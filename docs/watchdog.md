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

- **Crashed** — the plugin is enabled in Indigo but not running, and still not running when the watchdog looks again a minute and a half later. One seen stopped only once may be in the middle of a restart someone else started, so it is left alone if it is running by the second look. If the cooldown since its last restart is still running, or it has used the day's restarts, the Event Log says so when it is first seen stopped, and says when it will be restarted.
- **Wedged** — the plugin is running, but none of its devices has been heard from within that plugin's time limit.

A plugin you have disabled, or one that is not installed, is left alone. A plugin the watchdog has just restarted is given five minutes to come back before it is judged again.

## What it does about it

- **In Dry-run**, which is how it starts, it writes a warning to the Event Log starting **[DRY RUN]** and sends a Pushover message headed "... would have been restarted", saying why, but does not restart anything. It keeps to the same cooldown and daily limit as a real restart, so you get the messages you would get for real, not one at every check. When a plugin reaches its daily limit you get one message saying it would now need attention. Leave it like this until you have seen a few of these and agree with them.
- **Once Dry-run is off**, it restarts the plugin, writes a warning to the Event Log, and sends a Pushover message saying which restart of the day it was.

Each plugin has a **cooldown**, a number of minutes after a restart before it may be restarted again, and a **daily limit** on restarts. When a plugin is still failing after its daily limit, the watchdog stops restarting it and sends one high-priority Pushover message saying it **needs attention**. If a restart itself fails, you get a high-priority message about that too. The counts start again each day, or when you choose **Reset Watchdog Restart Counters**.

### When a restart did not help

Some plugins go quiet because their devices have nothing to say, not because the plugin has stopped. A restart cannot change that. The watchdog counts the restarts for being quiet that brought nothing back, where nothing means no device heard from apart from what the plugin writes as it starts. Up to the daily limit nothing changes: the plugin is restarted at each cooldown, because one restart that brings nothing proves very little when, say, its internet connection is still down. When the daily limit is reached and every one of those restarts brought nothing, the watchdog stops restarting it for being quiet until midnight, and sends one high-priority Pushover message headed **Restarting ... did not help** in place of the **needs attention** message. If a daily limit's worth of restarts in a row has brought nothing but some of them were before midnight, so today's count is short of the limit, the message goes straight away, saying how many more restarts the plugin gets today, and it is not sent again when the limit is reached. A restart after a crash never counts towards this.

Only one high-priority message goes for a plugin in a day, as before. If it comes back by itself and then goes quiet again with the day's restarts used up, the **needs attention** message still goes, at normal priority. If it has stopped running, that message is always high priority.

At midnight, when the daily count starts again, the plugin is given one more restart, written to the Event Log but not sent to your phone, and if that brings nothing back it waits until the next midnight. So a plugin that is quiet by design costs its daily limit on the first day and one restart a day after that, and one that has died gets its first restart of each day no later than it used to. While it stays quiet the **did not help** message is repeated at most once a week.

A plugin with a long time limit of its own, eight hours or more, may never use the day's restarts before midnight, so from the day after the **did not help** message it is given one restart a day, as the message says.

A crash is still restarted, and starts the count again. The moment one of the plugin's devices is heard from, the watchdog forgets all of this, so if the plugin dies later you hear about each restart as a new event. **Reset Watchdog Restart Counters** clears it too. If a plugin keeps getting this message, give it a longer time limit, or `null` for never, under **overrides**.

### A plugin that is quiet for long spells

When a plugin's devices go quiet for longer than its time limit and then speak by themselves, the watchdog takes that as normal for that plugin and stretches its limit to fit, a quarter longer than the spell and never more than twelve hours. A spell counts only if the watchdog saw it quiet past its limit and no restart of its own came in the middle of it, because a plugin a restart cured may take a while to speak again, and that is not its normal way. The one exception is a plugin that had used up a day's restarts with nothing to show for it and was not restarted again before it spoke. A plugin with a time limit of its own in the table below, or in `watchdog_plugins.json`, is never stretched past three times that limit, because somebody measured how often it speaks. Once a restart for being quiet has brought nothing back, the stretch is set aside and the plugin is judged at its own limit until one of its devices is heard from. Without that, a plugin that writes to its devices as it starts looked fresh after every restart and was restarted only once per stretched limit, so a real death could take days to reach a high-priority message.

One such spell stretches the limit for a day, and two keep it stretched for a week. Once the spells stop, the stretch goes, so it never becomes a permanent exemption. **Show Watchdog Status** shows the stretched limit beside the plugin's own. A plugin that has died never speaks by itself, so it never stretches its limit. The watchdog cannot see a restart someone else makes between two of its checks, so a long silence ended that way can be taken as a quiet spell.

### A plugin that is quiet for more than twelve hours a day

The stretch never goes past twelve hours, so a plugin quiet for longer than that each day still went past its limit every night, was restarted up to its daily limit and sent a high-priority message, and then spoke by itself in the morning. Now, when a silence of more than twelve hours has outlasted the restarts and ended with the plugin speaking by itself, the next silence that starts within a day counts those restarts too. So it gets one restart, and if that brings nothing back it is left alone until it speaks, with the **did not help** message at most once a week, at normal priority. If a silence goes on a quarter longer than the one before, it is not the plugin's usual quiet: it is restarted and reported as a plugin that has gone quiet, with a high-priority message. The one before is counted as a day at most, however long it was, so a plugin that dies soon after a long outage is still reported within a day and a half. A plugin with a time limit of its own is never treated this way.

One case looks the same as a healthy plugin and cannot be told apart: a plugin that has really died, but whose devices are written once a day by something outside it (another plugin, a schedule, or a restart that makes it write its devices as it starts). Its devices then seem to speak once a day, so after the first high-priority message it gets only the weekly reminder. If a plugin you rely on works like that, give it a time limit of its own in the rules file, so it is judged on that limit every day.

### A plugin that says whether it is working

A plugin watched for crashes only can still keep a state on its device saying whether it is working, as Z-Wave Lock does with `lockAnswering`. Give it `health_state` (the state's name) and, if the healthy value is not `true`, `healthy_value` under **overrides**. When the state reads unhealthy at two checks in a row you get one Pushover message saying so, and another only after it has read healthy again. The plugin is never restarted for it. A state none of its devices has says nothing either way.

### If Pushover cannot be reached

A watchdog message that cannot be sent is kept, up to five of them, and sent at a later check once Pushover answers again, with a line saying when it was meant to arrive. No more than three go in one check, and one more than a day old is dropped, with a line in the Event Log saying so, because news of a restart that long ago helps nobody. A restart of Device Health Monitor does not lose them.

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

Any other plugin the watchdog finds is judged as wedged after **Auto-discovered default stale threshold** in the plugin's settings, 60 minutes to start with, with a 30-minute cooldown and three restarts a day. A plugin whose devices only speak now and then may be restarted for being quiet up to its daily limit before the watchdog learns that restarts do not help, or learns its quiet spells (see above). Give such a plugin a time limit of its own, or `null` for never, under **overrides**.

## Changing the rules

The rules live in `watchdog_plugins.json`, in the same `Indigo/DeviceHealthMonitor` folder in the Documents folder of the Mac user that runs Indigo. The plugin writes it the first time it runs and re-reads it before every check, so a change takes effect at the next check. It starts empty, and holds only the changes you make. Anything you leave out follows the built-in rules above, so a better limit in a later version reaches you without you doing anything.

Each plugin is named in the file by its identifier, the long dotted name its developer gave it, such as `com.clives.indigoplugin.shellydirect`. The file has four parts:

| Part | What it does |
|---|---|
| **overrides** | Limits for a particular plugin: `stale_minutes` (wedged after this many minutes, or `null` for never), `cooldown_minutes`, `max_per_day`, `enabled` (`false` to stop watching that plugin), and the optional `health_state` and `healthy_value` (see above). You only need the ones you want to change, and anything you leave out keeps its built-in value. |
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

If the file cannot be read, the Event Log says so once, and the watchdog keeps the rules it last read from the file. Until the file is put right it still restarts a plugin that has crashed. If the file has been read since Device Health Monitor started, those rules apply in full. If not, every restart for being quiet is held back, because a limit you had lengthened may have been lost with the file. The Event Log says when the file reads again.

A value it cannot use, such as a word where a number should be or a time limit of 0, is left out and the built-in value used instead. The Event Log names it once. A `max_per_day` of 0 means never restart: the watchdog sends you one message instead, the first time the plugin fails each day.
