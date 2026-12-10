#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    battery_logic.py
# Description: Battery tracking for Device Health Monitor: reading a level, judging it,
#              spotting a changed battery, finding the cell type from the bundled
#              library, and writing the report and the message in plain English.
#              Pure functions, no Indigo import, so the tests run with no server.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        10-12-2026
# Version:     1.0
#
# The cell-type library (battery_library.json) is the Battery Notes library,
# https://github.com/andrew-codechimp/HA-Battery-Notes, MIT licence, Copyright (c)
# 2023-2026 Andrew Jackson; see BATTERY_NOTES_LICENSE.txt beside it.

import json
import re
from datetime import datetime

# A level outside this is not a reading. 0 is what a state holds before the first
# report, and a sensor that is transmitting cannot be at 0%.
VALID_RANGE = (1, 100)

# A battery counts as changed when the level jumps up by at least this much and ends
# at or above REPLACED_TO. A radiator valve that reports only 50 or 100 still counts.
REPLACED_JUMP = 25
REPLACED_TO   = 70

# Library entries whose type is not a cell to buy.
NOT_BOUGHT = ("rechargeable", "irreplaceable", "manual")

_NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven",
                 "eight", "nine", "ten", "eleven", "twelve")


def count_word(n):
    n = int(n)
    return _NUMBER_WORDS[n] if 0 <= n < len(_NUMBER_WORDS) else str(n)


def join_english(items):
    items = [str(i) for i in items if str(i).strip()]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} and {items[-1]}"


def join_capped(items, limit=8):
    items = list(items)
    if len(items) <= limit:
        return join_english(items)
    return join_english(items[:limit] + [f"{count_word(len(items) - limit)} more"])


# ---------------------------------------------------------------------------
# Reading one device
# ---------------------------------------------------------------------------

def _as_flag(value):
    return value is True or str(value).strip().lower() == "true"


def supports_battery_level(dev):
    """True when the device's own plugin settings say it reports a battery level."""
    try:
        props = dev.globalProps.get(dev.pluginId, {}) if getattr(dev, "pluginId", "") else {}
        return _as_flag(props.get("SupportsBatteryLevel", False))
    except Exception:
        return False


def raw_level(dev):
    """Indigo's batteryLevel, else the plugin's own `battery` state when its settings
    say it supports one (Woad does not add the native property to a device made before
    the plugin turned the setting on). None when the device gives nothing."""
    level = getattr(dev, "batteryLevel", None)
    if level is not None:
        return level
    if not supports_battery_level(dev):
        return None
    try:
        value = dev.states.get("battery")
    except Exception:
        return None
    return None if value is None or value == "" else value


def valid_level(value):
    """An integer 1 to 100, or None. True and False are not readings."""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    num = int(round(num))
    return num if VALID_RANGE[0] <= num <= VALID_RANGE[1] else None


def valve_flag(dev):
    """The low-battery flag of a radiator valve ('ok', 'low', 'unknown'), or None for
    any other device. These valves report only 50 or 100, so the flag judges them."""
    try:
        value = dev.states.get("trvBatteryWarn")
    except Exception:
        return None
    return None if value is None else str(value).strip().lower()


def is_battery_device(dev):
    """A device worth tracking: it gives a battery level, can give one, or is a valve."""
    if getattr(dev, "batteryLevel", None) is not None:
        return True
    return supports_battery_level(dev) or valve_flag(dev) is not None


def make_model(dev):
    """(vendor, model) as the owning plugin knows them, for the library lookup."""
    vendor = model = ""
    try:
        props = dev.globalProps.get(dev.pluginId, {}) or {}
        vendor = str(props.get("vendor", "") or props.get("manufacturer", "") or "")
        model = str(props.get("model", "") or props.get("modelId", "") or "")
    except Exception:
        pass
    if not model:
        model = str(getattr(dev, "model", "") or "")
    return vendor.strip(), model.strip()


# ---------------------------------------------------------------------------
# The library
# ---------------------------------------------------------------------------

def build_library(data):
    """Index the Battery Notes library: ({lower model or model_id: [entries]}, [pattern entries])."""
    exact, pattern = {}, []
    entries = data.get("devices", []) if isinstance(data, dict) else []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("battery_type"):
            continue
        model = str(entry.get("model", "")).strip().lower()
        method = str(entry.get("model_match_method", "")).strip().lower()
        if method in ("startswith", "endswith", "contains") and model:
            pattern.append(entry)
            continue
        for key in (model, str(entry.get("model_id", "")).strip().lower()):
            if key:
                exact.setdefault(key, []).append(entry)
    return exact, pattern


def load_library(path):
    """(index, problem). An unreadable file gives an empty index and a sentence."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return build_library(json.load(handle)), ""
    except Exception as e:
        return ({}, []), f"could not read the battery library ({e})"


def _same_maker(vendor, entry):
    a = re.sub(r"[^a-z0-9]", "", vendor.lower())
    b = re.sub(r"[^a-z0-9]", "", str(entry.get("manufacturer", "")).lower())
    return bool(a and b and (a in b or b in a))


def _answer(entry):
    kind = str(entry.get("battery_type", "")).strip()
    try:
        count = max(int(entry.get("battery_quantity", 1)), 1)
    except (TypeError, ValueError):
        count = 1
    return kind, count


def lookup_battery(index, vendor, model):
    """(type, count) for a device, or None when the library does not know, or when two
    entries for the model disagree and the maker does not settle it."""
    exact, pattern = index
    model_key = (model or "").strip().lower()
    if not model_key:
        return None
    found = list(exact.get(model_key, []))
    if not found:
        for entry in pattern:
            want = str(entry.get("model", "")).strip().lower()
            method = str(entry.get("model_match_method", "")).strip().lower()
            if ((method == "startswith" and model_key.startswith(want))
                    or (method == "endswith" and model_key.endswith(want))
                    or (method == "contains" and want in model_key)):
                found.append(entry)
    if not found:
        return None
    by_maker = [e for e in found if _same_maker(vendor or "", e)]
    pool = by_maker or found
    answers = {_answer(e) for e in pool}
    if len(answers) != 1:
        return None
    kind, count = answers.pop()
    if kind.lower() == "manual":
        return None
    return kind, count


# ---------------------------------------------------------------------------
# Judging a level
# ---------------------------------------------------------------------------

def update_record(rec, level, now):
    """Fold one reading into the device's record. Returns (record, replaced_now).

    rec: {"level", "level_at", "replaced"} or None. A rise of REPLACED_JUMP points to at
    least REPLACED_TO is a changed battery; its time is kept as `replaced`.
    """
    rec = dict(rec or {})
    replaced_now = False
    if level is None:
        return rec, False
    previous = valid_level(rec.get("level"))
    if previous is not None and level - previous >= REPLACED_JUMP and level >= REPLACED_TO:
        rec["replaced"] = now.isoformat(timespec="seconds")
        replaced_now = True
    if rec.get("level") != level:
        rec["level_at"] = now.isoformat(timespec="seconds")
    rec["level"] = level
    return rec, replaced_now


def judge(level, flag, low_percent):
    """'low', 'ok' or 'none' for one device.

    A valve with a flag is judged by it alone ('low' only when it says so; 'unknown'
    is no verdict). Otherwise a valid level at or under low_percent is low.
    """
    if flag is not None:
        return "low" if flag == "low" else ("ok" if flag == "ok" else "none")
    if level is None:
        return "none"
    return "low" if level <= low_percent else "ok"


def parse_info(data):
    """Read battery_info.json: {"devices": {"<id or name>": {"type", "count", "replaced"}}}.

    Returns (by_id, by_name, problems). A bad entry is skipped and named, never fatal.
    """
    by_id, by_name, problems = {}, {}, []
    entries = data.get("devices") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return by_id, by_name, ["battery_info.json has no 'devices' table"]
    for key, item in entries.items():
        if not isinstance(item, dict):
            problems.append(f"{key!r}: not a table")
            continue
        clean = {}
        kind = str(item.get("type", "") or "").strip()
        if kind:
            clean["type"] = kind
        if "count" in item:
            try:
                count = int(item["count"])
                if count < 1 or count > 20:
                    raise ValueError
                clean["count"] = count
            except (TypeError, ValueError):
                problems.append(f"{key!r}: count must be a whole number from 1 to 20")
        if item.get("replaced"):
            try:
                datetime.fromisoformat(str(item["replaced"]))
                clean["replaced"] = str(item["replaced"])
            except ValueError:
                problems.append(f"{key!r}: replaced must be a date such as 2026-12-10")
        k = str(key).strip()
        if k.isdigit():
            by_id[int(k)] = clean
        elif k:
            by_name[k.lower()] = clean
    return by_id, by_name, problems


def cell_for(dev_id, name, vendor, model, info_id, info_name, index):
    """(type, count, source) for a device. The user's file wins over the library.
    type is '' when nobody knows."""
    mine = info_id.get(dev_id) or info_name.get((name or "").lower()) or {}
    kind, count, source = "", 1, ""
    found = lookup_battery(index, vendor, model)
    if found:
        kind, count = found
        source = "library"
    if mine.get("type"):
        kind, source = mine["type"], "yours"
        count = mine.get("count", 1 if found is None or found[0] != kind else count)
    elif mine.get("count") and kind:
        count = mine["count"]
    return kind, count, source


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------

def _clock(when):
    if when.minute == 0 and when.hour in (0, 12):
        return "midday" if when.hour == 12 else "midnight"
    hour = when.hour % 12 or 12
    tail = "am" if when.hour < 12 else "pm"
    return f"{hour}{tail}" if when.minute == 0 else f"{hour}:{when.minute:02d}{tail}"


def day_words(when, now):
    """'today', 'yesterday', 'on Saturday', 'on 7 November'."""
    days = (now.date() - when.date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"on {when.strftime('%A')}"
    return f"on {when.day} {when.strftime('%B')}"


def friendly(name):
    """A device name as it would be said: 'the bedroom window'."""
    text = " ".join(str(name).split())
    for tail in (" Contact Sensor", " Motion Sensor"):
        if text.endswith(tail):
            text = text[: -len(tail)]
    return f"the {text.lower()}"


def cells_words(kind, count):
    if not kind:
        return "a battery of a type nobody has recorded"
    if kind.lower() in NOT_BOUGHT:
        return f"a {kind.lower()} battery"
    return f"{count_word(count)} {kind}" if count != 1 else f"one {kind}"


def _level_words(row):
    if row.get("flag") is not None:
        return "says its battery is low"
    return f"is at {row['level']}%"


def buy_list(rows):
    """[(type, total)] for the devices that are low, most needed first.
    Unknown types are grouped under '' and rechargeable cells are left out."""
    totals = {}
    for row in rows:
        if row["verdict"] != "low":
            continue
        kind = row.get("type", "")
        if kind.lower() in NOT_BOUGHT:
            continue
        totals[kind] = totals.get(kind, 0) + int(row.get("count", 1))
    return sorted(totals.items(), key=lambda kv: (kv[0] == "", -kv[1], kv[0]))


def buy_sentence(rows):
    """One sentence on what to buy, or '' when nothing is low."""
    items = buy_list(rows)
    if not items:
        return ""
    parts = []
    for kind, total in items:
        parts.append(f"{count_word(total)} {kind}" if kind
                     else f"{count_word(total)} of a type to be found out")
    return f"To change them you need {join_english(parts)}."


def low_sentences(rows, now):
    """One sentence per low device, lowest first."""
    out = []
    low = sorted((r for r in rows if r["verdict"] == "low"),
                 key=lambda r: (r.get("level") is None, r.get("level") or 0, r["name"]))
    for row in low:
        text = f"{friendly(row['name']).capitalize()} {_level_words(row)}"
        if row.get("type") and row["type"].lower() not in NOT_BOUGHT:
            text += f" and takes {cells_words(row['type'], row['count'])}"
        out.append(text + ".")
    return out


def silent_sentence(rows):
    names = [friendly(r["name"]) for r in rows if r["verdict"] == "silent"]
    if not names:
        return ""
    verb = "is" if len(names) == 1 else "are"
    return (f"{join_capped(names).capitalize()} {verb} not reporting, so the "
            f"battery may be flat.")


def report_lines(rows, now):
    """The Show Battery Report text, one string per line."""
    lines = []
    tracked = len(rows)
    if not tracked:
        return ["No device with a battery level was found."]
    low = [r for r in rows if r["verdict"] == "low"]
    silent = [r for r in rows if r["verdict"] == "silent"]
    lines.append(f"{count_word(tracked).capitalize()} battery device"
                 f"{'' if tracked == 1 else 's'} tracked: "
                 f"{count_word(len(low))} low, {count_word(len(silent))} not reporting.")
    lines.extend(low_sentences(rows, now))
    text = silent_sentence(rows)
    if text:
        lines.append(text)
    text = buy_sentence(rows)
    if text:
        lines.append(text)
    # Every cell in use, by type, so a stock check needs no second list.
    use = {}
    unknown = 0
    for row in rows:
        kind = row.get("type", "")
        if not kind:
            unknown += 1
        elif kind.lower() not in NOT_BOUGHT:
            use[kind] = use.get(kind, 0) + int(row.get("count", 1))
    if use:
        parts = [f"{count_word(n)} {k}" for k, n in sorted(use.items(), key=lambda kv: (-kv[1], kv[0]))]
        lines.append(f"Cells in use: {join_english(parts)}.")
    if unknown:
        lines.append(f"{count_word(unknown).capitalize()} device{'' if unknown == 1 else 's'} "
                     f"{'has' if unknown == 1 else 'have'} no known battery type: "
                     f"{join_capped([friendly(r['name']) for r in rows if not r.get('type')])}.")
    changed = sorted((r for r in rows if r.get("replaced")), key=lambda r: r["replaced"], reverse=True)
    for row in changed[:5]:
        try:
            when = datetime.fromisoformat(row["replaced"])
        except ValueError:
            continue
        lines.append(f"{friendly(row['name']).capitalize()} had its battery changed "
                     f"{day_words(when, now)}.")
    return lines


def low_keys(rows):
    """Stable keys for the devices that are low, for change detection."""
    return sorted(f"{r['id']}:low" for r in rows if r["verdict"] == "low")


CLEAR_MARGIN = 5     # points above the low threshold before a device counts as changed


def next_told(rows, told, low_percent, margin=CLEAR_MARGIN):
    """(kept, new) low keys. `kept` is every key told before that still stands, `new` the keys
    to announce now.

    A key is dropped only when its device reads well again: a valve flag of ok, or a level more
    than `margin` points above the threshold. A device that is silent, offline, unreadable or
    inside the margin keeps its key, so it is not announced again when it comes back. A device
    no longer tracked drops its key. Changing one battery never touches the other keys.
    """
    by_id = {str(r["id"]): r for r in rows}
    kept = []
    for key in told:
        row = by_id.get(key.split(":", 1)[0])
        if row is None:
            continue                          # no longer tracked
        if row["verdict"] == "ok" and (
                row.get("flag") is not None
                or (row.get("level") is not None and row["level"] > low_percent + margin)):
            continue                          # reads well again: forget it
        kept.append(key)                      # low, silent, unreadable or inside the margin
    new = [k for k in low_keys(rows) if k not in kept]
    return sorted(kept), new


def message(rows, now, only_ids=None):
    """(title, sentences) for the optional Pushover, or None when nothing is low.

    With only_ids, devices not in it are left out (they were told about before)."""
    if only_ids is not None:
        rows = [r for r in rows if r["verdict"] != "low" or r["id"] in only_ids]
    low = [r for r in rows if r["verdict"] == "low"]
    if not low:
        return None
    if len(low) == 1:
        title = f"{friendly(low[0]['name']).capitalize()} battery needs changing"
    else:
        title = f"{count_word(len(low)).capitalize()} batteries need changing"
    sentences = low_sentences(rows, now)
    extra = buy_sentence(rows)
    if extra:
        sentences.append(extra)
    return title, sentences
