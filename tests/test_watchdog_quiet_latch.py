#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_quiet_latch.py
# Description: 2.16.0, redesigned in 2.17.0's review (DHM3). Restarts for silence
#              that bring no traffic back stop once a full daily cap of them has
#              failed, and only then. Z-Wave Lock (one device, written only when the lock reports)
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


def restart_days(watched_times):
    return sorted({t.date() for t in watched_times})


class TimedStartWriter(StartWritingPlugin):
    """The same plugin, keeping the time of each restart."""
    def __init__(self, dev, clock):
        super().__init__(dev, clock)
        self.times = []

    def restart(self, waitUntilDone=True):
        self.times.append(self.clock.now)
        super().restart(waitUntilDone)


@pytest.fixture
def timed(house, indigo_mod):
    plugin, clock, dev, _, pushover = house
    watched = TimedStartWriter(dev, clock)
    indigo_mod.server.plugins[PID] = watched
    return plugin, clock, dev, watched, pushover


def test_two_quiet_days_cost_the_cap_then_one_restart_a_day(timed):
    """Fails on 2.15.2: three restarts and a 'needs attention' page every day.
    DHM3: the first day is 2.15.2's, restarts at each cooldown up to the cap, with
    one 'did not help' at the cap in place of 'needs attention'. After that the
    latch lapses at each midnight for one restart, logged only."""
    plugin, clock, _, watched, pushover = timed
    walk(plugin, clock, T0, T0 + timedelta(days=2))
    first_day = [t for t in watched.times if t.date() == T0.date()]
    assert len(first_day) == 3, "the cap on the first day, as 2.15.2"
    later = [t for t in watched.times if t.date() > T0.date()]
    assert [t.strftime("%H:%M") for t in later] == ["00:00", "00:00"]
    t = titles(pushover)
    assert t.count(f"{LABEL} was restarted") == 3
    assert t.count(f"Restarting {LABEL} did not help") == 1
    assert not [x for x in t if "needs attention" in x]
    sent = [p for _, p in pushover.sent if "did not help" in p["msgTitle"]][0]
    assert sent["msgPriority"] == "1", "it stands where 2.15.2's priority page stood"
    assert plugin.restart_state[PID]["quiet_latch"], "latched again after the day's restart"


def test_one_restart_that_brings_nothing_does_not_latch(timed):
    """Fails on 2.17.0, which latched after ONE unhelpful restart for most of a
    day. 2.15.2 retried at each cooldown up to the cap, and so does DHM3."""
    plugin, clock, _, watched, pushover = timed
    walk(plugin, clock, T0, T0 + timedelta(hours=2, minutes=30))
    assert len(watched.times) == 2
    assert not plugin.restart_state[PID].get("quiet_latch")
    assert not [x for x in titles(pushover) if "did not help" in x]


def test_a_device_heard_from_again_rearms_the_check_and_the_message(timed, indigo_mod):
    """Fails on 2.17.0: after one 'did not help', every silence restart in the next
    week went only to the log, and the latch's message hold was never cleared, so a
    later death was not told. DHM3 clears both the moment a device is heard from."""
    plugin, clock, dev, watched, pushover = timed
    walk(plugin, clock, T0, T0 + timedelta(hours=8))
    rec = plugin.restart_state[PID]
    assert rec["quiet_latch"] and rec["quiet_told_at"]
    clock.now = T0 + timedelta(hours=8, minutes=5)
    dev.lastSuccessfulComm = clock.now                 # the lock reports by itself
    walk(plugin, clock, T0 + timedelta(hours=8, minutes=10), T0 + timedelta(hours=8, minutes=10))
    for key in ("quiet_latch", "quiet_told_at", "quiet_run", "quiet_trial"):
        assert not rec.get(key), key
    assert any("has been heard from again" in m for m, _ in indigo_mod.server.lines)
    n_before = len(pushover.sent)
    # Now it dies for real. Its first restart is sent at once, as in 2.15.2, and the
    # next cap of restarts ends in a 'did not help' sent again.
    walk(plugin, clock, T0 + timedelta(hours=8, minutes=20), T0 + timedelta(hours=40))
    after = [p["msgTitle"] for _, p in pushover.sent[n_before:]]
    assert after[0] == f"{LABEL} was restarted", after
    assert after.count(f"Restarting {LABEL} did not help") == 1


def plugin_mod_lines(plugin):
    import indigo
    return indigo.server.lines


def test_a_crash_is_still_restarted_while_latched(timed):
    plugin, clock, _, watched, _ = timed
    walk(plugin, clock, T0, T0 + timedelta(hours=10, minutes=20))   # latched again after the day's one
    assert len(watched.times) == 4 and plugin.restart_state[PID]["quiet_latch"]
    watched.running = False
    walk(plugin, clock, T0 + timedelta(hours=10, minutes=30), T0 + timedelta(hours=10, minutes=50))
    assert len(watched.times) == 5, "the latch is about silence, never about a crash"
    rec = plugin.restart_state[PID]
    assert not rec.get("quiet_latch") and rec.get("quiet_run") == 0, \
        "a crash restart starts afresh and never counts towards the latch"


def test_a_restart_after_a_crash_never_counts_towards_the_latch(timed):
    """A plugin that crashed and then sits running but silent is restarted for the
    silence at the next cooldown, as in 2.15.2: the crash restart is not counted."""
    plugin, clock, dev, watched, pushover = timed
    dev.lastSuccessfulComm = T0
    watched.running = False
    walk(plugin, clock, T0, T0 + timedelta(minutes=40))
    assert len(watched.times) == 1
    assert plugin.restart_state[PID]["quiet_run"] == 0
    walk(plugin, clock, T0 + timedelta(minutes=50), T0 + timedelta(hours=4))
    assert len(watched.times) == 3, "silence restarts at each cooldown, two then the cap"
    assert not plugin.restart_state[PID].get("quiet_latch"), \
        "two restarts for silence are not the cap's worth"
    assert any("needs attention" in t for t in titles(pushover)), "2.15.2's page at the cap"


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


def test_the_latch_survives_a_restart_of_this_plugin(timed, plugin_mod, prefs):
    plugin, clock, _, watched, pushover = timed
    walk(plugin, clock, T0, T0 + timedelta(hours=5))
    assert plugin.restart_state[PID]["quiet_latch"] and len(watched.times) == 3
    fresh = plugin_mod.Plugin(plugin.pluginId, "Device Health Monitor", "2.17.0", prefs)
    fresh.watchdog_dry_run = False
    walk(fresh, clock, T0 + timedelta(hours=5, minutes=30), T0 + timedelta(hours=8, minutes=50))
    assert len(watched.times) == 3, "no silence restart before midnight"


def test_reset_restart_counters_clears_the_latch(timed):
    plugin, clock, _, watched, _ = timed
    walk(plugin, clock, T0, T0 + timedelta(hours=5))
    assert plugin.restart_state[PID]["quiet_latch"]
    plugin.menuResetRestartCounters()
    walk(plugin, clock, T0 + timedelta(hours=5, minutes=10), T0 + timedelta(hours=5, minutes=30))
    assert len(watched.times) == 4
    assert not plugin.restart_state[PID].get("quiet_spells"), \
        "without the restart record, the restart's own writes are not the plugin speaking"


def test_the_did_not_help_message_is_kept_if_pushover_is_down(timed):
    plugin, clock, _, _, pushover = timed
    walk(plugin, clock, T0, T0 + timedelta(hours=4))
    pushover.raises = True
    walk(plugin, clock, T0 + timedelta(hours=4, minutes=10), T0 + timedelta(hours=5))
    assert plugin.restart_state[PID].get("unsent")
    pushover.raises = False
    walk(plugin, clock, T0 + timedelta(hours=5, minutes=10), T0 + timedelta(hours=5, minutes=20))
    sent = [p for _, p in pushover.sent if p["msgTitle"] == f"Restarting {LABEL} did not help"]
    assert len(sent) == 1 and "Sent late" in sent[0]["msgBody"]
    assert not plugin.restart_state[PID].get("unsent")


# --------------------------------------------------------------------------
# F46: the "no comm timestamps" filter now sees Indigo's sentinel date
# --------------------------------------------------------------------------

def test_a_plugin_whose_devices_never_communicated_is_watched_for_crashes_only(
        plugin_mod, indigo_mod, plugin):
    """2.16.0 dropped such a plugin altogether, crash-watching included (2.17.0)."""
    never = FakeDevice(1, "Probe", PID)
    never.lastSuccessfulComm = datetime(2000, 1, 1)
    plugin._load_watchdog_config()
    assert PID in plugin._discover_candidates({PID: [never]})
    no_time = FakeDevice(2, "Virtual", "com.example.virtual")
    assert plugin._discover_candidates({"com.example.virtual": [no_time]}) == {}

    class Running:
        pluginDisplayName = LABEL
        running = True

        def isInstalled(self):
            return True

        def isEnabled(self):
            return True

        def isRunning(self):
            return self.running

    w = Running()
    indigo_mod.server.plugins[PID] = w
    assert plugin._assess_plugin_health(PID, {"stale_minutes": 60}, [never], T0)[0] == "ok"
    w.running = False
    assert plugin._assess_plugin_health(PID, {"stale_minutes": 60}, [never], T0)[0] == "crashed"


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
