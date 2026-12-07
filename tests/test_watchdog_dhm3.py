#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_dhm3.py
# Description: 2.17.0's review, batch DHM3. The audit held 2.17.0 because it could
#              leave a plugin that had really died less watched than 2.15.2 did.
#              These pin the cures: what a learned silence limit may learn from, the
#              latch lasting to the midnight after it forms, the health state's two
#              readings, a tuned plugin's stretch capped at three times its limit,
#              the exclusions menu after a failed save, and Z-Wave Lock under its
#              live override.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging
from datetime import datetime, timedelta

from conftest import FakeDevice

PID   = "com.example.dhm3"
LABEL = "Watched"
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


class Watched:
    pluginDisplayName = LABEL

    def __init__(self, dev, clock, start_write=False):
        self.dev, self.clock, self.start_write = dev, clock, start_write
        self.running, self.times, self.raises = True, [], None

    def isInstalled(self):
        return True

    def isEnabled(self):
        return True

    def isRunning(self):
        return self.running

    def restart(self, waitUntilDone=True):
        if self.raises:
            raise self.raises
        self.times.append(self.clock.now)
        self.running = True
        if self.start_write:
            self.dev.lastSuccessfulComm = self.clock.now + timedelta(seconds=30)


def setup(plugin_mod, indigo_mod, plugin, monkeypatch, policy=None, start_write=False):
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    dev = FakeDevice(1, "Watched Device", PID)
    dev.lastSuccessfulComm = T0
    indigo_mod.devices[1] = dev
    w = Watched(dev, clock, start_write)
    indigo_mod.server.plugins[PID] = w
    plugin.watchdog_enabled = True
    plugin.watchdog_dry_run = False
    plugin._load_watchdog_config()
    if policy:
        plugin.watchdog_overrides[PID] = dict(policy)
    return clock, dev, w


def walk(plugin, clock, start, end, on_tick=None, step=10):
    t = start
    while t <= end:
        clock.now = t
        if on_tick:
            on_tick(t)
        plugin._run_plugin_watchdog()
        t += timedelta(minutes=step)


def titles(pushover):
    return [p["msgTitle"] for _, p in pushover.sent]


# --------------------------------------------------------------------------
# Learning: never a spell a restart of ours may have ended, never across a sleep
# --------------------------------------------------------------------------

def test_a_slow_speaker_a_restart_cured_teaches_nothing_and_is_not_condemned(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 10415fd (2.17.0): its traffic came 40 minutes after the restart,
    past the 30-minute credit window, so the wedge was learned as normal for it and
    its limit stretched for a day. A restart is inside the spell, so DHM3 learns
    nothing, and two restarts are not the cap's worth, so no 'did not help'."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)

    def plugin_tick(t):
        if not w.times:
            if t < T0 + timedelta(minutes=20):
                dev.lastSuccessfulComm = t          # healthy, then it wedges
            return
        if t >= w.times[0] + timedelta(minutes=40):
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    walk(plugin, clock, T0, T0 + timedelta(hours=6), on_tick=plugin_tick)
    rec = plugin.restart_state[PID]
    assert w.times, "it was restarted"
    assert not rec.get("quiet_spells"), rec.get("quiet_spells")
    assert plugin._learned_limit(PID, 60.0, clock.now) is None
    assert not [t for t in titles(pushover) if "did not help" in t]


def test_no_spell_is_learned_across_a_sleep(plugin_mod, plugin):
    """Only the part this plugin watched counts. Before the sleep it last heard the
    plugin at 12:00; after the wake (16:00) it saw it quiet at 16:10 and heard it at
    16:15. That is 15 minutes watched, not a four-hour spell."""
    plugin._load_watchdog_config()
    wake = datetime(2026, 12, 4, 16, 0)
    dev = FakeDevice(1, "Watched Device", PID)
    dev.lastSuccessfulComm = wake + timedelta(minutes=15)
    plugin._watching_since = wake
    plugin._natural_comm = {PID: datetime(2026, 12, 4, 12, 0)}
    plugin._natural_seen = {PID: wake + timedelta(minutes=10)}
    plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev], wake + timedelta(minutes=20))
    assert not (plugin.restart_state.get(PID) or {}).get("quiet_spells")


def test_a_spell_seen_past_its_limit_with_no_restart_is_learned(plugin_mod, plugin):
    """The control for the two above: the same plugin quiet from 12:00, watched all
    the way, seen quiet at 14:50, heard at 14:55. That is learned."""
    plugin._load_watchdog_config()
    dev = FakeDevice(1, "Watched Device", PID)
    dev.lastSuccessfulComm = datetime(2026, 12, 4, 14, 55)
    plugin._watching_since = datetime(2026, 12, 4, 8, 0)
    plugin._natural_comm = {PID: datetime(2026, 12, 4, 12, 0)}
    plugin._natural_seen = {PID: datetime(2026, 12, 4, 14, 50)}
    plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev], datetime(2026, 12, 4, 15, 0))
    assert plugin.restart_state[PID]["quiet_spells"] == [["2026-12-04T14:55:00", 175.0]]


def test_a_tuned_limit_is_stretched_to_three_times_it_at_most(plugin_mod, plugin):
    """Fails on 10415fd: one three-hour outage SigenEnergyManager rode out by itself
    stretched its tuned ten minutes to 237 for a day."""
    sigen = "com.clives.indigoplugin.sigenergy-energy-manager"
    plugin._load_watchdog_config()
    now = datetime(2026, 12, 7, 12, 0)
    spell = [[(now - timedelta(hours=1)).isoformat(), 190.0]]
    plugin.restart_state[sigen] = {"quiet_spells": spell}
    tuned = plugin.watchdog_overrides[sigen]["stale_minutes"]
    assert plugin._learned_limit(sigen, float(tuned), now) == 3 * float(tuned)
    plugin.restart_state[PID] = {"quiet_spells": spell}
    assert plugin._learned_limit(PID, 60.0, now) == 237.5, "an untuned plugin is not capped so"


# --------------------------------------------------------------------------
# The latch: only after a cap's worth of restarts, to the midnight after it forms
# --------------------------------------------------------------------------

def test_the_latch_lasts_until_the_midnight_after_it_forms(plugin_mod, indigo_mod, plugin,
                                                          pushover, monkeypatch):
    """A run of restarts that straddles midnight, then the day's attempts refused by
    Indigo: the latch forms at 01:20 naming yesterday's restart. It must hold until
    tonight's midnight, not lapse at once as if timed from that restart. And at the
    cap its message is sent even inside a week of the last one, as 2.15.2 sent its
    'needs attention' every day."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    day = datetime(2026, 12, 5, 0, 0)
    dev.lastSuccessfulComm = day - timedelta(minutes=19, seconds=30)
    plugin.restart_state[PID] = {
        "day": "2026-12-05", "restarts_today": 3, "cap_alerted": False,
        "last_issued": (day - timedelta(minutes=20)).isoformat(),
        "last_restart": (day + timedelta(minutes=40)).isoformat(),
        "quiet_run": 3, "quiet_told_at": (day - timedelta(days=2)).isoformat()}
    policy = plugin._discover_candidates({PID: [dev]})[PID]
    assert plugin._quiet_latch_holds(PID, policy, [dev], day + timedelta(minutes=80)) is True
    rec = plugin.restart_state[PID]
    assert rec["quiet_retry_at"] == "2026-12-06T00:00:00"
    assert plugin._quiet_latch_holds(PID, policy, [dev], day + timedelta(minutes=90)) is True
    assert plugin._quiet_latch_holds(PID, policy, [dev], day + timedelta(hours=23)) is True
    sent = [p for _, p in pushover.sent if "did not help" in p["msgTitle"]]
    assert len(sent) == 1 and sent[0]["msgPriority"] == "1"


def test_the_days_one_restart_must_be_made_before_it_can_fail(plugin_mod, indigo_mod, plugin,
                                                             pushover, monkeypatch):
    """At midnight a latched plugin is allowed one restart. If Indigo refuses it,
    the latch must not form again on the strength of yesterday's restart: the
    attempt is repeated at the next cooldown, and the refusal is sent as before."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True)
    walk(plugin, clock, T0, T0 + timedelta(hours=8, minutes=50))
    assert len(w.times) == 3 and plugin.restart_state[PID]["quiet_latch"]
    w.raises = RuntimeError("refused")
    walk(plugin, clock, T0 + timedelta(hours=9), T0 + timedelta(hours=9, minutes=20))
    rec = plugin.restart_state[PID]
    assert not rec.get("quiet_latch") and rec.get("quiet_trial"), \
        "a refused restart is not a restart that failed to help"
    assert f"{LABEL} could not be restarted" in titles(pushover), "sent, as in 2.15.2"
    w.raises = None
    walk(plugin, clock, T0 + timedelta(hours=9, minutes=30), T0 + timedelta(hours=9, minutes=40))
    assert len(w.times) == 4, "the day's one restart is made once Indigo takes it"
    walk(plugin, clock, T0 + timedelta(hours=9, minutes=50), T0 + timedelta(hours=10, minutes=50))
    assert plugin.restart_state[PID]["quiet_latch"], "and latched again once it has failed"
    assert len(w.times) == 4


# --------------------------------------------------------------------------
# The health state is reported only after two bad readings in a row
# --------------------------------------------------------------------------

def test_a_health_state_needs_two_bad_readings_in_a_row(plugin, indigo_mod, pushover):
    pid = "com.clives.indigoplugin.zwavelock"
    dev = FakeDevice(1, "Front Door Lock Events", pid, states={"lockAnswering": False})
    indigo_mod.server.plugins[pid] = Watched(dev, None)
    policy = {"stale_minutes": None, "health_state": "lockAnswering", "healthy_value": True}
    now = datetime(2026, 12, 7, 10, 0)
    plugin._check_health_state(pid, policy, [dev], now)
    assert pushover.sent == [], "one bad reading is not enough"
    dev.states["lockAnswering"] = True
    plugin._check_health_state(pid, policy, [dev], now + timedelta(minutes=10))
    dev.states["lockAnswering"] = False
    plugin._check_health_state(pid, policy, [dev], now + timedelta(minutes=20))
    assert pushover.sent == [], "a good reading between starts the count again"
    plugin._check_health_state(pid, policy, [dev], now + timedelta(minutes=30))
    assert len(pushover.sent) == 1


# --------------------------------------------------------------------------
# Z-Wave Lock under its live override
# --------------------------------------------------------------------------

def test_zwave_lock_under_its_live_override_is_never_restarted(plugin_mod, indigo_mod, plugin,
                                                              pushover, monkeypatch):
    """The override written on 06-Dec-2026 (stale_minutes null). A week of a device
    written only at 00:30 and 30 s after a start: no restart, no message."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True,
                          policy={"stale_minutes": None, "cooldown_minutes": 60,
                                  "max_per_day": 2, "enabled": True})
    dev.lastSuccessfulComm = T0 - timedelta(minutes=653)

    def lock(t):
        if t.hour == 0 and t.minute == 30:
            dev.lastSuccessfulComm = t

    walk(plugin, clock, T0, T0 + timedelta(days=7), on_tick=lock)
    assert w.times == [] and pushover.sent == []


# --------------------------------------------------------------------------
# Add Offline Devices to Exclusions after a failed save
# --------------------------------------------------------------------------

def test_a_failed_exclusions_save_changes_nothing_and_says_so(plugin_mod, plugin, indigo_mod):
    """Fails on 10415fd: it cleared the alerts and said the devices were excluded
    when the file had not changed, so they were reported afresh next scan."""
    path = plugin_mod.EXCLUSIONS_FILE
    with open(path, "w", encoding="utf-8") as f:
        f.write("not json")
    indigo_mod.devices[5] = FakeDevice(5, "Garage Plug", "com.clives.indigoplugin.shellydirect")
    plugin.alerted = {5: "2026-12-07T10:00:00"}
    assert plugin.menuAddOfflineToExclusions() is True
    assert plugin.alerted == {5: "2026-12-07T10:00:00"}
    with open(path, encoding="utf-8") as f:
        assert f.read() == "not json"
    errors = [m for m, lvl in indigo_mod.server.lines if lvl == logging.ERROR]
    assert any("Nothing was added to the exclusions" in m for m in errors)
    assert not [m for m, _ in indigo_mod.server.lines if "Added 1 device(s) to exclusions" in m]
    json.dumps(plugin.alerted)
