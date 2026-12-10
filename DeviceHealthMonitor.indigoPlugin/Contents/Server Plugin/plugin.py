#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin.py
# Description: Device Health Monitor — scans all physical devices for offline/stale
#              status and sends consolidated Pushover alerts, AND auto-discovers
#              comms plugins, restarting any that crash or wedge.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        10-12-2026
# Version:     2.18.0
#
# Release history: docs/changelog.md in the repository.

import json
import math
import os
import os as _os
import shutil
import sys as _sys
import threading
import time
from datetime import date, datetime, timedelta

import indigo  # noqa — provided by Indigo runtime

_sys.path.insert(0, _os.getcwd())
try:
    from plugin_utils import log_startup_banner
except ImportError:
    log_startup_banner = None
try:
    import battery_logic as bl
except ImportError:          # a bundle without the module: tracking is off, the scan is not
    bl = None
try:
    from plugin_utils import as_bool
except ImportError:
    def as_bool(value, default=False):
        """Fallback for a bundled plugin_utils older than v1.3.

        Per-key import so a missing as_bool cannot also cost us the banner.
        """
        if isinstance(value, bool):
            return value
        if value is None or value == "":
            return default
        if isinstance(value, (int, float)):
            return bool(value)
        return str(value).strip().lower() in ("true", "1", "yes", "on")

# ---------------------------------------------------------------------------
# Device-level health checks: which plugins we know how to check, and how.
# (This is the per-DEVICE offline scan — distinct from the plugin watchdog,
# which auto-discovers and restarts whole plugins.)
# ---------------------------------------------------------------------------
MONITORED_PLUGINS = {
    "com.clives.indigoplugin.z2mbridge":               "z2m",
    "com.clives.indigoplugin.shellydirect":            "shelly",
    "com.clives.indigoplugin.shellyg1":                "shelly",
    "com.perceptiveautomation.indigoplugin.zwave":     "zwave",
    "com.clives.indigoplugin.ecowitt":                 "ecowitt",
    "com.clives.indigoplugin.esphomebridge":           "esphome",
    "uk.co.clives.ramses.esp":                         "ramses",
}

# What Show Plugin Info calls each watched plugin. Keyed like MONITORED_PLUGINS so the
# list is built from it and cannot drift: until 2.11.0 it was typed out by hand and
# still named five kinds of device after ESPHome and RAMSES ESP had been added.
MONITORED_LABELS = {
    "com.clives.indigoplugin.z2mbridge":               "Z2M",
    "com.clives.indigoplugin.shellydirect":            "ShellyDirect",
    "com.clives.indigoplugin.shellyg1":                "ShellyGen1",
    "com.perceptiveautomation.indigoplugin.zwave":     "Z-Wave",
    "com.clives.indigoplugin.ecowitt":                 "Ecowitt",
    "com.clives.indigoplugin.esphomebridge":           "ESPHome",
    "uk.co.clives.ramses.esp":                         "RAMSES ESP",
}


def monitored_protocols_label():
    """Every watched plugin, in MONITORED_PLUGINS order, for Show Plugin Info."""
    return ", ".join(MONITORED_LABELS.get(pid, pid) for pid in MONITORED_PLUGINS)


PUSHOVER_PLUGIN_ID = "io.thechad.indigoplugin.pushover"

# A device must have been latched offline at least this long to be in the daily
# reminder, so a device first reported shortly before the reminder is not sent twice.
# It was 1 until 2.15.0, and with the reminder at 9am anything that failed between
# 8am and 9am was paged twice inside the hour (HP Printer Power Plug, 07-11-2026:
# 08:48 then 09:48). The default for the reminderMinAgeHours setting.
REMINDER_MIN_AGE_HOURS = 12

# FLAP DAMPING. A device that has dropped out and come back more than this many
# times in the last FLAP_WINDOW_DAYS is flapping. The drop that takes it over the
# limit is reported once, saying how many, and its later drops are not sent to the
# phone until it has gone FLAP_QUIET_HOURS without one. The default for the
# flapLimitPerWeek setting; 0 switches the damping off.
#
# A rolling week, NOT a calendar day. Replayed against the [OFFLINE] lines of
# 27-10-2026 to 10-11-2026 (76 alerts, 14 days), a tally that reset at midnight
# would have sent 70 of the 76: the plugs drop once or twice a day for many days
# running (25 device-days with one drop, 8 with two, only 5 with four or more), so
# a daily count almost never reached its limit. This rule would have sent 36.
FLAP_LIMIT       = 3
FLAP_WINDOW_DAYS = 7
FLAP_QUIET_HOURS = 48
# A drop that was not sent, and has now lasted this long, is not another flap: it
# is sent as a device that has stayed offline. Of 185 outages with a recovery in
# the logs of October and November 2026 (measured 10-11-2026), 164 were over
# within 3 hours and the median was 40 minutes.
FLAP_MUTE_MAX_HOURS = 3

# Pushover cuts a body above this without saying so.
PUSHOVER_BODY_LIMIT = 1024


# ---------------------------------------------------------------------------
# Plain English for the phone (2.15.0)
# ---------------------------------------------------------------------------
# The raw reason ("errorState='unreachable'", "availability=offline, and not seen
# for 37 min (grace 30 min)") is the right thing for the Event Log and the wrong
# thing for a Pushover. Each check now hands back BOTH, on one object, so the two
# cannot drift and nothing has to guess a sentence from the raw text afterwards.

class Reason(str):
    """A raw reason for the log, carrying its plain-English form for a message.

    It IS the raw string, so every caller and test that compares or formats a
    reason keeps working. `plain` is a verb phrase that follows the device name
    ("has stopped answering"); `title` is the short form for a message title.
    """

    def __new__(cls, raw, plain="", title=""):
        obj       = super().__new__(cls, raw)
        obj.plain = plain or "has stopped answering"
        obj.title = title or "has stopped answering"
        return obj

    def also(self, raw_suffix, plain_suffix=""):
        """The same reason with more raw text, and optionally more plain text."""
        return Reason(f"{self}{raw_suffix}", f"{self.plain}{plain_suffix}", self.title)


def plain_of(reason):
    """(plain, title) for any reason, including a bare string from older code."""
    return (getattr(reason, "plain", "") or "has stopped answering",
            getattr(reason, "title", "") or "has stopped answering")


_NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven",
                 "eight", "nine", "ten", "eleven", "twelve")
_ORDINAL_WORDS = ("", "first", "second", "third", "fourth", "fifth", "sixth",
                  "seventh", "eighth", "ninth", "tenth", "eleventh", "twelfth")


def pushover_error_words(exc):
    """A Pushover send failure as plain words, for the WARNING line. (2.15.1)

    Indigo raises "unable to convert python exception" in the caller when the Pushover
    plugin's own action raised, which in practice means it could not reach the internet.
    """
    text = str(exc).strip()
    if "unable to convert python exception" in text:
        return "the Pushover plugin could not send it, most often because the internet is down"
    if text == "Pushover plugin not enabled":
        return "the Pushover plugin is switched off in Indigo"
    if text == "Pushover plugin enabled but not running":
        return "the Pushover plugin is enabled but has stopped running"
    return text or exc.__class__.__name__


def number_word(n):
    """Small whole numbers as a person says them: 'four', not '4'."""
    n = int(n)
    return _NUMBER_WORDS[n] if 0 <= n < len(_NUMBER_WORDS) else str(n)


def ordinal_word(n):
    n = int(n)
    if 1 <= n < len(_ORDINAL_WORDS):
        return _ORDINAL_WORDS[n]
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _counted(n, unit):
    if n == 1:
        return f"{'an' if unit == 'hour' else 'a'} {unit}"
    return f"{number_word(n)} {unit}s"


def span_words(hours):
    """A length of time in words: '37 minutes', 'over two hours', 'nearly three days'."""
    try:
        hours = max(float(hours), 0.0)
    except (TypeError, ValueError):
        return "some time"
    minutes = hours * 60.0
    if minutes < 1:
        return "less than a minute"
    if minutes < 59.5:
        return _counted(int(minutes + 0.5), "minute")
    value, unit = (hours, "hour") if hours < 47.5 else (hours / 24.0, "day")
    # From the WHOLE part, not the rounded value: rounding first called two and a
    # half days "nearly three days", and the number is the one fact in the sentence.
    n    = int(value)
    frac = value - n
    if frac >= 0.75:
        return f"nearly {_counted(n + 1, unit)}"
    return f"{'about' if frac < 0.15 else 'over'} {_counted(max(n, 1), unit)}"


def clock_words(when):
    """A time of day as a person says it: '4pm', '11:41am', 'midday', 'midnight'."""
    if when.minute == 0 and when.hour in (0, 12):
        return "midday" if when.hour == 12 else "midnight"
    hour = when.hour % 12 or 12
    tail = "am" if when.hour < 12 else "pm"
    return f"{hour}{tail}" if when.minute == 0 else f"{hour}:{when.minute:02d}{tail}"


def when_words(when, now):
    """A moment in words: '11:41am today', '4pm yesterday', '11:41am on Saturday'."""
    days = (now.date() - when.date()).days
    if days == 0:
        return f"{clock_words(when)} today"
    if days == 1:
        return f"{clock_words(when)} yesterday"
    if 1 < days < 7:
        return f"{clock_words(when)} on {when.strftime('%A')}"
    return f"{clock_words(when)} on {when.day} {when.strftime('%B')}"


# Where the devices a cut message leaves out can be read (2.17.0). A new alert logs
# an [OFFLINE] line for each device in the same scan, so the Event Log is true for it.
# The reminder and "stayed offline" messages repeat devices logged hours or days ago,
# so they point at the menu item that lists them now.
WHERE_EVENT_LOG = "in the Indigo Event Log"
WHERE_STALE_MENU = ("by Show Offline/Stale Devices in the Device Health Monitor "
                    "plugin menu")


def cap_body(sentences, limit=PUSHOVER_BODY_LIMIT, where=WHERE_EVENT_LOG):
    """Join one sentence per line, keeping WHOLE lines under Pushover's limit.

    Pushover cuts a long body in the middle of a word and says nothing. When
    lines have to be left out the last line says how many and where they are.
    """
    sentences = list(sentences)
    body = "\n".join(sentences)
    if len(body) <= limit:
        return body
    for keep in range(len(sentences) - 1, 0, -1):
        left = len(sentences) - keep
        tail = (f"{number_word(left).capitalize()} more "
                f"{'is' if left == 1 else 'are'} listed {where}.")
        body = "\n".join(sentences[:keep] + [tail])
        if len(body) <= limit:
            return body
    return sentences[0][:limit]


def error_reason(protocol, error_state):
    """A Reason for a device Indigo holds in an error state.

    The strings each plugin writes are known (see the checks below). One this
    table does not know is shown in quotes rather than dropped, so a fault added
    to a plugin later reaches the phone instead of vanishing.
    """
    raw  = f"errorState={error_state!r}"
    text = str(error_state).strip().lower()
    if protocol == "shelly" and text == "unreachable":
        return Reason(raw, "has stopped answering")
    if protocol == "shelly" and text == "wrong device":
        return Reason(raw, "has a different Shelly answering at its address",
                      "has the wrong device at its address")
    if protocol == "zwave" and text == "no ack":
        return Reason(raw, "is not answering the Z-Wave controller")
    if protocol == "ramses" and text == "valve silent":
        return Reason(raw, "has a radiator valve that has gone quiet",
                      "has a silent radiator valve")
    return Reason(raw, f'is reporting a fault, "{error_state}"', "is reporting a fault")

PLUGIN_ID      = "com.clives.indigoplugin.device-health-monitor"
PLUGIN_NAME    = "Device Health Monitor"
PLUGIN_VERSION = "2.18.0"

# Battery tracking (2.18.0). The library is the Battery Notes library (MIT) bundled
# beside plugin.py; battery_info.json holds the user's own cell type, count and
# changed date per device, in the same folder as the other files.
BATTERY_LIBRARY_FILE = os.path.join(_os.getcwd(), "battery_library.json")
BATTERY_INFO_FILE = os.path.expanduser(
    "~/Documents/Indigo/DeviceHealthMonitor/battery_info.json"
)

EXCLUSIONS_FILE = os.path.expanduser(
    "~/Documents/Indigo/DeviceHealthMonitor/exclusions.json"
)

# ---------------------------------------------------------------------------
# Quiet devices — per-device staleness thresholds.
# ---------------------------------------------------------------------------
# Some sensors are silent BY DESIGN. A cupboard presence sensor that only reports
# when the door opens goes days without a word and is perfectly healthy; against
# the 12-hour z2m default it was reported offline 17 times, once at 01:36. A health
# monitor that cries wolf gets swiped away without reading, and then a real outage
# looks exactly the same.
#
# Deliberately a longer THRESHOLD rather than an exclusion: a flat battery must
# still surface eventually. exclusions.json remains the way to ignore a device
# outright.
#
# Its own file, NOT a key inside exclusions.json. Until 2.17.0 _save_exclusions
# rebuilt that document from a literal dict, so anything kept there was destroyed by
# the next "Add All Offline Devices to Exclusions" click; it now keeps every key, but
# the two files still answer different questions.
QUIET_DEVICES_FILE = os.path.expanduser(
    "~/Documents/Indigo/DeviceHealthMonitor/quiet_devices.json"
)

# Ships EMPTY with a worked example. Seeding real device ids would paint in one
# person's install and mean nothing on anybody else's.
QUIET_DEVICES_EXAMPLE = [
    {"id": 123456789, "name": "Bathroom Cupboard Presence Sensor", "hours": 240,
     "note": "Example only — delete this and add your own. Reports just twice a "
             "week, so 10 days of silence is normal; a flat battery still alerts."},
    {"id": 987654321, "name": "Washing Machine Plug", "offline_hours": 336,
     "note": "Example only. Switched off at the wall between uses, so being away "
             "is normal — but a plug that never comes back is a dead plug, and "
             "two weeks says so."},
]

# Presence gate. A device that leaves with the people in the house (a car battery
# monitor that drops off the IoT network whenever the car is driven) is not offline
# while a named presence device reads away. The ids are one install's, so the file
# is never seeded and the plugin ships no entries: it is created by hand, beside
# quiet_devices.json, and an absent file means every device is judged as before.
PRESENCE_GATED_FILE = os.path.expanduser(
    "~/Documents/Indigo/DeviceHealthMonitor/presence_gated.json"
)
PRESENCE_STATES = ("home", "away")


def parse_presence_gated(data):
    """Parse presence_gated.json: a list of {"id", "presence_ids", "name"?}.

    Returns (by_id, problems). by_id maps the gated device's id to the list of
    presence device ids to read. A bad entry is reported and skipped, and a skipped
    entry is judged as before: the gate fails towards alerting, never away from it.
    """
    by_id, problems = {}, []
    if data is None:
        return by_id, problems
    if not isinstance(data, list):
        return by_id, ["the file must hold a list of entries"]
    for entry in data:
        if not isinstance(entry, dict):
            problems.append(f"not an object: {entry!r}")
            continue
        label = entry.get("name") or entry.get("id")
        try:
            dev_id = int(entry["id"])
            pids   = [int(p) for p in entry["presence_ids"]]
        except (KeyError, TypeError, ValueError):
            problems.append(f"{label!r} needs an integer 'id' and a list of integer 'presence_ids'")
            continue
        if not pids:
            problems.append(f"{label!r} has an empty 'presence_ids' list")
            continue
        by_id[dev_id] = pids
    return by_id, problems


def presence_gate_away(states):
    """Should an offline verdict for a presence-gated device be held back?

    `states` is the raw "presence" state of each presence device, None where it
    could not be read. The verdict is held back ONLY when every reading is a real
    answer ("home" or "away") and at least one says away. A missing, unknown or
    unreadable reading means alert as today: a gate that fails open would hide a
    genuine outage behind a sensor that has simply stopped answering.
    """
    if not states:
        return False
    if any(s not in PRESENCE_STATES for s in states):
        return False
    return "away" in states


_QUIET_BAD = object()   # distinct from None, which legitimately means "never"


def _quiet_hours(raw):
    """Coerce a quiet entry's 'hours': a non-negative number, or None for "never"."""
    if isinstance(raw, str) and raw.strip().lower() == "never":
        return None
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        return _QUIET_BAD
    return hours if hours >= 0 else _QUIET_BAD


def parse_quiet_devices(data):
    """Parse the quiet-devices document into two lookup maps.

    Returns (by_id, by_name, problems). A value is float hours, or None meaning
    "never alert on silence".

    Never raises. One malformed entry is reported in `problems` and skipped while
    the rest of the list still loads — a single bad hand-edit must not silently
    disable the exemption for every other device.

    TWO SEPARATE MAPS, deliberately. JSON object keys are always strings, so a map
    keyed by device would leave "1035480788" ambiguous between an id and a name.
    Keying ints and lowercased strings apart makes the collision impossible: a
    device NAMED "1035480788" can only ever match through by_name.
    """
    by_id, by_name, problems = {}, {}, []
    for entry in (data.get("quiet_devices") or []):
        if not isinstance(entry, dict):
            problems.append(f"{entry!r} is not an object")
            continue
        label = entry.get("name") or entry.get("id")
        # 'hours' became OPTIONAL in v2.4.0, when 'offline_hours' joined it in this
        # file. An entry carrying only a tolerance is a perfectly good entry and
        # must pass through here in silence — treating its absent 'hours' as a
        # malformed value logged a WARNING on every load about a correct file.
        # An entry with NEITHER key does nothing at all, so that IS worth saying.
        if entry.get("hours") in (None, ""):
            if entry.get("offline_hours") in (None, ""):
                problems.append(f"{label!r} sets neither 'hours' nor 'offline_hours'")
            continue
        hours = _quiet_hours(entry.get("hours"))
        if hours is _QUIET_BAD:
            problems.append(f"{label!r}: bad 'hours' value {entry.get('hours')!r}")
            continue
        if entry.get("id") not in (None, ""):
            try:
                by_id[int(entry["id"])] = hours
            except (TypeError, ValueError):
                problems.append(f"{label!r}: bad 'id' value {entry['id']!r}")
            continue
        name = str(entry.get("name") or "").strip().lower()
        if name:
            by_name[name] = hours
        else:
            problems.append(f"{entry!r} has neither 'id' nor 'name'")
    return by_id, by_name, problems


def parse_offline_tolerance(data):
    """Parse the optional 'offline_hours' on each quiet-devices entry.

    Returns (by_id, by_name, problems), same two-map shape and same reasoning as
    parse_quiet_devices — see that docstring for why ids and names are kept apart.

    A SEPARATE function reading the SAME file on purpose. 'hours' relaxes SILENCE;
    'offline_hours' relaxes BEING AWAY, whatever the signal. Two different
    questions about one device, so they get two knobs and two parsers, and the
    existing quiet-hours contract is left exactly as it was.

    Entries with no 'offline_hours' are skipped and appear in neither map, which
    is what keeps the default behaviour — alert as soon as the device is reported
    away — for every device nobody has said otherwise about.
    """
    by_id, by_name, problems = {}, {}, []
    for entry in (data.get("quiet_devices") or []):
        if not isinstance(entry, dict) or entry.get("offline_hours") in (None, ""):
            continue
        label = entry.get("name") or entry.get("id")
        hours = _quiet_hours(entry.get("offline_hours"))
        if hours is _QUIET_BAD:
            problems.append(
                f"{label!r}: bad 'offline_hours' value {entry.get('offline_hours')!r}")
            continue
        if entry.get("id") not in (None, ""):
            try:
                by_id[int(entry["id"])] = hours
            except (TypeError, ValueError):
                problems.append(f"{label!r}: bad 'id' value {entry['id']!r}")
            continue
        name = str(entry.get("name") or "").strip().lower()
        if name:
            by_name[name] = hours
        else:
            problems.append(f"{entry!r} has neither 'id' nor 'name'")
    return by_id, by_name, problems


def resolve_offline_tolerance(dev_id, dev_name, by_id, by_name):
    """How long this device may be out of contact before it counts as a fault.

    Returns (hours, configured). `configured` False means nobody has said anything
    about this device, so the answer is the long-standing one: report it the moment
    it is seen to be away. hours None (from "never") means tolerate indefinitely.

    Id wins over name, matching resolve_quiet_hours — a name can be edited in the
    Indigo UI at any time, an id cannot.
    """
    if dev_id in by_id:
        return by_id[dev_id], True
    key = str(dev_name or "").strip().lower()
    if key in by_name:
        return by_name[key], True
    return 0.0, False


def resolve_quiet_hours(dev_id, dev_name, default_hours, by_id, by_name):
    """Staleness threshold for one device: its quiet override, else the default.

    Id wins over name — naming a device by id is the more specific statement, and
    a name can be edited in the Indigo UI at any time.

    Returns (hours, overridden). hours is None when the device is set to "never",
    meaning never alert on silence. One source of truth for both the threshold and
    whether it was overridden, so the log text cannot drift from the decision.
    """
    if dev_id in by_id:
        return by_id[dev_id], True
    key = str(dev_name or "").strip().lower()
    if key in by_name:
        return by_name[key], True
    return default_hours, False


def parse_last_seen(raw):
    """A device's lastSeen state as a naive LOCAL datetime, or None if unreadable.

    Reads every shape zigbee2mqtt's last_seen setting can produce, and ESPHome's:
      * ISO text, with a 'T' or a space, with or without fractions of a second,
        with or without a time zone ('Z' or '+01:00'). A zoned value is turned into
        local time, because every age here is measured against datetime.now().
      * an epoch number, in seconds or milliseconds (z2m's 'epoch' option), as a
        number or as text.
    A result outside 2000-2100 is treated as unreadable rather than believed.
    Until 2.14.2 only '%Y-%m-%dT%H:%M:%S' and '%Y-%m-%d %H:%M:%S' were read.
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        if isinstance(raw, (int, float)) or str(raw).strip().replace(".", "", 1).isdigit():
            num = float(raw)
            if num > 1e11:                       # milliseconds
                num /= 1000.0
            seen = datetime.fromtimestamp(num)
        else:
            text = str(raw).strip()
            if not text:
                return None
            seen = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if seen.tzinfo is not None:
                seen = seen.astimezone().replace(tzinfo=None)
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    if not 2000 <= seen.year <= 2100:
        return None
    return seen


# ---------------------------------------------------------------------------
# Ecowitt feed — the states Ecowitt Weather Station keeps, read as it writes them.
# ---------------------------------------------------------------------------
# lastUpdate is written ONLY when a reading arrives ("%Y-%m-%d %H:%M:%S", local
# time; the gateway's own clock for the Main Gateway). lastUpdateAgeSec (gateway
# only) is rewritten every 60 s, counted from the plugin's start when nothing has
# arrived since. deviceOnline goes False after Ecowitt's stale timeout (5 min by
# default); connectionStatus (gateway only) reads Live / Stale / Offline.
ECOWITT_STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def ecowitt_feed_age_hours(states, now):
    """Hours since this Ecowitt device last delivered a reading, or None.

    Takes the OLDER of the two clocks. After an Ecowitt restart lastUpdateAgeSec
    starts again from zero while lastUpdate still holds the real last reading, so
    the age counter alone would forgive a dead gateway for one stale timeout per
    restart. A stamp in the future (a gateway clock running ahead) counts as no
    age at all rather than a negative one.
    """
    ages = []
    raw_age = states.get("lastUpdateAgeSec")
    if raw_age not in (None, ""):
        try:
            ages.append(max(float(raw_age), 0.0) / 3600.0)
        except (TypeError, ValueError):
            pass
    raw_stamp = states.get("lastUpdate")
    if raw_stamp:
        try:
            seen = datetime.strptime(str(raw_stamp).strip(), ECOWITT_STAMP_FORMAT)
            ages.append(max((now - seen).total_seconds(), 0.0) / 3600.0)
        except (TypeError, ValueError):
            pass
    return max(ages) if ages else None


def ecowitt_verdict(states):
    """Ecowitt's own view: True = it says offline, False = online, None = silent.

    deviceOnline can arrive as a bool or as the string "True"/"False", so it goes
    through as_bool rather than bool(). An ABSENT state is None, never online.
    """
    spoke   = False
    offline = False
    if states.get("deviceOnline") not in (None, ""):
        spoke = True
        if not as_bool(states.get("deviceOnline")):
            offline = True
    status = str(states.get("connectionStatus") or "").strip().lower()
    if status:
        spoke = True
        if status == "offline":
            offline = True
    return offline if spoke else None

# ---------------------------------------------------------------------------
# Plugin Watchdog — auto-discover and restart crashed or wedged comms plugins.
# ---------------------------------------------------------------------------
# Restarting the MCP bridge would sever the very channel Claude uses (and has a
# known reflector dead-zone on self-restart), so it is excluded in code and cannot
# be re-included. This plugin never restarts itself.
CLAUDEBRIDGE_ID = "com.clives.indigoplugin.claudebridge"

# Don't re-judge a plugin for this many minutes after WE restart it (let it come
# back up and re-establish before assessing running state / staleness again).
POST_RESTART_GRACE_MIN = 5

# Don't judge ANY plugin for this many minutes after this plugin starts, or after a
# gap between watchdog checks longer than WATCHDOG_GAP_MIN (the Mac slept, or Indigo
# was stopped). Plugins are still starting and devices have not reported yet, so
# "not running" and "no comm for N minutes" mean nothing for a while. The scan's own
# 30-second start-up wait was the only allowance before 2.13.1.
WATCHDOG_STARTUP_GRACE_MIN = 10
WATCHDOG_GAP_MIN           = 30


def watchdog_gap_limit(scan_interval_sec):
    """Minutes between two watchdog checks that mean the Mac slept or Indigo stopped. (2.16.0)

    Measured against the cadence, not a fixed 30. At the offered "Every 30 minutes"
    every gap is 30 minutes plus the scan's own run time, so a fixed 30 started a
    fresh start-up grace at every check and the watchdog never judged anything.
    """
    try:
        interval_min = float(scan_interval_sec) / 60.0
    except (TypeError, ValueError):
        interval_min = 10.0
    if not math.isfinite(interval_min) or interval_min < 0:
        interval_min = 10.0
    return max(float(WATCHDOG_GAP_MIN), 2.0 * interval_min + 5.0)


# A restart writes to a plugin's devices as it starts (Z-Wave Lock sets the lock's
# clock 30 seconds after every start, and writes lockAnswering in deviceStartComm),
# which refreshes their comm time. A comm no later than this many minutes after a
# restart is the restart's own doing, not the plugin hearing from anything.
RESTART_WRITES_MIN = 5

# The "restarting did not help" message is said once in this many days per plugin
# WHILE IT STAYS SILENT: the daily latches after the first are logged only. The
# moment one of its devices is heard from the count starts again, so a later death
# is told as a new event. The latch's line in the Event Log is never held back.
QUIET_LATCH_TELL_DAYS = 7

# The quiet latch is a limit that EXPIRES, and it forms only where 2.15.2 would
# have stopped anyway. A plugin that has gone quiet is restarted at each cooldown up
# to its daily cap, exactly as 2.15.2 did, so one that only needs a restart once
# its upstream is back gets it within a cooldown. The latch forms when the day's
# cap is reached and a full cap's worth of restarts for silence, one after another,
# brought no traffic at all (a restart after a crash never counts). It lapses at
# midnight, which is when 2.15.2 started restarting again: the plugin is given one
# restart (logged, not sent to the phone) and is latched again if that brings
# nothing back. So a quiet-by-design plugin costs the cap on its first day and one
# restart a day after, and a dead one gets its first restart of each day no later
# than 2.15.2 gave it. Tried and dropped during 2.17.0's review: a latch after ONE
# unhelpful restart, lapsing a day later, left a poller that needed a restart after
# a 20-minute outage down for 23 hours.

# A plugin's own quiet spells stretch its silence limit (2.17.0). A plugin whose
# devices speak every two hours, under the 60-minute discovered default, was
# restarted about 24 times and paged eight times in a week: the restart's own
# writes reset the clock, the next event came before the latch could judge, and the
# spell after went past the limit again. A spell counts only when it ended with the
# plugin speaking on its own. The restart record decides that, not how long the
# traffic took to come back: a spell with a restart of ours inside it is never
# learned (a slow speaker that a restart cured may not speak for an hour), unless
# the plugin was latched when it spoke and has not been restarted since, because a
# full cap of restarts had then been shown to make no difference. Nor is one
# learned across a sleep, a stop of this plugin, a crash or a plugin switched off
# (which is how a restart by a person shows, when a check catches it stopped). The
# limit becomes, plus a quarter and capped, the longer of
# the longest such spell in the last day and the second longest in the last week:
# one spell stretches it for a day, two keep it stretched. Spells older than a week
# are forgotten, so the stretch EXPIRES as behaviour changes; it is never an
# exemption. A plugin that has died never speaks, so it never stretches its limit.
LEARN_WINDOW_DAYS  = 7
LEARN_RECENT_HOURS = 24
LEARN_MIN_SPELLS   = 2
LEARN_MARGIN       = 1.25
LEARN_CAP_MIN      = 720
LEARN_SPELLS_KEPT  = 10
# A plugin with a tuned limit of its own (an override with stale_minutes, built in
# or in watchdog_plugins.json) is never stretched past this many times that limit:
# someone measured its cadence. One three-hour upstream outage that SigenEnergy
# Manager rode out by itself had stretched its 10 minutes to 237 for a day.
LEARN_TUNED_FACTOR = 3

# Quiet longer than any stretch (2.17.2). A plugin quiet by design for more than
# LEARN_CAP_MIN a day can never have that quiet learned, so each day it went past
# its limit, a restart did not help, the stretch was set aside, it was restarted up
# to the daily cap and paged, and then it spoke by itself: 43 restarts and 14 high-
# priority messages in a fortnight for a plugin quiet 16 hours a day. Now, when a
# silence longer than QUIET_CARRY_MIN_SPELL that restarts did not shorten ends with
# the plugin speaking by itself, those restarts are carried over to the next
# silence, if it starts within QUIET_CARRY_HOURS. There they count toward the cap
# of unhelpful restarts in a row, so one unhelpful restart latches the plugin. Only
# while the new silence is no longer than the one before it, plus LEARN_MARGIN, and
# that one is counted as no more than QUIET_CARRY_MAX_MIN however long it was: past
# that it is not the plugin's usual quiet, the carry is dropped, and it is restarted
# and reported as a new failure. Never for a plugin with a tuned limit of its own.
# The ceiling came from the audit of 2.17.2 as first written, which measured against
# the longest silence in the chain: a three-day outage that ended by itself, then a
# death three hours later, went unreported for 90 hours.
QUIET_CARRY_MIN_SPELL = LEARN_CAP_MIN
QUIET_CARRY_HOURS     = 24
QUIET_CARRY_MAX_MIN   = 1440

# Messages about a restart that Pushover could not take are kept (persisted with the
# restart counts) and sent at a later check. At most this many per plugin, none
# older than a day (2.17.0: a 21-day outage then sent 30 at once, each "sent late"),
# and at most WATCHDOG_RESEND_PER_CHECK in one check across all plugins.
WATCHDOG_OUTBOX_MAX           = 5
WATCHDOG_OUTBOX_MAX_AGE_HOURS = 24
WATCHDOG_RESEND_PER_CHECK     = 3

# A crash is restarted only when a plugin is seen not running at two checks in a
# row, at least this far apart (2.17.0). A single sample could land inside a restart
# someone else started (Woad, the user, a plugin update) and restart it on top.
CRASH_CONFIRM_SEC = 60
# The second look comes this many seconds after the first sighting (2.17.1), not
# at the next full check: waiting for the scan took a crash restart from about 3
# minutes in 2.15.2 to 13 (up to 20) at the 10-minute scan. Between checks the
# concurrent thread sleeps in steps of at most CRASH_WAIT_STEP_SEC, so a stop first
# seen from the Run Watchdog Now menu is looked at again on time too.
CRASH_RECHECK_SEC   = 90
CRASH_WAIT_STEP_SEC = 15

# Indigo's "never communicated" is a date in 2000, not None (the Conformance probes
# read "last comm 14 million minutes ago"). Anything before this is no comm at all.
COMM_SENTINEL_BEFORE = datetime(2001, 1, 1)
# The class itself, held apart from the module name `datetime`, which the tests
# replace with a frozen-clock subclass; isinstance against that would refuse a real one.
_DATETIME = datetime


def real_comm(when):
    """A lastSuccessfulComm that records real contact, or None. (2.16.0)"""
    if not isinstance(when, _DATETIME):
        return None
    try:
        return when if when >= COMM_SENTINEL_BEFORE else None
    except TypeError:
        return None


def clean_watchdog_policy(pol):
    """One rules-file policy with every value checked. Pure: (clean, problems). (2.16.0)

    The file is edited by hand, so each value is coerced here, once, instead of at
    every use. stale_minutes null or "never" is transmit-only; anything else must be
    a number of minutes above 0, or it is left out so the built-in limit applies.
    enabled goes through as_bool, so the text "false" switches watching off.
    max_per_day 0 or below means report only, never restart.
    """
    clean, problems = {}, []

    def number(value):
        if isinstance(value, bool):
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        return num if math.isfinite(num) else None

    for key, value in (pol or {}).items():
        if key == "stale_minutes":
            if value is None or (isinstance(value, str)
                                 and value.strip().lower() in ("never", "null", "none")):
                clean[key] = None
                continue
            num = number(value)
            if num is None or num <= 0:
                problems.append(f"stale_minutes {value!r} is not a number of minutes above 0, "
                                f"so the built-in limit is used")
                continue
            clean[key] = num
        elif key == "cooldown_minutes":
            num = number(value)
            if num is None or num < 0:
                problems.append(f"cooldown_minutes {value!r} is not a number of minutes, "
                                f"so the built-in cooldown is used")
                continue
            clean[key] = num
        elif key == "max_per_day":
            num = number(value)
            if num is None:
                problems.append(f"max_per_day {value!r} is not a whole number, "
                                f"so the built-in daily limit is used")
                continue
            clean[key] = max(int(num), 0)
        elif key == "enabled":
            clean[key] = as_bool(value, True)
        elif key == "health_state":
            # A device state the plugin keeps to say it is working (2.17.0).
            if not isinstance(value, str) or not value.strip():
                problems.append(f"health_state {value!r} is not the name of a device "
                                f"state, so no health state is read")
                continue
            clean[key] = value.strip()
        elif key == "healthy_value":
            if isinstance(value, (dict, list)):
                problems.append(f"healthy_value {value!r} is not a single value, so "
                                f"true is used")
                continue
            clean[key] = value
        else:
            clean[key] = value
    return clean, problems


def learned_quiet_limit(spells, base_min, now, ceiling_min=None):
    """A silence limit stretched by a plugin's own quiet spells, or None. Pure. (2.17.0)

    spells: [[iso end time, minutes], ...] as kept in the restart record. Only spells
    in the last LEARN_WINDOW_DAYS and longer than base_min count. The limit is
    LEARN_MARGIN times the longer of the longest spell that ended in the last
    LEARN_RECENT_HOURS and the LEARN_MIN_SPELLS-th longest in the window, capped at
    LEARN_CAP_MIN, and at ceiling_min too when one is given (a tuned plugin's own
    limit times LEARN_TUNED_FACTOR). None when nothing stretches the base.
    """
    try:
        base = float(base_min)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(base) or base <= 0:
        return None
    cutoff = now - timedelta(days=LEARN_WINDOW_DAYS)
    recent = now - timedelta(hours=LEARN_RECENT_HOURS)
    kept, fresh = [], []
    for item in spells or []:
        try:
            end, minutes = _DATETIME.fromisoformat(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if end > cutoff and math.isfinite(minutes) and minutes > base:
            kept.append(minutes)
            if end > recent:
                fresh.append(minutes)
    kept.sort(reverse=True)
    choices = list(fresh)
    if len(kept) >= LEARN_MIN_SPELLS:
        choices.append(kept[LEARN_MIN_SPELLS - 1])
    if not choices:
        return None
    limit = min(max(choices) * LEARN_MARGIN, float(LEARN_CAP_MIN))
    if ceiling_min is not None:
        try:
            ceiling = float(ceiling_min)
        except (TypeError, ValueError):
            ceiling = None
        if ceiling is not None and math.isfinite(ceiling) and ceiling > 0:
            limit = min(limit, ceiling)
    return limit if limit > base else None


def same_state_value(value, wanted):
    """Does a device state read the healthy value? Case and bool spelling ignored."""
    if isinstance(wanted, bool) or str(wanted).strip().lower() in ("true", "false"):
        text = str(value).strip().lower()
        if isinstance(value, bool) or text in ("true", "false", "1", "0", "yes", "no",
                                               "on", "off"):
            return as_bool(value) == as_bool(wanted)
        return False
    return str(value).strip().lower() == str(wanted).strip().lower()


def _limit_words(minutes):
    """A time limit as a person says it: '15 minutes', 'an hour', 'three hours'."""
    try:
        minutes = float(minutes)
    except (TypeError, ValueError):
        return "its time limit"
    if not math.isfinite(minutes):
        return "its time limit"
    if minutes >= 60 and minutes % 60 == 0:
        return _counted(int(minutes // 60), "hour")
    if minutes == int(minutes):
        # Words up to twelve and figures above, as span_words does (2.17.0): one
        # message said "twelve minutes" next to "5 minutes".
        return _counted(int(minutes), "minute")
    return f"{minutes:g} minutes"


def _times_word(n):
    n = int(n)
    return {1: "once", 2: "twice"}.get(n, f"{number_word(n)} times")


def _more_times(n):
    """'one more time', 'two more times'. (2.17.1)"""
    n = int(n)
    return f"{number_word(n)} more {'time' if n == 1 else 'times'}"


def restart_error_words(exc):
    """An error Indigo gave for a restart, safe for a Pushover sentence."""
    text = str(exc).strip() or exc.__class__.__name__
    text = text.encode("ascii", "replace").decode("ascii")
    for ch in "=|()\n\r\t":
        text = text.replace(ch, " ")
    text = " ".join(text.replace('"', "'").split())
    if len(text) > 200:
        text = text[:197].rstrip() + "..."
    return text


def _watchdog_detail(verdict, reason, present=False):
    """Why a plugin was judged failed, as the end of a sentence starting 'because'."""
    if verdict == "crashed":
        return "it has stopped running" if present else "it had stopped running"
    age, limit, n = (getattr(reason, "age_min", None), getattr(reason, "stale_min", None),
                     getattr(reason, "devices", None))
    try:
        usable = (n and math.isfinite(float(age)) and math.isfinite(float(limit)))
    except (TypeError, ValueError):
        usable = False
    if not usable:
        return "it has gone quiet" if present else "it had gone quiet"
    has = "has" if present else "had"
    if n == 1:
        lead = f"its one device {has} not been heard from"
    else:
        lead = f"none of its {number_word(n)} devices {has} been heard from"
    return (f"{lead} for {span_words(age / 60.0)}, and it is allowed "
            f"{_limit_words(limit)} of quiet")


def watchdog_text(kind, label, verdict="", reason="", now=None, count=0, cap=0,
                  error=None, restarted_at=None, state="", value=None, wanted=None,
                  devices=(), left=None):
    """Title and body of a watchdog Pushover, in plain English. Pure. (2.16.0)

    kind: restarted, dry_run, failed, needs_attention, dry_needs_attention,
    report_only, did_not_help or unhealthy. Until 2.16.0 these were raw text such as
    "wedged: newest of 1 device(s) last comm 70m ago (threshold 60m)".
    """
    now  = now or datetime.now()
    when = clock_words(now)
    cap_words = f"out of {number_word(cap)} allowed"
    if kind == "restarted":
        title = f"{label} was restarted"
        lines = [f"Device Health Monitor restarted {label} at {when} because "
                 f"{_watchdog_detail(verdict, reason)}.",
                 f"That is the {ordinal_word(count)} restart today, {cap_words}."]
    elif kind == "dry_run":
        title = f"{label} would have been restarted"
        lines = [f"Device Health Monitor would have restarted {label} at {when} because "
                 f"{_watchdog_detail(verdict, reason)}.",
                 "The watchdog is in dry run, so nothing was restarted.",
                 f"That is the {ordinal_word(count)} time today, {cap_words}."]
    elif kind == "failed":
        title = f"{label} could not be restarted"
        lines = [f"Device Health Monitor tried to restart {label} at {when} because "
                 f"{_watchdog_detail(verdict, reason)}, but Indigo would not restart it "
                 f"and said \"{restart_error_words(error)}\".",
                 f"That was the {ordinal_word(count)} try today, {cap_words}."]
    elif kind == "needs_attention":
        title = f"{label} needs attention"
        lines = [f"{label} is still not working, because "
                 f"{_watchdog_detail(verdict, reason, present=True)}.",
                 f"{number_word(count).capitalize()} "
                 f"{'restart' if count == 1 else 'restarts'} today "
                 f"{'has' if count == 1 else 'have'} not put it right, so the watchdog has "
                 f"stopped restarting it until tomorrow and it needs looking at.",
                 "Its own lines in the Indigo Event Log are the place to start."]
    elif kind == "dry_needs_attention":
        title = f"{label} would need attention"
        lines = [f"{label} is still not working, because "
                 f"{_watchdog_detail(verdict, reason, present=True)}.",
                 f"The watchdog is in dry run and would have restarted it "
                 f"{_times_word(count)} today.",
                 "Out of dry run it would now stop restarting it until tomorrow and ask "
                 "for it to be looked at."]
    elif kind == "report_only":
        title = f"{label} needs attention"
        lines = [f"{label} is not working, because "
                 f"{_watchdog_detail(verdict, reason, present=True)}.",
                 "It is set never to be restarted by the watchdog, so it needs looking at."]
    elif kind == "did_not_help":
        title = f"Restarting {label} did not help"
        since = when_words(restarted_at, now) if isinstance(restarted_at, _DATETIME) else "earlier"
        runs  = _as_int(count, 0)
        if runs >= 2:
            first = (f"Device Health Monitor has restarted {label} {_times_word(runs)} in "
                     f"a row, the last time at {since}, and none of its devices has been "
                     f"heard from in all that time, apart from what the plugin writes as "
                     f"it starts.")
        else:
            first = (f"Device Health Monitor last restarted {label} at {since}, and none "
                     f"of its devices has been heard from since, apart from what the "
                     f"plugin writes as it starts.")
        if left:
            # 2.17.1: sent before today's cap, when the run straddled midnight.
            then = (f"It will be restarted up to {_more_times(left)} today, as "
                    f"usual. If that brings nothing back, then until one of its devices is "
                    f"heard from the watchdog will try only one restart a day, and will "
                    f"not send a message about each one.")
        else:
            then = ("Restarts do not seem to cure silence like that, so until one of its "
                    "devices is heard from the watchdog will try only one restart a day, "
                    "and will not send a message about each one.")
        lines = [first,
                 then,
                 "If it stops running, it is still restarted and you are told.",
                 f"If {label} is quiet by design, give it \"stale_minutes\": null under "
                 f"overrides in watchdog_plugins.json. If it should be talking, it needs "
                 f"looking at."]
    elif kind == "unhealthy":
        names = [str(d) for d in devices] or ["one of its devices"]
        who   = (names[0] if len(names) == 1
                 else f"{', '.join(names[:-1])} and {names[-1]}")
        reads = "reads" if len(names) == 1 else "read"
        title = f"{label} says it is not working"
        lines = [f"{label} reports a fault of its own: {who} {reads} "
                 f"{restart_error_words(value)} for {restart_error_words(state)}, where "
                 f"{restart_error_words(wanted)} means all is well.",
                 "The watchdog does not restart a plugin for this, so it needs looking at.",
                 "You are not told again until it has read healthy and then gone wrong "
                 "again."]
    else:
        raise ValueError(f"unknown watchdog message kind {kind!r}")
    return title, cap_body(lines)

# The watchdog AUTO-DISCOVERS plugins to watch: any plugin that owns at least one
# enabled, configured device that has really communicated is a candidate, unless
# excluded. Crashed-detection (enabled but not running) applies to every candidate;
# staleness-detection uses a tuned threshold if we have one, else the discovered
# default (the Configure dialog's figure, 60 minutes to start with). That default is
# NOT generous for a plugin whose devices only report when something happens: the
# "restarting did not help" latch (2.16.0) is what stops one being restarted to the
# daily cap every day, and a tuned override is still the proper answer.

# Tuned per-plugin thresholds (applied to discovered plugins whose cadence we know).
#   stale_minutes / cooldown_minutes / max_per_day / enabled
#
# stale_minutes = None means TRANSMIT-ONLY: the plugin's devices have no inbound
# path, so lastSuccessfulComm only advances when we command them and its age says
# nothing about the plugin's health. Such a plugin is judged on crashed only.
# Do NOT use a large number for this — a threshold implies silence eventually
# means something, and for these devices it never does.
WATCHDOG_OVERRIDES = {
    "com.clives.indigoplugin.z2mbridge":                {"stale_minutes": 5,   "cooldown_minutes": 15, "max_per_day": 6, "enabled": True},
    "com.clives.indigoplugin.tasmotabridge":            {"stale_minutes": 8,   "cooldown_minutes": 15, "max_per_day": 6, "enabled": True},
    "com.clives.indigoplugin.esphomebridge":            {"stale_minutes": 10,  "cooldown_minutes": 20, "max_per_day": 4, "enabled": True},
    "com.clives.indigoplugin.sigenergy-energy-manager": {"stale_minutes": 10,  "cooldown_minutes": 20, "max_per_day": 4, "enabled": True},
    # EcoFlow Cloud v1.8+ actively polls each device every ~10s (River 3 / Delta 3 don't
    # stream passively), so lastSuccessfulComm stays fresh — a 60-min gap now means a
    # genuine wedge (dead MQTT + failed reconnect), not normal idle. Tightened 720->60.
    "com.clives.indigoplugin.ecoflowcloud":             {"stale_minutes": 60,  "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    "com.clives.indigoplugin.ecowitt":                  {"stale_minutes": 20,  "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    # RAMSES TRVs report infrequently (esp. summer, heating off) — lenient threshold.
    "uk.co.clives.ramses.esp":                          {"stale_minutes": 180, "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    # DahuaEvents' lastSuccessfulComm only advances on a detection or a stream
    # status CHANGE, not on continued healthy silence (dahua_worker.py's CameraWorker
    # confirms CONNECTED once, at stream-open, and never re-affirms it). A quiet
    # night with nobody about routinely produces 70min+ gaps with the stream fully
    # healthy — live-measured 03-Sep-2026: three false "wedged" restarts overnight,
    # capping out at "needs manual attention" for cameras that answered instantly
    # when checked. Genuine faults (dead heartbeat, camera-closed-stream) DO log a
    # RECONNECTING warning well inside a minute, so this plugin is not going blind —
    # it is only the SILENT-and-healthy case being tightened here. 240 min clears
    # the longest quiet gap seen so far (3h18m, 02-Sep) with margin.
    "com.clives.indigoplugin.dahuaevents":               {"stale_minutes": 240, "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    "com.clives.indigoplugin.shellydirect":             {"stale_minutes": 15,  "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    # ShellyGen1 is known HTTP-flaky — long threshold + low cap so we don't thrash it.
    "com.clives.indigoplugin.shellyg1":                 {"stale_minutes": 30,  "cooldown_minutes": 60, "max_per_day": 2, "enabled": True},
    # Humax Aura (TV) only comms when in use — staleness is not a wedge signal.
    "com.clives.indigoplugin.humaxaura":                {"stale_minutes": None, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True},
    # Broadlink RF devices are TRANSMITTERS. The fire, the blinds and anything else
    # they drive send nothing back, so lastSuccessfulComm moves only when we transmit.
    "com.clives.indigoplugin.broadlinkrf":              {"stale_minutes": None, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True},
    # Z-Wave Controller Backup has ONE device whose states change only when a user
    # runs Backup / Verify / Restore from its Configure dialog — there is no natural
    # interval to size a staleness threshold against, and idle-between-runs is the
    # plugin working as intended. Live-hit 13-Sep-2026 (the day it shipped): the
    # discovered default (60 min) restarted it three times chasing that idleness and
    # hit its own daily cap. Crashed-detection (which does not depend on comm age)
    # still catches a genuine wedge.
    "com.clives.indigoplugin.zwave-controller-backup":  {"stale_minutes": None, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True},
}

# Never auto-restart these. ClaudeBridge (MCP channel) and this plugin are added in
# code and cannot be re-included. The rest are native / virtual / derived / bridge /
# notification plugins where a restart is wrong, meaningless, or too disruptive to
# automate. Un-exclude one via "include" in the config file if you do want it watched.
WATCHDOG_DENYLIST = {
    "com.perceptiveautomation.indigoplugin.zwave",             # native — restart re-inits the whole Z-Wave mesh
    "com.perceptiveautomation.indigoplugin.devicecollection",  # virtual devices
    "com.perceptiveautomation.indigoplugin.timersandpesters",  # timers / pesters
    "com.GlennNZ.indigoplugin.HomeKitLink-Siri",               # HomeKit bridges
    "com.indigodomo.email",                                    # SMTP, no polling
    "com.howartp.clockdisplay",                                # clock display
    "com.howartp.lockmanager",                                 # derived lock logic
    "com.drjason.temp-adapter",                                # derived temperature
    "com.clives.indigoplugin.deviceactivitymonitor",           # derived activity / presence
    "com.clives.indigoplugin.appliancemonitor",                # derived appliance state
    "com.clives.universal-zwave-sensor",                       # derived from Z-Wave
    "io.thechad.indigoplugin.pushover",                        # notifications
}

# Policy for auto-discovered plugins with no tuned override. Not generous for an
# event-driven plugin (Z-Wave Lock was restarted to the cap three nights running in
# December 2026 at this default): the quiet latch limits that to one restart a day,
# learned quiet spells stretch the limit (2.17.0), and an override is the proper
# answer. stale_minutes ALWAYS comes
# from the "Auto-discovered default stale threshold" preference — from 2.11.0 the
# rules file cannot override it, because until then the file's copy silently won and
# the setting did nothing after the first run.
DISCOVERED_DEFAULT = {"stale_minutes": 60, "cooldown_minutes": 30, "max_per_day": 3, "enabled": True}

WATCHDOG_CONFIG_FILE = os.path.expanduser(
    "~/Documents/Indigo/DeviceHealthMonitor/watchdog_plugins.json"
)

# The config file OVERLAYS the code and was only ever written when absent, so any
# threshold tuned in a later release never reached an install that already had the
# file. On this install that shadowed BOTH the v2.1 EcoFlow 720->60 tightening and
# the v2.2 entry removal — neither had ever been in effect. The schema marker plus
# the frozen v1 baseline below let us undo that once, without discarding real edits.
#
# Schema 3 (2.11.0): 2.3.0 fixed that for OLD files but went on writing every NEW file
# with a full copy of the built-in limits, the never-restart list and the discovered
# default — so a file written by 2.3.0 to 2.10.2 froze the limits of the day it was
# written, and its discovered_default.stale_minutes outvoted the preference for good.
# A fresh file now holds only the user's own edits, and a schema-2 file is reconciled
# once against WATCHDOG_SHIPPED_OVERRIDES below.
WATCHDOG_SCHEMA = 3

# The v2.0 overrides that seeded every pre-schema file. An on-disk policy identical
# to its entry here was never touched by anyone, so the current code default wins.
# DO NOT update this to track WATCHDOG_OVERRIDES — it is a historical record of what
# was written, and rewriting it would make real user edits look like untouched seeds.
WATCHDOG_V1_BASELINE = {
    "com.clives.indigoplugin.z2mbridge":                {"stale_minutes": 5,    "cooldown_minutes": 15, "max_per_day": 6, "enabled": True},
    "com.clives.indigoplugin.tasmotabridge":            {"stale_minutes": 8,    "cooldown_minutes": 15, "max_per_day": 6, "enabled": True},
    "com.clives.indigoplugin.esphomebridge":            {"stale_minutes": 10,   "cooldown_minutes": 20, "max_per_day": 4, "enabled": True},
    "com.clives.indigoplugin.sigenergy-energy-manager": {"stale_minutes": 10,   "cooldown_minutes": 20, "max_per_day": 4, "enabled": True},
    "com.clives.indigoplugin.mqttexplorerbridge":       {"stale_minutes": 10,   "cooldown_minutes": 20, "max_per_day": 4, "enabled": True},
    "com.clives.indigoplugin.ecoflowcloud":             {"stale_minutes": 720,  "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    "com.clives.indigoplugin.ecowitt":                  {"stale_minutes": 20,   "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    "uk.co.clives.ramses.esp":                          {"stale_minutes": 180,  "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    "com.clives.indigoplugin.shellydirect":             {"stale_minutes": 15,   "cooldown_minutes": 30, "max_per_day": 3, "enabled": True},
    "com.clives.indigoplugin.shellyg1":                 {"stale_minutes": 30,   "cooldown_minutes": 60, "max_per_day": 2, "enabled": True},
    "com.clives.indigoplugin.humaxaura":                {"stale_minutes": 1440, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True},
}


def migrate_watchdog_config(data, v1_baseline):
    """Reconcile a pre-schema watchdog config against the baseline that seeded it.

    An on-disk policy EQUAL to its v1 baseline is an untouched default, so it is
    dropped and the current code default takes over. Anything that differs is a
    real edit and is kept, as is any plugin id we never shipped a default for.
    'exclude' and 'include' are preserved verbatim — that list is hand-curated.

    The one cost is that an edit which happens to match the old baseline exactly is
    reverted, which is harmless: that is precisely the case where the code default
    moving is the answer you wanted.

    Pure — plain dicts in, plain dicts out, so the riskiest change in this release
    is testable without breaking a live file.

    Returns (migrated_data, dropped_ids, kept_ids).
    """
    overrides    = dict(data.get("overrides") or {})
    dropped, kept = [], []
    for pid in sorted(overrides):
        baseline = v1_baseline.get(pid)
        if baseline is not None and overrides[pid] == baseline:
            dropped.append(pid)
        else:
            kept.append(pid)
    migrated = dict(data)
    migrated["overrides"] = {pid: overrides[pid] for pid in kept}
    migrated["schema"]    = 2     # the v1 -> v2 step; migrate_watchdog_config_v3 follows
    return migrated, dropped, kept


# Every built-in override a schema-2 file could have been seeded with: the values of
# WATCHDOG_OVERRIDES as shipped from 2.3.0 to 2.10.2, read from the git history on
# 27-09-2026. Like WATCHDOG_V1_BASELINE this is a HISTORICAL RECORD — do not update
# it to track WATCHDOG_OVERRIDES. From 2.11.0 no file is seeded with the built-ins,
# so nothing written later can need it.
WATCHDOG_SHIPPED_OVERRIDES = {
    "com.clives.indigoplugin.z2mbridge":                [{"stale_minutes": 5,    "cooldown_minutes": 15, "max_per_day": 6, "enabled": True}],
    "com.clives.indigoplugin.tasmotabridge":            [{"stale_minutes": 8,    "cooldown_minutes": 15, "max_per_day": 6, "enabled": True}],
    "com.clives.indigoplugin.esphomebridge":            [{"stale_minutes": 10,   "cooldown_minutes": 20, "max_per_day": 4, "enabled": True}],
    "com.clives.indigoplugin.sigenergy-energy-manager": [{"stale_minutes": 10,   "cooldown_minutes": 20, "max_per_day": 4, "enabled": True}],
    "com.clives.indigoplugin.ecoflowcloud":             [{"stale_minutes": 60,   "cooldown_minutes": 30, "max_per_day": 3, "enabled": True}],
    "com.clives.indigoplugin.ecowitt":                  [{"stale_minutes": 20,   "cooldown_minutes": 30, "max_per_day": 3, "enabled": True}],
    "uk.co.clives.ramses.esp":                          [{"stale_minutes": 180,  "cooldown_minutes": 30, "max_per_day": 3, "enabled": True}],
    "com.clives.indigoplugin.dahuaevents":              [{"stale_minutes": 240,  "cooldown_minutes": 30, "max_per_day": 3, "enabled": True}],
    "com.clives.indigoplugin.shellydirect":             [{"stale_minutes": 15,   "cooldown_minutes": 30, "max_per_day": 3, "enabled": True}],
    "com.clives.indigoplugin.shellyg1":                 [{"stale_minutes": 30,   "cooldown_minutes": 60, "max_per_day": 2, "enabled": True}],
    "com.clives.indigoplugin.humaxaura":                [{"stale_minutes": 1440, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True},
                                                         {"stale_minutes": None, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True}],
    "com.clives.indigoplugin.broadlinkrf":              [{"stale_minutes": None, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True}],
    "com.clives.indigoplugin.zwave-controller-backup":  [{"stale_minutes": None, "cooldown_minutes": 60, "max_per_day": 2, "enabled": True}],
}

WATCHDOG_FILE_COMMENTS = {
    "_comment":  "Device Health Monitor — plugin watchdog policy (auto-discovering).",
    "_comment2": "The watchdog auto-discovers any plugin that owns comms devices. "
                 "'overrides' holds only YOUR per-plugin limits (stale_minutes / "
                 "cooldown_minutes / max_per_day / enabled) — a plugin not listed uses "
                 "the plugin's current built-in limits, and a key you leave out keeps its "
                 "built-in value. 'exclude' adds plugin ids never to restart; the built-in "
                 "never-restart list always applies. 'include' takes a plugin off that "
                 "built-in list. 'discovered_default' can change cooldown_minutes / "
                 "max_per_day / enabled for discovered plugins with no limits of their own; "
                 "their stale threshold is set in the plugin's Configure dialog.",
    "_comment4": "'Show Watchdog Status' lists the policy actually in force for every "
                 "watched plugin.",
}


def migrate_watchdog_config_v3(data, shipped, denylist, discovered_default, dialog_stale):
    """Reconcile a schema-2 file: drop what it was seeded with, keep what was edited.

    * An override equal to ANY built-in value we ever shipped for that plugin is an
      untouched seed and is dropped, so the current built-in applies. The one cost is
      the same as the v1 step: an edit that matches an old built-in exactly is reverted.
    * An 'exclude' entry already on the built-in never-restart list is dropped — the
      code applies that list anyway, and a copy would outlive a later change to it.
    * 'discovered_default' loses any key equal to the built-in, and always loses
      stale_minutes, which lives in the Configure dialog from now on. Where the file's
      figure was the one really in force and the dialog was never moved off its
      starting value, the file's figure is handed back as 'adopt_stale' so the caller
      can carry it into the dialog and nothing the user set is lost.

    Pure — plain values in, plain values out. Returns (migrated, report).
    """
    overrides     = dict(data.get("overrides") or {})
    dropped, kept = [], []
    for pid in sorted(overrides):
        if overrides[pid] in (shipped.get(pid) or []):
            dropped.append(pid)
        else:
            kept.append(pid)

    exclude          = list(data.get("exclude") or [])
    dropped_excludes = [pid for pid in exclude if pid in denylist]

    dd         = dict(data.get("discovered_default") or {})
    had_stale  = "stale_minutes" in dd
    file_stale = dd.pop("stale_minutes", None)
    dd         = {k: v for k, v in dd.items() if discovered_default.get(k, object()) != v}

    adopt = None
    try:
        file_num = float(file_stale) if file_stale is not None else None
    except (TypeError, ValueError):
        file_num = None
    if (file_num is not None and file_num > 0 and file_num != dialog_stale
            and dialog_stale == discovered_default.get("stale_minutes")):
        adopt = file_num

    migrated = dict(data)
    migrated["overrides"]          = {pid: overrides[pid] for pid in kept}
    migrated["exclude"]            = [pid for pid in exclude if pid not in denylist]
    migrated["discovered_default"] = dd
    migrated.update(WATCHDOG_FILE_COMMENTS)
    migrated["schema"] = WATCHDOG_SCHEMA
    report = {
        "dropped":          dropped,
        "kept":             kept,
        "dropped_excludes": dropped_excludes,
        "file_stale":       file_stale if had_stale else None,
        "adopt_stale":      adopt,
    }
    return migrated, report


import logging


_LOG_LEVELS = {
    "DEBUG":   logging.DEBUG,
    "INFO":    logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR":   logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _lvl(level):
    """Map a level NAME to a Python logging int.

    indigo.server.log(level=...) wants an int. A STRING is silently ignored
    and the line logs as plain Info, which hid every WARNING and ERROR raised
    through log() until this was corrected (21-07-2026).
    """
    if isinstance(level, int):
        return level
    return _LOG_LEVELS.get(str(level).upper(), logging.INFO)


def log(message, level="INFO"):
    indigo.server.log(f"[{datetime.now().strftime('%H:%M:%S.%f')[:-3]}] {message}", level=_lvl(level))


def _as_float(value, fallback):
    """Coerce a config value to float, returning fallback on blank/None/non-numeric.

    Indigo re-serialises every textfield as a STRING once a dialog has been saved,
    and a cleared field comes back as "". A bare float("") raises ValueError in
    __init__, which stops the plugin loading altogether. The fallback is coerced
    too, so a string default can never leak unconverted into arithmetic.
    """
    try:
        if value not in (None, ""):
            return float(value)
    except (TypeError, ValueError):
        pass
    try:
        return float(fallback)
    except (TypeError, ValueError):
        return fallback


def _as_int(value, fallback):
    """Coerce a config value to int, returning fallback on blank/None/non-numeric.
    The fallback is coerced too so a string default can't leak into arithmetic."""
    try:
        if value not in (None, ""):
            return int(value)
    except (TypeError, ValueError):
        pass
    try:
        return int(fallback)
    except (TypeError, ValueError):
        return fallback


# Every numeric setting, checked the same way in the dialog and at load (2.17.0).
# key: (label, default, lowest allowed, highest allowed or None, whole numbers only).
# A blank, non-numeric, infinite or nan value falls back to the default; one out of
# range is brought to the nearest end of it. Where 0 means "off" (mains Z-Wave checks,
# the z2m grace, the flap damping, the reminder age) 0 is allowed. Until 2.17.0 a
# watchdog limit of 0 restarted every discovered plugin to its daily cap, and 0 for
# z2m, Ecowitt or battery Z-Wave paged every device.
PREF_LIMITS = {
    "scanIntervalMinutes":     ("Scan interval", 10, 1, 1440, True),
    "zwave_battery_hours":     ("Battery device threshold", 24, 1, None, False),
    "zwave_mains_hours":       ("Mains device quiet time", 6, 0, None, False),
    "ecowitt_hours":           ("Ecowitt no-reading threshold", 24, 1, None, False),
    "z2m_stale_hours":         ("Z2M device stale threshold", 12, 1, None, False),
    "z2mOfflineGraceMinutes":  ("Grace before trusting an offline flag", 30, 0, None, False),
    "dailyReminderHour":       ("Reminder hour", 9, 0, 23, True),
    "reminderMinAgeHours":     ("Only remind after this many hours",
                                REMINDER_MIN_AGE_HOURS, 0, None, False),
    "flapLimitPerWeek":        ("Drops in a week before alerts stop", FLAP_LIMIT, 0, None, True),
    "watchdogDefaultStaleMin": ("Auto-discovered default stale threshold", 60, 5, None, False),
    "batteryLowPercent":       ("Battery low level", 30, 1, 99, True),
}


def check_pref(key, raw):
    """(value, problem) for one numeric setting. Pure. problem is "" when it is fine."""
    label, default, low, high, whole = PREF_LIMITS[key]
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default, ""
    try:
        num = float(raw)
    except (TypeError, ValueError):
        num = None
    if num is None or not math.isfinite(num):
        return default, f"{label} must be a number; {raw!r} is not, so {default:g} is used"
    if whole and num != int(num):
        return default, (f"{label} must be a whole number; {raw!r} is not, so "
                         f"{default:g} is used")
    if num < low:
        return (int(low) if whole else float(low)), (
            f"{label} cannot be below {low:g}; {raw!r} is, so {low:g} is used")
    if high is not None and num > high:
        return (int(high) if whole else float(high)), (
            f"{label} cannot be above {high:g}; {raw!r} is, so {high:g} is used")
    return (int(num) if whole else num), ""


class Plugin(indigo.PluginBase):

    def __init__(self, pluginId, pluginDisplayName, pluginVersion, pluginPrefs):
        super().__init__(pluginId, pluginDisplayName, pluginVersion, pluginPrefs)

        # One lock for every piece of state the scan, the watchdog and the menu items
        # share (2.17.0). Menu callbacks run on the plugin's main thread while
        # runConcurrentThread runs the same code on its own, and nothing kept them
        # apart: a menu click mid-scan could send a page twice, restart a plugin
        # twice inside its cooldown, or end a cycle with "dictionary changed size".
        # Re-entrant, because a menu item calls code that takes it again.
        self._lock = threading.RLock()
        # In memory as well as in pluginPrefs (2.17.0): saving the Configure dialog
        # writes back every pref as it was when the dialog opened, which could undo a
        # reminder sent while it was open and send it a second time that day.
        self._last_reminder_day = str(pluginPrefs.get("last_reminder_day", "") or "")
        self._pref_problems: set[str] = set()
        self._apply_prefs(pluginPrefs)

        # device_id -> datetime first alerted
        self.alerted: dict[int, datetime] = {}
        # When each quiet mains Z-Wave node was last poked. In memory only:
        # a restart re-probes them all, which is ~10 frames and costs nothing.
        self._zwave_probed: dict[int, datetime] = {}
        # z2m device_id -> {"seen": lastSeen when we last asked, "strikes": int}.
        # In memory only, like _zwave_probed: a restart re-asks every flagged
        # device, which costs a handful of frames and cannot suppress anything.
        self._z2m_probes: dict[int, dict] = {}
        # device_id -> when the device was LAST HEARD FROM, stored with the latch
        # (2.15.0). The latch time is when a threshold tripped, which for a silent
        # sensor is hours after it actually stopped: the Living Room Left window
        # sensor last reported at 11:41 on 07-11-2026 and was latched at 12:41 the
        # next day, so the reminder said "offline since 12:41 08-Nov". Only present
        # where the protocol has an honest clock; see _last_heard.
        self.last_heard: dict[int, datetime] = {}
        # device_id -> when (ISO) its latest drop was latched WITHOUT a Pushover,
        # because the device was already known to be flapping. Persisted, so a
        # restart cannot turn "not sent yet" into "never sent": a muted device
        # still offline after FLAP_MUTE_MAX_HOURS is sent as having stayed offline.
        self._muted: dict[int, str] = {}
        # device_id -> the times of its new outages in the last FLAP_WINDOW_DAYS,
        # and device_id -> when the one "keeps dropping out" message was sent.
        # Both persisted: the count runs over a week, so a restart must not lose it.
        self._drops: dict[int, list[datetime]]   = {}
        self._flap_noticed: dict[int, datetime] = {}
        self._restore_alerted()
        # Device ids whose alert we could not deliver — so a Pushover outage keeps
        # retrying instead of latching the device as "already alerted" (see _run_scan).
        self._undelivered: set[int] = set()

        # Offline flags the z2m grace held back, counted per day so a device that
        # flaps all day is still reported once — see _note_flap. In memory only:
        # the worst a restart can do is reset a day's tally, and the alternative
        # (persisting it) would make a restart able to SUPPRESS the report.
        self._flap_day: str            = date.today().isoformat()
        self._flap_counts: dict[int, int] = {}
        self._flap_said: set[int]      = set()

        # Ids of WATCHED devices that were disabled at the last scan, so a change
        # either way is logged once. None until the first scan, which logs a summary.
        self._disabled_ids: set[int] | None = None
        # Devices already warned about for an unreadable lastSeen (2.14.2).
        self._unreadable_seen: set[int] = set()

        # Exclusion list (set of lowercase device names) for the device-level scan
        self.excluded_names: set[str] = set()
        self._load_exclusions()

        # Quiet devices — per-device staleness overrides for sensors that are
        # silent BY DESIGN (a cupboard door opened twice a week).
        self.quiet_by_id: dict[int, float | None]   = {}
        self.quiet_by_name: dict[str, float | None] = {}
        # Away tolerance — how long a device may be OUT OF CONTACT before it counts
        # as a fault (a plug switched off at the wall between uses). Same file,
        # different question: 'hours' relaxes silence, 'offline_hours' relaxes
        # absence. Empty maps mean the original behaviour everywhere.
        self.offline_tol_by_id: dict[int, float | None]   = {}
        self.offline_tol_by_name: dict[str, float | None] = {}
        self._load_quiet_devices()
        # Presence gate — gated device id -> the presence device ids to read.
        self.presence_gated_by_id: dict[int, list[int]] = {}
        self._load_presence_gated()

        # pluginId -> {"last_restart": iso|None, "restarts_today": int, "day": str, "cap_alerted": bool,
        #              plus the dry-run twins last_dry_run / dry_runs_today / dry_cap_alerted}
        self.restart_state: dict = {}
        self._restore_watchdog_state()
        # Resolved config (seeded from code, overlaid by the editable JSON file)
        self.watchdog_overrides: dict          = {}
        self.watchdog_exclude: set             = set()
        self.watchdog_discovered_default: dict = {}
        # The last rules file that parsed (2.16.0). A file broken by a hand edit
        # keeps this in force rather than dropping its excludes and overrides, and
        # staleness restarts are held until it reads again (crash restarts carry on).
        self._watchdog_last_good: tuple | None = None
        self._watchdog_file_broken: bool       = False
        self._watchdog_bad_mtime               = None
        self._policy_warned: set[str]          = set()
        self._load_watchdog_config()
        # Start-up / wake grace for the watchdog (see WATCHDOG_STARTUP_GRACE_MIN).
        # In memory on purpose: a restart of this plugin should start a fresh grace.
        self._watchdog_last_run: datetime | None    = None
        self._watchdog_grace_until: datetime | None = None
        # When the current unbroken run of checks began (2.17.0): a quiet spell is
        # learned only if this plugin watched all of it. pid -> the newest comm that
        # was the plugin speaking for itself (not a restart's own writes); and pid ->
        # when it was first seen not running, for the two-check crash rule.
        self._watching_since: datetime | None = None
        self._natural_comm: dict[str, datetime] = {}
        # pid -> the latest check at which that comm was still its newest.
        self._natural_seen: dict[str, datetime] = {}
        self._not_running_seen: dict[str, datetime] = {}
        # time.monotonic() at which a plugin first seen stopped is looked at again
        # (2.17.1), or None. Monotonic, so a clock change cannot stall the scan.
        self._crash_recheck_due: float | None = None
        self._health_bad: set[str] = set()
        # Pushover delivery (2.17.0): one WARNING when it starts failing, one line
        # when it recovers, the retries in between only in debug.
        self._pushover_down_since: datetime | None = None
        self._pushover_fail_new = False
        # Monitored plugins that are not running, so their devices are skipped.
        self._paused_seen: dict[str, str] = {}
        self._paused_said: dict[str, tuple] = {}
        # Problems already logged for each policy file, and exclusion names that
        # match no device, so each is said once per change, not every ten minutes.
        self._file_problems_said: dict[str, frozenset] = {}
        self._dead_exclusions_said: set[str] = set()

        # Battery tracking (2.18.0): device id -> {"level", "level_at", "replaced"},
        # the ids last told about, and the library and the user's file.
        self._battery_records: dict[int, dict] = {}
        self._battery_told: list[str] = []
        self._battery_index = ({}, [])
        self._battery_problem_said: set[str] = set()
        self._battery_loaded = False
        self._restore_battery_state()

        # Startup banner moved to showPluginInfo on demand (revised 25-May-2026 per Jay).

    def _apply_prefs(self, values):
        """Read every preference into its attribute, guarded.

        One home for the lot, called from both __init__ and closedPrefsConfigUi —
        they used to carry the same nine lines twice, which is how a pref gets
        added to one and forgotten in the other.
        """
        # Every number through check_pref (2.17.0): blank, rubbish, inf and nan fall
        # back to the default, out of range is brought into range, each with a
        # WARNING the first time it is seen.
        num = {}
        for key in PREF_LIMITS:
            value, problem = check_pref(key, values.get(key))
            num[key] = value
            said = self.__dict__.setdefault("_pref_problems", set())
            if problem and problem not in said:
                said.add(problem)
                log(f"Setting: {problem}.", level="WARNING")
        self.debug                     = as_bool(values.get("showDebugInfo", False))
        self.scan_interval_sec         = int(num["scanIntervalMinutes"]) * 60
        self.zwave_battery_hours       = float(num["zwave_battery_hours"])
        self.zwave_mains_hours         = float(num["zwave_mains_hours"])
        self.ecowitt_hours             = float(num["ecowitt_hours"])
        self.z2m_stale_hours           = float(num["z2m_stale_hours"])
        # How long a z2m device must ALSO have been silent before its own
        # availability=offline flag is paged. 0 disables the grace entirely.
        self.z2m_offline_grace_min     = float(num["z2mOfflineGraceMinutes"])
        # Plugin watchdog (auto-discovering).
        # as_bool, not bool: Indigo re-serialises a saved checkbox as the STRING
        # "false", and bool("false") is True — which would silently switch dry-run
        # back ON and quietly disable every real restart.
        self.watchdog_enabled          = as_bool(values.get("watchdogEnabled", True), True)
        self.watchdog_dry_run          = as_bool(values.get("watchdogDryRun", True), True)
        self.watchdog_discovered_stale = float(num["watchdogDefaultStaleMin"])
        # Daily reminder of devices still offline (2.14.0). Hour 0-23.
        self.daily_reminder            = as_bool(values.get("dailyReminder", True), True)
        self.daily_reminder_hour       = int(num["dailyReminderHour"])
        # How long a device must have been reported before the reminder repeats it
        # (2.15.0). 0 is "remind about everything". float() accepts "inf" and "nan":
        # infinity would switch the reminder off without a word, and nan would let
        # every device through, so check_pref refuses both.
        self.reminder_min_age_hours    = float(num["reminderMinAgeHours"])
        # Drops a device may have in a week before it is called flapping and its
        # further drops stop being sent (2.15.0). 0 = no damping.
        self.flap_limit                = int(num["flapLimitPerWeek"])
        # Battery tracking (2.18.0). Tracking and the report are on by default; the
        # phone message is off, because a house may already have one owner of battery
        # messages and two would say everything twice.
        self.battery_tracking          = as_bool(values.get("batteryTracking", True), True)
        self.battery_low_percent       = int(num["batteryLowPercent"])
        self.battery_notify            = as_bool(values.get("batteryNotify", False), False)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def startup(self):
        log(f"{PLUGIN_NAME} v{PLUGIN_VERSION} started — {len(MONITORED_PLUGINS)} device protocols, "
            f"watchdog {'ON' if self.watchdog_enabled else 'OFF'} "
            f"({'dry-run' if self.watchdog_dry_run else 'LIVE'}, auto-discover, "
            f"{len(self.watchdog_exclude)} excluded), {len(self.excluded_names)} device exclusion(s), "
            f"{len(self.quiet_by_id) + len(self.quiet_by_name)} quiet device(s), "
            f"{len(self.offline_tol_by_id) + len(self.offline_tol_by_name)} away tolerance(s)")

    def shutdown(self):
        self._persist_alerted()
        self._persist_watchdog_state()
        log(f"{PLUGIN_NAME} shutting down")

    def validatePrefsConfigUi(self, valuesDict):
        """Refuse a number the plugin cannot use, field by field. (2.17.0)

        Blank is allowed (the default applies). Rubbish, infinity, nan and values
        out of range are refused with the reason under the field.
        """
        errors = indigo.Dict()
        for key in PREF_LIMITS:
            raw = valuesDict.get(key)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            _, problem = check_pref(key, raw)
            if problem:
                errors[key] = problem.split(";")[0] + "."
        if errors:
            return False, valuesDict, errors
        return True, valuesDict

    def closedPrefsConfigUi(self, valuesDict, userCancelled):
        if not userCancelled:
            with self._state_lock():
                self._apply_prefs(valuesDict)
                self._load_watchdog_config()
                # The dialog wrote back every hidden pref as it stood when it opened
                # (F52). Put this session's state back over it.
                self.pluginPrefs["last_reminder_day"] = self.__dict__.get(
                    "_last_reminder_day", "")
                self._persist_alerted()
                self._persist_watchdog_state()
                self._persist_battery_state()
            log("Preferences updated")

    def _state_lock(self):
        """The shared-state lock; created here too for a Plugin built without __init__."""
        return self.__dict__.setdefault("_lock", threading.RLock())

    # ------------------------------------------------------------------
    # Main scan + watchdog loop
    # ------------------------------------------------------------------

    def runConcurrentThread(self):
        self.sleep(30)  # brief delay to let Indigo finish loading devices
        while True:
            self._run_cycle()
            self._wait_for_next_cycle()

    def _wait_for_next_cycle(self):
        """Sleep one scan interval, waking for the second look at a stopped plugin. (2.17.1)

        Sleeps in steps of at most CRASH_WAIT_STEP_SEC through self.sleep, so a stop
        of this plugin is never held up, and the lock is taken only for the re-check
        itself, never across a sleep, so a menu item is never kept waiting.
        """
        end = time.monotonic() + float(self.scan_interval_sec)
        while True:
            now = time.monotonic()
            due = self.__dict__.get("_crash_recheck_due")
            if due is not None and now >= due:
                self._crash_recheck_due = None
                try:
                    with self._state_lock():
                        self._recheck_stopped_plugins()
                except self.StopThread:
                    raise
                except Exception as e:
                    log(f"Cycle error in the second look at a stopped plugin: {e}",
                        level="ERROR")
                continue
            left = end - now
            if left <= 0:
                return
            step = min(left, float(CRASH_WAIT_STEP_SEC))
            if due is not None:
                step = min(step, max(due - now, 0.5))
            self.sleep(step)

    def _run_cycle(self):
        """One scan and one watchdog check, each stage in its own try. (2.16.0)

        Until 2.16.0 one try covered the lot, so a fault in the device scan that
        recurred every cycle also switched off the plugin watchdog for as long as
        it lasted. The watchdog now runs whatever the scan does.
        """
        stages = (
            ("reloading the device files", self._reload_device_files),
            ("the device scan",            self._run_scan),
            ("battery tracking",           self._run_battery_scan),
            ("reloading the watchdog rules", self._load_watchdog_config),
            ("the plugin watchdog",        self._run_plugin_watchdog),
        )
        for what, stage in stages:
            try:
                with self._state_lock():
                    stage()
            except self.StopThread:
                raise
            except Exception as e:
                log(f"Cycle error in {what}: {e}", level="ERROR")

    def _reload_device_files(self):
        self._load_exclusions()       # reload each cycle — edits take effect without restart
        self._load_quiet_devices()    # same, so a quiet threshold can be tuned live
        self._load_presence_gated()   # and the presence gate

    def _run_scan(self):
        now       = datetime.now()
        pending   = []   # [(dev_id, name, reason)] offline and not yet notified
        recovered = []
        heard: dict[int, datetime | None] = {}   # pending dev_id -> last heard from
        self._prune_drops(now)
        self._z2m_no_clock_now = set()           # filled by _check_z2m (2.16.0)

        disabled_now: dict[int, str] = {}   # watched, not excluded, disabled: id -> name
        # Monitored plugins that are not running and that the watchdog is dealing
        # with. Their devices are skipped only from the second scan in a row that
        # finds them so; until then, and for every other stopped plugin, devices
        # are checked exactly as 2.15.2 checked them.
        paused = self._paused_monitored_plugins()
        before = self.__dict__.get("_paused_seen") or {}
        skip   = {pid for pid, why in paused.items() if before.get(pid) == why}
        skipped: dict[str, int] = {}
        names_seen: set[str] = set()
        for dev in indigo.devices:
            names_seen.add(str(dev.name).lower())
            if not dev.enabled:
                if (MONITORED_PLUGINS.get(dev.pluginId) is not None
                        and dev.name.lower() not in self.excluded_names):
                    disabled_now[dev.id] = dev.name
                    self._note_disabled(dev)
                continue
            if dev.name.lower() in self.excluded_names:
                # Excluding a device by hand-editing the file used to leave any
                # existing latch stuck for good — the skip happens before the
                # recovery branch below, so it could never be cleared. Two Z2M
                # bridge devices had been listed as outstanding since 12-Jun-2026.
                # (The "Add Offline Devices to Exclusions" menu already did this.)
                if self.alerted.pop(dev.id, None) is not None:
                    log(f"Cleared alert for now-excluded device {dev.name}")
                self._undelivered.discard(dev.id)
                continue

            if dev.pluginId in skip:
                # Its states are frozen while its plugin is stopped (2.17.0): a
                # ShellyDirect device would read online for ever. Not checked, and
                # its latch neither set nor cleared, until the plugin runs again.
                # Only where the watchdog is restarting that plugin or has told
                # you about it: the plugin's own fault is then the news.
                skipped[dev.pluginId] = skipped.get(dev.pluginId, 0) + 1
                continue

            is_offline, reason = self._check_device_health(dev)
            if is_offline is None:
                continue  # device type not monitored

            if is_offline:
                if dev.id in self.alerted:
                    continue                      # already notified for this outage
                # Log in full the first time. On a sustained delivery outage the
                # device stays in _undelivered and we stop repeating the line every
                # scan interval — _send_pushover's own WARNING is the heartbeat.
                if dev.id not in self._undelivered:
                    log(f"[OFFLINE] {dev.name}: {reason}", level="WARNING")
                    # A new outage, as against a retry of an alert that could not
                    # be delivered: counted once, for the flap damping.
                    self._note_drop(dev.id, now)
                pending.append((dev.id, dev.name, reason))
                heard[dev.id] = self._last_heard(dev, now)
            else:
                # A quiet mains Z-Wave node gets poked rather than accused. Silence
                # cannot separate healthy from dead here (measured 09-09-2026 — the
                # two interleave from 2191h to 15098h), but a ping can, and it sets
                # the errorState this check already trusts. See zwave_probe_due.
                # Guarded per device (2.16.0): one odd node must not end the scan.
                try:
                    self._probe_quiet_zwave(dev, now)
                except Exception as e:
                    log(f"Could not check whether to probe {dev.name}: {e}", level="WARNING")
                # Clear an undelivered entry silently: it recovered before we ever
                # managed to tell anyone, so there is no alert to report recovery from.
                self._undelivered.discard(dev.id)
                if dev.id in self.alerted:
                    del self.alerted[dev.id]
                    recovered.append(dev.name)
                    log(f"[RECOVERED] {dev.name}")

        self._note_disabled_changes(disabled_now)
        self._warn_z2m_no_clock()
        self._note_paused_plugins(paused, skipped, now)
        self._warn_dead_exclusions(names_seen)

        # A deleted device is never seen by the loop above, so its latch could
        # never be cleared and it sat in alerted_json for good — two devices
        # deleted on 27-Jul-2026 were still listed as outstanding alerts.
        for dev_id in [i for i in self.alerted if i not in indigo.devices]:
            del self.alerted[dev_id]
            self._undelivered.discard(dev_id)
            log(f"Cleared alert for deleted device {dev_id}")

        if pending:
            # Latch ONLY on a delivered alert. Latching inside the loop meant a
            # Pushover outage marked the device "already alerted", so the outage was
            # logged and never notified — the WaterLeakMonitor v1.8 bug class.
            #
            # FLAP DAMPING (2.15.0), for every protocol. A device within its
            # limit of drops for the week is sent as before. The drop that takes
            # it OVER the limit is sent once, saying how many times it has gone.
            # Later drops are latched without a Pushover and written to the log
            # until the device has gone FLAP_QUIET_HOURS without one, and any of
            # them that lasts FLAP_MUTE_MAX_HOURS is sent after all (see
            # _send_stayed_offline), so the damping can delay a page by that long
            # but never lose one.
            limit = self.flap_limit
            page, silent = [], []
            for dev_id, name, reason in pending:
                count = len(self._drops.get(dev_id, ())) or 1
                if limit > 0 and count > limit and dev_id in self._flap_noticed:
                    silent.append((dev_id, name, count))
                else:
                    flap = count if (limit > 0 and count > limit) else 0
                    page.append((dev_id, name, reason, heard.get(dev_id), flap))
            for dev_id, name, count in silent:
                self.alerted[dev_id] = now
                self._muted[dev_id]  = now.isoformat()
                self._undelivered.discard(dev_id)
                if heard.get(dev_id) is not None:
                    self.last_heard[dev_id] = heard[dev_id]
                log(f"[FLAPPING] {name}: offline again, {count} times in the last "
                    f"{FLAP_WINDOW_DAYS} days. Not sent to Pushover; it is sent if it "
                    f"stays offline for {FLAP_MUTE_MAX_HOURS} hours.", level="WARNING")
            if page:
                if self._alert_pushover([item[1:] for item in page]):
                    for dev_id, _, _, last, flap in page:
                        self.alerted[dev_id] = now
                        self._undelivered.discard(dev_id)
                        if last is not None:
                            self.last_heard[dev_id] = last
                        if flap:
                            self._flap_noticed[dev_id] = now
                else:
                    for dev_id, _, _, _, _ in page:
                        self._undelivered.add(dev_id)

        self._send_stayed_offline(now)
        self._persist_alerted()
        self._maybe_send_daily_reminder(now)

        if self.debug:
            log(f"Scan complete — {len(pending)} new offline, {len(recovered)} recovered, "
                f"{len(self.alerted)} total outstanding, {len(self._undelivered)} undelivered")

    def _prune_drops(self, now):
        """Forget drops older than the flap window, and notices with none left."""
        cutoff = now - timedelta(days=FLAP_WINDOW_DAYS)
        self._drops = {dev_id: kept for dev_id, times in self._drops.items()
                       if (kept := [t for t in times if t > cutoff])}
        self._flap_noticed = {k: v for k, v in self._flap_noticed.items() if k in self._drops}

    def _note_drop(self, dev_id, now):
        """Record one new outage for the flap damping.

        A device that was told off for flapping and has since gone
        FLAP_QUIET_HOURS without a drop has settled: its notice is forgotten, so
        this drop is sent. If it is still over the limit for the week that one
        message says so again, and the quiet starts over.
        """
        times = self._drops.setdefault(dev_id, [])
        if dev_id in self._flap_noticed and (
                not times or self._hours_since(times[-1], now) >= FLAP_QUIET_HOURS):
            del self._flap_noticed[dev_id]
        times.append(now)

    def _send_stayed_offline(self, now):
        """Send any drop that was held back as a flap and has not come back.

        Called after the scan loop, so a device still in both `alerted` and
        `_muted` was seen offline in this very scan (a recovery clears its latch
        there). Without this a device that flapped and then died for good was
        only ever a [FLAPPING] line in the log. The mute is dropped only when
        the message is delivered, so a Pushover outage retries at every scan,
        and it is persisted, so a restart cannot lose it either.
        """
        stayed = sorted((self.alerted[i], i) for i in self._muted
                        if i in self.alerted
                        and self._hours_since(self.alerted[i], now) >= FLAP_MUTE_MAX_HOURS)
        lines, names, ids = [], [], []
        for since, dev_id in stayed:
            try:
                name = indigo.devices[dev_id].name
            except Exception:
                continue            # deleted; the scan clears its latch
            lines.append(f"{name} dropped out at {when_words(since, now)} and this time "
                         f"it has not come back.")
            names.append(name)
            ids.append(dev_id)
        if not lines:
            return
        if len(lines) == 1:
            title = f"{names[0]} has stayed offline"
        else:
            title = f"{number_word(len(lines)).capitalize()} devices have stayed offline"
        if self._send_pushover(title, cap_body(lines, where=WHERE_STALE_MENU), priority="0"):
            for dev_id in ids:
                del self._muted[dev_id]
            log(f"Pushover alert sent: {len(lines)} flapping device(s) stayed offline")
            self._persist_alerted()
        else:
            self._log_undelivered(f"NOT DELIVERED - {len(lines)} flapping device(s) "
                                  f"stayed offline, retrying next scan")

    def _last_heard(self, dev, now=None):
        """When this device last genuinely spoke, or None where nothing honest says.

        Z2M and ESPHome keep their own lastSeen state. Ecowitt keeps the time of
        its last reading. A BATTERY Z-Wave node reports on its wake-up cadence, so
        its lastSuccessfulComm is a fair clock; a MAINS node's is not (it only
        tracks when the node was last used, and healthy ones read thousands of
        hours stale, see _check_zwave), so a mains node gives None.
        Shelly and RAMSES give None ON PURPOSE: their plugins write a state when
        the device goes away, and Indigo refreshes lastSuccessfulComm on any state
        write, so that clock reads "a moment ago" on a device that has just died
        (the measurement is in away_clock). A message then says when the device
        was FOUND offline, which is true, rather than guess when it stopped.
        Never raises, and never returns a time in the future.
        """
        now = now or datetime.now()
        try:
            protocol = MONITORED_PLUGINS.get(getattr(dev, "pluginId", ""))
            states   = getattr(dev, "states", None) or {}
            if protocol in ("z2m", "esphome"):
                last = parse_last_seen(states.get("lastSeen"))
            elif protocol == "ecowitt":
                age  = ecowitt_feed_age_hours(states, now)
                last = None if age is None else now - timedelta(hours=age)
            elif protocol == "zwave":
                battery = getattr(dev, "batteryLevel", None)
                last    = dev.lastSuccessfulComm if battery is not None else None
            else:
                last = None
            if not isinstance(last, datetime) or last > now:
                return None
            return last
        except Exception:
            return None

    def _note_disabled(self, dev):
        """A watched device is disabled: clear its latch and say so once. (2.14.1)

        Clearing the latch matters twice over: a disabled device is not being
        checked, so 'still offline' is no longer known, and if it is re-enabled
        while still dead it must be reported afresh rather than sit under an old
        latch that never alerts again.
        """
        self._undelivered.discard(dev.id)
        if self.alerted.pop(dev.id, None) is not None:
            log(f"Cleared alert for now-disabled device {dev.name} — it is not "
                f"checked while disabled, and is reported afresh if it is "
                f"re-enabled still offline")
        if self._disabled_ids is not None and dev.id not in self._disabled_ids:
            log(f"{dev.name} has been disabled in Indigo — it is no longer being "
                f"checked until it is enabled again", level="WARNING")

    def _note_disabled_changes(self, disabled_now):
        """Log re-enabled devices, and on the first scan list the disabled ones."""
        if self._disabled_ids is None:
            if disabled_now:
                names = ", ".join(sorted(disabled_now.values(), key=str.lower))
                log(f"{len(disabled_now)} watched device(s) are disabled in Indigo and "
                    f"not checked: {names}", level="WARNING")
        else:
            for dev_id in self._disabled_ids - set(disabled_now):
                try:
                    dev = indigo.devices[dev_id]
                except Exception:
                    continue            # deleted while disabled; nothing to watch
                if dev.enabled:
                    log(f"{dev.name} has been enabled again — it is being checked")
        self._disabled_ids = set(disabled_now)

    def _paused_monitored_plugins(self):
        """{pid: why} for each monitored plugin that has stopped AND is the watchdog's to mend.

        As first written for 2.17.0 this named every monitored plugin that was not
        installed, switched off or not running, and the scan skipped their devices
        with only a line in the log. With the Z-Wave interface off, a battery
        sensor silent for 30 hours was then never reported, where 2.15.2 paged it.
        So a plugin is named here only when it is enabled, not running, and watched
        by this plugin's own watchdog, which restarts it or sends a message about
        the plugin itself. A plugin on the never-restart list (Z-Wave among them),
        one the watchdog does not watch, a watchdog that is switched off, and a
        plugin that is switched off or not installed all keep 2.15.2's behaviour:
        their devices are checked, and a silent one is reported.

        Fails towards checking: a plugin that cannot be looked up, or answers
        oddly, is treated as running.
        """
        paused = {}
        for pid in MONITORED_PLUGINS:
            try:
                wrapper = indigo.server.getPlugin(pid)
                if not wrapper.isInstalled() or not wrapper.isEnabled():
                    continue
                if wrapper.isRunning():
                    continue
                if self._watchdog_handles(pid):
                    paused[pid] = "is not running"
            except Exception:
                continue
        return paused

    def _watchdog_handles(self, pid):
        """Will the plugin watchdog restart this plugin, or report it, when it stops?"""
        if not self.watchdog_enabled:
            return False
        if pid in (CLAUDEBRIDGE_ID, self.pluginId) or pid in self.watchdog_exclude:
            return False
        devs = [d for d in indigo.devices
                if d.pluginId == pid and d.enabled and d.configured]
        return pid in self._discover_candidates({pid: devs})

    def _note_paused_plugins(self, paused, skipped, now):
        """Say which plugins' devices are not being checked: once per change, and daily."""
        said  = self.__dict__.setdefault("_paused_said", {})
        today = now.strftime("%Y-%m-%d")
        for pid, why in paused.items():
            n = skipped.get(pid, 0)
            if not n:
                continue
            if said.get(pid) == (why, today):
                continue
            label = MONITORED_LABELS.get(pid, pid)
            log(f"{label} {why}, so its {number_word(n)} "
                f"{'device is' if n == 1 else 'devices are'} not being checked until it "
                f"is running again: what they show was frozen when it stopped. The "
                f"watchdog restarts it, and tells you if it cannot.",
                level="WARNING")
            said[pid] = (why, today)
        for pid in list(said):
            if pid not in paused:
                del said[pid]
                log(f"{MONITORED_LABELS.get(pid, pid)} is running again, so its devices "
                    f"are being checked again")
        self._paused_seen = dict(paused)

    def _warn_dead_exclusions(self, names_seen):
        """Name exclusions that match no device, once per change. (2.17.0)

        An exclusion is matched by name, so one left behind when its device went
        would silently exclude a new device given the same name.
        """
        dead = {n for n in self.excluded_names if n not in names_seen}
        said = self.__dict__.setdefault("_dead_exclusions_said", set())
        new  = sorted(dead - said)
        self._dead_exclusions_said = dead
        if not new:
            return
        shown = ", ".join(f'"{n}"' for n in new[:10])
        log(f"{EXCLUSIONS_FILE} excludes {shown}, but no device has "
            f"{'that name' if len(new) == 1 else 'those names'}. "
            f"{'It excludes' if len(new) == 1 else 'They exclude'} nothing today, but would "
            f"silently exclude a new device given {'that name' if len(new) == 1 else 'one of them'}: "
            f"take {'it' if len(new) == 1 else 'them'} out if the device has gone.",
            level="WARNING")

    # ------------------------------------------------------------------
    # Per-protocol device health checks
    # ------------------------------------------------------------------

    def _check_device_health(self, dev):
        """Returns (is_offline: bool, reason: str) or (None, None) if not monitored."""
        protocol = MONITORED_PLUGINS.get(dev.pluginId)
        if protocol is None:
            return None, None

        try:
            if protocol == "z2m":
                offline, reason = self._check_z2m(dev)
            elif protocol == "shelly":
                offline, reason = self._check_shelly(dev)
            elif protocol == "zwave":
                offline, reason = self._check_zwave(dev)
            elif protocol == "ecowitt":
                offline, reason = self._check_ecowitt(dev)
            elif protocol == "esphome":
                offline, reason = self._check_esphome(dev)
            elif protocol == "ramses":
                offline, reason = self._check_ramses(dev)
            else:
                return None, None
            if offline:
                offline, reason = self._apply_offline_tolerance(dev, reason)
            if offline and self._presence_gate_suppresses(dev):
                if self.debug:
                    log(f"{dev.name}: {reason} — held back, a presence device reads away")
                # NO VERDICT, not (False, ""), which means HEALTHY (2.16.0). A device
                # already latched offline was announced [RECOVERED] on every outing
                # and paged again as a new outage when the person came home.
                return None, None
            return offline, reason
        except Exception as e:
            log(f"Error checking {dev.name}: {e}", level="ERROR")

        return None, None

    # A node that answers three probes with nothing at all is not going to start.
    MAX_FRUITLESS_PROBES = 3

    @staticmethod
    def zwave_probe_strikes(previous_strikes, comm_at_probe, comm_now):
        """Fruitless probes in a row for this node.

        A status request that LANDS makes the device reply, which moves
        lastSuccessfulComm. If it has not moved, the probe went nowhere.

        That matters because Indigo refuses some devices outright — 09-09-2026,
        both Loft Repeater endpoints answered the very first probe round with
        `device "..." does not support status request command`, logged as a
        Z-Wave ERROR. It is LOGGED, not raised, so it cannot be caught, and
        `supportsStatusRequest` is True on both, so the capability flag cannot
        be trusted either. Left alone that is two permanent errors every period
        in a log Log_Error_Watch reads and pages on — noise this plugin created.

        Counting strikes is the one signal that works, and it self-heals: a
        node that ever does answer resets to zero and is probed normally again.
        """
        if comm_at_probe is None or comm_now != comm_at_probe:
            return 0
        try:
            return int(previous_strikes or 0) + 1
        except (TypeError, ValueError):
            return 1

    @staticmethod
    def zwave_probe_due(silent_hours, threshold_hours, hours_since_probe):
        """Should this quiet mains Z-Wave node be poked to see if it is there?

        SILENCE CANNOT BE THE VERDICT ON A MAINS NODE, and the 09-09-2026
        measurement is emphatic. Sorted by how long each had been quiet, the
        healthy and the dead interleave completely:

            2191 h  En Suite Floor Heating Switch      HEALTHY (pings fine)
            2192 h  En Suite Floor Heating Thermostat  DEAD
            3196 h  Loft Repeater Dimmable Load        HEALTHY
            4907 h  Garage Loft Repeater Smart Plug    HEALTHY
            5545 h  HP Printer Power Plug              DEAD
           15098 h  Bedroom 3 Repeater Smart Plug      DEAD

        No threshold separates those. A mains node nobody commands is simply
        quiet, for months, and that is normal — which is exactly what the
        29-05-2026 decision found and why this check was retired.

        A PING separates them perfectly. The network optimise that morning
        reached all eleven healthy nodes and failed on all three dead ones, and
        a hand-sent status request set errorState='no ack' on those three
        within seconds — the signal the check already trusts, which nothing had
        ever caused to be set because nobody commands an idle repeater.

        So silence does not raise an alert here. It schedules a POKE, and
        errorState delivers the verdict on the next scan. Three devices had
        been dead for 91, 231 and 629 days without one word from this plugin.

        Rate-limited to one probe per node per threshold period: the point is
        to notice within hours, not to poll.
        """
        if threshold_hours is None:
            return False
        try:
            silent = float(silent_hours)
            thresh = float(threshold_hours)
        except (TypeError, ValueError):
            return False
        if thresh <= 0 or silent <= thresh:
            return False
        if hours_since_probe is None:
            return True
        try:
            return float(hours_since_probe) >= thresh
        except (TypeError, ValueError):
            return True

    @staticmethod
    def away_clock(pluginId, states, last_successful_comm, now=None):
        """When this device was last GENUINELY in contact, or None.

        `lastSuccessfulComm` is the right clock for most protocols here, and the
        WRONG one for ESPHome and z2m. ESPHomeBridge writes connected=False and
        status=Disconnected from INSIDE its reconnect loop, on every failed
        attempt (its plugin.py:1311), and Indigo refreshes lastSuccessfulComm on
        any state write. So a node that has been unreachable for hours reports a
        comm time of seconds ago, and an away tolerance measured from it would
        never expire — the device could never be reported at all, which is the
        exact fault this whole change exists to fix.

        Measured 08-09-2026: an Athom freezer monitor dropped at 21:06:27, and
        at 21:08:02 its lastSuccessfulComm was 30 SECONDS old while its own
        `lastSeen` stood frozen at 21:04:23. `lastSeen` is the honest clock, and
        being a device STATE it survives a plugin restart exactly as
        lastSuccessfulComm does — so the standing rule that our own notice must
        never be the clock is kept.

        Z2M JOINED THAT LIST ON 18-09-2026, and the measurement is emphatic. The
        Dining Room Temperature and Humidity Sensor had been silent since
        16-09 04:22 — 67.2 hours — while its lastSuccessfulComm read 0.08 hours
        old, because z2mbridge keeps writing `availability` to it and every write
        refreshes the comm time. So the 12-hour z2m staleness threshold could
        never fire on ANY device: the one check meant to notice a dead Zigbee node
        was inert, and only the availability flag ever caught one.

        Safe to switch, measured before switching rather than after: over the
        seven days to 18-09-2026 only 2 of 61 z2m devices had a silence longer
        than 12 hours, and both were real faults (this sensor at 26.3 h in that
        window, Hall-Bedroom Motion Sensor at 20.6 h). The contact sensors cap at
        4.1 hours, so the default threshold keeps threefold headroom.
        """
        if MONITORED_PLUGINS.get(pluginId) in ("esphome", "z2m"):
            # Unparseable gives None rather than a guess: returning the comm time
            # here would reinstate the never-expiring tolerance. _device_clock
            # logs it, so the lost check is never silent (2.14.2).
            return parse_last_seen((states or {}).get("lastSeen"))
        return last_successful_comm

    def _device_clock(self, dev):
        """away_clock for a device, warning ONCE per device if its lastSeen is unreadable.

        An unreadable lastSeen turns off the silence check and the away tolerance
        for that device, so it must be said, once, and said again if it recurs after
        a readable value. A missing or empty lastSeen is not warned about: that is a
        device which has not reported one yet, and the callers already say so.
        """
        states = getattr(dev, "states", None)
        last   = self.away_clock(getattr(dev, "pluginId", ""), states, dev.lastSuccessfulComm)
        raw    = (states or {}).get("lastSeen") if states is not None else None
        unreadable = (last is None and raw not in (None, "")
                      and MONITORED_PLUGINS.get(getattr(dev, "pluginId", "")) in ("esphome", "z2m"))
        # Created on first use as well as in __init__, so a Plugin built without
        # __init__ (several tests do) cannot lose its health check to an AttributeError.
        warned = self.__dict__.setdefault("_unreadable_seen", set())
        if not unreadable:
            warned.discard(dev.id)
        elif dev.id not in warned:
            warned.add(dev.id)
            log(f"{dev.name}: cannot read its lastSeen value {raw!r}, so its "
                f"'not seen for' check and any away tolerance are not working for it. "
                f"Please report this value so the plugin can be taught to read it.",
                level="WARNING")
        return last

    def _apply_offline_tolerance(self, dev, reason):
        """Hold back a verdict for a device that is allowed to be away a while.

        Applied CENTRALLY, to every protocol and every kind of verdict, so the rule
        reads as one sentence: a device is reported unhealthy once it has been out
        of contact for longer than its own tolerance. Sniffing the reason string to
        tell a reported fault from a silence timeout would be the same rule with a
        fragile seam down the middle.

        The clock is the device's own record of when it last spoke — see
        away_clock — and NOT the moment we first noticed. That matters: our own
        notice is in memory, so a plugin restart would reset it and a device could
        sit inside a fresh grace period for ever, alerting never. The last time it
        actually spoke cannot be reset by anything we do.

        A device that has NEVER communicated is reported straight away however long
        the tolerance. There is no start point to measure from, and a device that
        has not once spoken is a pairing fault rather than a plug at the wall — the
        same call _check_zwave already makes for a battery node.
        """
        tol, configured = resolve_offline_tolerance(
            dev.id, dev.name, self.offline_tol_by_id, self.offline_tol_by_name)
        if not configured:
            return True, reason
        if tol is None:
            return False, ""
        # getattr on states too: this runs for every protocol, and only the
        # ESPHome branch reads them — a device object without them must not
        # take the whole health check down.
        last = self._device_clock(dev)
        if last is None:
            return True, Reason(
                f"{reason} — never communicated, so the away tolerance cannot apply",
                *plain_of(reason))
        away = self._hours_since(last)
        if away <= tol:
            return False, ""
        return True, Reason(f"{reason}; away {away:.1f}h (tolerance {tol:g}h)",
                            *plain_of(reason))

    def _check_z2m(self, dev):
        # Check silence first: availability can sit stale at "online" after a
        # bridge MQTT wedge (the Jane Lamp case, 29-05-2026), so a device that
        # has stopped talking is reported whatever the flag says.
        #
        # The clock is the device's own `lastSeen`, NOT lastSuccessfulComm — see
        # away_clock for the 18-09-2026 measurement that made this leg inert.
        last = self._device_clock(dev)
        if last is not None:
            thresh, quiet = self._threshold_for(dev, self.z2m_stale_hours)
            hours = self._hours_since(last)
            if thresh is not None and hours > thresh:
                note = " — quiet device" if quiet else ""
                return self._z2m_probe_verdict(dev, Reason(
                    f"not seen for {hours:.1f}h (threshold {thresh:g}h{note})",
                    f"has not been heard from for {span_words(hours)}",
                    "has gone quiet"))
        elif ((getattr(dev, "states", None) or {}).get("lastSeen") in (None, "")
              and getattr(dev, "deviceTypeId", "") not in self.Z2M_NO_LAST_SEEN_TYPES):
            # No lastSeen at all: zigbee2mqtt's last_seen setting is off (its
            # default), or the device has not reported yet. The silence check
            # cannot run, which _warn_z2m_no_clock says once per device (2.16.0).
            self.__dict__.setdefault("_z2m_no_clock_now", set()).add(dev.id)
        # A quiet device is exempt from SILENCE, never from a fault the stack has
        # actively reported. z2m marking it offline is exactly that.
        avail = dev.states.get("availability", "")
        if avail == "offline":
            verdict, reason = self._z2m_offline_verdict(dev, last)
            if not verdict:
                return verdict, reason
            return self._z2m_probe_verdict(dev, reason)
        self._z2m_probes.pop(dev.id, None)
        if last is None and avail != "online":
            # No clock and no availability (z2mbridge seeds it as "", and
            # zigbee2mqtt's availability is off by default): there is no evidence
            # either way, so no verdict, rather than calling it healthy (2.16.0).
            return None, None
        return False, ""

    # z2mbridge devices that never carry a last-seen time, whatever zigbee2mqtt's
    # settings: the coordinator and groups. Not named in the warning (2.17.0).
    Z2M_NO_LAST_SEEN_TYPES = frozenset({"z2mCoordinator", "z2mGroupLight", "z2mGroupRelay"})

    def _warn_z2m_no_clock(self):
        """One WARNING naming z2m devices newly found with no lastSeen. (2.16.0)

        Without it, an install on zigbee2mqtt's defaults (last_seen off) could
        never have a Zigbee device reported for going quiet, and nothing said so.
        Said once per device; a device that gains a lastSeen and loses it again is
        named again.
        """
        now_ids = self.__dict__.get("_z2m_no_clock_now") or set()
        warned  = self.__dict__.get("_z2m_no_clock_warned") or set()
        new_ids = sorted(now_ids - warned)
        self._z2m_no_clock_warned = set(now_ids)
        if not new_ids:
            return
        names = []
        for dev_id in new_ids:
            try:
                names.append(indigo.devices[dev_id].name)
            except Exception:
                names.append(str(dev_id))
        shown = ", ".join(names[:10])
        if len(names) > 10:
            shown += f" and {number_word(len(names) - 10)} more"
        count = number_word(len(names)).capitalize()
        log(f"{count} Zigbee {'device has' if len(names) == 1 else 'devices have'} no "
            f"last-seen time from zigbee2mqtt, so {'it' if len(names) == 1 else 'they'} "
            f"cannot be checked for going quiet: {shown}. A device that has only just "
            f"joined gets one when it first reports. If they all say this, turn on "
            f"last_seen in zigbee2mqtt's settings (Advanced, Last seen, ISO 8601).",
            level="WARNING")

    # A mains device that ignores two direct reads in a row is not there. One
    # failed read is a collision; two, ten minutes apart, is an absence.
    Z2M_PROBE_STRIKES = 2

    def _z2m_probe_verdict(self, dev, reason):
        """Ask the device directly before accusing it. (is_offline, reason)

        SILENCE IS NOT THE VERDICT ON A MAINS DEVICE — the same finding as
        zwave_probe_due, arrived at for Zigbee on 19-09-2026 and for the same
        reason: the thing that looked like evidence was really an absence of
        questions. z2m's availability ping is its ONLY traffic to an idle lamp,
        so raising `active.timeout` to 30 minutes on 18-09 also stretched the ping
        to 30 minutes — and one lost ping still declared the device offline. The
        30-minute grace added the night before could therefore never fire: by the
        time the flag exists, 30 minutes of silence has passed by construction.
        Measured that morning — Clive Lamp paged at 07:12 "not seen for 37 min",
        and CliveS had it dimming to 12% at 07:13.

        A `/get` settles it in seconds. Measured 19-09-2026, three lamps, all
        answering within six seconds of a statusRequest: Back Door Light had been
        silent 29 minutes and replied at once, so its silence was z2m not asking
        rather than the bulb not being there.

        BATTERY DEVICES ARE SKIPPED, and the negative control is what says so. A
        sleeping device cannot answer a read, so the probe proves nothing either
        way: the two genuinely dead devices here (a battery sensor silent 67 h and
        an uninterviewed node silent 222 h) did not budge, and neither did two
        perfectly healthy battery sensors. For those, silence is all there is —
        which is what z2m's 25-hour passive timeout is for. Probing them would
        turn the check into a coin toss.
        """
        if self._sleeps_by_design(dev):
            return True, reason            # asleep by design; a read proves nothing
        seen_now = str((getattr(dev, "states", None) or {}).get("lastSeen", ""))
        entry    = self._z2m_probes.get(dev.id)
        # A probe that LANDS makes the device answer, which moves lastSeen. If it
        # has not moved since we asked, the probe went nowhere — the same test
        # zwave_probe_strikes makes against lastSuccessfulComm.
        if entry is not None and entry["seen"] == seen_now:
            strikes = entry["strikes"] + 1
        else:
            strikes = 1
        self._z2m_probes[dev.id] = {"seen": seen_now, "strikes": strikes}
        # Asked no more once it has ignored the limit (2.17.0): a dead mains device
        # was sent a /get at every scan, about 144 a day, for as long as it stayed
        # dead. A lastSeen that moves starts the count again, and the asking with it.
        if strikes <= self.Z2M_PROBE_STRIKES:
            self._z2m_probe(dev)
        if strikes >= self.Z2M_PROBE_STRIKES:
            plain, title = plain_of(reason)
            ignored = min(strikes, self.Z2M_PROBE_STRIKES)
            return True, Reason(f"{reason}; ignored {ignored} direct reads",
                                f"{plain}, and it did not answer when asked directly",
                                title)
        if self.debug:
            log(f"{dev.name}: z2m says offline — asked it directly "
                f"(read {strikes} of {self.Z2M_PROBE_STRIKES}), holding off")
        self._note_flap(dev)
        # NO VERDICT YET — deliberately not (False, ""), which would mean HEALTHY.
        # A device already latched as offline would then be announced as
        # [RECOVERED] on the strength of a question nobody has answered, and
        # reported again as new the next scan: a spurious recovery and a spurious
        # alert for a device that never moved. Live-hit on the very first scan
        # after installing 2.10.0 — `[RECOVERED] 0xf84477fffe0a931d`, a node that
        # had then been silent 230 hours. None is the channel _run_scan already
        # has for "no opinion": it skips the device entirely, so the latch is
        # neither set nor cleared and an undelivered alert stays pending.
        return None, None

    # z2m's own word for a sleeping device. Read from globalProps, because
    # pluginProps reads back EMPTY for another plugin's device.
    Z2M_PLUGIN_ID = "com.clives.indigoplugin.z2mbridge"

    def _sleeps_by_design(self, dev):
        """Is this device one a direct read cannot reach? (bool)

        TWO SIGNALS, AND NEITHER IS RELIABLE ALONE — measured across all 61 z2m
        devices on 19-09-2026, so the union is a decision rather than a guess.

        `batteryLevel` is None until the device has actually REPORTED a level, and
        three devices here are in that state: a Shelly BLU RC Button that half-
        joined on 09-09 and has never sent one, the Dining Room Presence Sensor,
        and Living Room Main Light. The button is exactly the case that matters —
        z2m calls it `EndDevice` / `Battery`, so probing it measures nothing, yet
        it was being probed and reported as having "ignored 2 direct reads", which
        is a claim the probe cannot support about a device that was asleep.

        z2m's `power_source` is wrong the other way on ONE device: Living Room Main
        Light is a Tuya TS0011 mains switch module and z2m reports it as Battery.
        Taking the union therefore stops probing one genuinely mains device, which
        costs it nothing worse than the pre-2.10.0 behaviour — judged on silence
        against the 12-hour threshold, and it normally reports every ten minutes.
        Erring this way is deliberate: a read that cannot land must not become
        evidence, and that principle outranks probing one extra light.
        """
        if getattr(dev, "batteryLevel", None) is not None:
            return True
        try:
            props = dev.globalProps.get(self.Z2M_PLUGIN_ID, {})
            return str(props.get("power_source", "")).strip().lower() == "battery"
        except Exception:
            return False           # no props to read is not a reason to stop checking

    def _z2m_probe(self, dev):
        """Send a status request, which z2mbridge services with a z2m `/get`.

        Never raises: a probe failing to send IS the answer, and the strike count
        already carries it. Same contract as _probe_quiet_zwave.
        """
        try:
            indigo.device.statusRequest(dev.id)
        except Exception as e:
            if self.debug:
                log(f"{dev.name}: status request would not send — {e}")

    def _z2m_offline_verdict(self, dev, last_seen):
        """Should z2m's own offline flag be reported? (is_offline, reason)

        A GRACE PERIOD, because the flag flaps. zigbee2mqtt pings a mains device
        roughly every ten minutes and, with its `availability.active.timeout` at
        the ten-minute default, a SINGLE lost packet declared the device offline.
        Measured over the seven days to 18-09-2026: 41 offline reports across four
        devices, 13 of them on 18-09 alone, each one its own Pushover — while
        Clive Lamp, the SLZB-06P7 repeater and the Living Room Colour Lamp had
        not been silent for more than 20 minutes once in that week. The flag was
        right about Back Door Light (six silences, up to 109 minutes) and wrong
        about everything else. (The z2m timeout was raised to 30 minutes the same
        day; this grace is the independent half, so a bridge reconfigured back to
        a hair trigger cannot resume paging on its own.)

        The grace is measured against the device's OWN clock, never against a
        count of our scans. A counter lives in memory, so a plugin restart would
        reset it and a flapping device could sit inside a fresh grace period for
        ever — the trap _apply_offline_tolerance's docstring already names.

        No clock at all means report it: a device that has never published a
        `lastSeen` has no start point to measure from, which is the same call
        away_clock and _apply_offline_tolerance both make.
        """
        if self.z2m_offline_grace_min <= 0:
            return True, Reason("availability=offline",
                                "is marked offline by the Zigbee network")
        if last_seen is None:
            return True, Reason(
                "availability=offline — no lastSeen to measure a grace period from",
                "is marked offline by the Zigbee network and has never been heard from")
        quiet_min = self._hours_since(last_seen) * 60.0
        if quiet_min < self.z2m_offline_grace_min:
            if self.debug:
                log(f"{dev.name}: z2m says offline but it was seen "
                    f"{quiet_min:.1f} min ago — inside the "
                    f"{self.z2m_offline_grace_min:g} min grace, holding off")
            self._note_flap(dev)
            return False, ""
        return True, Reason(
            f"availability=offline, and not seen for {quiet_min:.0f} min "
            f"(grace {self.z2m_offline_grace_min:g} min)",
            f"is marked offline by the Zigbee network and has not been heard from "
            f"for {span_words(quiet_min / 60.0)}")

    # A device the grace holds back this often in one day is not healthy; it is
    # flapping, which is a different fault and worth saying once.
    FLAP_REPORT_THRESHOLD = 4

    def _note_flap(self, dev):
        """Count a held-back offline flag, and say so once a day if it mounts up.

        A GRACE PERIOD THAT SUPPRESSES IN SILENCE IS A MUTE, and a mute is how
        the estate hid 327 web-server errors for six weeks. So the held-back
        verdicts are counted and reported — once per device per day, in the log
        rather than by Pushover, because the whole point is to stop the phone
        buzzing thirteen times for one loose light.
        """
        today = date.today().isoformat()
        if self._flap_day != today:
            self._flap_day    = today
            self._flap_counts = {}
            self._flap_said   = set()
        self._flap_counts[dev.id] = self._flap_counts.get(dev.id, 0) + 1
        count = self._flap_counts[dev.id]
        if count >= self.FLAP_REPORT_THRESHOLD and dev.id not in self._flap_said:
            self._flap_said.add(dev.id)
            log(f"[FLAPPING] {dev.name}: zigbee2mqtt has called it offline "
                f"{count} times today and it answered every time we asked. Not "
                f"paged as offline, but its radio link is worth a look.",
                level="WARNING")

    def _probe_quiet_zwave(self, dev, now=None):
        """Send a status request to a quiet mains Z-Wave node. Returns True if
        one was sent. Never raises: a probe failing is the answer, not an error."""
        if MONITORED_PLUGINS.get(getattr(dev, "pluginId", "")) != "zwave":
            return False
        if dev.errorState:
            return False                 # already condemned; nothing to learn
        if getattr(dev, "batteryLevel", None) is not None:
            return False                 # battery nodes sleep; a ping proves nothing
        if getattr(dev, "supportsStatusRequest", True) is False:
            return False                 # it says it cannot be asked; believe it
                                         # (it is not sufficient — see the strike
                                         #  counter; both Loft Repeaters report True
                                         #  and are refused anyway)
        last = dev.lastSuccessfulComm
        if last is None:
            return False                 # never spoke: a pairing fault, not a quiet node
        now = now or datetime.now()
        silent = self._hours_since(last, now)
        prev = self._zwave_probed.get(dev.id)                # (when, comm_then, strikes)
        when, comm_then, strikes = prev if prev else (None, None, 0)
        since = None if when is None else self._hours_since(when, now)
        if not self.zwave_probe_due(silent, self.zwave_mains_hours, since):
            return False

        # Did the LAST probe achieve anything? A landed status request makes the
        # device reply, which moves lastSuccessfulComm.
        strikes = self.zwave_probe_strikes(strikes, comm_then, last)
        if strikes >= self.MAX_FRUITLESS_PROBES:
            if strikes == self.MAX_FRUITLESS_PROBES:
                log(f"{dev.name} has ignored {strikes} status requests — not asking "
                    f"again unless it speaks. Its health is whatever errorState says.",
                    level="WARNING")
            self._zwave_probed[dev.id] = (now, last, strikes)
            return False

        self._zwave_probed[dev.id] = (now, last, strikes)
        try:
            indigo.device.statusRequest(dev.id)
            if self.debug:
                log(f"Probed quiet mains Z-Wave node {dev.name} "
                    f"(silent {silent:.1f}h) — errorState decides on the next scan")
            return True
        except Exception as e:
            log(f"Could not probe {dev.name}: {e}", level="WARNING")
            return False

    def _check_esphome(self, dev):
        """ESPHome nodes are judged on the plugin's own connected flag.

        Not on silence: an ESPHome sensor publishes on change, so a freezer
        monitor sitting at a steady load can be quiet for a long time and be
        perfectly well. ESPHomeBridge tracks the API connection itself and
        writes `connected` on every transition, which is the honest signal.

        Added 09-09-2026 because ESPHomeBridge was not watched AT ALL: both
        freezer monitors are ESPHome, so a failure of either would have gone
        unnoticed indefinitely — which is exactly what happened on 08-09-2026,
        when one was away all evening and nothing anywhere said so.
        """
        raw = dev.states.get("connected", True)
        if isinstance(raw, bool):
            online = raw
        elif isinstance(raw, (int, float)):
            online = bool(raw)
        else:
            # bool("Disconnected") is True, so a string is never coerced.
            online = str(raw).strip().lower() not in ("false", "0", "no",
                                                      "offline", "disconnected")
        # An empty reason when healthy. _check_shelly hands back its reason
        # either way and the caller happens to ignore it, but a string reading
        # "connected=False" sitting on a connected device is the kind of thing
        # that gets quoted in a log line later and believed.
        if not online:
            return True, Reason("connected=False", "has lost its connection",
                                "has lost its connection")
        return False, ""

    def _check_ramses(self, dev):
        """An Evohome zone is judged on the error state RAMSES_ESP sets itself.

        NOT on silence, and the distinction matters more here than anywhere else in
        this file. A zone device is a THERMOSTAT the gateway keeps up to date — its
        temperature and setpoint arrive from the controller every few minutes — so
        lastSuccessfulComm stays fresh while the RADIATOR VALVE in that room has said
        nothing for days. Judging a zone on comm age would report every valve as
        healthy for ever. Same shape as the ESPHome case above, one layer further in:
        there the clock measured the plugin rather than the device, here it measures a
        different device altogether.

        RAMSES_ESP writes exactly one error string, "valve silent", and clears it when
        a valve answers again — checked, those are its only two errorState writes — so
        the flag is unambiguous. It also means the user's own "mark the zone device in
        error when a valve goes silent" setting is honoured by construction: with it
        unticked no error is written, and this check stands down without needing to
        know the setting exists.

        Deliberately NOT judged on the `trvStatus` state, which is written either way.

        A valve that has not been heard from YET reads "unknown", never "silent", and
        RAMSES_ESP will not call one silent until it has been listening longer than its
        own threshold — so a plugin reload cannot raise a fault about its own downtime
        and this check inherits that grace for free.

        Added 12-09-2026 with RAMSES_ESP 1.6.0, which gained per-valve liveness the
        same day. Without this the detector was complete and reached nobody: nothing
        read that error state, and the one WARNING it logs is recorded by
        Log_Error_Watch but deliberately never pushed.
        """
        if dev.errorState:
            return True, error_reason("ramses", dev.errorState)
        return False, ""

    def _check_shelly(self, dev):
        """A Shelly is judged on Indigo's errorState first, then on deviceOnline.

        Shelly Gen 1 has NO deviceOnline state. It marks a Shelly that stops
        answering with errorState "unreachable" (and "wrong device" when another
        Shelly answers at its address), so until 2.11.0 the missing state read as
        online and a dead Gen 1 device could never be reported. Shelly Direct
        4.7.0 and later sets the same two errors, so its devices are judged
        here too; while its Suppress Offline Alerts is ticked it sets none, and
        deviceOnline below is the verdict.

        Deliberately NOT applied to every protocol: z2mbridge sets errorState
        "offline" from the same availability flag _check_z2m already judges with
        a grace and a direct read, and reading the errorState there would skip
        both and bring back the false alarms they exist to stop.
        """
        if dev.errorState:
            return True, error_reason("shelly", dev.errorState)
        # deviceOnline may be bool or string depending on device type
        raw    = dev.states.get("deviceOnline", True)
        online = raw if isinstance(raw, bool) else str(raw).lower() not in ("false", "0", "no")
        return not online, Reason("deviceOnline=False", "has stopped answering")

    def _check_zwave(self, dev):
        # Indigo's own errorState is the reliable signal — it is set when the
        # controller can't reach the node (failed poll / dead node). lastSuccessfulComm
        # is NOT a health signal for mains Z-Wave devices that aren't actively polled:
        # it only tracks "time since last used", so an idle-but-alive light or repeater
        # reads stale for days. Confirmed 29-05-2026 — 11 of 20 mains nodes were >6h
        # stale with errorState clear (En Suite floor heating, Loft repeater, everyday
        # lights), every one perfectly healthy.
        if dev.errorState:
            return True, error_reason("zwave", dev.errorState)
        # Battery Z-Wave devices DO report on a wake cadence, so prolonged silence is
        # meaningful (flat battery / fallen off the mesh).
        if dev.batteryLevel is not None:
            last = dev.lastSuccessfulComm
            thresh, quiet = self._threshold_for(dev, self.zwave_battery_hours)
            if last is None:
                # "Never communicated" IS an inference from silence, so a device set
                # to "never" must not trip it. With a finite threshold it still does:
                # a node that has never once reported is a genuine pairing fault.
                if thresh is None:
                    return False, ""
                return True, Reason(
                    "battery device never communicated (lastSuccessfulComm=None)",
                    "has never reported since it was added", "has never reported")
            if thresh is None:
                return False, ""
            hours = self._hours_since(last)
            note  = " — quiet device" if quiet else ""
            return hours > thresh, Reason(
                f"battery device: last comm {hours:.1f}h ago (threshold {thresh:g}h{note})",
                f"has not reported for {span_words(hours)}", "has gone quiet")
        # Mains device with no error — healthy (stale comm is normal for un-polled nodes).
        return False, ""

    def _check_ecowitt(self, dev, now=None):
        """An Ecowitt device is judged on its FEED, then on Ecowitt's verdict.

        Until 2.12.0 this read dev.lastChanged alone, and that could never see a
        dead gateway: Ecowitt rewrites lastUpdateAgeSec on the gateway every 60 s
        and deviceOnline=False on a stale sensor, and each write refreshes
        lastChanged. Ecowitt never sets errorState, so that is no help either.

        Order:
        1. The time since the last reading (lastUpdate / lastUpdateAgeSec)
           against the threshold. This also catches Ecowitt itself hanging,
           when deviceOnline is never rewritten and stays True.
        2. Ecowitt says offline but there has never been a reading: offline.
        3. Neither feed state nor verdict (a device carrying none of them, as
           before Ecowitt 2.0): the old lastChanged rule.

        Ecowitt calls a device offline after 5 minutes. This plugin has no
        debounce, so a verdict inside the threshold is not reported on its own:
        it would page on every gateway reboot.
        """
        now    = now or datetime.now()
        states = dev.states
        thresh, quiet = self._threshold_for(dev, self.ecowitt_hours)
        note    = " — quiet device" if quiet else ""
        verdict = ecowitt_verdict(states)
        age     = ecowitt_feed_age_hours(states, now)

        if age is not None:
            if thresh is None:
                return False, ""
            said = ", and Ecowitt marks it offline" if verdict else ""
            return age > thresh, Reason(
                f"no reading for {age:.1f}h (threshold {thresh:g}h{note}){said}",
                f"has sent no reading for {span_words(age)}",
                "has stopped sending readings")
        if verdict is True:
            if thresh is None:
                return False, ""
            return True, Reason(
                "Ecowitt marks it offline and it has no reading on record",
                "is marked offline by the weather station plugin and has never "
                "sent a reading", "has never sent a reading")

        # No feed states at all. NB this judges lastChanged, not
        # lastSuccessfulComm — so it trips on an UNCHANGED VALUE rather than on
        # silence.
        last = dev.lastChanged
        if last is None:
            return True, Reason("lastChanged=None", "has never reported",
                                "has never reported")
        thresh, quiet = self._threshold_for(dev, self.ecowitt_hours)
        if thresh is None:
            return False, ""
        hours = self._hours_since(last)
        note  = " — quiet device" if quiet else ""
        return hours > thresh, Reason(
            f"lastChanged {hours:.1f}h ago (threshold {thresh:g}h{note})",
            f"has not changed its reading for {span_words(hours)}",
            "has stopped sending readings")

    # ------------------------------------------------------------------
    # Exclusion file (device-level scan)
    # ------------------------------------------------------------------

    def _load_exclusions(self):
        try:
            if not os.path.exists(EXCLUSIONS_FILE):
                self.excluded_names = set()
                return
            with open(EXCLUSIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            names = data.get("excluded_names", [])
            self.excluded_names = {n.lower() for n in names}
            if self.debug:
                log(f"Loaded {len(self.excluded_names)} exclusion(s) from file")
        except Exception as e:
            log(f"Failed to load exclusions file: {e}", level="ERROR")
            self.excluded_names = set()

    def _save_exclusions(self, names: list[str]):
        """Add names to exclusions.json, keeping everything else in it. (2.17.0)

        Until 2.17.0 the menu rebuilt the file from three fixed comments and the
        names, so every hand-written note in it (why each device is excluded, and
        when to take it out) was deleted, with no copy. Now only excluded_names
        changes, the old file is kept as exclusions.json.bak, and the new one is
        written beside it and moved into place, so a crash mid-write cannot leave
        half a file. A file that cannot be read is left alone.

        Returns True only when the file now holds the names; the menu acts on that.
        """
        try:
            os.makedirs(os.path.dirname(EXCLUSIONS_FILE), exist_ok=True)
            if os.path.exists(EXCLUSIONS_FILE):
                with open(EXCLUSIONS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("the file does not hold a JSON object")
                shutil.copy2(EXCLUSIONS_FILE, f"{EXCLUSIONS_FILE}.bak")
            else:
                data = {
                    "_comment":  "Device Health Monitor exclusion list.",
                    "_comment2": "Add device names to 'excluded_names' to permanently skip a device.",
                    "_comment3": "Use the plugin menu 'Add Offline Devices to Exclusions' to bulk-add current alerts.",
                }
            existing = data.get("excluded_names") or []
            if not isinstance(existing, list):
                raise ValueError("excluded_names is not a list")
            merged = sorted(set(existing) | set(names))
            data["excluded_names"] = merged
            temp = f"{EXCLUSIONS_FILE}.tmp"
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
            os.replace(temp, EXCLUSIONS_FILE)
            self._load_exclusions()
            log(f"Exclusions file updated — {len(merged)} device(s) excluded total")
            return True
        except Exception as e:
            log(f"Failed to save exclusions: {e}", level="ERROR")
            return False

    # ------------------------------------------------------------------
    # Quiet devices (per-device staleness thresholds)
    # ------------------------------------------------------------------

    def _threshold_for(self, dev, default_hours):
        """(threshold_hours, overridden) for this device. None hours = never."""
        return resolve_quiet_hours(dev.id, dev.name, default_hours,
                                   self.quiet_by_id, self.quiet_by_name)

    def _load_presence_gated(self):
        """Read presence_gated.json. Fail towards alerting: no gate on a broken file."""
        try:
            if not os.path.exists(PRESENCE_GATED_FILE):
                self.presence_gated_by_id = {}
                return
            with open(PRESENCE_GATED_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            by_id, problems = parse_presence_gated(data)
            self.presence_gated_by_id = by_id
            problems = [f"skipped a bad entry — {p}" for p in problems]
            for gated, pids in sorted(by_id.items()):
                for dev_id in [gated] + list(pids):
                    if dev_id not in indigo.devices:
                        problems.append(f"no device has id {dev_id}, so the entry for "
                                        f"{gated} does not do what it says")
            self._log_file_problems("Presence gate", problems)
            if self.debug:
                log(f"Loaded {len(by_id)} presence-gated device(s) from file")
        except Exception as e:
            log(f"Failed to load presence gate file: {e}", level="ERROR")
            self.presence_gated_by_id = {}

    def _presence_gate_suppresses(self, dev):
        """True when a presence device reads away, so this device's offline verdict is held back.

        Each presence device is read from its own "presence" state. A device that
        cannot be found or read is recorded as None, and presence_gate_away then
        refuses to suppress, so the alert goes out as it did before the gate.
        """
        pids = self.presence_gated_by_id.get(dev.id)
        if not pids:
            return False
        states = []
        for pid in pids:
            try:
                presence = indigo.devices[pid]
                states.append(presence.states.get("presence")
                              if self._presence_reading_is_fresh(presence) else None)
            except Exception:
                states.append(None)
        return presence_gate_away(states)

    # A presence device not written for this long is not evidence (2.16.0). UniFi
    # Health rewrites its client devices at every poll, home or away, so a reading
    # this old means the presence plugin itself has stopped, and a frozen "away"
    # would otherwise hide the gated device for as long as it stayed frozen.
    PRESENCE_MAX_AGE_HOURS = 3

    def _presence_reading_is_fresh(self, presence):
        """True when a presence device has been written recently. Fails towards alerting."""
        when = real_comm(getattr(presence, "lastSuccessfulComm", None))
        if when is None:
            when = real_comm(getattr(presence, "lastChanged", None))
        if when is None:
            return False
        return self._hours_since(when) <= self.PRESENCE_MAX_AGE_HOURS

    def _load_quiet_devices(self):
        try:
            if not os.path.exists(QUIET_DEVICES_FILE):
                self.quiet_by_id, self.quiet_by_name = {}, {}
                self.offline_tol_by_id, self.offline_tol_by_name = {}, {}
                self._write_quiet_devices()
                return
            with open(QUIET_DEVICES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            by_id, by_name, problems = parse_quiet_devices(data)
            self.quiet_by_id, self.quiet_by_name = by_id, by_name
            off_id, off_name, off_problems = parse_offline_tolerance(data)
            self.offline_tol_by_id, self.offline_tol_by_name = off_id, off_name
            said = [f"Quiet devices: skipped a bad entry — {p}" for p in problems]
            said += [f"Away tolerance: skipped a bad entry — {p}" for p in off_problems]
            for dev_id in sorted(set(by_id) | set(off_id)):
                if dev_id not in indigo.devices:
                    said.append(f"Quiet devices: no device has id {dev_id}, so its entry "
                                f"does nothing")
            self._log_file_problems("quiet devices", said, prefixed=True)
            if self.debug:
                log(f"Loaded {len(by_id) + len(by_name)} quiet device(s) and "
                    f"{len(off_id) + len(off_name)} away tolerance(s) from file")
        except Exception as e:
            # Fail OPEN: with no overrides every device is judged on the normal
            # thresholds, so a broken file costs noise, never a missed outage.
            log(f"Failed to load quiet devices file: {e}", level="ERROR")
            self.quiet_by_id, self.quiet_by_name = {}, {}
            self.offline_tol_by_id, self.offline_tol_by_name = {}, {}

    def _log_file_problems(self, what, problems, prefixed=False):
        """Log a policy file's problems once per change, not every ten minutes. (2.17.0)"""
        said = self.__dict__.setdefault("_file_problems_said", {})
        key  = frozenset(problems)
        if said.get(what) == key:
            return
        said[what] = key
        for problem in problems:
            log(problem if prefixed else f"{what}: {problem}", level="WARNING")

    def _write_quiet_devices(self):
        """Seed the file once, when it is absent. Never rewritten afterwards —
        there is no code-side list to reconcile against, so a rewrite could only
        lose the user's own entries."""
        try:
            os.makedirs(os.path.dirname(QUIET_DEVICES_FILE), exist_ok=True)
            doc = {
                "_comment":  "Device Health Monitor — devices that are silent BY DESIGN.",
                "_comment2": "Each entry takes 'id' (preferred) or 'name', then 'hours' or "
                             "'offline_hours' or both. 'hours' replaces the protocol default "
                             "staleness threshold for that device only, and may be higher OR "
                             "lower than the default. Use \"never\" for either to switch that "
                             "check off entirely for the device.",
                "_comment3": "'offline_hours' is for a device that is switched off BY DESIGN, "
                             "such as a washing-machine plug turned off at the wall between "
                             "uses. It is how long the device may be out of contact before it "
                             "is reported — measured from its last successful communication, "
                             "so a plugin restart cannot reset the clock. Without it a device "
                             "is reported the moment it is seen to be away. To ignore a device "
                             "completely instead, list it in exclusions.json.",
                "_comment5": "A device that has NEVER communicated is reported straight away "
                             "however long its tolerance: there is no start point to measure "
                             "from, and it is a pairing fault rather than a plug at the wall.",
                "_comment4": "Reloaded every scan cycle, so edits take effect without a "
                             "plugin restart. 'Show Quiet Devices' lists what is in force.",
                "_example":  QUIET_DEVICES_EXAMPLE,
                "quiet_devices": [],
            }
            with open(QUIET_DEVICES_FILE, "w", encoding="utf-8") as f:
                # ensure_ascii=False: this file exists to be hand-edited, and a
                # wall of — escapes in the guidance text helps nobody.
                json.dump(doc, f, indent=4, ensure_ascii=False)
            log(f"Quiet devices: wrote starter file to {QUIET_DEVICES_FILE}")
        except Exception as e:
            log(f"Quiet devices: failed to write starter file: {e}", level="ERROR")

    # ------------------------------------------------------------------
    # Pushover
    # ------------------------------------------------------------------

    def _send_pushover(self, title, body, priority="0", sound="vibrate"):
        """Send a single Pushover message. Returns True if it was HANDED OVER.

        True cannot mean delivered: the Pushover plugin's send action logs a refused
        message (bad key, quota, no internet) in its own log and returns nothing. The
        daily reminder (_maybe_send_daily_reminder) is the backstop for that.
        """
        try:
            plugin = indigo.server.getPlugin(PUSHOVER_PLUGIN_ID)
            if not plugin.isEnabled():
                raise RuntimeError("Pushover plugin not enabled")
            # Enabled but crashed or stopped: executeAction would hand the message to
            # nobody and nothing would say so (2.14.0). Pushover is on the watchdog's
            # never-restart list, so this is the only place that notices it.
            if not plugin.isRunning():
                raise RuntimeError("Pushover plugin enabled but not running")
            plugin.executeAction("send", props={
                "msgTitle":    title,
                "msgBody":     body,
                "msgPriority": str(priority),
                "msgSound":    sound,
            })
        except Exception as e:
            # Once per outage (2.17.0). Every scan retried and logged the whole
            # message again at WARNING, plus an ERROR per pending message: two to four
            # lines every ten minutes for as long as the internet was down.
            first = self.__dict__.get("_pushover_down_since") is None
            self._pushover_fail_new = first
            if first:
                self._pushover_down_since = datetime.now()
                log(f"Pushover message not sent: {pushover_error_words(e)}. Title: {title}. "
                    f"Message: {body}", level="WARNING")
            elif self.debug:
                log(f"Pushover still not taking messages ({pushover_error_words(e)}); "
                    f"not sent: {title}")
            return False
        self._pushover_fail_new = False
        down = self.__dict__.get("_pushover_down_since")
        if down is not None:
            self._pushover_down_since = None
            log(f"Pushover is taking messages again. It had been failing since "
                f"{when_words(down, datetime.now())}. Messages still waiting are sent from "
                f"now on.")
        return True

    def _log_undelivered(self, message):
        """An ERROR for a message Pushover would not take, once per outage. (2.17.0)

        Logged at ERROR only by the send that found Pushover failing; the retries in
        the same outage go to the debug log.
        """
        if self.__dict__.get("_pushover_fail_new"):
            log(message, level="ERROR")
        elif self.debug:
            log(message)

    def _maybe_send_daily_reminder(self, now):
        """Once a day, list every device still latched offline. (2.14.0)

        The backstop for an alert Pushover refused: its plugin logs the refusal and
        tells us nothing, so the device was latched as reported when nobody had been
        told. Sent at the first scan at or after daily_reminder_hour, only when there
        is something to say. The day is marked done ONLY when the send succeeds, and
        is kept in pluginPrefs so a plugin restart does not send it a second time.
        """
        if not self.daily_reminder:
            return
        today = now.strftime("%Y-%m-%d")
        if now.hour < self.daily_reminder_hour:
            return
        if self.__dict__.get("_last_reminder_day",
                             self.pluginPrefs.get("last_reminder_day", "")) == today:
            return
        lines = []
        names = []
        for dev_id, since in sorted(self.alerted.items(), key=lambda kv: kv[1]):
            if self._hours_since(since, now) < self.reminder_min_age_hours:
                continue
            try:
                name = indigo.devices[dev_id].name
            except Exception:
                continue            # deleted; the scan clears its latch
            # Say when it was LAST HEARD FROM where that is known. The latch time
            # is only when a threshold tripped, which for a silent sensor is hours
            # (25, for the window sensor of 07-11-2026) after it really stopped.
            last = self.last_heard.get(dev_id)
            if last is not None and last <= since:
                lines.append(f"{name} has not been heard from since {when_words(last, now)}, "
                             f"{span_words(self._hours_since(last, now))} ago.")
            else:
                lines.append(f"{name} was found offline at {when_words(since, now)}, "
                             f"{span_words(self._hours_since(since, now))} ago, and "
                             f"has not come back.")
            names.append(name)
        if not lines:
            return
        if len(lines) == 1:
            title = f"{names[0]} is still offline"
        else:
            title = f"{number_word(len(lines)).capitalize()} devices are still offline"
        if self._send_pushover(title, cap_body(lines, where=WHERE_STALE_MENU), priority="0"):
            self._last_reminder_day = today
            self.pluginPrefs["last_reminder_day"] = today
            try:
                indigo.server.savePluginPrefs()
            except Exception as e:
                log(f"Could not save the reminder date ({e}) — a restart today may "
                    f"send it again", level="WARNING")
            log(f"Daily reminder sent: {len(lines)} device(s) still offline")
        else:
            self._log_undelivered(f"Daily reminder NOT DELIVERED — {len(lines)} device(s) "
                                  f"still offline, retrying next scan")

    @staticmethod
    def _alert_text(offline_list, now=None):
        """(title, body) for a new-offline alert, in plain sentences.

        Each item is (name, reason) or (name, reason, last_heard, flap_count).
        The raw reason never appears here; it is in the Event Log's [OFFLINE]
        line. With one device the title names it and says what is wrong, so the
        message can be read at a glance. flap_count above 0 marks the one drop
        that is reported as flapping.
        """
        now       = now or datetime.now()
        sentences = []
        titles    = []
        for item in offline_list:
            name, reason = item[0], item[1]
            last = item[2] if len(item) > 2 else None
            flap = item[3] if len(item) > 3 else 0
            plain, short = plain_of(reason)
            if flap:
                # A fixed sentence, not the reason: "has not been heard from for 37
                # minutes, and ..., for the fourth time" was true and unreadable.
                window = ("week" if FLAP_WINDOW_DAYS == 7
                          else f"{number_word(FLAP_WINDOW_DAYS)} days")
                text = (f"{name} has dropped out {number_word(flap)} times in the last "
                        f"{window}. It came back each time before, so its later drops "
                        f"will not be sent until it has gone "
                        f"{_counted(FLAP_QUIET_HOURS // 24, 'day')} without one. You will "
                        f"be told if it stays offline for "
                        f"{_counted(FLAP_MUTE_MAX_HOURS, 'hour')}.")
                titles.append(f"{name} keeps dropping out")
            else:
                text = f"{name} {plain}."
                titles.append(f"{name} {short}")
            # Not after a reason that already gives the length of the silence.
            if (not flap and last is not None and "never" not in plain
                    and " for " not in plain):
                text += f" It was last heard from at {when_words(last, now)}."
            sentences.append(text)
        if len(sentences) == 1:
            title = titles[0]
        else:
            title = f"{number_word(len(sentences)).capitalize()} devices are offline"
        return title, cap_body(sentences)

    def _alert_pushover(self, offline_list):
        """Send one consolidated alert. Returns True only if it was DELIVERED.

        The caller latches on that bool, so this must never report success it
        did not achieve.
        """
        title, body = self._alert_text(offline_list)
        if self._send_pushover(title, body, priority="0"):
            log(f"Pushover alert sent: {len(offline_list)} device(s) offline")
            return True
        self._log_undelivered(f"NOT DELIVERED — {len(offline_list)} device(s) offline, "
                              f"retrying next scan")
        return False

    # ==================================================================
    # Plugin Watchdog (auto-discovering)
    # ==================================================================

    def _load_watchdog_config(self):
        """Resolve the watchdog policy: code defaults overlaid by an editable JSON
        file (created on first run). Holds tuned per-plugin overrides, an exclude
        list, optional includes (to un-exclude a denylisted plugin) and the default
        policy for auto-discovered plugins. ClaudeBridge and this plugin are always
        excluded in code and cannot be re-included."""
        overrides = {pid: dict(pol) for pid, pol in WATCHDOG_OVERRIDES.items()}
        exclude   = set(WATCHDOG_DENYLIST)
        default   = dict(DISCOVERED_DEFAULT)
        problems: list[str] = []
        try:
            if os.path.exists(WATCHDOG_CONFIG_FILE):
                with open(WATCHDOG_CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("the file does not hold a JSON object")
                schema = _as_int(data.get("schema", 0), 0)
                if schema < WATCHDOG_SCHEMA:
                    data = self._migrate_watchdog_file(data, schema)
                for pid, pol in (data.get("overrides") or {}).items():
                    if isinstance(pol, dict):
                        clean, bad = clean_watchdog_policy(pol)
                        problems += [f"Watchdog rules for {pid}: {b}" for b in bad]
                        overrides.setdefault(pid, {})
                        overrides[pid].update(clean)
                for pid in (data.get("exclude") or []):
                    exclude.add(pid)
                for pid in (data.get("include") or []):
                    exclude.discard(pid)
                if isinstance(data.get("discovered_default"), dict):
                    clean, bad = clean_watchdog_policy(
                        {k: v for k, v in data["discovered_default"].items()
                         if k != "stale_minutes"})
                    problems += [f"Watchdog rules, discovered_default: {b}" for b in bad]
                    default.update(clean)
                    self._note_ignored_file_stale(data["discovered_default"])
            else:
                self._write_watchdog_config()
        except Exception as e:
            self._watchdog_rules_unreadable(e)
            return
        was_holding = self._watchdog_holding_quiet()
        self.__dict__["_watchdog_last_good"] = (
            {pid: dict(pol) for pid, pol in overrides.items()}, set(exclude), dict(default))
        if self.__dict__.get("_watchdog_file_broken"):
            log(f"Watchdog: {WATCHDOG_CONFIG_FILE} reads again, so its rules apply"
                + (" and plugins that have gone quiet are restarted again" if was_holding
                   else ""))
        self._watchdog_file_broken = False
        self._watchdog_bad_mtime   = None
        # Each problem once, while it lasts (2.16.0); a fixed entry that breaks
        # again is warned about again.
        warned = self.__dict__.get("_policy_warned") or set()
        for problem in problems:
            if problem not in warned:
                log(problem, level="WARNING")
        self._policy_warned = set(problems)
        self._apply_watchdog_policy(overrides, exclude, default)

    def _watchdog_rules_unreadable(self, error):
        """Keep the last good rules when the file cannot be read. (2.16.0)

        Until 2.16.0 a stray comma fell back to the built-ins, which dropped the
        file's excludes and transmit-only overrides, so plugins the file protects
        (GarageDoor, Z-Wave Lock here) came back under the 60-minute default and
        could be restarted to their daily cap. Now the last good rules stay in force,
        restarts for being quiet are held until the file reads again (a crashed
        plugin is still restarted), and the ERROR is logged once per version of
        the file rather than every ten minutes.
        """
        try:
            mtime = os.path.getmtime(WATCHDOG_CONFIG_FILE)
        except OSError:
            mtime = None
        if not self.__dict__.get("_watchdog_file_broken") or self.__dict__.get(
                "_watchdog_bad_mtime") != mtime:
            # Quiet restarts are held only with no rules read since this plugin
            # started (2.17.0): the built-ins lack the file's excludes and
            # transmit-only overrides. With the last good rules in force there is
            # nothing to guard against, and holding would leave a wedged plugin down
            # for as long as a stray comma stayed in the file.
            if self.__dict__.get("_watchdog_last_good"):
                kept = "the rules it last read stay in force"
            else:
                kept = ("the built-in rules apply, and no plugin is restarted for being "
                        "quiet; a plugin that stops running is still restarted")
            log(f"Watchdog: cannot read {WATCHDOG_CONFIG_FILE} ({error}). Until it is put "
                f"right {kept}.", level="ERROR")
        self._watchdog_file_broken = True
        self._watchdog_bad_mtime   = mtime
        good = self.__dict__.get("_watchdog_last_good")
        if good:
            overrides, exclude, default = good
            self._apply_watchdog_policy({pid: dict(pol) for pid, pol in overrides.items()},
                                        set(exclude), dict(default))
        else:
            self._apply_watchdog_policy({pid: dict(pol) for pid, pol in WATCHDOG_OVERRIDES.items()},
                                        set(WATCHDOG_DENYLIST), dict(DISCOVERED_DEFAULT))

    def _watchdog_holding_quiet(self):
        """True while quiet restarts are held: the rules file is unreadable and no
        rules have been read from it since this plugin started. (2.17.0)"""
        return bool(self.__dict__.get("_watchdog_file_broken")
                    and not self.__dict__.get("_watchdog_last_good"))

    def _apply_watchdog_policy(self, overrides, exclude, default):
        # The Configure dialog is the ONE home of the discovered stale threshold. Set
        # after the file on purpose: until 2.11.0 the file's copy was applied last and
        # the setting did nothing once the file existed.
        default["stale_minutes"] = self.watchdog_discovered_stale
        # Hard excludes — never restartable, cannot be re-included.
        exclude.add(CLAUDEBRIDGE_ID)
        exclude.add(self.pluginId)
        self.watchdog_overrides          = overrides
        self.watchdog_exclude            = exclude
        self.watchdog_discovered_default = default

    def _migrate_watchdog_file(self, data, schema):
        """One-shot reconciliation of an older config file: back it up, rewrite it.

        Runs only while the file carries an older schema marker, so it never churns
        the file on the 10-minute reload — which would otherwise fight anyone editing
        it in a text editor. A v1 file takes both steps in turn.
        """
        dropped, kept = [], []
        if schema < 2:
            data, dropped, kept = migrate_watchdog_config(data, WATCHDOG_V1_BASELINE)
        migrated, report = migrate_watchdog_config_v3(
            data, WATCHDOG_SHIPPED_OVERRIDES, WATCHDOG_DENYLIST,
            DISCOVERED_DEFAULT, self.watchdog_discovered_stale)
        dropped = sorted(set(dropped) | set(report["dropped"]))
        kept    = report["kept"]

        adopt = report["adopt_stale"]
        if adopt is not None:
            # The file's figure was the one in force and the dialog was never moved,
            # so carry it into the dialog rather than lose it.
            self.watchdog_discovered_stale = adopt
            try:
                self.pluginPrefs["watchdogDefaultStaleMin"] = f"{adopt:g}"
                indigo.server.savePluginPrefs()
            except Exception as e:
                log(f"Watchdog: could not save the stale threshold to the plugin's "
                    f"settings ({e}) — it applies for this session", level="WARNING")
            log(f"Watchdog: the auto-discovered stale threshold of {adopt:g} minutes from "
                f"{WATCHDOG_CONFIG_FILE} is now in the plugin's Configure dialog, which is "
                f"where it is set from now on")
        elif report["file_stale"] is not None and report["file_stale"] != self.watchdog_discovered_stale:
            log(f"Watchdog: {WATCHDOG_CONFIG_FILE} held an auto-discovered stale threshold of "
                f"{report['file_stale']} minutes, and the plugin's Configure dialog says "
                f"{self.watchdog_discovered_stale:g}. The dialog's figure applies from now on.",
                level="WARNING")

        try:
            backup = f"{WATCHDOG_CONFIG_FILE}.bak-v{max(schema, 1)}"
            if not os.path.exists(backup):
                shutil.copy2(WATCHDOG_CONFIG_FILE, backup)
            with open(WATCHDOG_CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(migrated, f, indent=4)
            log(f"Watchdog: config migrated to schema {WATCHDOG_SCHEMA} — dropped {len(dropped)} "
                f"untouched default(s), kept {len(kept)} edit(s). Backup: {backup}")
            if dropped:
                log(f"Watchdog: current code defaults now apply to {', '.join(dropped)}")
        except Exception as e:
            # The reconciliation itself already succeeded in memory, so the right
            # policy applies this session even if we cannot persist it.
            log(f"Watchdog: could not rewrite config after migration ({e}) — "
                f"migrated policy applies for this session only", level="WARNING")
        return migrated

    def _note_ignored_file_stale(self, file_default):
        """Say once, not every ten minutes, that a stale threshold typed into the
        file's discovered_default is not used — the Configure dialog sets it."""
        if "stale_minutes" not in file_default:
            self._warned_file_stale = None
            return
        value = file_default.get("stale_minutes")
        if getattr(self, "_warned_file_stale", None) == value:
            return
        self._warned_file_stale = value
        log(f"Watchdog: stale_minutes under discovered_default in {WATCHDOG_CONFIG_FILE} is "
            f"not used. Set the auto-discovered stale threshold in the plugin's Configure "
            f"dialog (now {self.watchdog_discovered_stale:g} minutes).", level="WARNING")

    def _write_watchdog_config(self):
        """Write a fresh rules file holding NO copies of the built-ins.

        Until 2.11.0 a new file was seeded with every built-in limit, the whole
        never-restart list and the discovered default, and because the file
        overlays the code those copies outvoted every later change to the built-ins
        and the Configure dialog's stale threshold. Empty sections mean 'use the
        plugin's current built-ins'; the user adds only what they want to change.
        """
        try:
            os.makedirs(os.path.dirname(WATCHDOG_CONFIG_FILE), exist_ok=True)
            doc = dict(WATCHDOG_FILE_COMMENTS)
            doc["_comment3"] = f"{CLAUDEBRIDGE_ID} and {self.pluginId} are ALWAYS excluded in code."
            doc.update({
                # Stamp the schema on a fresh file so it is never put through the
                # one-shot reconciliation on its next load.
                "schema":             WATCHDOG_SCHEMA,
                "overrides":          {},
                "exclude":            [],
                "include":            [],
                "discovered_default": {},
            })
            with open(WATCHDOG_CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(doc, f, indent=4)
            log(f"Watchdog: wrote default config to {WATCHDOG_CONFIG_FILE}")
        except Exception as e:
            log(f"Watchdog: failed to write config file: {e}", level="ERROR")

    def _discover_candidates(self, plugin_devices):
        """Return {pid: policy} for every device-owning comms plugin to watch.
        A plugin qualifies if it owns >=1 enabled+configured device that has really
        communicated and it is not excluded. Policy = tuned override if known, else
        the discovered default."""
        candidates = {}
        for pid, devs in plugin_devices.items():
            if pid in self.watchdog_exclude:
                continue
            # A device with a comm time at all, even Indigo's "never" (a date in
            # 2000), belongs to a plugin that can crash, so it is watched for that.
            # Staleness needs a REAL comm (2.16.0, via _newest_comm): a plugin whose
            # devices have never been heard from is judged on crashes only. 2.16.0
            # dropped such plugins altogether, crash-watching included (2.17.0).
            if not any(isinstance(d.lastSuccessfulComm, _DATETIME) for d in devs):
                continue  # no comm time at all => virtual/derived
            policy = dict(self.watchdog_discovered_default)
            if pid in self.watchdog_overrides:
                policy.update(self.watchdog_overrides[pid])
            if not as_bool(policy.get("enabled", True), True):
                continue
            candidates[pid] = policy
        return candidates

    def _run_plugin_watchdog(self):
        if not self.watchdog_enabled:
            return
        now = datetime.now()
        self._roll_restart_day(now)
        self._flush_watchdog_outbox(now)
        if self._watchdog_in_grace(now):
            self._persist_watchdog_state()
            return

        plugin_devices: dict = {}
        for dev in indigo.devices:
            if dev.enabled and dev.configured:
                plugin_devices.setdefault(dev.pluginId, []).append(dev)

        candidates = self._discover_candidates(plugin_devices)
        for pid, policy in candidates.items():
            if pid in (CLAUDEBRIDGE_ID, self.pluginId):   # defensive
                continue
            try:
                devs = plugin_devices.get(pid, [])
                # Before the latch review, which needs to know whether the plugin
                # was latched when its traffic came back.
                self._learn_quiet_spell(pid, policy, devs, now)
                verdict, reason = self._assess_plugin_health(pid, policy, devs, now)
                if verdict in ("crashed", "unavailable"):
                    # No spell is learned across a crash or a plugin switched off.
                    self.__dict__.setdefault("_natural_comm", {}).pop(pid, None)
                    self.__dict__.setdefault("_natural_seen", {}).pop(pid, None)
                if verdict != "crashed":
                    self.__dict__.setdefault("_not_running_seen", {}).pop(pid, None)
                if verdict not in ("crashed", "unavailable"):
                    self._check_health_state(pid, policy, devs, now)
                self._review_quiet_latch(pid, devs, now)
                if verdict == "wedged" and self._quiet_latch_holds(pid, policy, devs, now):
                    continue
                if verdict == "wedged" and self._watchdog_holding_quiet():
                    if self.debug:
                        log(f"Watchdog: {self._plugin_label(pid)} {verdict} ({reason}), not "
                            f"restarted while {WATCHDOG_CONFIG_FILE} cannot be read")
                    continue
                if verdict == "crashed" and not self._crash_confirmed(pid, now, policy):
                    continue
                if verdict in ("crashed", "wedged"):
                    self._maybe_restart_plugin(pid, policy, verdict, reason, now)
                elif self.debug:
                    log(f"Watchdog: {self._plugin_label(pid)} {verdict} ({reason})")
            except Exception as e:
                log(f"Watchdog: error assessing {pid}: {e}", level="ERROR")

        self._persist_watchdog_state()

    def _recheck_stopped_plugins(self):
        """The second look at a plugin first seen stopped, CRASH_RECHECK_SEC on. (2.17.1)

        Crashes only. A plugin running again (a restart by Woad, by you or by an
        update has finished) is forgotten, and anything else waits for the next full
        check, so silence is never judged here. Still stopped, it is restarted, under
        the same cooldown and daily limit as at a full check.
        """
        seen = self.__dict__.setdefault("_not_running_seen", {})
        if not self.watchdog_enabled or not seen:
            return
        now = datetime.now()
        self._roll_restart_day(now)
        plugin_devices: dict = {}
        for dev in indigo.devices:
            if dev.enabled and dev.configured:
                plugin_devices.setdefault(dev.pluginId, []).append(dev)
        candidates = self._discover_candidates(plugin_devices)
        for pid in list(seen):
            policy = candidates.get(pid)
            if policy is None or pid in (CLAUDEBRIDGE_ID, self.pluginId):
                seen.pop(pid, None)
                continue
            try:
                verdict, reason = self._assess_plugin_health(
                    pid, policy, plugin_devices.get(pid, []), now)
                if verdict != "crashed":
                    seen.pop(pid, None)
                    if verdict != "unavailable":
                        log(f"Watchdog: {self._plugin_label(pid)} is running again, so it "
                            f"was not restarted")
                    continue
                if not self._crash_confirmed(pid, now, policy):
                    continue
                # Left in `seen`, as at a full check: a restart held back by the
                # cooldown or the daily limit is decided again at the next check.
                self._maybe_restart_plugin(pid, policy, verdict, reason, now)
            except Exception as e:
                log(f"Watchdog: error re-checking {pid}: {e}", level="ERROR")
        self._persist_watchdog_state()

    # ── the quiet latch (2.17.0) ─────────────────────────────────────────────
    #
    # ROOT CAUSE of the Z-Wave Lock loop (04 to 06-Dec-2026): nothing asked whether a
    # restart for silence had brought any traffic back. Z-Wave Lock's one device is
    # written only when the lock reports, so it aged past the 60-minute discovered
    # default; each restart refreshed the comm time with the plugin's own start-up
    # writes (the lock's clock is set 30 s after every start), the device aged out
    # again, and it was restarted three times a night and paged as needing attention,
    # every night, with the count forgotten at midnight.
    #
    # Now each restart for silence that brings no traffic is counted (quiet_run; a
    # comm no later than RESTART_WRITES_MIN after a restart is the restart's own
    # writing). Up to the daily cap nothing changes from 2.15.2: the plugin is
    # restarted at each cooldown. When the cap is reached and the run is at least
    # the cap, the plugin is latched: not restarted for silence again that day (it
    # is still restarted if it stops running), with one message in place of
    # 2.15.2's "needs attention". The latch lapses at midnight for one more
    # restart, logged only, and forms again if that brings nothing; while the
    # plugin stays silent the message is repeated once a week. The latch survives
    # a restart of this plugin. It is a limit that expires, not an exemption: the
    # moment one of the plugin's devices is heard from, other than straight after
    # a restart, the latch, the run and the week's hold on the message are all
    # cleared, so a later death is restarted and told about from the start. Reset
    # Watchdog Restart Counters clears them too.

    @staticmethod
    def _newest_comm(devs):
        comms = [c for c in (real_comm(d.lastSuccessfulComm) for d in devs) if c is not None]
        return max(comms) if comms else None

    @staticmethod
    def _next_midnight(when):
        """The start of the day after `when`: where the daily restart cap starts again."""
        return when.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

    def _review_quiet_latch(self, pid, devs, now):
        """Forget that restarts were not helping once the plugin is heard from.

        Heard from means a comm later than the last restart's own writes. It clears
        the latch, the day's trial, the run of unhelpful restarts and, since 2.17.0's
        review, the week's hold on the "did not help" message: left in place, that
        hold sent a plugin's NEXT failure to the log only for up to seven days.
        2.17.2: a silence longer than QUIET_CARRY_MIN_SPELL that restarts did not
        shorten is carried to the next one instead, with the week's hold, while the
        plugin keeps that pattern (see QUIET_CARRY_MIN_SPELL); a silence longer than
        the one carried drops both and is told as a new failure.
        """
        rec = self.restart_state.get(pid)
        if not rec:
            return
        keys = ("quiet_latch", "quiet_trial", "quiet_told_at", "quiet_run", "quiet_escalated")
        if not any(rec.get(k) for k in keys):
            return
        issued = self._parse_iso(rec.get("last_issued"))
        newest = self._newest_comm(devs)
        if newest is None:
            return
        if issued is None or newest > issued + timedelta(minutes=RESTART_WRITES_MIN):
            was_held = bool(rec.get("quiet_latch") or rec.get("quiet_trial")
                            or rec.get("quiet_escalated"))
            # A long silence that restarts did not shorten, ended by the plugin
            # itself, is carried to the next one (2.17.2), and so is the week's hold on
            # the message: it is the plugin's usual quiet, not a new failure.
            carried = self._carry_quiet_run(pid, rec, newest)
            rec["quiet_latch"] = None
            for key in ("quiet_trial", "quiet_retry_at", "quiet_run", "quiet_escalated",
                        "quiet_from", "quiet_latch_carry"):
                rec.pop(key, None)
            if carried:
                log(f"Watchdog: {self._plugin_label(pid)} has been heard from again, after "
                    f"{span_words(carried / 60.0)} of quiet that restarts did not shorten. If "
                    f"it goes quiet again within a day, it is restarted once and then left "
                    f"until it is heard from, unless it stays quiet longer than it did this "
                    f"time; then it is restarted and reported as before")
                return
            carry_at = self._parse_iso(rec.get("quiet_carry_at"))
            if carry_at is None or now - carry_at > timedelta(hours=QUIET_CARRY_HOURS):
                was_held = was_held or bool(rec.get("quiet_told_at"))
                for key in ("quiet_told_at", "quiet_carry", "quiet_carry_len",
                            "quiet_carry_at"):
                    rec.pop(key, None)
            # else: speaking as usual between its long silences, so the hold stays.
            if was_held:
                log(f"Watchdog: {self._plugin_label(pid)} has been heard from again, so "
                    f"if it goes quiet it is restarted and reported as before")

    def _has_tuned_limit(self, pid):
        """True when the plugin has a silence limit of its own in the overrides."""
        tuned = (self.watchdog_overrides.get(pid) or {}).get("stale_minutes")
        return isinstance(tuned, (int, float)) and not isinstance(tuned, bool)

    def _carry_quiet_run(self, pid, rec, newest):
        """Carry a long, unhelped silence's restarts over to the next one. (2.17.2)

        Called as the plugin is heard from. Returns the silence's length in minutes
        when it is carried, else 0. Only a silence with restarts for silence in it,
        longer than QUIET_CARRY_MIN_SPELL. It adds to a carry still in force (the
        silence began within QUIET_CARRY_HOURS of the last one's end) and starts a new
        one otherwise; either way the length kept is this silence's, at most
        QUIET_CARRY_MAX_MIN. Any other end leaves an earlier carry as it is, to expire.
        """
        run   = _as_int(rec.get("quiet_run", 0), 0)
        start = self._parse_iso(rec.get("quiet_from"))
        if run <= 0 or start is None or self._has_tuned_limit(pid):
            return 0
        minutes = (newest - start).total_seconds() / 60.0
        if minutes <= QUIET_CARRY_MIN_SPELL:
            return 0
        prev_at  = self._parse_iso(rec.get("quiet_carry_at"))
        prev_len = _as_float(rec.get("quiet_carry_len"), None)
        carry    = run
        if (prev_at is not None and isinstance(prev_len, float)
                and start - prev_at <= timedelta(hours=QUIET_CARRY_HOURS)):
            carry  += _as_int(rec.get("quiet_carry", 0), 0)
        rec["quiet_carry"]     = min(carry, 100)          # only ever compared with the cap
        # The next silence is measured against this one only, never the longest in
        # the chain, and never against more than QUIET_CARRY_MAX_MIN (2.17.2, after
        # its audit): one long outage that ended by itself must not let a death soon
        # after it go unreported for days.
        rec["quiet_carry_len"] = round(min(minutes, QUIET_CARRY_MAX_MIN), 1)
        rec["quiet_carry_at"]  = newest.isoformat()
        return minutes

    def _quiet_carry(self, pid, rec, now):
        """The unhelpful restarts carried into this silence, or 0. (2.17.2)

        In force only while this silence began within QUIET_CARRY_HOURS of the end of
        the one carried, and has not yet lasted longer than it (at most
        QUIET_CARRY_MAX_MIN), plus LEARN_MARGIN. The tuned-limit check matters: an
        override added after the carry formed (watchdog_plugins.json is re-read every
        cycle) must stop it at once.
        """
        carry = _as_int(rec.get("quiet_carry", 0), 0)
        if carry <= 0 or self._has_tuned_limit(pid):
            return 0
        start  = self._parse_iso(rec.get("quiet_from"))
        end    = self._parse_iso(rec.get("quiet_carry_at"))
        length = _as_float(rec.get("quiet_carry_len"), None)
        if start is None or end is None or not isinstance(length, float):
            return 0
        if start - end > timedelta(hours=QUIET_CARRY_HOURS):
            return 0
        if (now - start).total_seconds() / 60.0 > length * LEARN_MARGIN:
            return 0
        return carry

    def _quiet_latch_holds(self, pid, policy, devs, now):
        """True when a 'wedged' plugin must not be restarted, because restarts are not helping."""
        rec = self.restart_state.get(pid)
        if not rec:
            return False
        label = self._plugin_label(pid)
        if rec.get("quiet_latch") and rec.get("quiet_latch_carry"):
            if not self._quiet_carry(pid, rec, now):
                # Latched as the plugin's usual long quiet, and now quieter for longer
                # than that (2.17.2): treat it as a new failure. Its restarts start
                # again, and the run reaching the cap is told at high priority.
                rec["quiet_latch"] = None
                for key in ("quiet_retry_at", "quiet_trial", "quiet_latch_carry",
                            "quiet_carry", "quiet_carry_len", "quiet_carry_at"):
                    rec.pop(key, None)
                log(f"Watchdog: {label} has now been quiet for longer than it usually is "
                    f"between the times it speaks by itself, so it is restarted and "
                    f"reported as a plugin that has gone quiet", level="WARNING")
                return False
        if rec.get("quiet_latch"):
            retry = self._parse_iso(rec.get("quiet_retry_at"))
            if retry is None:
                # A latch with no retry time (one written by 2.16.0, which was never
                # released): the midnight after the restart it names.
                named = self._parse_iso(rec.get("quiet_latch"))
                retry = self._next_midnight(named) if named else now
            if now < retry:
                if self.debug:
                    log(f"Watchdog: {label} is still quiet, and restarting it has not "
                        f"helped; not restarting it for that before "
                        f"{retry.strftime('%H:%M %d-%b')}")
                return True
            # The latch lapses at midnight, when 2.15.2 would start again: one more
            # restart, sent to the log only. If it brings nothing back the plugin is
            # latched again below, once that restart's cooldown is over.
            rec["quiet_latch"] = None
            rec.pop("quiet_retry_at", None)
            rec["quiet_trial"] = now.isoformat()
            log(f"Watchdog: {label} is still quiet a day on, so it is given one more "
                f"restart in case that brings it back")
            return False
        issued = self._parse_iso(rec.get("last_issued"))
        newest = self._newest_comm(devs)
        if issued is None or newest is None:
            return False
        # Judge only once the cooldown is over, when a restart would otherwise be
        # made: a plugin that takes a few minutes to reconnect is not condemned at a
        # check its cooldown would have skipped anyway.
        last     = self._parse_iso(rec.get("last_restart"))
        cooldown = _as_float(policy.get("cooldown_minutes", 30), 30)
        if last and (now - last).total_seconds() < cooldown * 60:
            return False
        if newest > issued + timedelta(minutes=RESTART_WRITES_MIN):
            return False                  # it spoke after the restart
        run = _as_int(rec.get("quiet_run", 0), 0)
        if run <= 0:
            return False                  # the last restart was for a crash: not counted
        trial = rec.get("quiet_trial")
        if trial:
            # The day's one restart must have been made (not refused by Indigo, and
            # not still waiting for a cooldown) before it can be said to have failed.
            allowed = self._parse_iso(trial) if isinstance(trial, str) else None
            if allowed is not None and issued < allowed:
                return False
            self._form_quiet_latch(rec, label, issued, newest, now, run, at_cap=False)
            return True
        # Not latched before the daily cap: 2.15.2 retried at every cooldown up to
        # it, and one unhelpful restart proves little (the upstream may still be
        # down). Only a full cap of restarts for silence in a row, none bringing any
        # traffic, with today's cap reached so that 2.15.2 would stop here too.
        cap   = _as_int(policy.get("max_per_day", 3), 3)
        count = _as_int(rec.get("restarts_today", 0), 0)
        if self.watchdog_dry_run or cap <= 0:
            return False
        carry = self._quiet_carry(pid, rec, now) if run < cap else 0
        if run + carry < cap:
            return False
        if count < cap and carry:
            # The plugin's usual long quiet (2.17.2): the restarts carried from the
            # silences before it make the cap, so latch it now, as a daily latch.
            rec["quiet_latch_carry"] = True
            self._form_quiet_latch(rec, label, issued, newest, now, run, at_cap=False,
                                   carried=carry)
            return True
        escalated = self._parse_iso(rec.get("quiet_escalated"))
        if count < cap and escalated is not None and escalated.date() < now.date():
            # Told yesterday or before that it would be restarted up to the cap that
            # day and then once a day (2.17.2). With a limit of eight hours or more and
            # start-up writes the cap is never reached at a check, so keep that word:
            # latch it now. Nothing more is sent; the message went with the escalation.
            rec.pop("quiet_escalated", None)
            self._form_quiet_latch(rec, label, issued, newest, now, run, at_cap=False)
            return True
        if count < cap:
            # A full cap of restarts in a row has not helped, but they were spread
            # over midnight, so today's count is short of the cap (2.17.1). Say so
            # now, once, at high priority, and go on restarting up to the cap as
            # 2.15.2 would: the latch still forms only at the cap.
            if not rec.get("quiet_escalated"):
                self._escalate_quiet_run(rec, label, issued, newest, now, run, cap - count)
            return False
        self._form_quiet_latch(rec, label, issued, newest, now, run, at_cap=True)
        return True

    def _escalate_quiet_run(self, rec, label, issued, newest, now, run, left):
        """The high-priority message for a run of unhelpful restarts that is short of
        today's cap. Sent once per silence: hearing from a device or a crash restart
        clears it, and the latch at the cap then sends nothing more. (2.17.1)"""
        rec["quiet_escalated"]   = now.isoformat()
        rec["quiet_told_at"]     = now.isoformat()
        rec["high_priority_day"] = now.strftime("%Y-%m-%d")
        log(f"Watchdog: {label} has now been restarted {_times_word(run)} in a row for "
            f"being quiet, the last time at {issued.strftime('%H:%M')}, and none of its "
            f"devices has been heard from (newest comm {newest.strftime('%H:%M:%S')}). It is "
            f"restarted up to {_more_times(left)} today, then only once a day "
            f"until one of its devices is heard from.", level="ERROR")
        title, body = watchdog_text("did_not_help", label, now=now, restarted_at=issued,
                                    count=run, left=left)
        self._watchdog_send(rec, title, body, "1", now)

    def _form_quiet_latch(self, rec, label, issued, newest, now, run, at_cap, carried=0):
        """Latch a plugin until midnight and say so, at most weekly while it stays silent."""
        rec["quiet_latch"] = issued.isoformat()
        retry = self._next_midnight(now)
        rec["quiet_retry_at"] = retry.isoformat()
        rec.pop("quiet_trial", None)
        # At the cap this stands where 2.15.2 logged an ERROR and sent a high-
        # priority "needs attention", so it is no quieter than that. The daily
        # latches after it are a WARNING, and a normal-priority message once a week.
        if carried:
            log(f"Watchdog: {label} is quiet again, as it was before it last spoke by "
                f"itself, and the restart at {issued.strftime('%H:%M')} brought nothing "
                f"back, as restarts did not in the long quiet before it. Not restarting it "
                f"for being quiet before {retry.strftime('%H:%M %d-%b')} unless one of its "
                f"devices is heard from or it stays quiet longer than it did then; it is "
                f"still restarted if it stops running.", level="WARNING")
        else:
            log(f"Watchdog: {label} has now been restarted {_times_word(run)} in a row for "
                f"being quiet, the last time at {issued.strftime('%H:%M')}, and none of its "
                f"devices has been heard from (newest comm {newest.strftime('%H:%M:%S')}). "
                f"Not restarting it for being quiet before {retry.strftime('%H:%M %d-%b')} "
                f"unless one of its devices is heard from; it is still restarted if it stops "
                f"running.", level="ERROR" if at_cap else "WARNING")
        if at_cap:
            # It stands for 2.15.2's "needs attention", the one high-priority
            # message of the day (2.17.1). If the plugin speaks and then stops again
            # with the day's restarts used up, "needs attention" still goes, so the
            # second failure is not hidden, but at normal priority: before this it
            # was a second high-priority message on the same day.
            rec["high_priority_day"] = now.strftime("%Y-%m-%d")
            if rec.pop("quiet_escalated", None):
                # Already sent, before the cap, for this same silence.
                rec["quiet_told_at"] = now.isoformat()
                return
        # The message at the cap is otherwise always sent, as 2.15.2's "needs
        # attention" was: only the daily latches that follow it are held to one
        # message a week.
        if not at_cap and self._quiet_told_recently(rec, now):
            return
        rec["quiet_told_at"] = now.isoformat()
        title, body = watchdog_text("did_not_help", label, now=now, restarted_at=issued,
                                    count=run)
        self._watchdog_send(rec, title, body, "1" if at_cap else "0", now)

    def _quiet_told_recently(self, rec, now):
        """Was this plugin's "did not help" message sent in the last week?"""
        told = self._parse_iso(rec.get("quiet_told_at"))
        return told is not None and now - told < timedelta(days=QUIET_LATCH_TELL_DAYS)

    # ── learning a plugin's own quiet spells (2.17.0) ────────────────────────

    def _learn_quiet_spell(self, pid, policy, devs, now):
        """Record a quiet spell that ended with the plugin speaking for itself.

        Kept in the restart record as [end, minutes], only when longer than the
        plugin's limit (shorter ones change nothing), for LEARN_WINDOW_DAYS.

        A spell must have been SEEN: at some check the plugin's newest comm was
        already older than its limit. The time between the newest comm at one check
        and at the next is not a spell: for a plugin that talks all the time it is
        simply the scan interval, and counting it stretched Zigbee2MQTT Bridge's
        five minutes to twelve and a half (found in 2.17.0's review).

        It is measured only over the part this plugin watched. It is never learned
        when the restart record shows a restart of ours inside it, however long the
        traffic then took to come: a slow speaker that a restart cured must not
        teach the watchdog its wedge. The one exception is a spell that ends while
        the plugin is latched and has not been restarted since the latch formed: a
        full cap of restarts had been shown to make no difference, so the plugin
        spoke for itself.
        """
        stale = _as_float(policy.get("stale_minutes", self.watchdog_discovered_stale), None)
        if not isinstance(stale, float) or not math.isfinite(stale) or stale <= 0:
            return                                  # transmit-only, or no usable limit
        newest = self._newest_comm(devs)
        if newest is None:
            return
        rec     = self.restart_state.get(pid) or {}
        issued  = self._parse_iso(rec.get("last_issued"))
        natural = self.__dict__.setdefault("_natural_comm", {})
        seen    = self.__dict__.setdefault("_natural_seen", {})
        prev    = natural.get(pid)
        own     = (issued is not None
                   and issued <= newest <= issued + timedelta(minutes=RESTART_WRITES_MIN))
        if own or (prev is not None and newest <= prev):
            # Nothing new from the plugin itself (a restart's own writes do not
            # count). Note the latest check at which that was still so.
            if prev is not None:
                seen[pid] = now
            return
        natural[pid] = newest
        last_quiet   = seen.pop(pid, None)
        since        = self.__dict__.get("_watching_since")
        if prev is None or since is None or last_quiet is None:
            return
        # Only the part this plugin watched counts: from the start of this unbroken
        # run of checks at the earliest, so a sleep or a stop is never learned. What
        # was watched is a true lower bound on the spell.
        start = max(prev, since)
        if (last_quiet - start).total_seconds() / 60.0 <= stale:
            return                                  # never seen quiet past its limit
        minutes = (newest - start).total_seconds() / 60.0
        if minutes <= stale:
            return
        if issued is not None and prev < issued <= newest:
            latch = rec.get("quiet_latch")
            if not latch or latch != rec.get("last_issued"):
                return                              # a restart of ours may have ended it
        rec = self._restart_record(pid, now)
        cutoff = now - timedelta(days=LEARN_WINDOW_DAYS)
        spells = [s for s in (rec.get("quiet_spells") or [])
                  if isinstance(s, list) and len(s) == 2
                  and (self._parse_iso(s[0]) or cutoff) > cutoff]
        spells.append([newest.isoformat(), round(minutes, 1)])
        rec["quiet_spells"] = spells[-LEARN_SPELLS_KEPT:]
        if self.debug:
            log(f"Watchdog: {self._plugin_label(pid)} was quiet for {minutes:.0f} minutes and "
                f"then spoke by itself")

    def _learned_limit(self, pid, base, now):
        rec = self.restart_state.get(pid)
        if not rec:
            return None
        # Set aside once a restart for silence has brought nothing back, until a
        # device is heard from (2.17.1). The stretch excuses quiet the plugin has
        # shown it comes out of by itself; once a restart has not helped, the plugin
        # is judged at its own limit again. Without this, a plugin that writes its
        # devices as it starts reset the clock with each restart and was restarted
        # only once per stretched limit (about every ten hours for one quiet each
        # night), so it never reached the daily cap and a real death went without a
        # priority-1 message for five or six days, until its spells aged out.
        if _as_int(rec.get("quiet_run", 0), 0) > 0:
            return None
        # A plugin with a tuned limit of its own is stretched to three times it at
        # most (2.17.0's review): its cadence was measured, so one outage it rode
        # out must not leave it barely watched for a day.
        ceiling = None
        tuned = (self.watchdog_overrides.get(pid) or {}).get("stale_minutes")
        if isinstance(tuned, (int, float)) and not isinstance(tuned, bool):
            ceiling = LEARN_TUNED_FACTOR * float(base)
        return learned_quiet_limit(rec.get("quiet_spells"), base, now, ceiling)

    # ── crashes and health states (2.17.0) ───────────────────────────────────

    def _crash_confirmed(self, pid, now, policy=None):
        """True once a plugin has been seen not running at two looks in a row.

        The first sighting is only noted: a restart started by someone else (Woad,
        the user, a plugin update) looks the same for a few seconds. 2.17.1: it also
        books the second look CRASH_RECHECK_SEC later (_wait_for_next_cycle), rather
        than leaving it to the next full check. 2.17.2: a look too soon to confirm
        books the second look again, CRASH_RECHECK_SEC after the first sighting, so a
        plugin first seen just before another's second look is not left to the next
        full check; and the first sighting's log line says what will happen.
        """
        seen  = self.__dict__.setdefault("_not_running_seen", {})
        first = seen.get(pid)
        if first is None:
            seen[pid] = now
            self._book_crash_recheck(CRASH_RECHECK_SEC)
            log(f"Watchdog: {self._plugin_label(pid)} is not running. "
                f"{self._crash_plan_words(pid, policy or {}, now)}")
            return False
        waited = (now - first).total_seconds()
        if waited < CRASH_CONFIRM_SEC:
            self._book_crash_recheck(max(CRASH_RECHECK_SEC - waited, 1.0))
            return False
        return True

    def _book_crash_recheck(self, seconds):
        """Book the second look `seconds` from now, keeping any earlier booking."""
        due    = time.monotonic() + float(seconds)
        booked = self.__dict__.get("_crash_recheck_due")
        self._crash_recheck_due = due if booked is None else min(booked, due)

    def _crash_plan_words(self, pid, policy, now):
        """What happens next to a plugin first seen stopped, as a sentence. (2.17.2)

        2.17.1 always said it would be restarted in a minute and a half, even when
        the cooldown or the daily limit would hold the restart back.
        """
        rec  = self.restart_state.get(pid) or {}
        dry  = self.watchdog_dry_run
        last = self._parse_iso(rec.get("last_dry_run" if dry else "last_restart"))
        count    = _as_int(rec.get("dry_runs_today" if dry else "restarts_today", 0), 0)
        cap      = _as_int(policy.get("max_per_day", 3), 3)
        cooldown = _as_float(policy.get("cooldown_minutes", 30), 30)
        if cap <= 0:
            return ("It is set never to be restarted, so if it is still not running in a "
                    "minute and a half it is reported instead.")
        if count >= cap:
            return (f"It has already had the {number_word(cap)} "
                    f"{'restart' if cap == 1 else 'restarts'} allowed today, so it is not "
                    f"restarted again before tomorrow.")
        verb = "In dry run it would be restarted" if dry else "It is restarted"
        if last is not None:
            until = last + timedelta(minutes=cooldown)
            if until > now + timedelta(seconds=CRASH_RECHECK_SEC):
                return (f"It was last restarted at {clock_words(last)}, so it waits for the "
                        f"cooldown. {verb} at the first check after {clock_words(until)} if "
                        f"it is still not running then.")
        return f"{verb} if it is still not running in a minute and a half."

    def _check_health_state(self, pid, policy, devs, now):
        """Report a plugin whose own health state says it is not working. Never restarts.

        Optional override keys health_state and healthy_value (default true), for a
        plugin judged on crashes only that still keeps a state saying it is working,
        such as Z-Wave Lock's lockAnswering. A state no device has is unknown and
        says nothing. Reported once it has read unhealthy at two checks in a row, then
        not again until it has read healthy.
        """
        state = policy.get("health_state")
        rec   = self.restart_state.get(pid)
        pend  = self.__dict__.setdefault("_health_bad", set())
        if not isinstance(state, str) or not state:
            return
        wanted = policy.get("healthy_value", True)
        known, bad, value = False, [], None
        for d in devs:
            states = getattr(d, "states", None) or {}
            if state not in states:
                continue
            known = True
            if not same_state_value(states[state], wanted):
                bad.append(d.name)
                value = states[state]
        label = self._plugin_label(pid)
        if not bad:
            pend.discard(pid)
            if known and rec and rec.get("health_told"):
                rec.pop("health_told", None)
                log(f"Watchdog: {label} reads healthy again ({state})")
            return
        if pid not in pend:
            pend.add(pid)
            return
        rec = self._restart_record(pid, now)
        if rec.get("health_told"):
            return
        rec["health_told"] = now.isoformat()
        log(f"Watchdog: {label} reports itself not working: {', '.join(bad)} "
            f"{state}={value!r}, healthy is {wanted!r}. Not restarted for this.",
            level="WARNING")
        title, body = watchdog_text("unhealthy", label, now=now, state=state, value=value,
                                    wanted=wanted, devices=bad)
        self._watchdog_send(rec, title, body, "0", now)

    # ── messages ─────────────────────────────────────────────────────────────

    def _watchdog_send(self, rec, title, body, priority, now):
        """Send a watchdog Pushover; keep it for a later check if Pushover fails. (2.16.0)"""
        if self._send_pushover(title, body, priority=priority):
            return True
        box = rec.get("unsent")
        if not isinstance(box, list):
            box = rec["unsent"] = []
        box.append({"title": title, "body": body, "priority": str(priority),
                    "at": now.isoformat()})
        del box[:-WATCHDOG_OUTBOX_MAX]
        return False

    def _flush_watchdog_outbox(self, now):
        """Send the watchdog messages Pushover could not take earlier, oldest first.

        2.17.0: a message more than WATCHDOG_OUTBOX_MAX_AGE_HOURS old is dropped with
        one line saying so (news of a restart weeks ago helps nobody), at most
        WATCHDOG_RESEND_PER_CHECK go in one check, and a saved queue that is not a
        list of messages is thrown away rather than stopping the watchdog.
        """
        budget = WATCHDOG_RESEND_PER_CHECK
        cutoff = now - timedelta(hours=WATCHDOG_OUTBOX_MAX_AGE_HOURS)
        for pid, rec in list(self.restart_state.items()):
            if not isinstance(rec, dict) or "unsent" not in rec:
                continue
            box = rec.get("unsent")
            if not isinstance(box, list):
                rec.pop("unsent", None)
                log(f"Watchdog: the saved unsent messages for {pid} could not be read and "
                    f"were thrown away", level="WARNING")
                continue
            kept, dropped = [], []
            for item in box:
                when = self._parse_iso(item.get("at")) if isinstance(item, dict) else None
                if when is None or when < cutoff:
                    dropped.append(str(item.get("title", "")) if isinstance(item, dict)
                                   else "unreadable")
                else:
                    kept.append(item)
            if dropped:
                log(f"Watchdog: dropped {number_word(len(dropped))} "
                    f"{'message' if len(dropped) == 1 else 'messages'} about "
                    f"{self._plugin_label(pid)} that Pushover could not take within a "
                    f"day: {'; '.join(dropped)}", level="WARNING")
            rec["unsent"] = kept
            while kept and budget > 0:
                item = kept[0]
                when = self._parse_iso(item.get("at"))
                late = f"Sent late, because Pushover could not be reached at {when_words(when, now)}."
                body = cap_body([str(item.get("body", "")), late])
                if not self._send_pushover(str(item.get("title", "")), body,
                                           priority=str(item.get("priority", "0"))):
                    return                       # still down; try again next check
                kept.pop(0)
                budget -= 1
            if not kept:
                rec.pop("unsent", None)

    def _watchdog_in_grace(self, now):
        """True while the watchdog should not judge anything (start-up or wake).

        A grace starts on the first check after this plugin starts, and again
        whenever the gap since the previous check exceeds watchdog_gap_limit —
        the Mac slept or Indigo was stopped, so every plugin's devices look stale at
        once and some plugins may not be running yet. Logged once when it starts.
        The limit follows the scan interval (2.16.0): at a fixed 30 minutes the
        offered 30-minute interval kept the watchdog in grace for ever.
        """
        last = self._watchdog_last_run
        self._watchdog_last_run = now
        gap_min = None if last is None else (now - last).total_seconds() / 60.0
        limit   = watchdog_gap_limit(getattr(self, "scan_interval_sec", 600))
        if last is None or gap_min > limit:
            self._watchdog_grace_until = now + timedelta(minutes=WATCHDOG_STARTUP_GRACE_MIN)
            # Nothing seen before a sleep or a start carries over (2.17.0): no quiet
            # spell is learned across it, and no earlier "not running" confirms a crash.
            self._watching_since = now
            self.__dict__.setdefault("_not_running_seen", {}).clear()
            why = ("plugin start" if last is None
                   else f"a {gap_min:.0f}-minute gap since the last check (sleep or Indigo stop)")
            log(f"Watchdog: holding off for {WATCHDOG_STARTUP_GRACE_MIN} minutes after "
                f"{why}, so plugins still starting up are not judged")
        if self._watchdog_grace_until is not None and now < self._watchdog_grace_until:
            if self.debug:
                log(f"Watchdog: start-up grace until "
                    f"{self._watchdog_grace_until.strftime('%H:%M:%S')} — not judging")
            return True
        return False

    def _assess_plugin_health(self, pid, policy, devs, now):
        """Return (verdict, reason); verdict in ok / crashed / wedged / unavailable."""
        try:
            wrapper = indigo.server.getPlugin(pid)
        except Exception as e:
            return "unavailable", f"getPlugin failed: {e}"
        if not wrapper.isInstalled():
            return "unavailable", "not installed"
        if not wrapper.isEnabled():
            return "unavailable", "disabled by user"

        # Give a plugin we just restarted time to come back before re-judging it.
        last = self._last_restart_dt(pid)
        if last and (now - last).total_seconds() < POST_RESTART_GRACE_MIN * 60:
            return "ok", "post-restart grace"

        if not wrapper.isRunning():
            return "crashed", Reason("enabled but not running", "has stopped running")

        # Transmit-only: these devices cannot report in, so the age of their last
        # comm measures how long since WE last spoke to them, not their health.
        # Judging it would restart a working plugin for being quiet.
        stale_raw = policy.get("stale_minutes", self.watchdog_discovered_stale)
        if stale_raw is None:
            return "ok", "transmit-only — staleness is not a health signal"
        # Guarded (2.16.0): the rules file is cleaned as it loads, but a value that
        # still is not a number of minutes above 0 must not raise every scan, nor
        # (at 0 or below) restart a healthy plugin at every cooldown.
        stale = _as_float(stale_raw, None)
        if not isinstance(stale, float) or not math.isfinite(stale) or stale <= 0:
            return "ok", f"no usable stale limit ({stale_raw!r})"
        # Stretched by the plugin's own recent quiet spells (2.17.0).
        learned = self._learned_limit(pid, stale, now)
        note    = ""
        if learned is not None:
            note  = f", stretched from {stale:g}m by its own quiet spells"
            stale = learned

        newest = self._newest_comm(devs)
        if newest is None:
            return "ok", "no comm timestamps to assess"
        age_min = (now - newest).total_seconds() / 60.0
        if age_min > stale:
            n = len(devs)
            reason = Reason(f"newest of {n} device{'' if n == 1 else 's'} last comm "
                            f"{age_min:.0f}m ago (threshold {stale:g}m{note})", "has gone quiet")
            reason.age_min, reason.stale_min, reason.devices = age_min, stale, n
            return "wedged", reason
        return "ok", f"newest comm {age_min:.0f}m ago{note}"

    def _maybe_restart_plugin(self, pid, policy, verdict, reason, now):
        label        = self._plugin_label(pid)
        rec          = self._restart_record(pid, now)
        cooldown_min = _as_float(policy.get("cooldown_minutes", 30), 30)
        max_per_day  = _as_int(policy.get("max_per_day", 3), 3)
        dry          = self.watchdog_dry_run
        # Dry-run keeps its OWN count of the restarts it would have made, under the
        # same cooldown and daily limit. Until 2.11.0 those counted only real
        # restarts, so a dry run pushed at every check while a plugin looked failed.
        # Separate keys, so switching to LIVE starts from the real history, not the
        # pretend one.
        last_key, count_key, cap_key = (("last_dry_run", "dry_runs_today", "dry_cap_alerted")
                                        if dry else
                                        ("last_restart", "restarts_today", "cap_alerted"))
        last  = self._parse_iso(rec.get(last_key))
        count = _as_int(rec.get(count_key, 0), 0)

        if last and (now - last).total_seconds() < cooldown_min * 60:
            if self.debug:
                mins = (now - last).total_seconds() / 60.0
                log(f"Watchdog: {label} {verdict} but {'dry-run flagged' if dry else 'restarted'} "
                    f"{mins:.0f}m ago (cooldown {cooldown_min:.0f}m) — skipping")
            return

        if count >= max_per_day:
            if not rec.get(cap_key):
                # Latched ONLY once delivered (2.13.1). It used to be set before the
                # send, so a Pushover outage at this moment lost the one alert that
                # says a plugin is beyond automatic repair, for the rest of the day.
                # Until delivered it is retried at every check.
                # max_per_day 0 or below means report only, never restart (2.16.0);
                # it used to say "still wedged after 0 restart(s)".
                if max_per_day <= 0:
                    log(f"Watchdog: {label} {verdict} ({reason}); it is set never to be "
                        f"restarted, so it is only reported", level="ERROR")
                    title, body = watchdog_text("report_only", label, verdict, reason, now)
                    sent = self._send_pushover(title, body, priority="1")
                elif dry:
                    log(f"[DRY RUN] {label} still {verdict} after {count} dry-run restarts "
                        f"today (daily cap {max_per_day}). Live, it would now stop and ask for "
                        f"attention. {reason}", level="WARNING")
                    title, body = watchdog_text("dry_needs_attention", label, verdict, reason,
                                                now, count=count, cap=max_per_day)
                    sent = self._send_pushover(title, body, priority="0")
                else:
                    log(f"{label} still {verdict} after {count} restarts today (daily cap "
                        f"{max_per_day}). Needs manual attention. {reason}", level="ERROR")
                    title, body = watchdog_text("needs_attention", label, verdict, reason,
                                                now, count=count, cap=max_per_day)
                    # Normal priority if "did not help" already went at high priority
                    # today (2.17.1): one high-priority message a day, as in 2.15.2.
                    # A plugin that has stopped running is always high priority
                    # (2.17.2): a crash is news whatever its silence was told earlier.
                    told = (verdict != "crashed"
                            and rec.get("high_priority_day") == now.strftime("%Y-%m-%d"))
                    sent = self._send_pushover(title, body, priority="0" if told else "1")
                if sent:
                    rec[cap_key] = True
                else:
                    self._log_undelivered(f"Watchdog: the 'needs attention' alert for {label} "
                                          f"was NOT delivered — retrying at the next check")
            return

        if dry:
            rec[last_key]  = now.isoformat()
            rec[count_key] = count + 1
            log(f"[DRY RUN] Watchdog WOULD restart {label} — {verdict}: {reason}", level="WARNING")
            title, body = watchdog_text("dry_run", label, verdict, reason, now,
                                        count=rec[count_key], cap=max_per_day)
            self._watchdog_send(rec, title, body, "0", now)
            return

        log(f"Watchdog restarting {label} — {verdict}: {reason}", level="WARNING")
        # A sighting of it stopped from before this restart says nothing about it
        # afterwards (2.17.2): left in place, a single sighting after a short cooldown
        # restarted it at once, and the second look called it "running again".
        self.__dict__.setdefault("_not_running_seen", {}).pop(pid, None)
        try:
            try:
                indigo.server.getPlugin(pid).restart(waitUntilDone=False)
            except TypeError:
                indigo.server.getPlugin(pid).restart()
        except Exception as e:
            # A failed attempt COUNTS as an attempt (2.13.1). Recording nothing meant
            # the cooldown and daily cap never applied, so this priority-1 alert went
            # out at every scan for as long as the fault lasted. Now it is paced like
            # a restart, and the daily cap ends in the 'needs attention' alert.
            rec["last_restart"]   = now.isoformat()
            rec["restarts_today"] = _as_int(rec.get("restarts_today", 0), 0) + 1
            rec["cap_alerted"]    = False
            log(f"Watchdog: restart of {label} FAILED (attempt #{rec['restarts_today']} "
                f"today): {e}", level="ERROR")
            title, body = watchdog_text("failed", label, verdict, reason, now,
                                        count=rec["restarts_today"], cap=max_per_day, error=e)
            self._watchdog_send(rec, title, body, "1", now)
            return

        rec["last_restart"]   = now.isoformat()
        # Only a restart Indigo accepted, unlike last_restart, which a failed attempt
        # also sets for the cooldown. The quiet latch measures traffic against it.
        rec["last_issued"]    = now.isoformat()
        rec["restarts_today"] = _as_int(rec.get("restarts_today", 0), 0) + 1
        rec["cap_alerted"]    = False
        # How many restarts for silence in a row have brought no traffic. Hearing
        # from a device clears it (_review_quiet_latch); a restart after a crash
        # starts it again from nothing, because it says nothing about silence.
        rec["quiet_run"] = (_as_int(rec.get("quiet_run", 0), 0) + 1) if verdict == "wedged" else 0
        if rec["quiet_run"] == 1:
            # Where this silence began, for carrying a long one over (2.17.2).
            age = getattr(reason, "age_min", None)
            try:
                rec["quiet_from"] = (now - timedelta(minutes=float(age))).isoformat()
            except (TypeError, ValueError, OverflowError):
                rec.pop("quiet_from", None)
        if verdict != "wedged":
            rec.pop("quiet_from", None)
            rec.pop("quiet_latch_carry", None)
            # A plugin restarted after a crash starts afresh: if it then sits silent
            # it is restarted for that at each cooldown, as 2.15.2 did, and latched
            # again only after a full cap of restarts for silence brings nothing.
            rec["quiet_latch"] = None
            rec.pop("quiet_retry_at", None)
            rec.pop("quiet_trial", None)
            rec.pop("quiet_escalated", None)
        # Only the one restart a day given to a latched plugin is logged without a
        # message: you were told when it was latched. Every other restart is sent,
        # as in 2.15.2. (2.17.0 as first written also kept every silence restart in
        # the week after "did not help" to the log, which hid a later death.)
        if verdict == "wedged" and rec.get("quiet_trial"):
            log(f"Watchdog: {label} restart issued (#{rec['restarts_today']} today). Not sent "
                f"to Pushover: it is the one restart a day it is given while restarts are "
                f"not helping, and you were told that.")
            return
        log(f"Watchdog: {label} restart issued (#{rec['restarts_today']} today)")
        title, body = watchdog_text("restarted", label, verdict, reason, now,
                                    count=rec["restarts_today"], cap=max_per_day)
        self._watchdog_send(rec, title, body, "0", now)

    # ── watchdog state helpers ────────────────────────────────────────────────

    def _restart_record(self, pid, now):
        rec   = self.restart_state.get(pid)
        today = now.strftime("%Y-%m-%d")
        if rec is None:
            rec = {"last_restart": None, "restarts_today": 0, "day": today, "cap_alerted": False}
            self.restart_state[pid] = rec
        return rec

    def _roll_restart_day(self, now):
        today = now.strftime("%Y-%m-%d")
        for rec in self.restart_state.values():
            if rec.get("day") != today:
                rec["day"]             = today
                rec["restarts_today"]  = 0
                rec["cap_alerted"]     = False
                rec["dry_runs_today"]  = 0
                rec["dry_cap_alerted"] = False

    def _last_restart_dt(self, pid):
        rec = self.restart_state.get(pid)
        if not rec:
            return None
        return self._parse_iso(rec.get("last_restart"))

    @staticmethod
    def _parse_iso(value):
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except Exception:
            return None

    def _plugin_label(self, pid):
        try:
            name = indigo.server.getPlugin(pid).pluginDisplayName
            if name:
                return name
        except Exception:
            pass
        return pid

    def _persist_watchdog_state(self):
        try:
            self.pluginPrefs["watchdog_state_json"] = json.dumps(self.restart_state)
            indigo.server.savePluginPrefs()
        except Exception as e:
            log(f"Watchdog: failed to persist restart state: {e}", level="ERROR")

    def _restore_watchdog_state(self):
        try:
            raw  = self.pluginPrefs.get("watchdog_state_json", "{}")
            data = json.loads(raw) or {}
            if not isinstance(data, dict):
                raise ValueError("the saved restart state is not a JSON object")
            self.restart_state = {pid: rec for pid, rec in data.items() if isinstance(rec, dict)}
        except Exception as e:
            log(f"Watchdog: could not restore restart state: {e}", level="WARNING")
            self.restart_state = {}

    # ------------------------------------------------------------------
    # Battery tracking (2.18.0)
    # ------------------------------------------------------------------

    def _restore_battery_state(self):
        try:
            data = json.loads(self.pluginPrefs.get("battery_state_json", "{}") or "{}")
            self._battery_records = {int(k): v for k, v in data.items() if isinstance(v, dict)}
        except Exception as e:
            log(f"Battery tracking: could not restore the saved levels: {e}", level="WARNING")
            self._battery_records = {}
        try:
            told = json.loads(self.pluginPrefs.get("battery_told_json", "[]") or "[]")
            self._battery_told = [str(t) for t in told] if isinstance(told, list) else []
        except Exception as e:
            log(f"Battery tracking: could not restore the last message: {e}", level="WARNING")
            self._battery_told = []

    def _persist_battery_state(self):
        try:
            self.pluginPrefs["battery_state_json"] = json.dumps(
                {str(k): v for k, v in self._battery_records.items()})
            self.pluginPrefs["battery_told_json"] = json.dumps(self._battery_told)
            indigo.server.savePluginPrefs()
        except Exception as e:
            log(f"Battery tracking: failed to save the levels: {e}", level="ERROR")

    def _battery_say_once(self, problem, level="WARNING"):
        if problem not in self._battery_problem_said:
            self._battery_problem_said.add(problem)
            log(f"Battery tracking: {problem}", level=level)

    def _load_battery_files(self):
        """The library once, and the user's file every cycle (edits apply without a restart)."""
        if not self._battery_loaded:
            self._battery_index, problem = bl.load_library(BATTERY_LIBRARY_FILE)
            self._battery_loaded = True
            if problem:
                self._battery_say_once(problem)
        info_id, info_name = {}, {}
        try:
            if os.path.exists(BATTERY_INFO_FILE):
                with open(BATTERY_INFO_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                info_id, info_name, problems = bl.parse_info(data)
                for problem in problems:
                    self._battery_say_once(f"battery_info.json: {problem}")
        except Exception as e:
            self._battery_say_once(f"could not read battery_info.json ({e})")
        return info_id, info_name

    def _battery_rows(self, now):
        """One row per tracked device: name, level, verdict, cell type and count."""
        info_id, info_name = self._load_battery_files()
        rows = []
        for dev in indigo.devices:
            try:
                if not (getattr(dev, "enabled", True) and getattr(dev, "configured", True)):
                    continue
                if dev.name.lower() in self.excluded_names or not bl.is_battery_device(dev):
                    continue
                level = bl.valid_level(bl.raw_level(dev))
                flag = bl.valve_flag(dev)
                # Silence is the main scan's finding: a device it has latched offline,
                # or one Indigo marks in error, is "not reporting", and this module
                # never raises a second alert for it.
                silent = dev.id in self.alerted or bool(getattr(dev, "errorState", ""))
                verdict = "silent" if silent else bl.judge(level, flag, self.battery_low_percent)
                vendor, model = bl.make_model(dev)
                kind, count, source = bl.cell_for(dev.id, dev.name, vendor, model,
                                                  info_id, info_name, self._battery_index)
                rec, replaced_now = bl.update_record(self._battery_records.get(dev.id),
                                                     level, now)
                if replaced_now:
                    log(f"Battery tracking: {dev.name} had its battery changed "
                        f"(level rose to {level}%).")
                self._battery_records[dev.id] = rec
                mine = info_id.get(dev.id) or info_name.get(dev.name.lower()) or {}
                rows.append({"id": dev.id, "name": dev.name, "level": level, "flag": flag,
                             "verdict": verdict, "type": kind, "count": count,
                             "source": source,
                             "replaced": mine.get("replaced") or rec.get("replaced")})
            except Exception as e:
                log(f"Battery tracking: skipped a device it could not read: {e}", level="WARNING")
        return rows

    def _run_battery_scan(self):
        """Read every battery, keep the record, and tell the phone only when asked to."""
        if not self.__dict__.get("battery_tracking", True) or bl is None:
            return
        now = datetime.now()
        before = json.dumps(self._battery_records, sort_keys=True)
        rows = self._battery_rows(now)
        ids = {r["id"] for r in rows}
        self._battery_records = {k: v for k, v in self._battery_records.items() if k in ids}
        if self.battery_notify:
            kept, new = bl.next_told(rows, self._battery_told, self.battery_low_percent)
            told = kept
            if new:
                new_ids = {int(k.split(":", 1)[0]) for k in new}
                built = bl.message(rows, now, only_ids=new_ids)
                if built and self._send_pushover(built[0], cap_body(built[1])):
                    told = sorted(kept + new)
                # a failed send leaves the new keys untold, so the next scan retries them
            self._battery_told = told
        if (json.dumps(self._battery_records, sort_keys=True) != before):
            self._persist_battery_state()
        elif self._battery_told != self._battery_told_saved():
            self._persist_battery_state()

    def _battery_told_saved(self):
        try:
            return json.loads(self.pluginPrefs.get("battery_told_json", "[]") or "[]")
        except Exception:
            return []

    def batteryDeviceList(self, filter="", valuesDict=None, typeId="", targetId=0):
        """The menu list of devices that give a battery level, by name."""
        out = []
        for dev in indigo.devices:
            try:
                if bl is not None and bl.is_battery_device(dev):
                    out.append((str(dev.id), dev.name))
            except Exception:
                continue
        return sorted(out, key=lambda item: item[1].lower())

    def _save_battery_info(self, dev, updates):
        """Merge updates into this device's entry in battery_info.json. True on success.

        Written beside the old file's copy (.bak) and moved into place, so a crash
        cannot leave half a file; a file that cannot be read is left alone.
        """
        try:
            os.makedirs(os.path.dirname(BATTERY_INFO_FILE), exist_ok=True)
            if os.path.exists(BATTERY_INFO_FILE):
                with open(BATTERY_INFO_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("the file does not hold a JSON object")
                shutil.copy2(BATTERY_INFO_FILE, f"{BATTERY_INFO_FILE}.bak")
            else:
                data = {"_comment": "Device Health Monitor battery details. Key is a device "
                                    "id or name; type, count and replaced (2026-12-10) are optional."}
            devices = data.setdefault("devices", {})
            if not isinstance(devices, dict):
                raise ValueError("'devices' is not a table")
            entry = devices.get(str(dev.id))
            entry = dict(entry) if isinstance(entry, dict) else {}
            entry.update(updates)
            devices[str(dev.id)] = entry
            temp = f"{BATTERY_INFO_FILE}.tmp"
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
            os.replace(temp, BATTERY_INFO_FILE)
            return True
        except Exception as e:
            log(f"Failed to save battery details: {e}", level="ERROR")
            return False

    # ------------------------------------------------------------------
    # Alert state persistence (device-level scan)
    # ------------------------------------------------------------------

    def _persist_alerted(self):
        try:
            data = {str(k): v.isoformat() for k, v in self.alerted.items()}
            self.pluginPrefs["alerted_json"] = json.dumps(data)
            # The two companions of the latch are pruned to it HERE, the one place
            # every path that clears a latch already passes through, so neither
            # can outlive the latch it describes.
            self.last_heard = {k: v for k, v in self.last_heard.items() if k in self.alerted}
            self._muted     = {k: v for k, v in self._muted.items() if k in self.alerted}
            self.pluginPrefs["last_heard_json"] = json.dumps(
                {str(k): v.isoformat() for k, v in self.last_heard.items()})
            self.pluginPrefs["muted_json"] = json.dumps(
                {str(k): v for k, v in self._muted.items()})
            # Not pruned to the latch: the week's drops outlive each outage.
            self.pluginPrefs["drops_json"] = json.dumps(
                {str(k): [t.isoformat() for t in v] for k, v in self._drops.items()})
            self.pluginPrefs["flap_noticed_json"] = json.dumps(
                {str(k): v.isoformat() for k, v in self._flap_noticed.items()})
            indigo.server.savePluginPrefs()
        except Exception as e:
            log(f"Failed to persist alert state: {e}", level="ERROR")

    def _restore_alerted(self):
        try:
            raw  = self.pluginPrefs.get("alerted_json", "{}")
            data = json.loads(raw)
            self.alerted = {int(k): datetime.fromisoformat(v) for k, v in data.items()}
            if self.alerted:
                log(f"Restored {len(self.alerted)} outstanding alert(s) from previous session")
        except Exception as e:
            log(f"Could not restore alert state: {e}", level="WARNING")
            self.alerted = {}
        # Each on its own: an unreadable companion must not cost the latches, and
        # losing one only makes a message vaguer or a page earlier, never lost.
        try:
            data = json.loads(self.pluginPrefs.get("last_heard_json", "{}") or "{}")
            self.last_heard = {int(k): datetime.fromisoformat(v) for k, v in data.items()
                               if int(k) in self.alerted}
        except Exception as e:
            log(f"Could not restore the last-heard times: {e}", level="WARNING")
            self.last_heard = {}
        try:
            data = json.loads(self.pluginPrefs.get("muted_json", "{}") or "{}")
            self._muted = {int(k): str(v) for k, v in data.items()
                           if int(k) in self.alerted}
        except Exception as e:
            log(f"Could not restore the flap mutes: {e}", level="WARNING")
            self._muted = {}
        try:
            data = json.loads(self.pluginPrefs.get("drops_json", "{}") or "{}")
            self._drops = {int(k): sorted(datetime.fromisoformat(t) for t in v)
                           for k, v in data.items()}
        except Exception as e:
            log(f"Could not restore the week's drop counts: {e}", level="WARNING")
            self._drops = {}
        try:
            data = json.loads(self.pluginPrefs.get("flap_noticed_json", "{}") or "{}")
            self._flap_noticed = {int(k): datetime.fromisoformat(v) for k, v in data.items()}
        except Exception as e:
            log(f"Could not restore the flap notices: {e}", level="WARNING")
            self._flap_noticed = {}

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _hours_since(dt, now=None):
        """Hours between dt and now. `now` is injectable so the threshold checks
        can be tested deterministically rather than against the wall clock."""
        return ((now or datetime.now()) - dt).total_seconds() / 3600.0

    # ------------------------------------------------------------------
    # Menu callbacks
    # ------------------------------------------------------------------

    def menuScanNow(self, valuesDict=None, typeId=None):
        with self._state_lock():
            return self._menuScanNow_locked()

    def _menuScanNow_locked(self):
        log("Manual scan triggered")
        self._run_scan()
        return True

    def menuShowStaleDevices(self, valuesDict=None, typeId=None):
        if not self.alerted:
            log("No devices currently offline or stale")
            return True

        log(f"--- Currently offline/stale devices ({len(self.alerted)}) ---")
        for dev_id, first_seen in self.alerted.items():
            try:
                dev  = indigo.devices[dev_id]
                name = dev.name
            except Exception:
                name = f"[deleted device {dev_id}]"
            duration = self._hours_since(first_seen)
            log(f"  {name} -- offline for {duration:.1f}h (since {first_seen.strftime('%H:%M %d-%b')})",
                level="WARNING")
        log("---")
        return True

    def menuAddOfflineToExclusions(self, valuesDict=None, typeId=None):
        with self._state_lock():
            return self._menuAddOfflineToExclusions_locked()

    def _menuAddOfflineToExclusions_locked(self):
        if not self.alerted:
            log("No offline devices to add to exclusions")
            return True

        names = []
        for dev_id in list(self.alerted.keys()):
            try:
                names.append(indigo.devices[dev_id].name)
            except Exception:
                pass

        if names:
            if not self._save_exclusions(names):
                # Until 2.17.0's review this went on to clear the alerts and say the
                # devices were excluded, when the file had not changed: they were
                # reported afresh at the next scan, as if newly offline.
                log(f"Nothing was added to the exclusions: {EXCLUSIONS_FILE} could not be "
                    f"saved (the reason is in the line above). The "
                    f"{number_word(len(names))} offline "
                    f"{'device is' if len(names) == 1 else 'devices are'} still being "
                    f"watched and reported as before.", level="ERROR")
                return True
            # Clear alerted state for newly excluded devices so they don't linger
            for dev_id in list(self.alerted.keys()):
                try:
                    if indigo.devices[dev_id].name in names:
                        del self.alerted[dev_id]
                except Exception:
                    del self.alerted[dev_id]
            self._persist_alerted()
            log(f"Added {len(names)} device(s) to exclusions — they will not be monitored in future scans")
            for n in names:
                log(f"  Excluded: {n}")
        return True

    def menuShowExclusions(self, valuesDict=None, typeId=None):
        if not self.excluded_names:
            log(f"No exclusions defined. Edit {EXCLUSIONS_FILE} to add device names.")
            return True
        log(f"--- Excluded devices ({len(self.excluded_names)}) --- file: {EXCLUSIONS_FILE}")
        names_seen = {str(d.name).lower() for d in indigo.devices}
        for name in sorted(self.excluded_names):
            if name in names_seen:
                log(f"  {name}")
            else:
                log(f"  {name} (no device has this name, so it excludes nothing today)",
                    level="WARNING")
        log("---")
        return True

    @staticmethod
    def _quiet_label(hours):
        return "never alerts on silence" if hours is None else f"allowed {hours:g}h of silence"

    def menuShowQuietDevices(self, valuesDict=None, typeId=None):
        self._load_quiet_devices()
        total = len(self.quiet_by_id) + len(self.quiet_by_name)
        tol_total = len(self.offline_tol_by_id) + len(self.offline_tol_by_name)
        if not total and not tol_total:
            log(f"No quiet devices or away tolerances defined. Edit {QUIET_DEVICES_FILE} "
                f"to give a device that is silent by design a longer threshold of its "
                f"own, or one that is switched off by design an away tolerance.")
            return True

        if total:
            log(f"--- Quiet devices ({total}) — allowed to be SILENT --- file: {QUIET_DEVICES_FILE}")
            for dev_id, hours in sorted(self.quiet_by_id.items()):
                log(f"  {self._device_label(dev_id)} — {self._quiet_label(hours)} "
                    f"(matched by id {dev_id})")
            for name, hours in sorted(self.quiet_by_name.items()):
                log(f"  {name} — {self._quiet_label(hours)} (matched by name)")

        if tol_total:
            log(f"--- Away tolerances ({tol_total}) — allowed to be OFF ---")
            for dev_id, hours in sorted(self.offline_tol_by_id.items()):
                log(f"  {self._device_label(dev_id)} — {self._tolerance_label(hours)} "
                    f"(matched by id {dev_id})")
            for name, hours in sorted(self.offline_tol_by_name.items()):
                log(f"  {name} — {self._tolerance_label(hours)} (matched by name)")

        log("--- a device with no away tolerance is still reported the moment it is "
            "seen to be away: errorState, availability=offline, deviceOnline=False ---")
        return True

    @staticmethod
    def _device_label(dev_id):
        """Device name for a configured id, or a plain statement that it is gone.

        A tolerance pointing at a deleted device protects nothing, and saying so
        here is the only place anyone would find out.
        """
        try:
            return indigo.devices[dev_id].name
        except Exception:
            return f"[no device with id {dev_id}]"

    @staticmethod
    def _tolerance_label(hours):
        if hours is None:
            return "never reported while away"
        if hours >= 48:
            return f"reported after {hours / 24:g} days away"
        return f"reported after {hours:g}h away"

    def menuClearAlertState(self, valuesDict=None, typeId=None):
        with self._state_lock():
            return self._menuClearAlertState_locked()

    def _menuClearAlertState_locked(self):
        count = len(self.alerted)
        self.alerted = {}
        self._persist_alerted()
        log(f"Alert state cleared ({count} device(s) reset). Next scan starts fresh.")
        return True

    # ── watchdog menus ─────────────────────────────────────────────────────────

    def menuRunWatchdogNow(self, valuesDict=None, typeId=None):
        with self._state_lock():
            return self._menuRunWatchdogNow_locked()

    def _menuRunWatchdogNow_locked(self):
        log("Manual watchdog check triggered")
        self._load_watchdog_config()
        self._run_plugin_watchdog()
        return True

    def menuShowWatchdogStatus(self, valuesDict=None, typeId=None):
        with self._state_lock():
            return self._menuShowWatchdogStatus_locked()

    def _menuShowWatchdogStatus_locked(self):
        if log_startup_banner:
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion)
        self._load_watchdog_config()
        now = datetime.now()
        self._roll_restart_day(now)

        plugin_devices: dict = {}
        for dev in indigo.devices:
            if dev.enabled and dev.configured:
                plugin_devices.setdefault(dev.pluginId, []).append(dev)
        candidates = self._discover_candidates(plugin_devices)

        mode  = "DRY RUN" if self.watchdog_dry_run else "LIVE"
        state = "enabled" if self.watchdog_enabled else "DISABLED"
        log(f"--- Plugin Watchdog ({state}, {mode}, auto-discover) — {len(candidates)} plugin(s) watched ---")
        for pid in sorted(candidates):
            # Each plugin in its own try (2.16.0): one bad entry used to end the list.
            try:
                policy          = candidates[pid]
                devs            = plugin_devices.get(pid, [])
                verdict, reason = self._assess_plugin_health(pid, policy, devs, now)
                src             = "tuned" if pid in self.watchdog_overrides else "auto"
                rec             = self.restart_state.get(pid, {})
                extra           = ""
                if rec.get("last_restart"):
                    extra = f" | last restart {rec['last_restart']}, {rec.get('restarts_today', 0)} today"
                if rec.get("quiet_latch"):
                    extra += (" | not restarted for being quiet: restarts up to the one at "
                              f"{rec['quiet_latch']} brought no traffic back; one more is "
                              f"tried at {rec.get('quiet_retry_at') or 'the next check'}")
                if policy.get("health_state"):
                    extra += (f" | health state {policy['health_state']} "
                              f"(healthy {policy.get('healthy_value', True)!r})"
                              + (", reported as not working" if rec.get("health_told") else ""))
                lvl = "WARNING" if verdict in ("crashed", "wedged") else "INFO"
                _sm = policy.get('stale_minutes')
                if _sm is None:
                    _sm = "transmit-only"
                else:
                    _num = _as_float(_sm, None)
                    _sm = f"{_num:g}m" if isinstance(_num, float) else f"{_sm}m"
                    _lrn = (self._learned_limit(pid, _num, now)
                            if isinstance(_num, float) else None)
                    if _lrn is not None:
                        _sm += f", stretched to {_lrn:g}m"
                log(f"  {self._plugin_label(pid)}: {verdict} [{src} {_sm}] "
                    f"({reason}){extra}", level=lvl)
            except Exception as e:
                log(f"  {pid}: could not be assessed ({e})", level="ERROR")
        if self._watchdog_holding_quiet():
            log(f"--- {WATCHDOG_CONFIG_FILE} cannot be read: the built-in rules apply and "
                f"no plugin is restarted for being quiet ---", level="WARNING")
        elif self.__dict__.get("_watchdog_file_broken"):
            log(f"--- {WATCHDOG_CONFIG_FILE} cannot be read: the rules it last read "
                f"apply ---", level="WARNING")
        log(f"--- {len(self.watchdog_exclude)} excluded | config: {WATCHDOG_CONFIG_FILE} ---")
        return True

    def menuResetRestartCounters(self, valuesDict=None, typeId=None):
        with self._state_lock():
            return self._menuResetRestartCounters_locked()

    def _menuResetRestartCounters_locked(self):
        self.restart_state = {}
        # Without the restart record a restart's own start-up writes would read as
        # the plugin speaking for itself, and the silence before them would be
        # learned as normal for it. So no spell is learned across a reset.
        self.__dict__.setdefault("_natural_comm", {}).clear()
        self.__dict__.setdefault("_natural_seen", {}).clear()
        self._persist_watchdog_state()
        log("Watchdog: restart counters, cooldowns and quiet latches cleared.")
        return True

    def menuToggleDryRun(self, valuesDict=None, typeId=None):
        with self._state_lock():
            return self._menuToggleDryRun_locked()

    def _menuToggleDryRun_locked(self):
        self.watchdog_dry_run = not self.watchdog_dry_run
        self.pluginPrefs["watchdogDryRun"] = self.watchdog_dry_run
        indigo.server.savePluginPrefs()
        log(f"Watchdog dry-run -> {'ON (no real restarts)' if self.watchdog_dry_run else 'OFF (LIVE restarts)'}",
            level="WARNING")
        return True

    def menuShowBatteryReport(self, valuesDict=None, typeId=None):
        with self._state_lock():
            if bl is None:
                log("Battery tracking is not available: battery_logic.py is missing", level="ERROR")
                return True
            now = datetime.now()
            rows = self._battery_rows(now)
            log("--- Battery report ---")
            for line in bl.report_lines(rows, now):
                log(line)
            return True

    def _battery_device_from(self, valuesDict):
        try:
            dev_id = int(str((valuesDict or {}).get("deviceId", "")).strip())
            return indigo.devices[dev_id]
        except Exception:
            log("Battery details: choose a device from the list first.", level="WARNING")
            return None

    def menuSetBatteryDetails(self, valuesDict=None, typeId=None):
        with self._state_lock():
            dev = self._battery_device_from(valuesDict)
            if dev is None:
                return True
            kind = str((valuesDict or {}).get("batteryType", "") or "").strip()
            raw = str((valuesDict or {}).get("batteryCount", "") or "").strip()
            updates = {}
            if kind:
                updates["type"] = kind
            if raw:
                try:
                    count = int(raw)
                    if not 1 <= count <= 20:
                        raise ValueError
                    updates["count"] = count
                except ValueError:
                    log(f"Battery details: the count must be a whole number from 1 to 20, "
                        f"not {raw!r}. Nothing was saved.", level="WARNING")
                    return True
            if not updates:
                log("Battery details: enter a type, a count or both. Nothing was saved.",
                    level="WARNING")
                return True
            if self._save_battery_info(dev, updates):
                log(f"Battery details saved for {dev.name}: "
                    f"{', '.join(f'{k} {v}' for k, v in updates.items())}.")
            return True

    def menuMarkBatteryReplaced(self, valuesDict=None, typeId=None):
        with self._state_lock():
            dev = self._battery_device_from(valuesDict)
            if dev is None:
                return True
            today = date.today().isoformat()
            if self._save_battery_info(dev, {"replaced": today}):
                log(f"Battery changed today recorded for {dev.name}.")
            return True

    def showPluginInfo(self, valuesDict=None, typeId=None):
        if log_startup_banner:
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion, extras=[
                ("Scan interval:", f"{self.pluginPrefs.get('scanIntervalMinutes', 10)} min"),
                ("Z-Wave battery:", f"{self.zwave_battery_hours}h threshold"),
                ("Z-Wave mains:",   f"{self.zwave_mains_hours}h threshold"),
                ("Outstanding alerts:", str(len(self.alerted))),
                ("Exclusions:",    f"{len(self.excluded_names)} device(s)"),
                ("Exclusions file:", EXCLUSIONS_FILE),
                ("Quiet devices:", f"{len(self.quiet_by_id) + len(self.quiet_by_name)} device(s)"),
                ("Away tolerances:",
                 f"{len(self.offline_tol_by_id) + len(self.offline_tol_by_name)} device(s)"),
                ("Quiet file:",    QUIET_DEVICES_FILE),
                ("Protocols:",     monitored_protocols_label()),
                ("Watchdog:",      f"{'ON' if self.watchdog_enabled else 'OFF'} "
                                   f"({'dry-run' if self.watchdog_dry_run else 'LIVE'}, auto-discover)"),
                ("Watchdog tuned:", f"{len(self.watchdog_overrides)} plugin(s)"),
                ("Watchdog excluded:", f"{len(self.watchdog_exclude)} plugin(s)"),
                ("Watchdog config:",  WATCHDOG_CONFIG_FILE),
                ("Battery tracking:", f"{'ON' if self.battery_tracking else 'OFF'}, low at "
                                      f"{self.battery_low_percent}%, phone message "
                                      f"{'ON' if self.battery_notify else 'OFF'}"),
                ("Battery file:",     BATTERY_INFO_FILE),
            ])
        else:
            indigo.server.log(f"{self.pluginDisplayName} v{self.pluginVersion} | "
                              f"{len(self.alerted)} outstanding alert(s) | "
                              f"{len(self.excluded_names)} excluded | "
                              f"watchdog {'ON' if self.watchdog_enabled else 'OFF'}")
