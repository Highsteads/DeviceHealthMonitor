#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_robustness.py
# Description: 2.16.0. The plugin watchdog keeps working through the things that used
#              to switch it off or turn it against a healthy plugin: the offered
#              30-minute scan interval (F37), a rules file broken by a hand edit
#              (F40), a rules value that is not a number (F49), a fault in the device
#              scan (F56). Plus the end-to-end proof of the rules this house relies
#              on (F65) and the restart counts surviving a restart (F68).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import os
import types
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

import pytest

from conftest import SERVER_PLUGIN, FakeDevice

PID = "com.example.watched"
T0  = datetime(2026, 12, 7, 9, 0)


class FrozenClock:
    def __init__(self, plugin_mod, monkeypatch, start):
        self.now = start
        real  = plugin_mod.datetime
        clock = self

        class _DT(real):
            @classmethod
            def now(cls, tz=None):
                return clock.now
        monkeypatch.setattr(plugin_mod, "datetime", _DT)


class Watched:
    def __init__(self, name="Watched Plugin", running=True):
        self.pluginDisplayName = name
        self.running  = running
        self.restarts = 0

    def isInstalled(self):
        return True

    def isEnabled(self):
        return True

    def isRunning(self):
        return self.running

    def restart(self, waitUntilDone=True):
        self.restarts += 1


def add_plugin(indigo_mod, pid, dev_id, comm, running=True, name=None):
    dev = FakeDevice(dev_id, f"Device {dev_id}", pid)
    dev.lastSuccessfulComm = comm
    indigo_mod.devices[dev_id] = dev
    watched = Watched(name or pid, running)
    indigo_mod.server.plugins[pid] = watched
    return watched


def write_rules(plugin_mod, doc):
    with open(plugin_mod.WATCHDOG_CONFIG_FILE, "w", encoding="utf-8") as f:
        if isinstance(doc, str):
            f.write(doc)
        else:
            json.dump(doc, f)


# --------------------------------------------------------------------------
# F37 / F38 / F47: the gap that starts a new grace follows the scan interval
# --------------------------------------------------------------------------

def _interval_options():
    root = ET.parse(os.path.join(SERVER_PLUGIN, "PluginConfig.xml")).getroot()
    field = [f for f in root.iter("Field") if f.get("id") == "scanIntervalMinutes"][0]
    return [int(o.get("value")) for o in field.iter("Option")]


def test_the_interval_options_are_read():
    assert 30 in _interval_options()


@pytest.mark.parametrize("minutes", _interval_options())
def test_a_crashed_plugin_is_restarted_at_every_offered_interval(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch, minutes):
    """Fails on 2.15.2 at 30 minutes: every check started a fresh grace."""
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    watched = add_plugin(indigo_mod, PID, 1, T0, running=False)
    plugin.scan_interval_sec = minutes * 60
    plugin.watchdog_dry_run  = False
    plugin._load_watchdog_config()
    for i in range(4):
        # Each cycle is the interval plus a few seconds of scan time and timer slack.
        clock.now = T0 + i * timedelta(minutes=minutes, seconds=7)
        plugin._run_plugin_watchdog()
    assert watched.restarts >= 1


@pytest.mark.parametrize("interval_sec, want", (
    (300, 30.0), (600, 30.0), (900, 35.0), (1800, 65.0), ("rubbish", 30.0), (float("nan"), 30.0)))
def test_the_gap_limit(plugin_mod, interval_sec, want):
    assert plugin_mod.watchdog_gap_limit(interval_sec) == want


def test_a_real_sleep_still_starts_a_grace_at_30_minutes(plugin_mod, indigo_mod, plugin,
                                                       pushover, monkeypatch):
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    watched = add_plugin(indigo_mod, PID, 1, T0, running=False)
    plugin.scan_interval_sec = 1800
    plugin.watchdog_dry_run  = False
    plugin._run_plugin_watchdog()
    clock.now = T0 + timedelta(hours=3)          # the Mac slept
    plugin._run_plugin_watchdog()
    assert watched.restarts == 0


# --------------------------------------------------------------------------
# F40 / F62: a broken rules file keeps the last good rules
# --------------------------------------------------------------------------

GARAGE = "com.clives.indigoplugin.garagedoor"
ZLOCK  = "com.clives.indigoplugin.zwavelock"
MATTER = "com.example.matter"


def live_shaped_rules():
    """The shape of this house's watchdog_plugins.json (schema 3)."""
    return {
        "schema": 3,
        "overrides": {ZLOCK: {"stale_minutes": None}, MATTER: {"stale_minutes": None}},
        "exclude": [GARAGE, "com.clives.indigoplugin.conformance"],
        "include": [],
        "discovered_default": {},
    }


def test_a_broken_file_keeps_the_last_good_rules(plugin_mod, indigo_mod, plugin, pushover,
                                                 monkeypatch):
    """Fails on 2.15.2: the file's excludes and transmit-only overrides were dropped.

    2.17.0: with the last good rules in force they apply in full, restarts for
    silence included; holding those would leave a wedged plugin down for as long as
    a stray comma stayed in the file."""
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    write_rules(plugin_mod, live_shaped_rules())
    plugin._load_watchdog_config()
    write_rules(plugin_mod, '{"schema": 3, "overrides": {,}')
    plugin._load_watchdog_config()
    assert GARAGE in plugin.watchdog_exclude
    assert plugin.watchdog_overrides[ZLOCK]["stale_minutes"] is None
    garage = add_plugin(indigo_mod, GARAGE, 1, T0 - timedelta(hours=9))
    quiet  = add_plugin(indigo_mod, PID, 2, T0 - timedelta(hours=9))
    plugin.watchdog_dry_run = False
    for i in range(4):
        clock.now = T0 + timedelta(minutes=11 * i)
        plugin._run_plugin_watchdog()
    assert garage.restarts == 0
    assert quiet.restarts == 1, "the last good rules apply, silence restarts included"
    lines = [m for m, _ in indigo_mod.server.lines if "cannot read" in m]
    assert lines and "no plugin is restarted for being quiet" not in lines[-1]


def test_a_file_broken_from_the_start_holds_silence_restarts(plugin_mod, indigo_mod, plugin,
                                                              pushover, monkeypatch):
    """No rules read since start: the built-ins lack the file's excludes, so a quiet
    plugin is not restarted until the file reads; a crash still is."""
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    plugin._watchdog_last_good = None
    write_rules(plugin_mod, '{"schema": 3, "overrides": {,}')
    plugin._load_watchdog_config()
    quiet = add_plugin(indigo_mod, PID, 2, T0 - timedelta(hours=9))
    plugin.watchdog_dry_run = False
    for i in range(4):
        clock.now = T0 + timedelta(minutes=11 * i)
        plugin._run_plugin_watchdog()
    assert quiet.restarts == 0, "no restart for silence with only the built-in rules"
    write_rules(plugin_mod, live_shaped_rules())
    plugin._load_watchdog_config()
    clock.now = T0 + timedelta(minutes=55)
    plugin._run_plugin_watchdog()
    assert quiet.restarts == 1
    assert any("restarted again" in m for m, _ in indigo_mod.server.lines)


def test_a_crash_is_still_restarted_while_the_file_is_broken(plugin_mod, indigo_mod, plugin,
                                                             pushover, monkeypatch):
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    write_rules(plugin_mod, "not json")
    plugin._load_watchdog_config()
    crashed = add_plugin(indigo_mod, PID, 1, T0, running=False)
    plugin.watchdog_dry_run = False
    for i in range(3):
        clock.now = T0 + timedelta(minutes=11 * i)
        plugin._run_plugin_watchdog()
    assert crashed.restarts == 1


def test_a_broken_file_is_said_once_per_version(plugin_mod, indigo_mod, plugin):
    write_rules(plugin_mod, "not json")
    for _ in range(3):
        plugin._load_watchdog_config()
    errors = [m for m, lvl in indigo_mod.server.lines if "cannot read" in m]
    assert len(errors) == 1
    write_rules(plugin_mod, "still not json")
    os.utime(plugin_mod.WATCHDOG_CONFIG_FILE, (1, 1))
    plugin._load_watchdog_config()
    assert len([m for m, _ in indigo_mod.server.lines if "cannot read" in m]) == 2
    write_rules(plugin_mod, live_shaped_rules())
    plugin._load_watchdog_config()
    assert not plugin._watchdog_file_broken
    assert any("reads again" in m for m, _ in indigo_mod.server.lines)


# --------------------------------------------------------------------------
# F49 / F66 / F72: rules values are checked as they load
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw, want", (
    (None, None), ("never", None), ("NEVER", None), (45, 45.0), ("45", 45.0)))
def test_a_good_stale_value(plugin_mod, raw, want):
    clean, problems = plugin_mod.clean_watchdog_policy({"stale_minutes": raw})
    assert clean == {"stale_minutes": want} and problems == []


@pytest.mark.parametrize("raw", ("", "an hour", 0, -5, "inf", "nan", True))
def test_a_bad_stale_value_is_left_out_with_a_reason(plugin_mod, raw):
    clean, problems = plugin_mod.clean_watchdog_policy({"stale_minutes": raw})
    assert "stale_minutes" not in clean
    assert len(problems) == 1 and "built-in" in problems[0]


@pytest.mark.parametrize("raw, want", (("false", False), ("true", True), (False, False), (0, False)))
def test_enabled_is_read_as_a_bool(plugin_mod, raw, want):
    assert plugin_mod.clean_watchdog_policy({"enabled": raw})[0] == {"enabled": want}


@pytest.mark.parametrize("raw, want", ((0, 0), ("-3", 0), ("4", 4), (2.7, 2)))
def test_max_per_day(plugin_mod, raw, want):
    assert plugin_mod.clean_watchdog_policy({"max_per_day": raw})[0] == {"max_per_day": want}


def test_a_bad_value_in_the_file_is_warned_about_once_and_falls_back(plugin_mod, indigo_mod,
                                                                   plugin):
    write_rules(plugin_mod, {"schema": 3, "overrides": {
        PID: {"stale_minutes": "an hour", "cooldown_minutes": 45},
        "com.clives.indigoplugin.shellydirect": {"stale_minutes": 0}}})
    for _ in range(3):
        plugin._load_watchdog_config()
    warnings = [m for m, lvl in indigo_mod.server.lines if "Watchdog rules for" in m]
    assert len(warnings) == 2
    assert "stale_minutes" not in plugin.watchdog_overrides[PID]
    assert plugin.watchdog_overrides[PID]["cooldown_minutes"] == 45.0
    # The built-in limit is kept rather than replaced by a 0 that would restart it always.
    assert plugin.watchdog_overrides["com.clives.indigoplugin.shellydirect"]["stale_minutes"] == 15


def test_enabled_false_as_text_stops_watching(plugin_mod, indigo_mod, plugin):
    write_rules(plugin_mod, {"schema": 3, "overrides": {PID: {"enabled": "false"}}})
    plugin._load_watchdog_config()
    add_plugin(indigo_mod, PID, 1, T0)
    assert PID not in plugin._discover_candidates({PID: [indigo_mod.devices[1]]})


def test_max_per_day_zero_reports_and_never_restarts(plugin_mod, indigo_mod, plugin, pushover):
    watched = add_plugin(indigo_mod, PID, 1, T0, running=False, name="Odd Plugin")
    plugin.watchdog_dry_run = False
    policy = {"stale_minutes": 60, "cooldown_minutes": 30, "max_per_day": 0}
    for i in range(3):
        plugin._maybe_restart_plugin(PID, policy, "crashed",
                                     plugin_mod.Reason("x", "has stopped running"),
                                     T0 + timedelta(minutes=10 * i))
    assert watched.restarts == 0
    (props,) = [p for _, p in pushover.sent]
    assert props["msgTitle"] == "Odd Plugin needs attention"
    assert "0 restart" not in props["msgBody"] and "set never to be restarted" in props["msgBody"]


def test_an_unusable_stale_value_never_restarts(plugin_mod, indigo_mod, plugin):
    add_plugin(indigo_mod, PID, 1, T0 - timedelta(hours=5))
    for raw in (0, -5, "an hour"):
        verdict, _ = plugin._assess_plugin_health(PID, {"stale_minutes": raw},
                                                  [indigo_mod.devices[1]], T0)
        assert verdict == "ok", raw


def test_show_watchdog_status_lists_the_rest_when_one_entry_fails(plugin_mod, indigo_mod,
                                                                  plugin, monkeypatch):
    monkeypatch.setattr(plugin_mod, "log_startup_banner", None)
    add_plugin(indigo_mod, "com.example.a", 1, datetime.now())
    add_plugin(indigo_mod, "com.example.b", 2, datetime.now(), name="Plugin B")
    real = plugin._assess_plugin_health

    def assess(pid, *a):
        if pid == "com.example.a":
            raise ValueError("boom")
        return real(pid, *a)
    monkeypatch.setattr(plugin, "_assess_plugin_health", assess)
    plugin.menuShowWatchdogStatus()
    lines = [m for m, _ in indigo_mod.server.lines]
    assert any("Plugin B" in m for m in lines)
    assert any("com.example.a: could not be assessed" in m for m in lines)


# --------------------------------------------------------------------------
# F65: the rules this house relies on, end to end through a night
# --------------------------------------------------------------------------

def test_a_live_shaped_rules_file_restarts_nothing_overnight(plugin_mod, indigo_mod, plugin,
                                                             pushover, monkeypatch):
    clock = FrozenClock(plugin_mod, monkeypatch, datetime(2026, 12, 6, 22, 0))
    write_rules(plugin_mod, live_shaped_rules())
    lock   = add_plugin(indigo_mod, ZLOCK, 1, datetime(2026, 12, 6, 18, 0), name="Z-Wave Lock")
    garage = add_plugin(indigo_mod, GARAGE, 2, datetime(2026, 12, 6, 18, 0), name="Garage Door")
    plugin.watchdog_dry_run = False
    for i in range(6 * 10):                                       # 22:00 to 08:00
        clock.now = datetime(2026, 12, 6, 22, 0) + timedelta(minutes=10 * i)
        plugin._load_watchdog_config()
        plugin._run_plugin_watchdog()
    assert lock.restarts == 0 and garage.restarts == 0
    assert pushover.sent == []


def test_an_overridden_plugin_that_stops_running_is_still_restarted(plugin_mod, indigo_mod,
                                                                    plugin, pushover, monkeypatch):
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    write_rules(plugin_mod, live_shaped_rules())
    lock = add_plugin(indigo_mod, ZLOCK, 1, T0 - timedelta(hours=4), running=False,
                      name="Z-Wave Lock")
    plugin.watchdog_dry_run = False
    plugin._load_watchdog_config()
    for i in range(3):
        clock.now = T0 + timedelta(minutes=11 * i)
        plugin._run_plugin_watchdog()
    assert lock.restarts == 1


# --------------------------------------------------------------------------
# F68: restart counts and cooldowns survive a restart of this plugin
# --------------------------------------------------------------------------

POLICY = {"stale_minutes": 10, "cooldown_minutes": 30, "max_per_day": 2, "enabled": True}


def test_counts_and_the_attention_latch_survive_a_restart(plugin_mod, indigo_mod, plugin,
                                                          pushover, prefs):
    watched = add_plugin(indigo_mod, PID, 1, T0)
    plugin.watchdog_dry_run = False
    for i in range(3):                                   # two restarts and the page
        plugin._maybe_restart_plugin(PID, POLICY, "wedged", "quiet", T0 + timedelta(minutes=40 * i))
    plugin._persist_watchdog_state()
    assert "watchdog_state_json" in prefs
    fresh = plugin_mod.Plugin(plugin.pluginId, "Device Health Monitor", "2.16.0", prefs)
    fresh.watchdog_dry_run = False
    fresh._maybe_restart_plugin(PID, POLICY, "wedged", "quiet", T0 + timedelta(minutes=130))
    assert watched.restarts == 2
    assert len([p for _, p in pushover.sent if "needs attention" in p["msgTitle"]]) == 1


def test_a_cooldown_survives_a_restart(plugin_mod, indigo_mod, plugin, pushover, prefs):
    watched = add_plugin(indigo_mod, PID, 1, T0)
    plugin.watchdog_dry_run = False
    plugin._maybe_restart_plugin(PID, POLICY, "wedged", "quiet", T0)
    plugin._persist_watchdog_state()
    fresh = plugin_mod.Plugin(plugin.pluginId, "Device Health Monitor", "2.16.0", prefs)
    fresh.watchdog_dry_run = False
    fresh._maybe_restart_plugin(PID, POLICY, "wedged", "quiet", T0 + timedelta(minutes=10))
    assert watched.restarts == 1


@pytest.mark.parametrize("raw", ("not json", "[1, 2]"))
def test_an_unreadable_saved_state_starts_empty_with_a_warning(plugin_mod, indigo_mod, raw):
    p = plugin_mod.Plugin("com.clives.indigoplugin.device-health-monitor",
                          "Device Health Monitor", "2.16.0", {"watchdog_state_json": raw})
    assert p.restart_state == {}
    assert any("could not restore restart state" in m for m, lvl in indigo_mod.server.lines
               if lvl == plugin_mod.logging.WARNING)


# --------------------------------------------------------------------------
# F56 / F63 / F69: each stage of a cycle in its own try
# --------------------------------------------------------------------------

def test_a_scan_fault_does_not_stop_the_watchdog(plugin_mod, indigo_mod, plugin, monkeypatch):
    ran = []

    def broken_scan():
        raise RuntimeError("odd device")
    monkeypatch.setattr(plugin, "_run_scan", broken_scan)
    monkeypatch.setattr(plugin, "_run_plugin_watchdog", lambda: ran.append("watchdog"))
    plugin._run_cycle()
    assert ran == ["watchdog"]
    assert any("Cycle error in the device scan: odd device" in m
               for m, _ in indigo_mod.server.lines)


def test_the_loop_runs_a_cycle_then_sleeps(plugin_mod, indigo_mod, plugin, monkeypatch):
    # 2.17.1: the wait between cycles is slept in steps (so the second look at a
    # stopped plugin can come between them), adding up to one scan interval.
    cycles, slept = [], []
    clock = {"t": 1000.0}
    monkeypatch.setattr(plugin_mod, "time", types.SimpleNamespace(monotonic=lambda: clock["t"]))

    def run_cycle():
        cycles.append(1)
        if len(cycles) == 2:
            raise plugin.StopThread()
    monkeypatch.setattr(plugin, "_run_cycle", run_cycle)

    def sleep(seconds):
        slept.append(seconds)
        clock["t"] += seconds
    monkeypatch.setattr(plugin, "sleep", sleep)
    with pytest.raises(plugin.StopThread):
        plugin.runConcurrentThread()
    assert cycles == [1, 1]
    assert slept[0] == 30
    assert sum(slept[1:]) == pytest.approx(plugin.scan_interval_sec)
    assert max(slept[1:]) <= plugin_mod.CRASH_WAIT_STEP_SEC


def test_one_odd_zwave_node_does_not_end_the_scan(plugin_mod, indigo_mod, plugin, pushover,
                                                  monkeypatch):
    zwave = "com.perceptiveautomation.indigoplugin.zwave"
    indigo_mod.devices[1] = FakeDevice(1, "Odd Node", zwave, hours_since_comm=0.1)
    indigo_mod.devices[2] = FakeDevice(2, "Dead Plug", "com.clives.indigoplugin.shellydirect",
                                       states={"deviceOnline": False}, hours_since_comm=0.01)

    def probe(dev, now=None):
        raise AttributeError("no such property")
    monkeypatch.setattr(plugin, "_probe_quiet_zwave", probe)
    plugin._run_scan()
    assert 2 in plugin.alerted
