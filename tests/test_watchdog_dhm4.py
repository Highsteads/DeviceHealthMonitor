#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_dhm4.py
# Description: 2.17.1, the audit carries of 2.17.0 (batch DHM4). A plugin that
#              writes its devices as it starts must not have its high-priority
#              message put off for days by a stretched limit; the two test gaps the
#              audit's mutations found (a spell must be seen past its limit, and a
#              reset forgets the plugin's last comm); one high-priority message a day
#              for an outage then a wedge; and the second look at a stopped plugin a
#              minute and a half after the first, not at the next full check.
# Author:      CliveS & Claude Opus 5.5
# Date:        08-12-2026
# Version:     1.0

import types
from datetime import datetime, timedelta

from conftest import FakeDevice

PID   = "com.example.dhm4"
LABEL = "Watched"
T0    = datetime(2026, 12, 4, 15, 0)
SIGEN = {"stale_minutes": 10, "cooldown_minutes": 20, "max_per_day": 4, "enabled": True}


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
        self.running, self.times = True, []
        self.revives = True

    def isInstalled(self):
        return True

    def isEnabled(self):
        return True

    def isRunning(self):
        return self.running

    def restart(self, waitUntilDone=True):
        self.times.append(self.clock.now)
        if self.revives:
            self.running = True
        if self.start_write and self.running:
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


def sent_after(pushover, log_times, when):
    """(time, title, priority) of every Pushover sent at or after `when`."""
    return [(at, p["msgTitle"], str(p.get("msgPriority")))
            for at, (_, p) in zip(log_times, pushover.sent) if at >= when]


def timed_pushover(pushover, clock):
    """Record the clock time of each message as it is sent."""
    times = []
    real = pushover.executeAction

    def execute(action_id, props=None):
        times.append(clock.now)
        return real(action_id, props)
    pushover.executeAction = execute
    return times


# --------------------------------------------------------------------------
# 1. A stretched limit must not put off the high-priority message for days
# --------------------------------------------------------------------------

def test_quiet_every_night_then_dead_with_start_writes_pages_within_15h30(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on dd913e2 (2.17.0): quiet 23:00-07:00 every night, so its limit was
    stretched to about ten hours, and its start-up writes reset the clock at each
    restart. Dead for good at noon, it was restarted about every ten hours, two a day,
    never reaching the daily limit of three, and the first high-priority message came
    five days and 21 hours later. 2.15.2 sent it 15 hours 30 minutes after."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True)
    times = timed_pushover(pushover, clock)
    death = datetime(2026, 12, 6, 12, 0)

    def plugin_tick(t):
        if t < death and 7 <= t.hour < 23:
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    walk(plugin, clock, T0, death + timedelta(days=3), on_tick=plugin_tick)
    high = [(at, title) for at, title, prio in sent_after(pushover, times, death)
            if prio == "1"]
    assert high, "no high-priority message after the death"
    assert high[0][0] - death <= timedelta(hours=15, minutes=30), high[0]
    assert "did not help" in high[0][1]
    assert len(high) == 1, high


def test_a_stretched_limit_is_set_aside_once_a_restart_has_not_helped(plugin_mod, plugin):
    """The cure for the test above: with a run of unhelpful silence restarts the
    plugin is judged at its own limit, and the stretch comes back when it is heard."""
    plugin._load_watchdog_config()
    now = datetime(2026, 12, 7, 12, 0)
    spells = [[(now - timedelta(hours=5)).isoformat(), 490.0],
              [(now - timedelta(days=1, hours=5)).isoformat(), 490.0]]
    plugin.restart_state[PID] = {"quiet_spells": spells}
    assert plugin._learned_limit(PID, 60.0, now) == 612.5
    plugin.restart_state[PID]["quiet_run"] = 1
    assert plugin._learned_limit(PID, 60.0, now) is None


def test_a_run_short_of_the_days_limit_is_told_once_and_restarts_go_on(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Three unhelpful silence restarts spread over midnight: the high-priority
    message goes at once, saying how many more restarts today, and restarts carry on
    up to the limit; the latch at the limit then sends nothing more."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True)
    now = datetime(2026, 12, 5, 1, 40)
    clock.now = now
    issued = now - timedelta(minutes=70)
    dev.lastSuccessfulComm = issued + timedelta(seconds=30)
    plugin.restart_state[PID] = {
        "last_restart": issued.isoformat(), "last_issued": issued.isoformat(),
        "restarts_today": 1, "day": "2026-12-05", "cap_alerted": False, "quiet_run": 3}
    plugin._watchdog_last_run = now - timedelta(minutes=10)      # past start-up grace
    plugin._watching_since    = now - timedelta(hours=6)
    plugin._run_plugin_watchdog()
    assert len(w.times) == 1, "still restarted, as 2.15.2 would"
    sent = [(p["msgTitle"], str(p["msgPriority"]), p["msgBody"]) for _, p in pushover.sent]
    assert sent[0][0] == f"Restarting {LABEL} did not help" and sent[0][1] == "1"
    assert "up to two more times today" in sent[0][2]
    body = sent[0][2]
    assert body.isascii() and "|" not in body and "=" not in body
    assert sent[1][0] == f"{LABEL} was restarted"
    # Two more unhelpful restarts reach the limit: the latch forms, nothing more sent.
    walk(plugin, clock, now + timedelta(minutes=10), now + timedelta(hours=4))
    assert len(w.times) == 2, w.times          # with the one before: three today
    rec = plugin.restart_state[PID]
    assert rec.get("quiet_latch"), rec
    high = [p for _, p in pushover.sent if str(p.get("msgPriority")) == "1"]
    assert len(high) == 1, [p["msgTitle"] for p in high]


def test_quiet_by_design_with_start_writes_keeps_its_gains(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """The cure must not cost the gains of 2.17.0: quiet 23:00-07:00 every night,
    writing on start, is restarted four times in a week (2.15.2: 22) with one
    high-priority message (2.15.2: seven)."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True)

    def plugin_tick(t):
        if 7 <= t.hour < 23:
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    walk(plugin, clock, T0, T0 + timedelta(days=7), on_tick=plugin_tick)
    high = [p for _, p in pushover.sent if str(p.get("msgPriority")) == "1"]
    assert len(w.times) <= 4, w.times
    assert len(high) <= 1


# --------------------------------------------------------------------------
# 2. The audit's surviving mutations N10 and N11
# --------------------------------------------------------------------------

def test_a_spell_never_seen_past_its_limit_at_a_check_is_not_learned(plugin_mod, plugin):
    """N10: quiet from 12:00 with a 60-minute limit. The checks at 12:10 to 12:50 saw
    it quiet, then none until 13:10, when it had spoken at 13:05. 65 minutes, but no
    check ever saw it past its limit, so nothing is learned. Remove the 'seen past its
    limit' condition and it is."""
    plugin._load_watchdog_config()
    dev = FakeDevice(1, "Watched Device", PID)
    plugin._watching_since = datetime(2026, 12, 4, 8, 0)
    c1 = datetime(2026, 12, 4, 12, 0)
    dev.lastSuccessfulComm = c1
    for minutes in (10, 20, 30, 40, 50):
        plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev],
                                  c1 + timedelta(minutes=minutes))
    dev.lastSuccessfulComm = c1 + timedelta(minutes=65)
    plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev], c1 + timedelta(minutes=70))
    assert not (plugin.restart_state.get(PID) or {}).get("quiet_spells")


def test_the_same_spell_seen_past_its_limit_is_learned(plugin_mod, plugin):
    """The control for N10: one more check, at 13:02, saw it quiet past its limit."""
    plugin._load_watchdog_config()
    dev = FakeDevice(1, "Watched Device", PID)
    plugin._watching_since = datetime(2026, 12, 4, 8, 0)
    c1 = datetime(2026, 12, 4, 12, 0)
    dev.lastSuccessfulComm = c1
    for minutes in (10, 20, 30, 40, 50, 62):
        plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev],
                                  c1 + timedelta(minutes=minutes))
    dev.lastSuccessfulComm = c1 + timedelta(minutes=65)
    plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev], c1 + timedelta(minutes=70))
    assert plugin.restart_state[PID]["quiet_spells"] == [["2026-12-04T13:05:00", 65.0]]


def test_no_spell_is_learned_across_a_reset_of_the_counters(plugin_mod, plugin):
    """N11: quiet since 04:00 and seen so, then Reset Watchdog Restart Counters at
    14:00. The first comm after the reset is not measured from the comm before it:
    without the restart record, a restart's own writes would read as speech. Keep
    the old comm through the reset and an eight-hour spell is learned at 14:20."""
    plugin._load_watchdog_config()
    dev = FakeDevice(1, "Watched Device", PID)
    plugin._watching_since = datetime(2026, 12, 4, 2, 0)
    old = datetime(2026, 12, 4, 4, 0)
    dev.lastSuccessfulComm = old
    for hour in (5, 9, 13):
        plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev],
                                  datetime(2026, 12, 4, hour, 50))
    plugin.menuResetRestartCounters()
    assert not plugin._natural_comm and not plugin._natural_seen
    plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev], datetime(2026, 12, 4, 14, 10))
    dev.lastSuccessfulComm = datetime(2026, 12, 4, 14, 15)
    plugin._learn_quiet_spell(PID, {"stale_minutes": 60}, [dev], datetime(2026, 12, 4, 14, 20))
    assert not (plugin.restart_state.get(PID) or {}).get("quiet_spells")


# --------------------------------------------------------------------------
# 3. One high-priority message a day for an outage, then a wedge
# --------------------------------------------------------------------------

def test_an_outage_then_a_wedge_two_hours_later_is_one_high_priority_message(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on dd913e2: a three-hour SigenEnergyManager outage used its four
    restarts and sent 'did not help' at high priority; it came back by itself, then
    wedged two hours later with the day's restarts used up, and 'needs attention'
    went at high priority too. 2.15.2 sent one. Now the second goes at normal
    priority, so the wedge is still told."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, policy=SIGEN)
    o0, o1 = T0 + timedelta(minutes=30), T0 + timedelta(minutes=210)
    wedge = o1 + timedelta(hours=2)

    def plugin_tick(t):
        if not (o0 <= t < o1) and (t < wedge or len(w.times) > 4):
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    walk(plugin, clock, T0, wedge + timedelta(hours=6), on_tick=plugin_tick)
    sent = [(p["msgTitle"], str(p["msgPriority"])) for _, p in pushover.sent]
    high = [s for s in sent if s[1] == "1"]
    assert high == [(f"Restarting {LABEL} did not help", "1")], sent
    assert (f"{LABEL} needs attention", "0") in sent


# --------------------------------------------------------------------------
# 5. The second look at a stopped plugin, a minute and a half on
# --------------------------------------------------------------------------

def fake_monotonic(plugin_mod, monkeypatch, clock):
    """time.monotonic() that follows the frozen clock, and a sleep that moves both."""
    base = clock.now
    monkeypatch.setattr(plugin_mod, "time", types.SimpleNamespace(
        monotonic=lambda: (clock.now - base).total_seconds()))


def test_a_stopped_plugin_is_restarted_a_minute_and_a_half_after_it_is_seen(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """2.17.0 waited for the next full check, 13 minutes on average at the
    10-minute scan. Now the wait between checks wakes for a second look 90 s on."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    fake_monotonic(plugin_mod, monkeypatch, clock)
    walk(plugin, clock, T0, T0 + timedelta(minutes=20))       # out of start-up grace
    w.running = False
    seen_at = T0 + timedelta(minutes=30)
    clock.now = seen_at
    plugin._run_plugin_watchdog()
    assert not w.times, "never restarted at the first sighting"

    slept = []

    def sleep(seconds):
        slept.append(seconds)
        clock.now += timedelta(seconds=seconds)
    monkeypatch.setattr(plugin, "sleep", sleep)
    plugin._wait_for_next_cycle()
    assert len(w.times) == 1, w.times
    assert w.times[0] - seen_at == timedelta(seconds=plugin_mod.CRASH_RECHECK_SEC)
    assert sum(slept) == plugin.scan_interval_sec, "the scan keeps its own interval"
    assert [p["msgTitle"] for _, p in pushover.sent] == [f"{LABEL} was restarted"]


def test_a_plugin_running_again_at_the_second_look_is_left_alone(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """The protection the two looks exist for: Woad or you restarting it."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    fake_monotonic(plugin_mod, monkeypatch, clock)
    walk(plugin, clock, T0, T0 + timedelta(minutes=20))
    w.running = False
    clock.now = T0 + timedelta(minutes=30)
    plugin._run_plugin_watchdog()

    def sleep(seconds):
        clock.now += timedelta(seconds=seconds)
        w.running = True                       # someone else's restart finished
    monkeypatch.setattr(plugin, "sleep", sleep)
    plugin._wait_for_next_cycle()
    assert not w.times
    assert not pushover.sent
    assert not plugin._not_running_seen


def test_a_second_look_held_back_by_the_cooldown_is_decided_at_the_next_check(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """A plugin restarted for a crash a few minutes earlier stops again: the second
    look finds the cooldown running, so it is left to the full checks, as before."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    w.revives = False
    fake_monotonic(plugin_mod, monkeypatch, clock)
    walk(plugin, clock, T0, T0 + timedelta(minutes=20))
    w.running = False
    clock.now = T0 + timedelta(minutes=30)
    plugin._run_plugin_watchdog()

    def sleep(seconds):
        clock.now += timedelta(seconds=seconds)
    monkeypatch.setattr(plugin, "sleep", sleep)
    plugin._wait_for_next_cycle()
    assert len(w.times) == 1
    plugin._run_plugin_watchdog()               # 11.5 minutes after: in cooldown
    assert len(w.times) == 1
    clock.now = w.times[0] + timedelta(minutes=31)
    plugin._run_plugin_watchdog()
    assert len(w.times) == 2, "after the cooldown the second look is not needed again"
