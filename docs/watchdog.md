---
title: The plugin watchdog
nav_order: 6
---

# The plugin watchdog

The device check looks for single devices that have gone quiet. The watchdog looks one level up, at the plugins that run those devices, and restarts one that has stopped working. I added it after a Zigbee2MQTT Bridge lost its connection after a network blip and went silent, taking every Zigbee device with it.

It runs straight after each device check.

## Which plugins it watches

It finds them by itself. Any plugin that runs at least one enabled device with a record of when Indigo last heard from it is watched, unless it is on the list of plugins never to restart.

These are never restarted, because a restart would be wrong, pointless or too disruptive to do without you: Indigo's own Z-Wave, Virtual Devices, Timers and Pesters and Email+ plugins, HomeKitLink Siri, Pushover, a clock display, a lock manager, a temperature adapter, and plugins that work their devices out from other devices, such as Device Activity Monitor, Appliance Monitor and Universal Z-Wave Sensor. **Claude Bridge and Device Health Monitor itself** are never restarted, and nothing in the settings can change that.

**Plugins → Device Health Monitor → Show Watchdog Status** lists every plugin being watched and how it looks right now.

## What counts as a failure

- **Crashed** — the plugin is enabled in Indigo but not running.
- **Wedged** — the plugin is running, but none of its devices has been heard from within that plugin's time limit.

A plugin you have disabled, or one that is not installed, is left alone. A plugin the watchdog has just restarted is given five minutes to come back before it is judged again.

## What it does about it

- **In Dry-run**, which is how it starts, it writes a warning to the Event Log starting **[DRY RUN]** and sends a Pushover message headed "... would have been restarted", saying why, but does not restart anything. It keeps to the same cooldown and daily limit as a real restart, so you get the messages you would get for real, not one at every check. When a plugin reaches its daily limit you get one message saying it would now need attention. Leave it like this until you have seen a few of these and agree with them.
- **Once Dry-run is off**, it restarts the plugin, writes a warning to the Event Log, and sends a Pushover message saying which restart of the day it was.

Each plugin has a **cooldown**, a number of minutes after a restart before it may be restarted again, and a **daily limit** on restarts. When a plugin is still failing after its daily limit, the watchdog stops restarting it and sends one high-priority Pushover message saying it **needs attention**. If a restart itself fails, you get a high-priority message about that too. The counts start again each day, or when you choose **Reset Watchdog Restart Counters**.

### When a restart did not help

Some plugins go quiet because their devices have nothing to say, not because the plugin has stopped. A restart cannot change that. If the watchdog restarts a plugin for being quiet and, once the cooldown has passed, none of its devices has been heard from since, it stops restarting that plugin for being quiet and sends one Pushover message headed **Restarting ... did not help**. It does not send that message again for a week.

It is not switched off. A crash is still restarted straight away, and as soon as one of the plugin's devices is heard from again, the watchdog goes back to restarting it for being quiet as normal. **Reset Watchdog Restart Counters** clears this too. If a plugin keeps getting this message, give it a longer time limit, or `null` for never, under **overrides**.

### If Pushover cannot be reached

A watchdog message that cannot be sent is kept, up to five of them, and sent at a later check once Pushover answers again, with a line saying when it was meant to arrive. A restart of Device Health Monitor does not lose them.

## Time limits

Plugins whose habits are known have limits of their own:

| Plugin | Wedged after | Cooldown | Restarts a day |
|---|---|---|---|
| Zigbee2MQTT Bridge | 5 minutes | 15 minutes | 6 |
| Tasmota Bridge | 8 minutes | 15 minutes | 6 |
| ESPHome Bridge | 10 minutes | 20 minutes | 4 |
| Sigenergy Manager | 10 minutes | 20 minutes | 4 |
| Shelly Direct | 15 minutes | 30 minutes | 3 |
| Ecowitt Weather Station | 20 minutes | 30 minutes | 3 |
| Shelly Gen 1 | 30 minutes | 60 minutes | 2 |
| EcoFlow Cloud | 60 minutes | 30 minutes | 3 |
| RAMSES ESP | 3 hours | 30 minutes | 3 |
| DahuaEvents | 4 hours | 30 minutes | 3 |
| Humax Aura | never | 60 minutes | 2 |
| Broadlink RF | never | 60 minutes | 2 |
| Z-Wave Controller Backup | never | 60 minutes | 2 |

**Never** means the plugin is only checked for having crashed, never for being quiet. Broadlink RF only sends and never hears anything back, Humax Aura only speaks while the television is in use, and Z-Wave Controller Backup only changes when you run a backup, so silence tells you nothing about any of them.

Any other plugin the watchdog finds is judged as wedged after **Auto-discovered default stale threshold** in the plugin's settings, 60 minutes to start with, with a 30-minute cooldown and three restarts a day. A plugin whose devices only speak now and then may still be restarted once for being quiet, which is when the watchdog learns that a restart did not help (see above). Give such a plugin a time limit of its own, or `null` for never, under **overrides**.

## Changing the rules

The rules live in `watchdog_plugins.json`, in the same `Indigo/DeviceHealthMonitor` folder in the Documents folder of the Mac user that runs Indigo. The plugin writes it the first time it runs and re-reads it before every check, so a change takes effect at the next check. It starts empty, and holds only the changes you make. Anything you leave out follows the built-in rules above, so a better limit in a later version reaches you without you doing anything.

Each plugin is named in the file by its identifier, the long dotted name its developer gave it, such as `com.clives.indigoplugin.shellydirect`. The file has four parts:

| Part | What it does |
|---|---|
| **overrides** | Limits for a particular plugin: `stale_minutes` (wedged after this many minutes, or `null` for never), `cooldown_minutes`, `max_per_day`, and `enabled` (`false` to stop watching that plugin). You only need the ones you want to change, and anything you leave out keeps its built-in value. |
| **exclude** | Plugins never to restart, as well as the built-in list above. |
| **include** | Takes a plugin off the built-in never-restart list, if you do want it watched. Claude Bridge and this plugin cannot be taken off. |
| **discovered_default** | The cooldown, daily limit and `enabled` for any plugin with no limits of its own. Its time limit is **Auto-discovered default stale threshold** in the plugin's settings, and a figure typed here is not used. |

For example, to give Shelly Direct 30 minutes instead of 15, add an entry for it under **overrides** with just that change:

```json
"overrides": {
    "com.clives.indigoplugin.shellydirect": {
        "stale_minutes": 30
    }
}
```

**Show Watchdog Status** lists the limits in force for every plugin, so you can check a change has been picked up.

### Files from before version 2.11.0

Earlier versions wrote a copy of every built-in limit into a new file, and that copy stayed in charge after the built-in limits changed. The first time version 2.11.0 reads such a file, it takes out everything that is still exactly as it was written, keeps every change you made, and saves a copy of the old file beside it. If you had changed the time limit for other plugins in the file and left the setting alone, your figure is moved into the setting for you.

If the file cannot be read, the Event Log says so once, and the watchdog keeps the rules it last read from the file. Until the file is put right it still restarts a plugin that has crashed, but holds back every restart for being quiet, because a limit you had lengthened may have been lost with the file. The Event Log says when the file reads again.

A value it cannot use, such as a word where a number should be or a time limit of 0, is left out and the built-in value used instead. The Event Log names it once. A `max_per_day` of 0 means never restart: the watchdog sends you one message instead, the first time the plugin fails each day.
