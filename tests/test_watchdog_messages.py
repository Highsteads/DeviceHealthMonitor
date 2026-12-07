#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_messages.py
# Description: 2.16.0. What the plugin watchdog sends to the phone is plain English,
#              to the same rules as the device alerts (test_plain_alerts.py): the
#              answer in the title, sentences with full stops, counts as words with
#              the right singular or plural, no '|' or '=', ASCII, under 1024
#              characters. Until 2.16.0 a restart read "wedged: newest of 1 device(s)
#              last comm 70m ago (threshold 60m)". Also: a message Pushover could not
#              take is kept and sent at a later check (F55).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from datetime import datetime, timedelta

import pytest

from test_plain_alerts import assert_plain

PID   = "com.example.watched"
LABEL = "Z-Wave Lock"
NOW   = datetime(2026, 12, 6, 2, 34)
KINDS = ("restarted", "dry_run", "failed", "needs_attention", "dry_needs_attention",
         "report_only", "did_not_help")


def wedged(plugin_mod, devices=1, age=70.0, limit=60.0):
    r = plugin_mod.Reason("raw", "has gone quiet")
    r.age_min, r.stale_min, r.devices = age, limit, devices
    return r


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("verdict", ("wedged", "crashed"))
@pytest.mark.parametrize("count, devices", ((1, 1), (3, 4)))
def test_every_watchdog_message_is_plain(plugin_mod, kind, verdict, count, devices):
    reason = (wedged(plugin_mod, devices) if verdict == "wedged"
              else plugin_mod.Reason("enabled but not running", "has stopped running"))
    title, body = plugin_mod.watchdog_text(
        kind, LABEL, verdict, reason, NOW, count=count, cap=3,
        error=RuntimeError("plugin host refused: code=7 | (busy)"),
        restarted_at=NOW - timedelta(hours=1))
    assert_plain(body)
    for marker in ("|", "=", "#", "(s)", "wedged", "crashed", "threshold"):
        assert marker not in title and marker not in body, (marker, title, body)
    assert title.isascii() and LABEL in title
    assert len(body) <= 1024


def test_the_restart_message_explains_the_numbers(plugin_mod):
    title, body = plugin_mod.watchdog_text("restarted", LABEL, "wedged", wedged(plugin_mod),
                                           NOW, count=2, cap=3)
    assert title == "Z-Wave Lock was restarted"
    assert body == ("Device Health Monitor restarted Z-Wave Lock at 2:34am because its one "
                    "device had not been heard from for over an hour, and it is allowed an "
                    "hour of quiet.\nThat is the second restart today, out of three allowed.")


def test_several_devices_read_as_a_count(plugin_mod):
    _, body = plugin_mod.watchdog_text("restarted", LABEL, "wedged",
                                       wedged(plugin_mod, devices=4, age=20, limit=15),
                                       NOW, count=1, cap=3)
    assert "none of its four devices had been heard from for 20 minutes" in body
    assert "allowed 15 minutes of quiet" in body


def test_needs_attention_singular_and_plural(plugin_mod):
    _, one = plugin_mod.watchdog_text("needs_attention", LABEL, "crashed", "x", NOW, count=1, cap=1)
    _, three = plugin_mod.watchdog_text("needs_attention", LABEL, "crashed", "x", NOW, count=3, cap=3)
    assert "One restart today has not put it right" in one
    assert "Three restarts today have not put it right" in three


def test_a_bare_reason_still_makes_a_sentence(plugin_mod):
    """Older callers hand over a plain string; it must not leak to the phone."""
    _, body = plugin_mod.watchdog_text("restarted", LABEL, "wedged", "quiet", NOW, count=1, cap=3)
    assert "because it had gone quiet." in body
    assert "quiet." in body and "quiet\n" not in body


def test_the_restart_error_is_quoted_and_cleaned(plugin_mod):
    _, body = plugin_mod.watchdog_text("failed", LABEL, "crashed", "x", NOW, count=1, cap=3,
                                       error=RuntimeError("a=b | c (d)\nnext"))
    assert 'said "a b c d next".' in body


def test_an_unknown_kind_is_refused(plugin_mod):
    with pytest.raises(ValueError):
        plugin_mod.watchdog_text("nonsense", LABEL)


# --------------------------------------------------------------------------
# The messages the restart path really sends
# --------------------------------------------------------------------------

class Watched:
    pluginDisplayName = LABEL

    def __init__(self, raises=None):
        self.raises, self.restarts = raises, 0

    def restart(self, waitUntilDone=True):
        if self.raises:
            raise self.raises
        self.restarts += 1


POLICY = {"stale_minutes": 60, "cooldown_minutes": 30, "max_per_day": 2, "enabled": True}


def check(plugin, plugin_mod, when, verdict="wedged"):
    plugin._roll_restart_day(when)
    plugin._maybe_restart_plugin(PID, POLICY, verdict, wedged(plugin_mod), when)


@pytest.mark.parametrize("dry", (False, True))
def test_what_the_restart_path_sends_is_plain(plugin_mod, indigo_mod, plugin, pushover, dry):
    indigo_mod.server.plugins[PID] = Watched()
    plugin.watchdog_dry_run = dry
    for i in range(4):
        check(plugin, plugin_mod, NOW + timedelta(minutes=40 * i))
    assert len(pushover.sent) == 3                     # two restarts and the daily limit
    for _, props in pushover.sent:
        assert_plain(props["msgBody"])
        assert "|" not in props["msgTitle"] and "#" not in props["msgTitle"]


def test_a_failed_restart_message_is_plain(plugin_mod, indigo_mod, plugin, pushover):
    indigo_mod.server.plugins[PID] = Watched(raises=RuntimeError("host said no"))
    plugin.watchdog_dry_run = False
    check(plugin, plugin_mod, NOW)
    (props,) = [p for _, p in pushover.sent]
    assert props["msgTitle"] == "Z-Wave Lock could not be restarted"
    assert props["msgPriority"] == "1"
    assert_plain(props["msgBody"])


def test_the_raw_reason_stays_in_the_event_log(plugin_mod, indigo_mod, plugin, pushover):
    indigo_mod.server.plugins[PID] = Watched()
    plugin.watchdog_dry_run = False
    reason = plugin_mod.Reason("newest of 1 device last comm 70m ago (threshold 60m)",
                               "has gone quiet")
    plugin._maybe_restart_plugin(PID, POLICY, "wedged", reason, NOW)
    lines = [m for m, _ in indigo_mod.server.lines]
    assert any("last comm 70m ago (threshold 60m)" in m for m in lines)


# --------------------------------------------------------------------------
# F55: a message Pushover could not take is kept and sent later
# --------------------------------------------------------------------------

@pytest.mark.parametrize("kind, raises, dry", (
    ("was restarted", None, False),
    ("could not be restarted", RuntimeError("no"), False),
    ("would have been restarted", None, True),
))
def test_an_undelivered_watchdog_message_is_sent_at_a_later_check(
        plugin_mod, indigo_mod, plugin, pushover, prefs, kind, raises, dry):
    indigo_mod.server.plugins[PID] = Watched(raises=raises)
    plugin.watchdog_dry_run = dry
    pushover.raises = True
    check(plugin, plugin_mod, NOW)
    assert pushover.sent == []
    assert plugin.restart_state[PID]["unsent"]
    plugin._persist_watchdog_state()
    # Survives a restart of this plugin.
    fresh = plugin_mod.Plugin(plugin.pluginId, "Device Health Monitor", "2.16.0", prefs)
    pushover.raises = False
    fresh._flush_watchdog_outbox(NOW + timedelta(minutes=10))
    (props,) = [p for _, p in pushover.sent]
    assert kind in props["msgTitle"]
    assert "Sent late, because Pushover could not be reached at 2:34am today." in props["msgBody"]
    assert_plain(props["msgBody"])
    assert not fresh.restart_state[PID].get("unsent")
    fresh._flush_watchdog_outbox(NOW + timedelta(minutes=20))
    assert len(pushover.sent) == 1, "sent once, not at every check"


def test_the_outbox_is_bounded(plugin_mod, indigo_mod, plugin, pushover):
    indigo_mod.server.plugins[PID] = Watched()
    pushover.raises = True
    rec = plugin._restart_record(PID, NOW)
    for i in range(12):
        plugin._watchdog_send(rec, f"t{i}", "Body.", "0", NOW)
    assert [m["title"] for m in rec["unsent"]] == [f"t{i}" for i in range(7, 12)]


def test_the_outbox_waits_while_pushover_is_still_down(plugin_mod, indigo_mod, plugin, pushover):
    rec = plugin._restart_record(PID, NOW)
    pushover.raises = True
    plugin._watchdog_send(rec, "a", "Body.", "0", NOW)
    plugin._watchdog_send(rec, "b", "Body.", "0", NOW)
    plugin._flush_watchdog_outbox(NOW)
    assert len(rec["unsent"]) == 2
    pushover.raises = False
    plugin._flush_watchdog_outbox(NOW)
    assert [p["msgTitle"] for _, p in pushover.sent] == ["a", "b"]
