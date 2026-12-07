#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_review_fixes_2_17.py
# Description: 2.17.0. Regression tests for the fixes from the December 2026 deep
#              review (batch DHM2) and the carries from the 2.16.0 audit: the shared
#              lock, the exclusions file, the settings checks, Pushover outages,
#              paused plugins, the z2m probe, policy-file problems, the health state,
#              the resend queue, the rules-file hold and the wording.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging
import os
import threading
from datetime import datetime, timedelta

import pytest

from conftest import FakeDevice

WARN  = logging.WARNING
ERROR = logging.ERROR
Z2M    = "com.clives.indigoplugin.z2mbridge"
SHELLY = "com.clives.indigoplugin.shellydirect"


def lines(indigo_mod, level=None):
    """Logged lines without the [HH:MM:SS.mmm] stamp log() puts in front."""
    return [m.split("] ", 1)[1] if m.startswith("[") else m
            for m, lvl in indigo_mod.server.lines if level is None or lvl == level]


class Watched:
    pluginDisplayName = "Watched"

    def __init__(self, running=True, installed=True, enabled=True, raises=None):
        self.running, self.installed, self.enabled, self.raises = running, installed, enabled, raises
        self.restarts = 0

    def isInstalled(self):
        return self.installed

    def isEnabled(self):
        return self.enabled

    def isRunning(self):
        return self.running

    def restart(self, waitUntilDone=True):
        if self.raises:
            raise self.raises
        self.restarts += 1


# --------------------------------------------------------------------------
# F51, F64, F70, F74: one lock for the scan, the watchdog and the menus
# --------------------------------------------------------------------------

def _held_elsewhere(plugin):
    """Can another thread take the lock right now? False means it is held."""
    got = []

    def probe():
        ok = plugin._lock.acquire(blocking=False)
        got.append(ok)
        if ok:
            plugin._lock.release()
    t = threading.Thread(target=probe)
    t.start()
    t.join()
    return not got[0]


def test_every_cycle_stage_runs_under_the_lock(plugin, monkeypatch):
    seen = []
    for name in ("_reload_device_files", "_run_scan", "_load_watchdog_config",
                 "_run_plugin_watchdog"):
        monkeypatch.setattr(plugin, name, lambda n=name: seen.append((n, _held_elsewhere(plugin))))
    plugin._run_cycle()
    assert len(seen) == 4 and all(held for _, held in seen), seen


@pytest.mark.parametrize("menu", ["menuScanNow", "menuAddOfflineToExclusions",
                                  "menuClearAlertState", "menuRunWatchdogNow",
                                  "menuShowWatchdogStatus", "menuResetRestartCounters",
                                  "menuToggleDryRun"])
def test_menus_that_change_shared_state_take_the_lock(plugin, monkeypatch, menu):
    seen = []
    monkeypatch.setattr(plugin, f"_{menu}_locked", lambda: seen.append(_held_elsewhere(plugin)))
    getattr(plugin, menu)()
    assert seen == [True]


def test_closing_the_configure_dialog_takes_the_lock(plugin, monkeypatch):
    seen = []
    monkeypatch.setattr(plugin, "_load_watchdog_config",
                        lambda: seen.append(_held_elsewhere(plugin)))
    plugin.closedPrefsConfigUi({}, False)
    assert seen == [True]


# --------------------------------------------------------------------------
# F50, F58: Add Offline Devices to Exclusions keeps the rest of the file
# --------------------------------------------------------------------------

def test_saving_exclusions_keeps_every_note_and_a_backup(plugin_mod, plugin):
    path = plugin_mod.EXCLUSIONS_FILE
    doc = {"_comment": "mine", "_why_loft": "node 149 is off at the wall",
           "excluded_names": ["Loft Repeater Dimmable Load"], "extra": {"a": 1}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    plugin._save_exclusions(["Garage Plug"])
    with open(path, encoding="utf-8") as f:
        now = json.load(f)
    assert now["_why_loft"] == "node 149 is off at the wall"
    assert now["extra"] == {"a": 1}
    assert now["excluded_names"] == ["Garage Plug", "Loft Repeater Dimmable Load"]
    with open(f"{path}.bak", encoding="utf-8") as f:
        assert json.load(f) == doc
    assert not os.path.exists(f"{path}.tmp")


def test_saving_exclusions_goes_through_a_temporary_file(plugin_mod, plugin, monkeypatch):
    moved = []
    real = os.replace
    monkeypatch.setattr(plugin_mod.os, "replace",
                        lambda a, b: (moved.append((a, b)), real(a, b)))
    plugin._save_exclusions(["Garage Plug"])
    assert moved == [(f"{plugin_mod.EXCLUSIONS_FILE}.tmp", plugin_mod.EXCLUSIONS_FILE)]


@pytest.mark.parametrize("bad", ["[1, 2]", '{"excluded_names": "Garage Plug"}', "not json"])
def test_an_exclusions_file_that_cannot_be_read_is_left_alone(plugin_mod, plugin,
                                                              indigo_mod, bad):
    path = plugin_mod.EXCLUSIONS_FILE
    with open(path, "w", encoding="utf-8") as f:
        f.write(bad)
    plugin._save_exclusions(["Garage Plug"])
    with open(path, encoding="utf-8") as f:
        assert f.read() == bad
    assert any("Failed to save exclusions" in m for m in lines(indigo_mod, ERROR))


# --------------------------------------------------------------------------
# F59: an exclusion that matches no device
# --------------------------------------------------------------------------

def test_an_exclusion_matching_no_device_is_warned_once(plugin, indigo_mod):
    indigo_mod.devices[1] = FakeDevice(1, "Hall Lamp", Z2M, hours_since_comm=0.1)
    plugin.excluded_names = {"hall lamp", "dining room temperature"}
    plugin._warn_dead_exclusions({"hall lamp"})
    plugin._warn_dead_exclusions({"hall lamp"})
    said = [m for m in lines(indigo_mod, WARN) if "no device has" in m]
    assert len(said) == 1
    assert '"dining room temperature"' in said[0] and "hall lamp" not in said[0]


def test_show_exclusions_marks_a_name_with_no_device(plugin, indigo_mod):
    indigo_mod.devices[1] = FakeDevice(1, "Hall Lamp", Z2M, hours_since_comm=0.1)
    plugin.excluded_names = {"hall lamp", "gone sensor"}
    plugin.menuShowExclusions()
    assert any("gone sensor (no device has this name" in m for m in lines(indigo_mod, WARN))
    assert "  hall lamp" in lines(indigo_mod)


# --------------------------------------------------------------------------
# F52: closing the Configure dialog does not undo this session's state
# --------------------------------------------------------------------------

def test_closing_the_dialog_keeps_todays_reminder_and_the_latches(plugin, indigo_mod):
    plugin._last_reminder_day = "2026-12-07"
    plugin.alerted = {7: datetime(2026, 12, 7, 9, 0)}
    plugin.restart_state = {"com.example.x": {"quiet_latch": "2026-12-07T02:00:00"}}
    stale = {"last_reminder_day": "2026-12-06", "alerted_json": "{}",
             "watchdog_state_json": "{}"}
    plugin.pluginPrefs.update(stale)
    plugin.closedPrefsConfigUi(dict(stale), False)
    assert plugin.pluginPrefs["last_reminder_day"] == "2026-12-07"
    assert json.loads(plugin.pluginPrefs["alerted_json"]) == {"7": "2026-12-07T09:00:00"}
    assert "quiet_latch" in json.loads(plugin.pluginPrefs["watchdog_state_json"])["com.example.x"]


# --------------------------------------------------------------------------
# F53: settings the plugin cannot use are refused, or brought into range
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key, raw", [
    ("scanIntervalMinutes", "abc"), ("scanIntervalMinutes", "0"),
    ("scanIntervalMinutes", "2.5"), ("zwave_battery_hours", "inf"),
    ("z2m_stale_hours", "nan"), ("dailyReminderHour", "24"),
    ("watchdogDefaultStaleMin", "0"), ("ecowitt_hours", "-1"),
])
def test_the_dialog_refuses_a_number_it_cannot_use(plugin, key, raw):
    result = plugin.validatePrefsConfigUi({key: raw})
    assert result[0] is False and key in result[2]


@pytest.mark.parametrize("key, raw", [
    ("zwave_mains_hours", "0"), ("z2mOfflineGraceMinutes", "0"),
    ("flapLimitPerWeek", "0"), ("reminderMinAgeHours", "0"),
    ("scanIntervalMinutes", ""), ("dailyReminderHour", "23"),
])
def test_the_dialog_accepts_zero_where_it_means_off_and_blank(plugin, key, raw):
    assert plugin.validatePrefsConfigUi({key: raw})[0] is True


def test_a_bad_saved_value_is_brought_into_range_with_one_warning(plugin_mod, indigo_mod):
    p = plugin_mod.Plugin("x", "Device Health Monitor", "2.17.0",
                          {"watchdogDefaultStaleMin": "0", "scanIntervalMinutes": "inf"})
    p._apply_prefs({"watchdogDefaultStaleMin": "0", "scanIntervalMinutes": "inf"})
    assert p.watchdog_discovered_stale == 5.0
    assert p.scan_interval_sec == 600
    said = [m for m in lines(indigo_mod, WARN) if m.startswith("Setting: ")]
    assert len(said) == 2, said


# --------------------------------------------------------------------------
# F54: where a capped message points
# --------------------------------------------------------------------------

def test_a_capped_message_says_where_the_rest_is(plugin_mod):
    many = [f"Device {n} is offline." for n in range(200)]
    body = plugin_mod.cap_body(many, where=plugin_mod.WHERE_STALE_MENU)
    assert len(body) <= plugin_mod.PUSHOVER_BODY_LIMIT
    assert body.endswith(f"listed {plugin_mod.WHERE_STALE_MENU}.")
    assert plugin_mod.cap_body(many).endswith(f"listed {plugin_mod.WHERE_EVENT_LOG}.")


# --------------------------------------------------------------------------
# F57: one warning per Pushover outage, and one line when it recovers
# --------------------------------------------------------------------------

def test_a_pushover_outage_is_logged_once_and_its_end_too(plugin, indigo_mod, pushover):
    pushover.running = False
    for _ in range(4):
        assert plugin._send_pushover("Title", "Body.") is False
        plugin._log_undelivered("An alert was NOT delivered")
    assert len([m for m in lines(indigo_mod, WARN) if "not sent" in m]) == 1
    assert len([m for m in lines(indigo_mod, ERROR) if "NOT delivered" in m]) == 1
    pushover.running = True
    assert plugin._send_pushover("Title", "Body.") is True
    assert any("taking messages again" in m for m in lines(indigo_mod))
    pushover.running = False
    plugin._send_pushover("Title", "Body.")
    assert len([m for m in lines(indigo_mod, WARN) if "not sent" in m]) == 2, \
        "a new outage is a new warning"


# --------------------------------------------------------------------------
# F60: devices of a monitored plugin that is not running are not checked
# --------------------------------------------------------------------------

def test_a_stopped_plugins_devices_are_not_paged(plugin, indigo_mod, pushover):
    """Only where the watchdog will restart or report the plugin, and only from the
    second scan in a row that finds it stopped (DHM3)."""
    plugin.watchdog_enabled = True
    plugin._load_watchdog_config()
    dev = FakeDevice(1, "Twigs Plug", SHELLY, states={"deviceOnline": True},
                     hours_since_comm=0.01)
    indigo_mod.devices[1] = dev
    indigo_mod.server.plugins[SHELLY] = Watched(running=False)
    plugin._run_scan()                     # first sighting: checked, as in 2.15.2
    assert not [m for m in lines(indigo_mod, WARN) if "not being checked" in m]
    dev.states["deviceOnline"] = False
    plugin._run_scan()
    assert pushover.sent == []
    said = [m for m in lines(indigo_mod, WARN) if "not being checked" in m]
    assert len(said) == 1 and "one device is" in said[0]
    plugin._run_scan()
    assert len([m for m in lines(indigo_mod, WARN) if "not being checked" in m]) == 1
    indigo_mod.server.plugins[SHELLY].running = True
    plugin._run_scan()
    assert any("running again" in m for m in lines(indigo_mod))
    assert pushover.sent, "checked again once its plugin runs"


def test_a_stopped_plugin_is_checked_at_the_first_scan(plugin, indigo_mod, pushover):
    """Fails on 2.17.0, which skipped from the first scan that found it stopped."""
    plugin.watchdog_enabled = True
    plugin._load_watchdog_config()
    indigo_mod.devices[1] = FakeDevice(1, "Twigs Plug", SHELLY,
                                       states={"deviceOnline": False}, hours_since_comm=0.01)
    indigo_mod.server.plugins[SHELLY] = Watched(running=False)
    plugin._run_scan()
    assert pushover.sent, "one scan is not two scans agreeing"


def test_a_stopped_plugin_the_watchdog_does_not_handle_is_still_checked(plugin, indigo_mod,
                                                                      pushover):
    """Fails on 2.17.0. With the watchdog off nothing restarts the plugin or tells
    you about it, so its devices are checked as in 2.15.2."""
    plugin.watchdog_enabled = False
    indigo_mod.devices[1] = FakeDevice(1, "Twigs Plug", SHELLY,
                                       states={"deviceOnline": False}, hours_since_comm=0.01)
    indigo_mod.server.plugins[SHELLY] = Watched(running=False)
    for _ in range(3):
        plugin._run_scan()
    assert pushover.sent
    assert not [m for m in lines(indigo_mod, WARN) if "not being checked" in m]


@pytest.mark.parametrize("enabled", [True, False])
def test_zwave_switched_off_still_has_its_silent_nodes_reported(plugin, indigo_mod, pushover,
                                                               enabled):
    """Fails on 2.17.0: with the Z-Wave interface off, a battery sensor silent for 30
    hours was never reported. Z-Wave is on the never-restart list, so the watchdog
    never handles it, and its devices are checked as in 2.15.2."""
    zw = "com.perceptiveautomation.indigoplugin.zwave"
    plugin.watchdog_enabled = True
    plugin._load_watchdog_config()
    indigo_mod.devices[7] = FakeDevice(7, "Hall Motion", zw, battery=80, hours_since_comm=30)
    indigo_mod.server.plugins[zw] = Watched(running=False, enabled=enabled)
    for _ in range(3):
        plugin._run_scan()
    assert [p["msgTitle"] for _, p in pushover.sent] == ["Hall Motion has gone quiet"]


def test_a_plugin_that_cannot_be_looked_up_is_still_checked(plugin, indigo_mod, pushover):
    indigo_mod.devices[1] = FakeDevice(1, "Twigs Plug", SHELLY,
                                       states={"deviceOnline": False}, hours_since_comm=0.01)
    plugin._run_scan()                     # getPlugin raises: fail towards checking
    assert pushover.sent


# --------------------------------------------------------------------------
# F61: a dead mains z2m device is not asked at every scan for ever
# --------------------------------------------------------------------------

def test_the_z2m_probe_stops_at_the_limit_until_last_seen_moves(plugin, indigo_mod):
    dev = FakeDevice(1, "Back Door Light", Z2M, states={"availability": "offline"},
                     hours_since_comm=0.05, hours_since_seen=2)
    for _ in range(6):
        offline, reason = plugin._check_z2m(dev)
    assert offline is True and "ignored 2 direct reads" in reason
    assert indigo_mod.device.status_requests == [1, 1]
    dev.states["lastSeen"] = (datetime.now() - timedelta(minutes=90)).strftime("%Y-%m-%d %H:%M:%S")
    plugin._check_z2m(dev)
    assert indigo_mod.device.status_requests == [1, 1, 1]


# --------------------------------------------------------------------------
# Carry 4: the coordinator and groups never have a last-seen time
# --------------------------------------------------------------------------

def test_the_z2m_no_clock_warning_leaves_out_the_coordinator_and_groups(plugin, indigo_mod):
    for i, (name, kind) in enumerate([("Coordinator", "z2mCoordinator"),
                                      ("All Lights", "z2mGroupLight"),
                                      ("Porch Sensor", "z2mSensor")], start=1):
        dev = FakeDevice(i, name, Z2M, states={"availability": "online"},
                         hours_since_comm=0.1)
        dev.states.pop("lastSeen", None)
        dev.deviceTypeId = kind
        indigo_mod.devices[i] = dev
        plugin._check_z2m(dev)
    plugin._warn_z2m_no_clock()
    said = [m for m in lines(indigo_mod, WARN) if "last-seen" in m]
    assert len(said) == 1 and "Porch Sensor" in said[0]
    assert "Coordinator" not in said[0] and "All Lights" not in said[0]


# --------------------------------------------------------------------------
# F76: policy-file problems once per change; ids no device has
# --------------------------------------------------------------------------

def test_a_policy_file_problem_is_logged_once_per_change(plugin, indigo_mod):
    plugin._log_file_problems("quiet devices", ["bad entry A"])
    plugin._log_file_problems("quiet devices", ["bad entry A"])
    plugin._log_file_problems("quiet devices", ["bad entry A", "bad entry B"])
    said = [m for m in lines(indigo_mod, WARN) if "bad entry" in m]
    assert said == ["quiet devices: bad entry A", "quiet devices: bad entry A",
                    "quiet devices: bad entry B"]


def test_a_quiet_entry_for_an_id_no_device_has_is_warned_once(plugin_mod, plugin, indigo_mod):
    with open(plugin_mod.QUIET_DEVICES_FILE, "w", encoding="utf-8") as f:
        json.dump({"quiet_devices": [{"id": 424242, "hours": 48}]}, f)
    plugin._load_quiet_devices()
    plugin._load_quiet_devices()
    said = [m for m in lines(indigo_mod, WARN) if "no device has id 424242" in m]
    assert len(said) == 1


# --------------------------------------------------------------------------
# F73: a crash needs "not running" at two checks in a row
# --------------------------------------------------------------------------

def test_a_plugin_seen_stopped_once_is_not_restarted(plugin):
    now = datetime(2026, 12, 7, 10, 0)
    assert plugin._crash_confirmed("p", now) is False
    assert plugin._crash_confirmed("p", now + timedelta(seconds=30)) is False
    assert plugin._crash_confirmed("p", now + timedelta(minutes=10)) is True


# --------------------------------------------------------------------------
# F77: an optional health state, reported and never restarted for
# --------------------------------------------------------------------------

def test_a_health_state_is_reported_once_and_never_restarts(plugin, indigo_mod, pushover):
    pid = "com.clives.indigoplugin.zwavelock"
    dev = FakeDevice(1, "Front Door Lock Events", pid, states={"lockAnswering": False})
    indigo_mod.server.plugins[pid] = watched = Watched()
    policy = {"stale_minutes": None, "health_state": "lockAnswering", "healthy_value": True}
    now = datetime(2026, 12, 7, 10, 0)
    for i in range(4):
        plugin._check_health_state(pid, policy, [dev], now + timedelta(minutes=10 * i))
    assert [p["msgTitle"] for _, p in pushover.sent] == ["Watched says it is not working"]
    assert watched.restarts == 0
    dev.states["lockAnswering"] = "True"
    plugin._check_health_state(pid, policy, [dev], now + timedelta(hours=1))
    assert not plugin.restart_state[pid].get("health_told")


def test_a_health_state_no_device_has_says_nothing(plugin, pushover):
    dev = FakeDevice(1, "Events", "p", states={})
    for i in range(3):
        plugin._check_health_state("p", {"health_state": "lockAnswering"}, [dev],
                                   datetime(2026, 12, 7, 10, i))
    assert pushover.sent == []


def test_the_rules_file_checks_the_health_keys(plugin_mod):
    clean, problems = plugin_mod.clean_watchdog_policy(
        {"stale_minutes": None, "health_state": 7, "healthy_value": [1]})
    assert "health_state" not in clean and "healthy_value" not in clean
    assert len(problems) == 2


# --------------------------------------------------------------------------
# Carry 1: the resend queue
# --------------------------------------------------------------------------

def test_old_unsent_messages_are_dropped_with_one_line(plugin, indigo_mod, pushover):
    now = datetime(2026, 12, 7, 10, 0)
    plugin.restart_state = {"p": {"unsent": [
        {"title": "Old", "body": "x.", "priority": "0",
         "at": (now - timedelta(hours=30)).isoformat()},
        {"title": "New", "body": "y.", "priority": "0",
         "at": (now - timedelta(hours=1)).isoformat()}]}}
    plugin._flush_watchdog_outbox(now)
    assert [p["msgTitle"] for _, p in pushover.sent] == ["New"]
    assert len([m for m in lines(indigo_mod, WARN) if "dropped one message" in m]) == 1
    assert "unsent" not in plugin.restart_state["p"]


def test_no_more_than_three_are_resent_in_one_check(plugin_mod, plugin, pushover):
    now = datetime(2026, 12, 7, 10, 0)
    plugin.restart_state = {pid: {"unsent": [
        {"title": f"{pid}{i}", "body": "x.", "priority": "0",
         "at": (now - timedelta(minutes=5)).isoformat()} for i in range(3)]}
        for pid in ("a", "b")}
    plugin._flush_watchdog_outbox(now)
    assert len(pushover.sent) == plugin_mod.WATCHDOG_RESEND_PER_CHECK == 3
    plugin._flush_watchdog_outbox(now)
    assert len(pushover.sent) == 6


@pytest.mark.parametrize("bad", ["oops", 5, {"title": "x"}])
def test_a_malformed_queue_is_thrown_away(plugin, indigo_mod, pushover, bad):
    plugin.restart_state = {"p": {"unsent": bad}}
    plugin._flush_watchdog_outbox(datetime(2026, 12, 7, 10, 0))
    assert "unsent" not in plugin.restart_state["p"]
    assert any("could not be read" in m for m in lines(indigo_mod, WARN))
    rec = plugin.restart_state["p"]
    rec["unsent"] = "oops"
    pushover.running = False
    plugin._watchdog_send(rec, "T", "B.", "0", datetime(2026, 12, 7, 10, 0))
    assert isinstance(rec["unsent"], list) and len(rec["unsent"]) == 1


# --------------------------------------------------------------------------
# Carry 6: two mutations the audit found unguarded
# --------------------------------------------------------------------------

def test_a_refused_restart_does_not_count_as_issued(plugin, indigo_mod, pushover):
    indigo_mod.server.plugins["p"] = Watched(raises=RuntimeError("refused"))
    plugin.watchdog_dry_run = False
    now = datetime(2026, 12, 7, 10, 0)
    plugin._maybe_restart_plugin("p", {"cooldown_minutes": 30, "max_per_day": 3},
                                 "wedged", "quiet", now)
    rec = plugin.restart_state["p"]
    assert rec["last_restart"] == now.isoformat()
    assert "last_issued" not in rec


def test_the_start_up_grace_saves_the_state(plugin, indigo_mod):
    plugin.watchdog_enabled = True
    plugin.restart_state = {"p": {"quiet_latch": "2026-12-07T02:00:00"}}
    before = indigo_mod.server.saved_prefs
    plugin._run_plugin_watchdog()           # first check: start-up grace
    assert indigo_mod.server.saved_prefs > before
    assert "quiet_latch" in json.loads(plugin.pluginPrefs["watchdog_state_json"])["p"]


# --------------------------------------------------------------------------
# Carry 5: wording
# --------------------------------------------------------------------------

@pytest.mark.parametrize("minutes, want", [(5, "five minutes"), (12, "twelve minutes"),
                                           (60, "an hour")])
def test_a_limit_reads_as_a_person_says_it(plugin_mod, minutes, want):
    assert plugin_mod._limit_words(minutes) == want


def test_the_status_menu_shows_whole_minutes(plugin_mod, plugin, indigo_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod, "log_startup_banner", None)
    pid = "com.example.tuned"
    indigo_mod.devices[1] = FakeDevice(1, "Tuned Device", pid, hours_since_comm=0.1)
    indigo_mod.server.plugins[pid] = Watched()
    with open(plugin_mod.WATCHDOG_CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump({"schema": 3, "overrides": {pid: {"stale_minutes": 60.0}}}, f)
    plugin._load_watchdog_config()
    plugin.watchdog_overrides[pid] = {"stale_minutes": 60.0, "cooldown_minutes": 30,
                                      "max_per_day": 3, "enabled": True}
    plugin.menuShowWatchdogStatus()
    row = [m for m in lines(indigo_mod) if "Watched:" in m]
    assert row and "60m" in row[0] and "60.0m" not in row[0]
