#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_battery.py
# Description: Battery tracking (2.18.0): reading a level, judging it, spotting a changed
#              battery, the cell-type library, the report and the optional message.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        10-12-2026
# Version:     1.0
#
# FIXTURE SOURCES. The library rows in LIB below are copied in shape from the Battery
# Notes library (https://github.com/andrew-codechimp/HA-Battery-Notes, library/library.json,
# commit 4770dd3, MIT): fields manufacturer, model, battery_type, battery_quantity and
# model_match_method are that project's documented schema (docs/library.md). The two
# real-model assertions at the end read the bundled library itself. The valve flag
# (trvBatteryWarn) and the z2m globalProps (vendor, model, SupportsBatteryLevel) are the
# shapes read from the live house on 10-Dec-2026.

import json
import os
import pytest
import sys
from datetime import datetime, timedelta


from conftest import SERVER_PLUGIN, FakeDevice, Z2M_PLUGIN_ID

sys.path.insert(0, SERVER_PLUGIN)
import battery_logic as bl  # noqa: E402

NOW = datetime(2026, 12, 10, 10, 0, 0)

LIB = {"version": 1, "devices": [
    {"manufacturer": "Aqara", "model": "MCCGQ14LM", "battery_type": "CR1632"},
    {"manufacturer": "Acme", "model": "Twin", "battery_type": "AAA", "battery_quantity": 2},
    {"manufacturer": "Acme", "model": "Split", "battery_type": "AA"},
    {"manufacturer": "Other", "model": "Split", "battery_type": "CR2032"},
    {"manufacturer": "Apple", "model": "iPhone", "battery_type": "Rechargeable",
     "model_match_method": "startswith"},
    {"manufacturer": "Odd", "model": "Variant", "battery_type": "MANUAL"},
]}
IDX = bl.build_library(LIB)


# ---------------------------------------------------------------- reading a level

def test_valid_level_rejects_zero_bool_and_junk():
    assert bl.valid_level(50) == 50
    assert bl.valid_level("73") == 73
    for bad in (0, 101, True, False, None, "", "x", float("nan"), float("inf")):
        assert bl.valid_level(bad) is None


def test_raw_level_falls_back_to_battery_state_only_when_supported():
    dev = FakeDevice(1, "A", Z2M_PLUGIN_ID, states={"battery": 64},
                     global_props={"SupportsBatteryLevel": True})
    assert bl.raw_level(dev) == 64
    plain = FakeDevice(2, "B", Z2M_PLUGIN_ID, states={"battery": 64})
    assert bl.raw_level(plain) is None
    native = FakeDevice(3, "C", Z2M_PLUGIN_ID, battery=40, states={"battery": 64})
    assert bl.raw_level(native) == 40


def test_judge_valve_uses_flag_and_ignores_level():
    assert bl.judge(50, "ok", 30) == "ok"
    assert bl.judge(10, "ok", 30) == "ok"
    assert bl.judge(100, "low", 30) == "low"
    assert bl.judge(None, "unknown", 30) == "none"


def test_judge_level_edges():
    assert bl.judge(30, None, 30) == "low"
    assert bl.judge(31, None, 30) == "ok"
    assert bl.judge(None, None, 30) == "none"


# ---------------------------------------------------------------- changed battery

def test_replacement_detected_on_big_rise():
    rec, _ = bl.update_record(None, 12, NOW)
    rec, changed = bl.update_record(rec, 100, NOW + timedelta(hours=1))
    assert changed and rec["replaced"].startswith("2026-12-10")


def test_small_rise_or_low_top_is_not_a_replacement():
    rec, _ = bl.update_record(None, 50, NOW)
    rec, changed = bl.update_record(rec, 60, NOW)
    assert not changed and "replaced" not in rec
    rec, _ = bl.update_record(None, 10, NOW)
    rec, changed = bl.update_record(rec, 40, NOW)          # +30 but ends under 70
    assert not changed


def test_first_reading_is_never_a_replacement():
    rec, changed = bl.update_record(None, 100, NOW)
    assert not changed and rec["level"] == 100


def test_level_at_moves_only_when_level_changes():
    rec, _ = bl.update_record(None, 80, NOW)
    first = rec["level_at"]
    rec, _ = bl.update_record(rec, 80, NOW + timedelta(hours=3))
    assert rec["level_at"] == first


# ---------------------------------------------------------------- the library

def test_lookup_exact_with_count_and_maker():
    assert bl.lookup_battery(IDX, "Aqara", "mccgq14lm") == ("CR1632", 1)
    assert bl.lookup_battery(IDX, "Acme", "Twin") == ("AAA", 2)


def test_lookup_conflict_settled_by_maker_else_unknown():
    assert bl.lookup_battery(IDX, "Other", "Split") == ("CR2032", 1)
    assert bl.lookup_battery(IDX, "", "Split") is None      # two answers, no maker


def test_lookup_pattern_manual_and_unknown():
    assert bl.lookup_battery(IDX, "Apple", "iPhone15,2") == ("Rechargeable", 1)
    assert bl.lookup_battery(IDX, "Odd", "Variant") is None
    assert bl.lookup_battery(IDX, "x", "nothing") is None
    assert bl.lookup_battery(IDX, "x", "") is None


def test_bundled_library_knows_real_models():
    idx, problem = bl.load_library(os.path.join(SERVER_PLUGIN, "battery_library.json"))
    assert problem == ""
    assert bl.lookup_battery(idx, "Aqara", "MCCGQ14LM") == ("CR1632", 1)
    assert bl.lookup_battery(idx, "Tuya", "SNTZ007") == ("CR2032", 1)


def test_unreadable_library_gives_empty_index_and_a_sentence(tmp_path):
    bad = tmp_path / "lib.json"
    bad.write_text("{not json")
    idx, problem = bl.load_library(str(bad))
    assert idx == ({}, []) and "could not read" in problem


def test_user_file_wins_and_bad_entries_are_named():
    by_id, by_name, problems = bl.parse_info({"devices": {
        "5": {"type": "CR2450", "count": 2}, "Hall": {"count": 0}, "7": {"replaced": "nope"}}})
    assert by_id[5] == {"type": "CR2450", "count": 2}
    assert len(problems) == 2
    kind, count, source = bl.cell_for(5, "x", "Aqara", "MCCGQ14LM", by_id, by_name, IDX)
    assert (kind, count, source) == ("CR2450", 2, "yours")
    kind, count, source = bl.cell_for(9, "x", "Aqara", "MCCGQ14LM", {}, {}, IDX)
    assert (kind, count, source) == ("CR1632", 1, "library")
    assert bl.cell_for(9, "x", "", "", {}, {}, IDX) == ("", 1, "")


# ---------------------------------------------------------------- words

def _row(i, name, level, verdict, kind="", count=1, flag=None, replaced=None):
    return {"id": i, "name": name, "level": level, "flag": flag, "verdict": verdict,
            "type": kind, "count": count, "replaced": replaced}


def test_buy_list_sums_cells_and_skips_rechargeable():
    rows = [_row(1, "A", 10, "low", "CR2032"), _row(2, "B", 20, "low", "CR2032"),
            _row(3, "C", 5, "low", "AAA", 2), _row(4, "D", 5, "low", "Rechargeable"),
            _row(5, "E", 90, "ok", "CR2032"), _row(6, "F", 9, "low", "")]
    assert bl.buy_list(rows) == [("AAA", 2), ("CR2032", 2), ("", 1)]
    assert bl.buy_sentence(rows) == ("To change them you need two AAA, two CR2032 and "
                                     "one of a type to be found out.")
    assert bl.buy_sentence([_row(1, "A", 90, "ok", "AA")]) == ""


def test_message_title_carries_the_answer_singular_and_plural():
    one = bl.message([_row(1, "Hall Door Contact Sensor", 12, "low", "CR2032")], NOW)
    assert one[0] == "The hall door battery needs changing"
    assert one[1][0] == "The hall door is at 12% and takes one CR2032."
    two = bl.message([_row(1, "A", 12, "low"), _row(2, "B", 8, "low")], NOW)
    assert two[0] == "Two batteries need changing"
    assert bl.message([_row(1, "A", 90, "ok")], NOW) is None


def test_message_text_is_plain_ascii_without_pipes_or_equals():
    rows = [_row(1, "Hall", 12, "low", "CR2032"), _row(2, "Lounge Valve", None, "low",
                                                      "AA", 2, flag="low")]
    title, sentences = bl.message(rows, NOW)
    text = title + "\n".join(sentences)
    assert text.isascii() and "|" not in text and "=" not in text
    assert all(s.endswith(".") for s in sentences)
    assert "says its battery is low" in text


def test_report_lines_cover_low_silent_cells_unknown_and_changed():
    rows = [_row(1, "Hall", 12, "low", "CR2032"), _row(2, "Bath", None, "silent", "CR2032"),
            _row(3, "Loft", 90, "ok", "AAA", 2, replaced="2026-12-09T08:00:00"),
            _row(4, "Mystery", 80, "ok", "")]
    lines = bl.report_lines(rows, NOW)
    assert lines[0] == "Four battery devices tracked: one low, one not reporting."
    assert "The bath is not reporting, so the battery may be flat." in lines
    assert "Cells in use: two AAA and two CR2032." in lines
    assert any("no known battery type: the mystery" in l for l in lines)
    assert "The loft had its battery changed yesterday." in lines
    assert bl.report_lines([], NOW) == ["No device with a battery level was found."]


def test_low_keys_are_stable_under_level_drift():
    a = bl.low_keys([_row(1, "A", 22, "low")])
    b = bl.low_keys([_row(1, "A", 21, "low")])
    assert a == b == ["1:low"]


# ---------------------------------------------------------------- inside the plugin

def _z2m(i, name, level, model="MCCGQ14LM", vendor="Aqara", **kw):
    return FakeDevice(i, name, Z2M_PLUGIN_ID, battery=level, hours_since_comm=1,
                      global_props={"SupportsBatteryLevel": True, "vendor": vendor,
                                    "model": model}, **kw)


def test_scan_records_levels_and_builds_rows(plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 12)
    indigo_mod.devices[2] = _z2m(2, "Loft Window", 90)
    rows = plugin._battery_rows(NOW)
    by = {r["name"]: r for r in rows}
    assert by["Hall Door"]["verdict"] == "low" and by["Hall Door"]["type"] == "CR1632"
    assert by["Loft Window"]["verdict"] == "ok"


def test_silent_device_is_not_reported_as_low_and_not_alerted_twice(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 5)
    plugin.alerted[1] = NOW                       # the main scan has latched it offline
    plugin._run_battery_scan()
    assert pushover.sent == []                    # the offline alert owns silence
    rows = plugin._battery_rows(NOW)
    assert rows[0]["verdict"] == "silent"


def test_default_sends_nothing_even_when_low(plugin, indigo_mod, pushover):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 5)
    plugin._run_battery_scan()
    assert pushover.sent == []


def test_notify_sends_once_per_change_and_never_for_drift(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 22)
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1
    props = pushover.sent[0][1]
    assert props["msgTitle"] == "The hall door battery needs changing"
    assert len(props["msgBody"]) <= 1024
    indigo_mod.devices[1].batteryLevel = 21        # drift, same key
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1
    indigo_mod.devices[2] = _z2m(2, "Loft Window", 9)   # a new low: a change
    plugin._run_battery_scan()
    assert len(pushover.sent) == 2


def test_failed_send_is_retried_next_scan(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 22)
    pushover.raises = True
    plugin._run_battery_scan()
    pushover.raises = False
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1


def test_all_clear_sends_nothing_and_a_later_low_sends_again(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 22)
    plugin._run_battery_scan()
    indigo_mod.devices[1].batteryLevel = 100       # changed
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1 and plugin._battery_told == []
    indigo_mod.devices[1].batteryLevel = 20
    plugin._run_battery_scan()
    assert len(pushover.sent) == 2


def test_tracking_off_does_nothing(plugin, indigo_mod, pushover):
    plugin.battery_tracking = False
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 5)
    plugin._run_battery_scan()
    assert pushover.sent == [] and plugin._battery_records == {}


def test_excluded_and_disabled_devices_are_skipped(plugin, indigo_mod):
    plugin.excluded_names = {"hall door"}
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 5)
    indigo_mod.devices[2] = _z2m(2, "Off", 5, enabled=False)
    assert plugin._battery_rows(NOW) == []


def test_valve_judged_by_flag_not_level(plugin, indigo_mod):
    indigo_mod.devices[1] = FakeDevice(1, "Hall Valve", "uk.co.clives.ramses.esp", battery=50,
                                       states={"trvBatteryWarn": "ok"})
    indigo_mod.devices[2] = FakeDevice(2, "Bed Valve", "uk.co.clives.ramses.esp", battery=100,
                                       states={"trvBatteryWarn": "low"})
    by = {r["name"]: r["verdict"] for r in plugin._battery_rows(NOW)}
    assert by == {"Hall Valve": "ok", "Bed Valve": "low"}


def test_mains_device_is_not_tracked(plugin, indigo_mod):
    indigo_mod.devices[1] = FakeDevice(1, "Plug", Z2M_PLUGIN_ID, hours_since_comm=1)
    assert plugin._battery_rows(NOW) == []


def test_state_persists_and_restores(plugin_mod, indigo_mod, plugin, prefs):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 12)
    plugin._run_battery_scan()
    assert json.loads(plugin.pluginPrefs["battery_state_json"])["1"]["level"] == 12
    again = plugin_mod.Plugin("x", "y", "2.18.0", dict(plugin.pluginPrefs))
    assert again._battery_records[1]["level"] == 12


def test_bad_saved_state_is_survived(plugin_mod, indigo_mod):
    p = plugin_mod.Plugin("x", "y", "2.18.0", {"battery_state_json": "{oops",
                                                "battery_told_json": "7"})
    assert p._battery_records == {} and p._battery_told == []


def test_replacement_logged_once(plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 10)
    plugin._run_battery_scan()
    indigo_mod.devices[1].batteryLevel = 100
    plugin._run_battery_scan()
    plugin._run_battery_scan()
    said = [m for m, _ in indigo_mod.server.lines if "had its battery changed" in m]
    assert len(said) == 1
    assert plugin._battery_records[1]["replaced"]


def test_user_file_sets_type_and_replaced_date(plugin_mod, plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 50, model="Unknown1")
    with open(plugin_mod.BATTERY_INFO_FILE, "w") as f:
        json.dump({"devices": {"1": {"type": "CR2450", "count": 2, "replaced": "2026-11-01"}}}, f)
    row = plugin._battery_rows(NOW)[0]
    assert (row["type"], row["count"], row["replaced"]) == ("CR2450", 2, "2026-11-01")


def test_menu_set_details_writes_file_and_keeps_other_entries(plugin_mod, plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 50)
    with open(plugin_mod.BATTERY_INFO_FILE, "w") as f:
        json.dump({"devices": {"77": {"type": "AA"}}}, f)
    plugin.menuSetBatteryDetails({"deviceId": "1", "batteryType": "CR2032", "batteryCount": "2"})
    data = json.load(open(plugin_mod.BATTERY_INFO_FILE))
    assert data["devices"]["1"] == {"type": "CR2032", "count": 2}
    assert data["devices"]["77"] == {"type": "AA"}
    assert os.path.exists(plugin_mod.BATTERY_INFO_FILE + ".bak")


def test_menu_set_details_refuses_bad_count_and_empty(plugin_mod, plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 50)
    plugin.menuSetBatteryDetails({"deviceId": "1", "batteryCount": "x"})
    plugin.menuSetBatteryDetails({"deviceId": "1"})
    plugin.menuSetBatteryDetails({"deviceId": "", "batteryType": "AA"})
    assert not os.path.exists(plugin_mod.BATTERY_INFO_FILE)


def test_menu_mark_changed_writes_today(plugin_mod, plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 50)
    plugin.menuMarkBatteryReplaced({"deviceId": "1"})
    data = json.load(open(plugin_mod.BATTERY_INFO_FILE))
    assert data["devices"]["1"]["replaced"] == datetime.now().date().isoformat()


def test_menu_will_not_overwrite_an_unreadable_file(plugin_mod, plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 50)
    with open(plugin_mod.BATTERY_INFO_FILE, "w") as f:
        f.write("{broken")
    plugin.menuSetBatteryDetails({"deviceId": "1", "batteryType": "AA"})
    assert open(plugin_mod.BATTERY_INFO_FILE).read() == "{broken"


def test_report_menu_logs_lines(plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 12)
    plugin.menuShowBatteryReport()
    text = "\n".join(m for m, _ in indigo_mod.server.lines)
    assert "Battery report" in text and "To change them you need one CR1632." in text


def test_device_list_for_menu_is_sorted_and_battery_only(plugin, indigo_mod):
    indigo_mod.devices[1] = _z2m(1, "Zed", 12)
    indigo_mod.devices[2] = _z2m(2, "Alpha", 12)
    indigo_mod.devices[3] = FakeDevice(3, "Plug", Z2M_PLUGIN_ID)
    assert plugin.batteryDeviceList() == [("2", "Alpha"), ("1", "Zed")]


def test_pref_limits_and_defaults(plugin_mod):
    assert plugin_mod.check_pref("batteryLowPercent", "")[0] == 30
    assert plugin_mod.check_pref("batteryLowPercent", "0")[0] == 1
    assert plugin_mod.check_pref("batteryLowPercent", "x")[1] != ""
    p = plugin_mod.Plugin("x", "y", "2.18.0", {})
    assert p.battery_tracking is True and p.battery_notify is False
    q = plugin_mod.Plugin("x", "y", "2.18.0", {"batteryNotify": "true", "batteryTracking": "false"})
    assert q.battery_notify is True and q.battery_tracking is False


# ---------------------------------------------------------------- repeat control (2.18.0 audit)

def test_one_battery_changed_does_not_reannounce_the_others(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 10)
    indigo_mod.devices[2] = _z2m(2, "Loft Window", 10)
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1
    indigo_mod.devices[1].batteryLevel = 100       # one changed
    plugin._run_battery_scan()
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1 and plugin._battery_told == ["2:low"]


def test_new_low_message_names_only_the_new_device(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 10)
    plugin._run_battery_scan()
    indigo_mod.devices[2] = _z2m(2, "Loft Window", 9)
    plugin._run_battery_scan()
    assert len(pushover.sent) == 2
    body = pushover.sent[1][1]["msgBody"].lower()
    assert "loft window" in body and "hall door" not in body


def test_silent_device_keeps_its_key_and_is_not_reannounced_on_return(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 10)
    plugin._run_battery_scan()
    plugin.alerted[1] = NOW                        # goes offline
    plugin._run_battery_scan()
    assert plugin._battery_told == ["1:low"]
    del plugin.alerted[1]                          # comes back, still low
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1


def test_key_clears_only_beyond_the_hysteresis_margin(plugin, indigo_mod, pushover):
    plugin.battery_notify = True
    limit = plugin.battery_low_percent
    indigo_mod.devices[1] = _z2m(1, "Hall Door", limit - 5)
    plugin._run_battery_scan()
    indigo_mod.devices[1].batteryLevel = limit + 5     # ok, but not past the margin
    plugin._run_battery_scan()
    assert plugin._battery_told == ["1:low"]
    indigo_mod.devices[1].batteryLevel = limit - 1     # low again: no repeat
    plugin._run_battery_scan()
    assert len(pushover.sent) == 1
    indigo_mod.devices[1].batteryLevel = limit + 6     # past the margin: forgotten
    plugin._run_battery_scan()
    assert plugin._battery_told == []
    indigo_mod.devices[1].batteryLevel = limit - 1
    plugin._run_battery_scan()
    assert len(pushover.sent) == 2


def test_next_told_keeps_old_and_names_only_new():
    rows = [_row(1, "A", 10, "low"), _row(2, "B", 10, "low")]
    kept, new = bl.next_told(rows, ["1:low"], 30)
    assert kept == ["1:low"] and new == ["2:low"]


# ---------------------------------------------------------------- never overwrite valid non-object JSON

@pytest.mark.parametrize("text", ["[1, 2]", "42", '"text"', "null"])
def test_menu_will_not_overwrite_valid_json_that_is_not_an_object(plugin_mod, plugin, indigo_mod, text):
    indigo_mod.devices[1] = _z2m(1, "Hall Door", 50)
    with open(plugin_mod.BATTERY_INFO_FILE, "w") as f:
        f.write(text)
    plugin.menuSetBatteryDetails({"deviceId": "1", "batteryType": "AA"})
    assert open(plugin_mod.BATTERY_INFO_FILE).read() == text
