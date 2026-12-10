---
title: Batteries
nav_order: 5.5
---

# Batteries

The plugin keeps track of every enabled device that gives Indigo a battery level, and of Evohome radiator valves, which say only whether their battery is low. **Show Battery Report** in the plugin menu writes the result to the Event Log:

- how many battery devices it found, how many are low and how many are not reporting
- one sentence for each low battery, lowest first, with the cell it takes
- the cells to buy, added up by type, such as "two CR2032 and one AAA"
- every cell in use, by type, for a stock check
- devices whose battery type nobody has recorded
- batteries that were changed lately

## What counts as low

A level at or under **Battery is low at or under (%)** in Configure. It starts at 30. A radiator valve is judged on its own low-battery flag only, because these valves report 50 or 100 and nothing between. A reading of 0 is not a reading, because a device that is still transmitting cannot be at 0%.

## Which cell a device takes

The plugin carries the [Battery Notes](https://github.com/andrew-codechimp/HA-Battery-Notes) library (MIT licence, copyright Andrew Jackson, 2,410 devices), and looks a device up by its make and model as the device's own plugin knows them. If the library holds two different answers for one model and the make does not settle it, the plugin says the type is not known and does not guess. **This part is built from the library, not yet proven on every make: if a type is wrong for your device, tell me which device and I will correct it.**

You can always say what a device takes. Choose **Set Battery Type and Count...** in the plugin menu, or write it in `battery_info.json`, in the same folder as the other files. What you write wins over the library:

```
{"devices": {"123456789": {"type": "CR2032", "count": 2, "replaced": "2026-11-01"}}}
```

The key is a device ID or a device name. `type`, `count` (1 to 20) and `replaced` (a date) are each optional. A bad entry is named once in the Event Log and skipped.

## A changed battery

When a level rises by 25 points or more and ends at 70% or more, the plugin takes it that the battery was changed, writes a line to the Event Log and keeps the date. A device that goes from 100 to 12 and stays there is simply running down. **Mark Battery Changed Today...** records a change the plugin could not see, such as a valve that reports 50 or 100 only.

## Silence

A battery device that stops reporting is the offline alert's job, and the battery report only lists it as not reporting. Nothing in this part sends a second message about it.

## The phone message

It is off. Tick **Send a Pushover when a battery is low** in Configure to turn it on. It goes out when the set of low batteries changes, never because a level moved from 22 to 21, and says which battery, how low, and what to buy. When every battery has been changed, nothing is sent.

If a script or another plugin already sends battery messages for your house, leave the box clear, or each low battery is reported twice.
