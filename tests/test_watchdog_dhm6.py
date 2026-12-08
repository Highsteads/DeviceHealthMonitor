#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_dhm6.py
# Description: 2.17.2 after its audit (batch DHM6). The carried silence is measured
#              against the one before it only, and never counted as more than a
#              day: as first written it kept the longest silence in the chain with
#              no ceiling, so one long outage that ended by itself let a death soon
#              after go unreported for days. One test per audit row, and tests for
#              the three mutations the audit found surviving.
# Author:      CliveS & Claude Opus 5.5
# Date:        08-12-2026
# Version:     1.0

from datetime import datetime, timedelta

from conftest import FakeDevice
from test_watchdog_dhm5 import PID, T0, setup, timed_pushover, walk

# A relapse is paged within this long of the death: the carried silence is counted
# as at most a day, plus a quarter, then the restarts up to the cap. The exact
# figure moves with the hour of the death against midnight (29 to 32 hours here).
PAGED_WITHIN = timedelta(hours=33)


def _first_high_after(pushover, times, death):
    return [at for at, (_, p) in zip(times, pushover.sent)
            if at >= death and str(p.get("msgPriority")) == "1"]


# --------------------------------------------------------------------------
# The audit's four rows: a death soon after one long silence
# --------------------------------------------------------------------------

def _outage_then_death(plugin_mod, indigo_mod, plugin, pushover, monkeypatch, hours):
    """A chatty plugin (no limit of its own) out for `hours`, back by itself, then
    dead for good three hours later."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True)
    times = timed_pushover(pushover, clock)
    o0 = T0 + timedelta(minutes=30)
    o1 = o0 + timedelta(hours=hours)
    death = o1 + timedelta(hours=3)

    def plugin_tick(t):
        if not (o0 <= t < o1) and t < death:
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    walk(plugin, clock, T0, death + timedelta(days=2), on_tick=plugin_tick)
    return _first_high_after(pushover, times, death), death


def test_a_death_three_hours_after_a_three_day_outage_is_paged_within_a_day_or_so(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on f4a0f65: paged 90 hours after the death (2.15.2: 7, 2.17.1: 13.5)."""
    high, death = _outage_then_death(plugin_mod, indigo_mod, plugin, pushover,
                                     monkeypatch, 72)
    assert high and high[0] - death <= PAGED_WITHIN, (high[:1], death)


def test_a_death_three_hours_after_a_week_long_outage_is_paged_within_a_day_or_so(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on f4a0f65: paged 210 hours after the death."""
    high, death = _outage_then_death(plugin_mod, indigo_mod, plugin, pushover,
                                     monkeypatch, 168)
    assert high and high[0] - death <= PAGED_WITHIN, (high[:1], death)


def _daily_with_one_long_silence(plugin_mod, indigo_mod, plugin, pushover, monkeypatch,
                                 hours):
    """Speaks 7am to 3pm each day; one silence of `hours` from 3pm on day three,
    ended by itself; dead for good at 3pm five days after it ended."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch, start_write=True)
    times = timed_pushover(pushover, clock)
    hs = T0 + timedelta(days=3)
    he = hs + timedelta(hours=hours)
    death = he.replace(hour=15, minute=0) + timedelta(days=5)
    if death <= he:
        death += timedelta(days=1)

    def plugin_tick(t):
        if 7 <= t.hour < 15 and not (hs <= t < he) and t < death:
            dev.lastSuccessfulComm = t - timedelta(seconds=20)

    walk(plugin, clock, T0, death + timedelta(days=2), on_tick=plugin_tick)
    return _first_high_after(pushover, times, death), death


def test_a_daily_quiet_plugin_after_a_three_day_silence_is_paged_when_it_dies(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on f4a0f65: the 72-hour silence set the measure for every nightly quiet
    after it, and the death five days later was paged after 111 hours."""
    high, death = _daily_with_one_long_silence(plugin_mod, indigo_mod, plugin, pushover,
                                               monkeypatch, 72)
    assert high and high[0] - death <= PAGED_WITHIN, (high[:1], death)


def test_a_daily_quiet_plugin_after_a_week_long_silence_is_paged_when_it_dies(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Fails on f4a0f65: paged 231 hours after the death."""
    high, death = _daily_with_one_long_silence(plugin_mod, indigo_mod, plugin, pushover,
                                               monkeypatch, 168)
    assert high and high[0] - death <= PAGED_WITHIN, (high[:1], death)


# --------------------------------------------------------------------------
# The length kept: this silence's, at most a day
# --------------------------------------------------------------------------

def test_the_carried_length_is_the_last_silence_and_at_most_a_day(plugin_mod, plugin):
    """Fails on f4a0f65, which kept the longest silence in the chain, uncapped."""
    plugin._load_watchdog_config()
    end = datetime(2026, 12, 5, 7, 0)
    rec = {"quiet_run": 2, "quiet_from": (end - timedelta(hours=72)).isoformat()}
    assert plugin._carry_quiet_run(PID, rec, end) == 4320.0
    assert rec["quiet_carry_len"] == plugin_mod.QUIET_CARRY_MAX_MIN == 1440
    # A 16-hour silence starting soon after: added to the carry, and its own length
    # is the measure from now on, not the 72 hours before it.
    nxt_end = end + timedelta(hours=24)
    rec.update({"quiet_run": 1, "quiet_from": (nxt_end - timedelta(hours=16)).isoformat()})
    assert plugin._carry_quiet_run(PID, rec, nxt_end) == 960.0
    assert rec["quiet_carry"] == 3 and rec["quiet_carry_len"] == 960.0, rec


# --------------------------------------------------------------------------
# The three surviving mutations
# --------------------------------------------------------------------------

def test_a_tuned_limit_added_after_the_carry_formed_stops_it(plugin_mod, plugin):
    """Mutation (a): the tuned-limit check in _quiet_carry removed. It is not
    redundant with the one in _carry_quiet_run: watchdog_plugins.json is re-read
    every cycle, so a limit can be given to a plugin that already holds a carry."""
    plugin._load_watchdog_config()
    end = datetime(2026, 12, 5, 7, 0)
    start = end + timedelta(hours=8)
    rec = {"quiet_carry": 4, "quiet_carry_len": 960.0, "quiet_carry_at": end.isoformat(),
           "quiet_from": start.isoformat()}
    now = start + timedelta(hours=2)
    assert plugin._quiet_carry(PID, rec, now) == 4
    plugin.watchdog_overrides[PID] = {"stale_minutes": 600}
    assert plugin._quiet_carry(PID, rec, now) == 0


def test_a_crash_restart_forgets_where_the_silence_began_and_the_carried_latch(
        plugin_mod, indigo_mod, plugin, pushover, monkeypatch):
    """Mutation (b): a restart for a crash keeping quiet_from and quiet_latch_carry.
    Kept, a later silence would be carried from a start that was not its own."""
    clock, dev, w = setup(plugin_mod, indigo_mod, plugin, monkeypatch)
    now = datetime(2026, 12, 5, 14, 0)
    clock.now = now
    plugin.restart_state[PID] = {"last_restart": (now - timedelta(hours=2)).isoformat(),
                                 "restarts_today": 1, "day": "2026-12-05", "quiet_run": 1,
                                 "quiet_from": (now - timedelta(hours=20)).isoformat(),
                                 "quiet_latch_carry": True}
    plugin._maybe_restart_plugin(PID, {"max_per_day": 3}, "crashed", "stopped", now)
    assert len(w.times) == 1
    rec = plugin.restart_state[PID]
    assert "quiet_from" not in rec and "quiet_latch_carry" not in rec, rec


def test_the_release_drops_the_old_carry(plugin_mod, plugin):
    """Mutation (c): the release (quiet longer than the carried silence) keeping the
    old carry. Kept, the plugin's next speech would add the old restarts to the new
    failure's, as if it were still the usual quiet."""
    plugin._load_watchdog_config()
    end = datetime(2026, 12, 5, 7, 0)
    start = end + timedelta(hours=8)
    issued = start + timedelta(hours=10)
    now = start + timedelta(hours=21)            # past 16 h plus a quarter
    plugin.restart_state[PID] = {
        "quiet_carry": 4, "quiet_carry_len": 960.0, "quiet_carry_at": end.isoformat(),
        "quiet_from": start.isoformat(), "quiet_run": 2,
        "quiet_latch": issued.isoformat(), "quiet_latch_carry": True,
        "quiet_retry_at": (issued + timedelta(days=1)).isoformat(),
        "last_issued": issued.isoformat()}
    dev = FakeDevice(1, "Watched Device", PID)
    dev.lastSuccessfulComm = issued
    assert plugin._quiet_latch_holds(PID, {"max_per_day": 3}, [dev], now) is False
    rec = plugin.restart_state[PID]
    for key in ("quiet_carry", "quiet_carry_len", "quiet_carry_at", "quiet_latch_carry"):
        assert key not in rec, (key, rec)
    # It then speaks by itself: the carry it forms holds this silence's restarts only.
    dev.lastSuccessfulComm = now + timedelta(hours=1)
    plugin._review_quiet_latch(PID, [dev], now + timedelta(hours=1, minutes=5))
    assert rec["quiet_carry"] == 2, rec
