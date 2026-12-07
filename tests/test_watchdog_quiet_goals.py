#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_quiet_goals.py
# Description: 2.17.0. The goals of the quiet latch, walked over days and weeks, from
#              the 2.16.0 audit's scenarios. A plugin quiet by design costs at most one
#              silence restart a day and one message a week. A truly dead plugin is
#              still restarted at least once a day (DHM3: the cap on the first day,
#              as 2.15.2, then once a day). 2.16.0 failed the second: its latch
#              never lapsed, so a poller that does not reconnect by itself stayed dead
#              for 30 days. A plugin whose devices speak every two hours no longer
#              costs about 24 restarts and 8 pages a week: its limit stretches from its
#              own recent quiet spells, and the stretch expires with them.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from collections import Counter
from datetime import datetime, timedelta

from conftest import FakeDevice

PID   = "com.example.poller"
LABEL = "Poller"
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


class Poller:
    """Polls its device every check while connected. Connects only at start, and
    only if the upstream is up then: no retry, the kind a watchdog exists for."""
    pluginDisplayName = LABEL

    def __init__(self, dev, clock, upstream, self_recover=False, start_write=False):
        self.dev, self.clock, self.upstream = dev, clock, upstream
        self.connected     = True
        self.restart_times = []
        self.self_recover  = self_recover
        self.start_write   = start_write

    @property
    def restarts(self):
        return len(self.restart_times)

    def isInstalled(self):
        return True

    def isEnabled(self):
        return True

    def isRunning(self):
        return True

    def restart(self, waitUntilDone=True):
        self.restart_times.append(self.clock.now)
        self.connected = self.upstream(self.clock.now)
        if self.start_write:
            self.dev.lastSuccessfulComm = self.clock.now + timedelta(seconds=30)

    def tick(self, t):
        up = self.upstream(t)
        if not up:
            self.connected = False
        elif self.self_recover:
            self.connected = True
        if self.connected and up:
            self.dev.lastSuccessfulComm = t - timedelta(seconds=20)


def setup(plugin_mod, indigo_mod, plugin, monkeypatch, upstream, policy, **kw):
    clock = FrozenClock(plugin_mod, monkeypatch, T0)
    dev = FakeDevice(1, "Polled", PID)
    dev.lastSuccessfulComm = T0
    indigo_mod.devices[1] = dev
    w = Poller(dev, clock, upstream, **kw)
    indigo_mod.server.plugins[PID] = w
    plugin.watchdog_enabled = True
    plugin.watchdog_dry_run = False
    plugin._load_watchdog_config()
    if policy:
        plugin.watchdog_overrides[PID] = dict(policy)
    return clock, dev, w


def walk(plugin, clock, w, start, end, step=10):
    t = start
    while t <= end:
        clock.now = t
        w.tick(t)
        plugin._run_plugin_watchdog()
        t += timedelta(minutes=step)


def per_day(times):
    return Counter((t - T0).days for t in times)


def titles(pushover):
    return Counter(p["msgTitle"] for _, p in pushover.sent)


OUT_START, OUT_END = T0 + timedelta(minutes=30), T0 + timedelta(hours=3)


def outage(t):
    return not (OUT_START <= t < OUT_END)


def test_a_poller_left_down_by_an_outage_is_back_within_a_day(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 2.16.0: latched during the outage, never restarted again, dead for 30
    days. 2.15.2 recovered it at the next midnight."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, outage, SIGEN)
    walk(plugin, clock, w, T0, T0 + timedelta(days=30))
    assert w.connected, "still dead after 30 days"
    assert (clock.now - dev.lastSuccessfulComm) < timedelta(minutes=30)
    back = [t for t in w.restart_times if t >= OUT_END]
    assert back and back[0] - OUT_END <= timedelta(hours=24), w.restart_times
    assert w.restarts <= 8


def test_the_same_poller_under_the_discovered_default(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, outage, None)
    walk(plugin, clock, w, T0, T0 + timedelta(days=30))
    assert w.connected
    back = [t for t in w.restart_times if t >= OUT_END]
    assert back and back[0] - OUT_END <= timedelta(hours=24), w.restart_times


def test_a_poller_that_comes_back_by_itself_costs_no_more_than_2_15_2(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """A 2.5-hour outage it rides out by itself. 2.15.2 restarted it up to the cap
    and paged 'needs attention'. DHM3 does the same restarts, says 'did not help' in
    place of that page, and forgets it all the moment the plugin is heard from."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, outage, SIGEN,
                          self_recover=True)
    walk(plugin, clock, w, T0, T0 + timedelta(days=3))
    assert w.connected
    assert w.restarts <= SIGEN["max_per_day"]
    assert all(OUT_START <= t < OUT_END for t in w.restart_times)
    t = titles(pushover)
    assert t[f"Restarting {LABEL} did not help"] <= 1
    assert not [x for x in t if "needs attention" in x]
    assert not plugin.restart_state[PID].get("quiet_told_at"), "cleared once heard from"


def test_a_truly_dead_plugin_is_still_restarted_every_day(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """The upstream goes for good. The first day is 2.15.2's: a restart at each
    cooldown up to the cap. After that one restart a day, logged only, and the
    'did not help' message at most once a week."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch,
                          lambda t: t < T0 + timedelta(minutes=30), None)
    walk(plugin, clock, w, T0, T0 + timedelta(days=30))
    by_date = Counter(t.date() for t in w.restart_times)
    dates = sorted(by_date)
    assert by_date[T0.date()] == 3                      # the cap, as in 2.15.2
    assert all(by_date[d] == 1 for d in dates[1:]), sorted(by_date.items())
    assert len(dates) == 31, "at least one restart every day"
    t = titles(pushover)
    assert t[f"{LABEL} was restarted"] == 3
    assert 4 <= t[f"Restarting {LABEL} did not help"] <= 5   # once a week
    assert not [x for x in t if "needs attention" in x]


def test_a_plugin_whose_devices_speak_every_two_hours(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on 2.15.2: about 24 restarts and 8 'needs attention' pages in a week.
    DHM3: the first day's cap of restarts, then its own quiet spells, which no
    restart of ours ended, stretch its limit and it is left alone."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, lambda t: True, None,
                          start_write=True)
    t = T0
    while t <= T0 + timedelta(days=7):
        clock.now = t
        if (t - T0).total_seconds() % 7200 == 0:
            dev.lastSuccessfulComm = t - timedelta(seconds=30)
        plugin._run_plugin_watchdog()
        t += timedelta(minutes=10)
    assert w.restarts <= 3
    assert all(r.date() == T0.date() for r in w.restart_times)
    assert sum(titles(pushover).values()) <= 4
    assert plugin.restart_state[PID].get("quiet_spells"), "the spells are learned"


def test_the_stretch_expires_when_the_spells_stop(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """A limit that expires, not an exemption: a week after the last long quiet spell
    the plugin is judged on its plain limit again."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, lambda t: True, None)
    now = T0 + timedelta(days=10)
    spells = [[(now - timedelta(days=8, hours=h)).isoformat(), 200.0] for h in (1, 2)]
    plugin.restart_state[PID] = {"quiet_spells": spells}
    assert plugin._learned_limit(PID, 60.0, now) is None
    recent = [[(now - timedelta(hours=h)).isoformat(), 200.0] for h in (1, 30)]
    plugin.restart_state[PID] = {"quiet_spells": recent}
    assert plugin._learned_limit(PID, 60.0, now) == 250.0


def test_learned_quiet_limit(plugin_mod):
    f, now = plugin_mod.learned_quiet_limit, datetime(2026, 12, 7, 12, 0)

    def ago(h, m):
        return [(now - timedelta(hours=h)).isoformat(), m]

    assert f([], 60, now) is None
    assert f(None, 60, now) is None
    assert f([ago(2, 100)], 60, now) == 125.0                # one spell, a day only
    assert f([ago(30, 100)], 60, now) is None                # one spell, older than a day
    assert f([ago(30, 100), ago(50, 90)], 60, now) == 112.5  # the second-longest of a week
    assert f([ago(2, 5000)], 60, now) == plugin_mod.LEARN_CAP_MIN
    assert f([ago(2, 40)], 60, now) is None                  # never shrinks the limit
    assert f([["junk", 100], ago(2, "x"), 7], 60, now) is None
