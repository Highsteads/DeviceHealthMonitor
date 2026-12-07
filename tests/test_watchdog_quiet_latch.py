#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_quiet_latch.py
# Description: 2.16.0. A restart for silence that brings no traffic back is not
#              repeated. Z-Wave Lock (one device, written only when the lock reports)
#              was restarted three times a night and paged as needing attention on
#              04, 05 and 06-Dec-2026, because each restart's own start-up write made
#              the device look fresh and nothing asked whether the restart had helped.
#              Walked through _run_plugin_watchdog, through the discovered default,
#              as the house met it.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from datetime import datetime, timedelta

import pytest

from conftest import FakeDevice

PID   = "com.example.quietlock"
LABEL = "Quiet Lock"
T0    = datetime(2026, 12, 4, 15, 0)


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


class StartWritingPlugin:
    """A plugin whose start-up writes its device 30 s after every restart, as Z-Wave
    Lock does (its clock job and lockAnswering), and is otherwise silent."""
    pluginDisplayName = LABEL

    def __init__(self, dev, clock):
        self.dev, self.clock = dev, clock
        self.running  = True
        self.restarts = 0

    def isInstalled(self):
        return True

    def isEnabled(self):
        return True

    def isRunning(self):
        return self.running

    def restart(self, waitUntilDone=True):
        self.restarts += 1
        self.running   = True
        self.dev.lastSuccessfulComm = self.clock.now + timedelta(seconds=30)


@pytest.fixture
def house(plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    dev = FakeDevice(1, "Front Door Lock Events", PID)
    dev.lastSuccessfulComm = T0 - timedelta(minutes=20)
    indigo_mod.devices[1] = dev
    watched = StartWritingPlugin(dev, clock)
    indigo_mod.server.plugins[PID] = watched
    plugin.watchdog_enabled = True
    plugin.watchdog_dry_run = False
    plugin._load_watchdog_config()         # discovered default: 60 / 30 / 3 a day
    return plugin, clock, dev, watched, pushover


def walk(plugin, clock, start, end, step_min=10, on_tick=None):
    t = start
    while t <= end:
        clock.now = t
        if on_tick:
            on_tick(t)
        plugin._run_plugin_watchdog()
        t += timedelta(minutes=step_min)


def titles(pushover):
    return [p["msgTitle"] for _, p in pushover.sent]


def test_two_quiet_days_cost_one_restart_and_one_message(house):
    """Fails on 2.15.2: six restarts and two 'needs attention' pages over two days."""
    plugin, clock, _, watched, pushover = house
    walk(plugin, clock, T0, T0 + timedelta(days=2))
    assert watched.restarts == 1
    t = titles(pushover)
    assert t.count(f"Restarting {LABEL} did not help") == 1
    assert not [x for x in t if "needs attention" in x]
    assert plugin.restart_state[PID]["quiet_latch"], "the latch outlives midnight"


def test_a_device_heard_from_again_rearms_the_check(house):
    """Traffic without our restart behind it clears the latch, so a real wedge later
    is still restarted. The advice is not repeated inside a week."""
    plugin, clock, dev, watched, pushover = house
    report_at = T0 + timedelta(hours=20)

    def lock_reports(t):
        if t == report_at:
            dev.lastSuccessfulComm = t - timedelta(minutes=1)

    walk(plugin, clock, T0, T0 + timedelta(days=2), on_tick=lock_reports)
    assert watched.restarts == 2, "one restart before the report and one after it"
    assert titles(pushover).count(f"Restarting {LABEL} did not help") == 1
    lines = [m for m, _ in plugin_mod_lines(plugin)]
    assert any("has been heard from again" in m for m in lines)


def plugin_mod_lines(plugin):
    import indigo
    return indigo.server.lines


def test_a_crash_is_still_restarted_while_latched(house):
    plugin, clock, _, watched, _ = house
    walk(plugin, clock, T0, T0 + timedelta(hours=4))
    assert watched.restarts == 1 and plugin.restart_state[PID]["quiet_latch"]
    watched.running = False
    walk(plugin, clock, T0 + timedelta(hours=4, minutes=10), T0 + timedelta(hours=4, minutes=20))
    assert watched.restarts == 2, "the latch is about silence, never about a crash"


def test_a_restart_that_brings_traffic_back_does_not_latch(plugin_mod, indigo_mod, plugin,
                                                          pushover, monkeypatch):
    """A real wedge that a restart cures is restarted again next time it wedges."""
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    dev = FakeDevice(1, "Bridge Device", PID)
    dev.lastSuccessfulComm = T0 - timedelta(minutes=90)
    indigo_mod.devices[1] = dev

    class Cured(StartWritingPlugin):
        def restart(self, waitUntilDone=True):
            self.restarts += 1
            self.dev.lastSuccessfulComm = self.clock.now + timedelta(minutes=8)

    watched = Cured(dev, clock)
    indigo_mod.server.plugins[PID] = watched
    plugin.watchdog_dry_run = False
    plugin._load_watchdog_config()
    walk(plugin, clock, T0, T0 + timedelta(hours=5))
    assert not plugin.restart_state[PID].get("quiet_latch")
    assert watched.restarts >= 2


def test_the_latch_survives_a_restart_of_this_plugin(house, plugin_mod, prefs):
    plugin, clock, _, watched, pushover = house
    walk(plugin, clock, T0, T0 + timedelta(hours=4))
    assert plugin.restart_state[PID]["quiet_latch"]
    fresh = plugin_mod.Plugin(plugin.pluginId, "Device Health Monitor", "2.16.0", prefs)
    fresh.watchdog_dry_run = False
    walk(fresh, clock, T0 + timedelta(hours=5), T0 + timedelta(hours=12))
    assert watched.restarts == 1


def test_reset_restart_counters_clears_the_latch(house):
    plugin, clock, _, watched, _ = house
    walk(plugin, clock, T0, T0 + timedelta(hours=4))
    plugin.menuResetRestartCounters()
    walk(plugin, clock, T0 + timedelta(hours=4, minutes=10), T0 + timedelta(hours=5, minutes=30))
    assert watched.restarts == 2


def test_the_did_not_help_message_is_kept_if_pushover_is_down(house):
    plugin, clock, _, _, pushover = house
    walk(plugin, clock, T0, T0 + timedelta(hours=1, minutes=50))
    pushover.raises = True
    walk(plugin, clock, T0 + timedelta(hours=2), T0 + timedelta(hours=3))
    assert plugin.restart_state[PID].get("unsent")
    pushover.raises = False
    walk(plugin, clock, T0 + timedelta(hours=3, minutes=10), T0 + timedelta(hours=3, minutes=20))
    sent = [p for _, p in pushover.sent if p["msgTitle"] == f"Restarting {LABEL} did not help"]
    assert len(sent) == 1 and "Sent late" in sent[0]["msgBody"]
    assert not plugin.restart_state[PID].get("unsent")


# --------------------------------------------------------------------------
# F46: the "no comm timestamps" filter now sees Indigo's sentinel date
# --------------------------------------------------------------------------

def test_a_plugin_whose_devices_never_communicated_is_not_watched(plugin_mod, plugin):
    never = FakeDevice(1, "Probe", PID)
    never.lastSuccessfulComm = datetime(2000, 1, 1)
    plugin._load_watchdog_config()
    assert plugin._discover_candidates({PID: [never]}) == {}


def test_a_sentinel_comm_does_not_count_as_the_newest(plugin_mod, indigo_mod, plugin):
    """One live device and one that never spoke: judged on the live one."""
    live, never = FakeDevice(1, "Live", PID), FakeDevice(2, "Never", PID)
    live.lastSuccessfulComm, never.lastSuccessfulComm = T0 - timedelta(minutes=5), datetime(2000, 1, 1)

    class Running:
        pluginDisplayName = LABEL

        def isInstalled(self):
            return True

        def isEnabled(self):
            return True

        def isRunning(self):
            return True

    indigo_mod.server.plugins[PID] = Running()
    verdict, _ = plugin._assess_plugin_health(PID, {"stale_minutes": 60}, [never, live], T0)
    assert verdict == "ok"
    verdict, _ = plugin._assess_plugin_health(PID, {"stale_minutes": 60}, [never], T0)
    assert verdict == "ok"


def test_the_generous_wording_is_gone():
    import os
    from conftest import SERVER_PLUGIN
    with open(os.path.join(SERVER_PLUGIN, "PluginConfig.xml"), encoding="utf-8") as f:
        xml = f.read()
    assert "never nuisance-restarted" not in xml
    with open(os.path.join(SERVER_PLUGIN, "plugin.py"), encoding="utf-8") as f:
        assert "never nuisance-restarted" not in f.read()


def test_a_slow_reconnect_inside_the_cooldown_is_not_condemned(plugin_mod, indigo_mod, plugin,
                                                               pushover, monkeypatch):
    """A bridge whose traffic comes back 12 minutes after a restart, with a 5-minute
    limit and a 15-minute cooldown, looks wedged at the 10-minute check. That check
    is inside the cooldown, so it must not latch or say the restart did not help."""
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    dev = FakeDevice(1, "Bridge Device", PID)
    dev.lastSuccessfulComm = T0 - timedelta(minutes=30)
    indigo_mod.devices[1] = dev
    watched = StartWritingPlugin(dev, clock)
    indigo_mod.server.plugins[PID] = watched
    plugin.watchdog_dry_run = False
    plugin._load_watchdog_config()
    plugin.watchdog_overrides[PID] = {"stale_minutes": 5, "cooldown_minutes": 15,
                                      "max_per_day": 6, "enabled": True}
    restart_at = T0 + timedelta(minutes=10)

    def reconnects(t):
        if t >= restart_at + timedelta(minutes=12) and watched.restarts:
            dev.lastSuccessfulComm = t - timedelta(minutes=1)

    walk(plugin, clock, T0, T0 + timedelta(hours=1), on_tick=reconnects)
    assert watched.restarts == 1
    assert not plugin.restart_state[PID].get("quiet_latch")
    assert not [t for t in titles(pushover) if "did not help" in t]
