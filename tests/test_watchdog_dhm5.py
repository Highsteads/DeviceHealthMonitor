#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_dhm5.py
# Description: 2.17.2, the audit carries of 2.17.1 (batch DHM5). A plugin quiet
#              longer than any stretch (16 or 23 hours a day) must not be restarted
#              to the cap and paged every day, while a real death of it is still
#              paged; a long tuned limit keeps the "once a day" promise; a crash's
#              "needs attention" stays high priority; the second look is rebooked
#              for a plugin first seen just before another's, a restart forgets the
#              sighting before it, the first sighting's log line says what will
#              happen; and tests for the eight mutations the audit found surviving.
# Author:      CliveS & Claude Opus 5.5
# Date:        08-12-2026
# Version:     1.0

import threading
import types
from datetime import datetime, timedelta

from conftest import FakeDevice

PID   = "com.example.dhm5"
PID2  = "com.example.dhm5b"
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
    def __init__(self, dev, clock, start_write=False, label=LABEL):
        self.dev, self.clock, self.start_write = dev, clock, start_write
        self.pluginDisplayName = label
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


def add_second(indigo_mod, clock):
    dev = FakeDevice(2, "Second Device", PID2)
    dev.lastSuccessfulComm = clock.now
    indigo_mod.devices[2] = dev
    w = Watched(dev, clock, label="Second")
    indigo_mod.server.plugins[PID2] = w
    return dev, w


def walk(plugin, clock, start, end, on_tick=None, step=10):
    t = start
    while t <= end:
        clock.now = t
        if on_tick:
            on_tick(t)
        plugin._run_plugin_watchdog()
        t += timedelta(minutes=step)


def timed_pushover(pushover, clock):
    times = []
    real = pushover.executeAction

    def execute(action_id, props=None):
        times.append(clock.now)
        return real(action_id, props)
    pushover.executeAction = execute
    return times


def fake_monotonic(plugin_mod, monkeypatch, clock):
    base = clock.now
    monkeypatch.setattr(plugin_mod, "time", types.SimpleNamespace(
        monotonic=lambda: (clock.now - base).total_seconds()))


def high_priority(pushover):
    return [p["msgTitle"] for _, p in pushover.sent if str(p.get("msgPriority")) == "1"]


def out_of_grace(plugin, clock):
    walk(plugin, clock, T0, T0 + timedelta(minutes=20))


# --------------------------------------------------------------------------
# C1. Quiet longer than any stretch, every day
# --------------------------------------------------------------------------

def _daily(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, h0, h1, days=14,
           death=None):
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True)
    times = timed_pushover(pushover, clock)

    def plugin_tick(t):
        if h0 <= t.hour < h1 and (death is None or t < death):
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    end = (death + timedelta(days=2)) if death else T0 + timedelta(days=days)
    walk(plugin, clock, T0, end, on_tick=plugin_tick)
    return clock, w, times


def test_quiet_sixteen_hours_a_day_is_not_restarted_to_the_cap_every_day(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 87d4ebf (2.17.1): speaking 7am to 3pm only, writing as it starts.
    Its quiet is longer than the twelve hours the stretch allows, so each night one
    restart did not help, the stretch was set aside, and it was restarted to the cap
    and paged: 43 restarts and 14 high-priority messages in a fortnight (2.17.0: 29
    and 7). Now the first night's run is carried over: 17 and one."""
    _, w, _ = _daily(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, 7, 15)
    assert len(w.times) <= 20, len(w.times)
    assert len(high_priority(pushover)) <= 2, high_priority(pushover)
    # The routine is told once a week, not every morning.
    told = [p for _, p in pushover.sent if "did not help" in p["msgTitle"]]
    assert len(told) <= 3, len(told)


def test_quiet_twenty_three_hours_a_day_is_not_restarted_to_the_cap_every_day(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """The same for one hour of speech a day (2.17.1: 43 and 14; 2.17.0: 35 and 6)."""
    _, w, _ = _daily(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, 12, 13)
    assert len(w.times) <= 20, len(w.times)
    assert len(high_priority(pushover)) <= 2, high_priority(pushover)


def test_a_long_quiet_plugin_that_dies_is_still_paged(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """The carry must never hide a death: quiet 16 hours a day, then dead for good
    at 10am on day five. Once it has been quiet longer than it ever is, it is
    restarted and paged as a plugin that has gone quiet, within a day."""
    death = datetime(2026, 12, 9, 10, 0)
    clock, w, times = _daily(plugin_mod, indigo_mod, plugin, pushover, monkeypatch,
                             7, 15, death=death)
    high = [(at, p["msgTitle"]) for at, (_, p) in zip(times, pushover.sent)
            if at >= death and str(p.get("msgPriority")) == "1"]
    assert high, "no high-priority message after the death"
    assert high[0][0] - death <= timedelta(hours=24), high[0]
    assert "did not help" in high[0][1]


def test_only_a_silence_longer_than_any_stretch_is_carried(plugin_mod, plugin):
    """A three-hour outage that restarts did not shorten says nothing about the
    plugin's usual quiet, and neither does any silence of a tuned plugin."""
    plugin._load_watchdog_config()
    end = datetime(2026, 12, 5, 7, 0)
    rec = {"quiet_run": 2, "quiet_from": (end - timedelta(hours=3)).isoformat()}
    assert plugin._carry_quiet_run(PID, rec, end) == 0 and "quiet_carry" not in rec
    rec = {"quiet_run": 2, "quiet_from": (end - timedelta(hours=16)).isoformat()}
    assert plugin._carry_quiet_run(PID, rec, end) == 960.0
    assert rec["quiet_carry"] == 2 and rec["quiet_carry_len"] == 960.0
    plugin.watchdog_overrides[PID] = {"stale_minutes": 600}
    rec = {"quiet_run": 2, "quiet_from": (end - timedelta(hours=16)).isoformat()}
    assert plugin._carry_quiet_run(PID, rec, end) == 0


def test_a_carry_holds_only_for_a_like_silence_soon_after(plugin_mod, plugin):
    """In force while the new silence began within a day of the last one's end and
    is no longer than it plus a quarter; otherwise it is a new failure."""
    plugin._load_watchdog_config()
    end = datetime(2026, 12, 5, 7, 0)
    rec = {"quiet_carry": 4, "quiet_carry_len": 960.0, "quiet_carry_at": end.isoformat()}
    start = end + timedelta(hours=8)
    rec["quiet_from"] = start.isoformat()
    assert plugin._quiet_carry(PID, rec, start + timedelta(hours=13)) == 4
    assert plugin._quiet_carry(PID, rec, start + timedelta(hours=21)) == 0
    rec["quiet_from"] = (end + timedelta(hours=25)).isoformat()
    assert plugin._quiet_carry(PID, rec, end + timedelta(hours=37)) == 0


# --------------------------------------------------------------------------
# C5. A long tuned limit keeps the "once a day" promise
# --------------------------------------------------------------------------

def test_a_long_tuned_limit_is_latched_the_day_after_it_is_told(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 87d4ebf: an eight-hour limit with start-up writes never shows the
    day's cap at a check, so the latch never formed and it was restarted every eight
    hours for ever, though the message said 'then only one restart a day'."""
    policy = {"stale_minutes": 480, "cooldown_minutes": 30, "max_per_day": 3,
              "enabled": True}
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, policy=policy,
                          start_write=True)
    death = T0 + timedelta(hours=1)

    def plugin_tick(t):
        if t < death:
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    walk(plugin, clock, T0, death + timedelta(days=10), on_tick=plugin_tick)
    assert len(high_priority(pushover)) == 1, high_priority(pushover)
    told = [p for _, p in pushover.sent if "did not help" in p["msgTitle"]][0]
    assert "only one restart a day" in told["msgBody"]
    later = [t for t in w.times if t >= death + timedelta(days=4)]
    days = [t.date() for t in later]
    assert len(days) == len(set(days)), "more than one restart a day after the latch"


# --------------------------------------------------------------------------
# C2 and C7(a). "Needs attention" priority
# --------------------------------------------------------------------------

def _at_cap(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, told_today):
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    now = datetime(2026, 12, 5, 14, 0)
    clock.now = now
    rec = {"last_restart": (now - timedelta(hours=2)).isoformat(), "restarts_today": 3,
           "day": "2026-12-05", "cap_alerted": False}
    if told_today:
        rec["high_priority_day"] = "2026-12-05"
    plugin.restart_state[PID] = rec
    return now


def test_a_crash_needs_attention_is_high_priority_after_did_not_help(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 87d4ebf: a plugin paged earlier for silence, then found stopped
    with the day's restarts used, was reported at normal priority."""
    now = _at_cap(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, told_today=True)
    plugin._maybe_restart_plugin(PID, {"max_per_day": 3}, "crashed", "stopped", now)
    sent = [(p["msgTitle"], str(p["msgPriority"])) for _, p in pushover.sent]
    assert sent == [(f"{LABEL} needs attention", "1")], sent


def test_a_silence_needs_attention_after_did_not_help_stays_normal(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """2.17.1's one high-priority message a day still holds for silence."""
    now = _at_cap(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, told_today=True)
    plugin._maybe_restart_plugin(PID, {"max_per_day": 3}, "wedged", "quiet", now)
    assert [str(p["msgPriority"]) for _, p in pushover.sent] == ["0"]


def test_needs_attention_on_a_clean_day_is_high_priority(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Mutation: 'needs attention' always at normal priority."""
    now = _at_cap(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, told_today=False)
    plugin._maybe_restart_plugin(PID, {"max_per_day": 3}, "wedged", "quiet", now)
    assert [str(p["msgPriority"]) for _, p in pushover.sent] == ["1"]


# --------------------------------------------------------------------------
# C3, C4 and C7(h). The second look
# --------------------------------------------------------------------------

def test_a_plugin_seen_just_before_another_second_look_is_rebooked(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 87d4ebf: A first seen stopped; B first seen 80 s later, just before
    A's second look. B was not looked at again until the next full check, and the
    second look said A 'is running again, so it was not restarted' just after
    restarting it. B is restarted 90 s after it was first seen, never sooner than
    60 s (the confirmation the second look must keep)."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    fake_monotonic(plugin_mod, monkeypatch, clock)
    dev2, w2 = add_second(indigo_mod, clock)

    def speak(t):
        dev.lastSuccessfulComm = dev2.lastSuccessfulComm = t
    walk(plugin, clock, T0, T0 + timedelta(minutes=20), on_tick=speak)
    w.running = False
    t1 = T0 + timedelta(minutes=30)
    clock.now = t1
    plugin._run_plugin_watchdog()                        # A first seen; look at +90 s
    w2.running = False
    b_seen = t1 + timedelta(seconds=80)
    clock.now = b_seen
    plugin.menuRunWatchdogNow()                          # A restarted; B first seen
    assert len(w.times) == 1

    def sleep(seconds):
        clock.now += timedelta(seconds=seconds)
    monkeypatch.setattr(plugin, "sleep", sleep)
    plugin._wait_for_next_cycle()
    assert len(w2.times) == 1, "B left to the next full check"
    assert timedelta(seconds=60) <= w2.times[0] - b_seen <= timedelta(seconds=120)
    lines = [m for m, _ in indigo_mod.server.lines]
    assert not any("running again" in m for m in lines), lines


def test_a_restart_forgets_the_sighting_before_it(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 87d4ebf: with a five-minute cooldown (under the ten-minute scan), a
    plugin restarted at the second look that stops again was restarted at the next
    full check on a single sighting, from the sighting before the restart."""
    policy = {"stale_minutes": 60, "cooldown_minutes": 5, "max_per_day": 3,
              "enabled": True}
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, policy=policy)
    fake_monotonic(plugin_mod, monkeypatch, clock)
    out_of_grace(plugin, clock)
    w.running = False
    t1 = T0 + timedelta(minutes=30)
    clock.now = t1
    plugin._run_plugin_watchdog()

    def sleep(seconds):
        clock.now += timedelta(seconds=seconds)
        if w.times:
            w.running = False                            # stops again at once
    monkeypatch.setattr(plugin, "sleep", sleep)
    plugin._wait_for_next_cycle()
    assert len(w.times) == 1
    clock.now = t1 + timedelta(minutes=10)
    plugin._run_plugin_watchdog()
    assert len(w.times) == 1, "restarted on one sighting"
    assert PID in plugin._not_running_seen


# --------------------------------------------------------------------------
# C6. The first sighting says what will happen
# --------------------------------------------------------------------------

def test_the_first_sighting_says_what_will_happen(plugin_mod, indigo_mod, plugin,
                                                   monkeypatch):
    """Fails on 87d4ebf: 'restarted in a minute and a half' even when the cooldown
    or the day's limit would hold the restart back."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    now = datetime(2026, 12, 5, 14, 0)
    policy = {"cooldown_minutes": 30, "max_per_day": 3}
    plugin.restart_state[PID] = {"last_restart": (now - timedelta(minutes=5)).isoformat(),
                                 "restarts_today": 1}
    words = plugin._crash_plan_words(PID, policy, now)
    assert "minute and a half" not in words and "2:25pm" in words, words
    plugin.restart_state[PID] = {"last_restart": (now - timedelta(hours=2)).isoformat(),
                                 "restarts_today": 3}
    words = plugin._crash_plan_words(PID, policy, now)
    assert "not restarted again before tomorrow" in words, words
    plugin.restart_state[PID] = {}
    assert "in a minute and a half" in plugin._crash_plan_words(PID, policy, now)
    for text in (plugin._crash_plan_words(PID, {"max_per_day": 0}, now),
                 plugin._crash_plan_words(PID, policy, now)):
        assert text.isascii() and "|" not in text and "=" not in text


def test_the_first_sighting_log_line_uses_the_plan(plugin_mod, indigo_mod, plugin,
                                                   monkeypatch):
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    out_of_grace(plugin, clock)
    clock.now = T0 + timedelta(minutes=30)
    plugin.restart_state[PID] = {"last_restart": (clock.now - timedelta(minutes=5)).isoformat(),
                                 "restarts_today": 1, "day": "2026-12-04"}
    w.running = False
    plugin._run_plugin_watchdog()
    line = [m for m, _ in indigo_mod.server.lines if "is not running" in m][-1]
    assert "waits for the cooldown" in line, line


# --------------------------------------------------------------------------
# C7. Tests for the audit's surviving mutations
# --------------------------------------------------------------------------

def _seen_then_wait(plugin_mod, indigo_mod, plugin, monkeypatch, between=None):
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    fake_monotonic(plugin_mod, monkeypatch, clock)
    out_of_grace(plugin, clock)
    w.running = False
    clock.now = T0 + timedelta(minutes=30)
    plugin._run_plugin_watchdog()
    assert PID in plugin._not_running_seen
    slept = []

    def sleep(seconds):
        clock.now += timedelta(seconds=seconds)
        slept.append(seconds)
        if between:
            between(clock, dev, w)
    monkeypatch.setattr(plugin, "sleep", sleep)
    plugin._wait_for_next_cycle()
    return w


def test_the_second_look_acts_on_crashes_only(plugin_mod, indigo_mod, plugin, monkeypatch):
    """Mutation: the second look judging silence. Running again but quiet past its
    limit, it waits for the next full check."""
    def back_but_quiet(clock, dev, w):
        w.running = True
        dev.lastSuccessfulComm = clock.now - timedelta(hours=3)
    w = _seen_then_wait(plugin_mod, indigo_mod, plugin, monkeypatch, back_but_quiet)
    assert not w.times


def test_the_second_look_does_nothing_with_the_watchdog_off(
        plugin_mod, indigo_mod, plugin, monkeypatch):
    """Mutation: the second look running with the watchdog switched off."""
    def off(clock, dev, w):
        plugin.watchdog_enabled = False
    w = _seen_then_wait(plugin_mod, indigo_mod, plugin, monkeypatch, off)
    assert not w.times


def test_the_second_look_leaves_an_excluded_plugin_alone(
        plugin_mod, indigo_mod, plugin, monkeypatch):
    """Mutation: the second look acting on a plugin excluded since the first."""
    def exclude(clock, dev, w):
        plugin.watchdog_exclude = set(plugin.watchdog_exclude) | {PID}
    w = _seen_then_wait(plugin_mod, indigo_mod, plugin, monkeypatch, exclude)
    assert not w.times
    assert PID not in plugin._not_running_seen


def test_the_lock_is_free_while_the_wait_sleeps(plugin_mod, indigo_mod, plugin, monkeypatch):
    """Mutation: the lock held across the sleep, which keeps a menu item waiting."""
    free = []

    def probe(clock, dev, w):
        got = []

        def other_thread():
            lock = plugin._state_lock()
            ok = lock.acquire(blocking=False)
            if ok:
                lock.release()
            got.append(ok)
        t = threading.Thread(target=other_thread)
        t.start()
        t.join()
        free.append(bool(got and got[0]))
    _seen_then_wait(plugin_mod, indigo_mod, plugin, monkeypatch, probe)
    assert free and all(free), free


def test_hearing_from_a_device_clears_the_escalation(plugin_mod, plugin):
    """Mutation: the escalation flag kept when the plugin is heard from, which
    silenced the high-priority message for its next failure."""
    plugin._load_watchdog_config()
    issued = datetime(2026, 12, 5, 1, 0)
    plugin.restart_state[PID] = {"last_issued": issued.isoformat(), "quiet_run": 3,
                                 "quiet_escalated": issued.isoformat(),
                                 "quiet_told_at": issued.isoformat()}
    dev = FakeDevice(1, "Watched Device", PID)
    dev.lastSuccessfulComm = issued + timedelta(minutes=40)
    plugin._review_quiet_latch(PID, [dev], issued + timedelta(minutes=50))
    rec = plugin.restart_state[PID]
    assert "quiet_escalated" not in rec and "quiet_told_at" not in rec, rec


def test_a_crash_restart_clears_the_escalation(plugin_mod, indigo_mod, plugin, pushover,
                                                monkeypatch):
    """Mutation: the escalation flag kept across a restart for a crash."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    now = datetime(2026, 12, 5, 14, 0)
    clock.now = now
    plugin.restart_state[PID] = {"last_restart": (now - timedelta(hours=2)).isoformat(),
                                 "restarts_today": 1, "day": "2026-12-05", "quiet_run": 3,
                                 "quiet_escalated": (now - timedelta(hours=3)).isoformat()}
    plugin._maybe_restart_plugin(PID, {"max_per_day": 3}, "crashed", "stopped", now)
    assert len(w.times) == 1
    rec = plugin.restart_state[PID]
    assert "quiet_escalated" not in rec and rec["quiet_run"] == 0, rec
