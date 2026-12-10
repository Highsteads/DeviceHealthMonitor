---
title: Version history
nav_order: 10
---

# Version history

## 2.18.0 — 10 December 2026

Battery tracking, which the plugin did not have. Other monitors keep a record of batteries, and a flat cell is the commonest reason a sensor goes quiet, so the plugin now says so before the silence.

- **Show Battery Report** in the plugin menu reads every enabled device with a battery level, and every Evohome valve, and writes how many are low and how many are not reporting, a sentence for each low battery, the cells to buy by type, the cells in use, and any battery changed lately.
- **Which cell a device takes** comes from the Battery Notes library (MIT, 2,410 devices), bundled with the plugin, or from what you set yourself with **Set Battery Type and Count...** or in `battery_info.json`. This part is built from the library, not yet proven on every make; two entries that disagree are shown as not known rather than guessed.
- **A changed battery is noticed** when a level rises by 25 points or more to 70% or more. **Mark Battery Changed Today...** records one the plugin cannot see.
- **A Pushover message for low batteries** is in Configure and starts off, because a house may already have another owner of battery messages. It goes out only when the set of low batteries changes, never for a level moving by a point, and says which battery, how low and what to buy.
- A device the main check has found offline is listed as not reporting and never sent a second message.
- New settings: **Track batteries** (on), **Battery is low at or under (%)** (30), **Send a Pushover when a battery is low** (off). New guide page: Batteries.

## 2.17.3 — 9 December 2026

No change to how the plugin works. Shelly Direct 4.7.0 marks a Shelly that has stopped answering, or one with a different device at its address, with an error in Indigo. The plugin already reported those; a note in its code and the guide's table now say so.

## 2.17.2 — 8 December 2026

The last round of the review of 2.17.1, which again found nothing that made it worse than 2.15.2, and a few places where it could be better.

- **A plugin that is quiet for more than twelve hours a day is no longer restarted three times and paged every night.** The watchdog never stretches a plugin's time limit past twelve hours, so each night one restart did nothing, the stretch was set aside, and the plugin was restarted up to its daily limit and sent a high-priority message, before speaking again by itself in the morning. A plugin quiet sixteen hours a day got 43 restarts and 14 high-priority messages in a fortnight. Now, once a silence of more than twelve hours has outlasted the restarts and ended with the plugin speaking by itself, the next silence that starts within a day gets one restart, and if that brings nothing it is left until it speaks: about one restart a day, and one high-priority message in the fortnight. If a silence goes on a quarter longer than the one before, it is not the plugin's usual quiet, and it is restarted and paged as a plugin that has gone quiet. The one before is counted as a day at most, however long it was, so a plugin that dies soon after a three-day or week-long outage is still paged within a day and a half, not three or nine days later.
- **A plugin with a long time limit of its own now gets one restart a day once restarts are not helping**, as the **did not help** message says. With a limit of eight hours or more, and a plugin that writes to its devices as it starts, the day's limit was never reached at a check, so it was restarted every eight hours for ever. Now it is latched the day after the message.
- **A plugin that has stopped running gets its needs attention message at high priority**, even when a **did not help** message went earlier the same day.
- **A plugin first seen stopped just before another plugin's second look gets its own second look ninety seconds on**, rather than waiting for the next check, and the Event Log no longer says a plugin the watchdog has just restarted "is running again, so it was not restarted".
- **A restart forgets that the plugin was seen stopped before it.** With a cooldown shorter than the check, a plugin that stopped again straight after its restart was restarted on a single sighting.
- **The Event Log says what will happen to a plugin first seen stopped.** It always said it would be restarted in a minute and a half, even when the cooldown or the day's limit would hold the restart back.

## 2.17.1 — 8 December 2026

The last round of the review of 2.17.0, which found nothing that made it worse than 2.15.2 but a few places where it could be better.

- **A plugin that has stopped is restarted about a minute and a half after it is first seen stopped.** 2.17.0 waited for the next check before trusting what it saw, so at the usual ten-minute check a crash took thirteen minutes to put right, and up to twenty. Now the watchdog takes its second look ninety seconds later, and if the plugin is running again by then, because Woad, you or an update was restarting it, it is left alone.
- **A plugin that writes to its devices as it starts no longer puts off its high-priority message for days when it really dies.** If its devices are quiet every night, its time limit is stretched to fit, up to about ten hours, and each restart's own writes made it look fresh again, so a dead one was restarted only twice a day and never reached its daily limit. The first high-priority message came five or six days later. Now, once a restart for being quiet has brought nothing back, the stretch is set aside until one of its devices is heard from, and the plugin is judged at its own limit again. In the same case 2.15.2 sent its message fifteen and a half hours after the plugin died, and this does it in under fourteen.
- **Restarts that did not help are told about even when they fall either side of midnight.** When a full day's worth of restarts for being quiet has brought nothing back, but some of them were yesterday, the **did not help** message goes at once at high priority, saying how many more restarts it gets today. It is not sent again when the daily limit is reached.
- **One high-priority message a day, as in 2.15.2.** A plugin that used up its restarts in an outage, came back by itself and then stopped again the same day used to get **did not help** and then **needs attention**, both at high priority. The second now comes at normal priority, so you still hear about it.
- **The Configure dialog says what the watchdog really does** about a quiet plugin: one high-priority message, then one restart a day written to the Event Log, with the message repeated once a week at normal priority while it stays quiet.

## 2.17.0 — 7 December 2026

This release carries 2.16.0 as well, which was held back after its own review and never released by itself. Its first draft was held too, because in three ways it could leave a plugin that had really died less watched than 2.15.2 did, and what follows is the version that came out of that.

- **A quiet plugin is no longer restarted three times a night and paged about it, every night, for ever.** The watchdog now counts the restarts for being quiet that brought nothing back, apart from what the plugin writes as it starts. Up to the daily limit it restarts the plugin at each cooldown exactly as before, because one restart that brings nothing proves very little when the plugin's connection may still be down. Only when the day's limit is reached with every one of those restarts bringing nothing does it stop, sending **Restarting Z-Wave Lock did not help** in place of the old **needs attention** message. After that the plugin gets one restart at each midnight, written to the Event Log but not sent to your phone, and the message comes at most once a week while it stays quiet. A plugin that has really died gets its first restart of each day no later than it did in 2.15.2.
- **Hearing from a plugin wipes the slate clean.** The moment one of its devices is heard from, the count, the overnight hold and the once-a-week hold on the message all go, so if it dies later you are told about each restart as a new event. A restart after a crash never counts as a restart for being quiet, and starts the count again.
- **A plugin whose devices are quiet for long spells by design learns its own limit.** A plugin whose devices speak every two hours, under the one-hour limit, was restarted about two dozen times a week and sent several "needs attention" messages. When a plugin's devices go quiet for longer than its limit and then speak by themselves, the watchdog now stretches that plugin's limit to fit, up to twelve hours, and never past three times the limit of a plugin that has one of its own, such as Sigenergy Manager's ten minutes. A spell only counts if no restart of the watchdog's came in the middle of it, because a plugin that a restart cured can take a while to speak again. The stretch lasts a day after one such spell, a week after two, and goes once the spells stop, so it never turns into a permanent exemption. **Show Plugin Watchdog Status** shows the stretched limit.
- **A plugin is restarted for having stopped only when it is seen stopped at two checks in a row**, so one caught in the middle of a restart started by someone else is left alone.
- **An optional health state for a plugin watched for crashes only.** In `watchdog_plugins.json` a plugin can be given `health_state`, such as `lockAnswering`, and `healthy_value`. If it reads unhealthy at two checks in a row you get one message saying so. It is never restarted for it.
- **Devices of a plugin that is not running are not reported, while the watchdog is looking after that plugin.** What they show was frozen when it stopped, so the scan used to page them as offline. Now, once two checks in a row have found such a plugin stopped, its devices are left out, and the Event Log says once which plugin it is and how many of its devices are not being checked, and again when it is running. A plugin the watchdog leaves alone, such as Indigo's own Z-Wave, or one you have switched off, keeps its devices checked, so a battery sensor that has gone quiet is still reported.
- **Add Offline Devices to Exclusions keeps your notes.** It used to rewrite `exclusions.json` from scratch, losing every comment in it. It now changes only the list of names, keeps the old file as `exclusions.json.bak`, and writes the new one safely. If the file cannot be saved, nothing changes and the Event Log says so, where it used to clear the alerts and say the devices had been left out. An exclusion that matches no device is named once in the Event Log and marked in **Show Exclusions**, because it would quietly exclude a new device given that name.
- **A setting the plugin cannot use is refused in the Configure dialog**, with the reason under the field. A watchdog limit of 0, for example, used to restart every plugin it watched as often as it was allowed. A bad value already saved is brought into range, with one warning.
- **Saving the Configure dialog no longer sends the daily reminder a second time**, or forgets a quiet latch set while the dialog was open.
- **A Pushover outage is logged once**, with one line when Pushover takes messages again, instead of two to four lines every ten minutes. A watchdog message more than a day old is dropped rather than sent late, no more than three are sent late in one check, and a damaged queue of unsent messages no longer stops them all.
- **A dead Zigbee light is asked whether it is there twice, not every ten minutes for ever.** It is asked again once it is heard from.
- **A broken `watchdog_plugins.json` holds quiet restarts only if no good rules have been read since the plugin started.** Otherwise the last good rules apply in full.
- **Smaller things.** The Zigbee coordinator and groups are no longer named in the warning about devices with no last-seen time. A plugin whose devices have never been written to is still watched for crashes. A problem in a policy file is logged once until it changes, and an entry for a device id that does not exist is named. Times read "midday" and "midnight", limits read "five minutes" alongside "twelve minutes", and the status menu shows "60m" rather than "60.0m". The menus, the scan and the watchdog no longer run over each other.

## 2.16.0 — 7 December 2026

Held back after its review and not released by itself. Everything here is in 2.17.0.

- **A restart that brings nothing back is not repeated.** A plugin whose devices only report when something happens, such as a door lock, can look wedged after an hour of quiet. The watchdog restarted it, the plugin's own start-up made its device look fresh for a moment, and an hour later it was restarted again, three times a night and then a "needs attention" message, every night. Now, if nothing has been heard from the plugin's devices since a restart apart from what the plugin writes as it starts, the watchdog stops restarting it for being quiet and sends one message, **Restarting Z-Wave Lock did not help**, saying so and how to mark it as quiet by design. It still restarts the plugin if it stops running, and the moment one of its devices is heard from again it is watched as before.
- **Watchdog messages are in plain English.** They used to read like "wedged: newest of 1 device(s) last comm 70m ago (threshold 60m)". They now say what happened and why in sentences, for example **Z-Wave Lock was restarted** with "its one device had not been heard from for over an hour, and it is allowed an hour of quiet". The shorthand is still in the Event Log.
- **The watchdog works with the 30-minute scan interval.** At **Every 30 minutes** it took every check for a gap after the Mac had slept, so it never judged a plugin at all. The gap it looks for now follows the scan interval.
- **A mistake in `watchdog_plugins.json` no longer brings back restarts the file was stopping.** If the file cannot be read, the rules it last read stay in force, no plugin is restarted for being quiet until it reads again, and a plugin that stops running is still restarted. The Event Log says so once, not every ten minutes.
- **A value in `watchdog_plugins.json` that is not a number is caught.** A `stale_minutes` of "an hour", 0 or less is left out, with one warning, and the built-in limit applies. `"never"` means the same as `null`, `"false"` for `enabled` now switches watching off, and a `max_per_day` of 0 means report it but never restart it.
- **A watchdog message that Pushover could not take is sent later**, with a line saying it is late. Only the "needs attention" message used to be tried again.
- **A device held back by the presence gate is no longer announced as recovered.** Each time the car went out, a car battery monitor already reported offline was written up as recovered and reported again on the way home. A presence device that has not been updated for three hours no longer holds an alert back.
- **A Zigbee device with no last-seen time is named in the Event Log.** With Zigbee2MQTT's own last-seen setting off, no Zigbee device could ever be reported for going quiet, and nothing said so. The warning names the setting to turn on.
- **A fault in the device check no longer switches off the watchdog** for as long as it lasts. The two now run separately.

## 2.15.2 — 30 November 2026

Housekeeping only: nothing changes in how the plugin works. The long version history at the top of plugin.py now lives only in the changelog.

## 2.15.1 — 17 November 2026

- **A Pushover message that could not be sent is explained in the Event Log.** With the internet down the warning read "unable to convert python exception", which says nothing. It now says "the Pushover plugin could not send it, most often because the internet is down", followed by the title and text of the message. The message is still sent again at the next check, as before.

## 2.15.0 — 10 November 2026

- **Messages are in plain English, and one device is named in the title.** A message used to be headed **Device Health: 1 offline** with the plugin's own shorthand underneath. It now reads, for example, **Twigs Plug has stopped answering**, and the message says what is wrong in a sentence. The shorthand is still in the Event Log's **[OFFLINE]** line.
- **A device that keeps dropping out stops sending a message for every drop.** Once a device has dropped out and come back more than three times in seven days, the next drop sends one message, **Twigs Plug keeps dropping out**, saying how many times it has gone. Its later drops go in the Event Log only, until it has gone two days without one. A drop that lasts three hours is always sent, headed **Twigs Plug has stayed offline**. This applies to every kind of device. Change the number, or set it to 0 to switch this off, under **Devices that keep dropping out** in the Configure dialog.
- **The daily reminder says when a device was last heard from.** It used to give the moment the plugin decided the device was offline, which for a silent sensor can be a day after it stopped. It now reads, for example, "has not been heard from since 11:41am on Saturday, nearly three days ago". For Shelly devices, heating zones and mains-powered Z-Wave devices, which keep no honest record of when they last spoke, it says when the device was found offline.
- **The daily reminder no longer follows the first alert within the hour.** A device is left out of the reminder until it has been offline for 12 hours. Change this under **Daily reminder** in the Configure dialog.
- **A long message is cut at the end of a line.** If more devices are offline than one Pushover message can hold, the last line says how many more are in the Event Log.

## 2.14.2 — 1 November 2026

- **A "last seen" time in an unexpected format no longer switches a check off in silence.** Zigbee and ESPHome devices are judged on when they were last seen, and only two exact ways of writing that time were understood. A time with fractions of a second, a time zone, or written as a plain number could not be read, and then the "not seen for" check and any away tolerance stopped working for that device with nothing in the log. All of those are now read. If a value still cannot be read, the Event Log gives a warning for that device, once.

## 2.14.1 — 1 November 2026

- **A disabled device no longer drops out of watching in silence.** The Event Log now says when a watched device is disabled in Indigo, and again when it is enabled. Each time the plugin starts, one line lists the watched devices that are disabled.
- **A device disabled while reported offline is no longer stuck as reported.** It used to stay on the **Show Offline/Stale Devices** list for good, and if it was enabled again while still offline it was never reported. Now its report is cleared when it is disabled, so it is reported afresh if it comes back still offline.

## 2.14.0 — 1 November 2026

- **An alert Pushover refused is no longer lost for good.** The Pushover plugin records a refused message (a wrong key, the monthly limit, no internet) in its own log and tells this plugin nothing, so the device was counted as reported when nobody had been told. Once a day, at the first check after 9 am, one message headed **Device Health: N still offline** now lists every device that is still offline. Set the hour, or switch it off, under **Daily reminder** in the Configure dialog. Nothing is sent on a day when every device is healthy.
- **A Pushover plugin that has stopped running counts as a failed send.** The alert stays waiting and goes out at the first check after Pushover is running again.

## 2.13.1 — 1 November 2026

- **A restart that keeps failing no longer sends an urgent message at every check.** A failed restart is now counted like a real one, so it keeps to the cooldown and the daily limit, and the daily limit ends in one "needs attention" message.
- **The "needs attention" message is not lost if Pushover is down.** It used to be marked as sent before Pushover was tried. It is now retried at every check until it gets through.
- **No false "crashed" or "wedged" verdicts just after start-up.** The watchdog waits 10 minutes after the plugin starts, and after a gap of more than 30 minutes between checks (the Mac slept, or Indigo was stopped), before judging any plugin. The device checks are not affected.

## 2.13.0 — 19 October 2026

- **A device that goes out with the household is not reported offline while someone is away.** A car battery monitor drops off the network whenever the car is driven, so it was reported offline on every trip. A device listed in `presence_gated.json` is now held back while a presence device reads away. If a presence device is missing or unreadable, the alert goes out as before.
- The [Dashboards](https://highsteads.github.io/Dashboards/) System Health page says "out of contact while someone is away" for the same device, instead of "unreachable".

The newest version is at the top.

## 2.12.0 — 5 October 2026

- **An Ecowitt gateway or sensor that stops sending is reported.** The plugin judged an Ecowitt device on when it last changed. Ecowitt updates its gateway every minute, and marks a silent sensor offline, even when no reading arrives, so the device always looked recently changed and a dead gateway was never reported. The plugin now goes by the time since the device's last reading.
- The setting is now called **Ecowitt no-reading threshold (hours)**. It keeps its value.

## 2.11.0 — 27 September 2026

- **A Shelly Gen 1 device that stops answering is reported.** The plugin looked for a sign of life that Shelly Gen 1 devices do not have, took its absence as good news, and so never reported one. It now also goes by Indigo's error mark, which is how Shelly Gen 1 shows a Shelly that has gone. Shelly Gen 1 is back on the list of plugins it watches.
- **Auto-discovered default stale threshold works.** It was copied into the watchdog's rules file the first time the plugin ran, and the copy was used from then on, so changing the setting did nothing.
- **Better built-in watchdog limits in a later version now reach you.** A new rules file held a copy of the built-in limits as they were on the day it was written. It now starts empty and holds only your own changes. An older file is tidied once, keeping every change you made, with a copy of it saved beside it.
- **Dry-run no longer sends a message at every check** while a plugin looks failed. It keeps to the same cooldown and daily limit as a real restart.
- **Show Plugin Info lists all seven plugins** whose devices it watches. ESPHome Bridge and RAMSES ESP were missing.

## 2.10.2 — 19 September 2026

A Zigbee device is treated as battery-powered if Zigbee2MQTT says it runs on a battery, as well as if it has ever reported a battery level. A Shelly button here had joined the network without ever reporting a battery level, so it was being asked directly — which a sleeping device cannot answer — and then reported as having ignored the question. It is still reported, because it really has gone, but for the right reason.

## 2.10.1 — 19 September 2026

While the plugin is waiting for a Zigbee device to answer, it no longer treats the device as well. Before, a device already reported offline was announced as recovered while the question was still unanswered, and then reported as a fresh fault at the next check.

## 2.10.0 — 19 September 2026

- **A mains Zigbee device is asked whether it is there before it is called offline.** It must ignore a direct request on two checks in a row before anything reaches your phone. A bedside lamp had been reported offline one morning a minute before it was dimmed from Indigo.
- Battery Zigbee devices are not asked, because a sleeping device cannot answer.

## 2.9.0 — 18 September 2026

- **Zigbee2MQTT's offline mark has a grace period,** set with the new **Grace before trusting an offline flag** setting, 30 minutes to start with. A loose Zigbee light had been sending thirteen messages a day, because one missed check by Zigbee2MQTT was enough to mark it offline.
- A device held back by the grace four or more times in a day is named once in the Event Log as **[FLAPPING]**.
- **The Zigbee silence limit works.** It had been measuring a clock that Indigo refreshes whenever the Zigbee plugin writes to a device, even a dead one, so it could never report anything. It now goes by the time the device itself last spoke.

## 2.8.1 — 13 September 2026

The watchdog no longer restarts Z-Wave Controller Backup for being quiet. Its one device only changes when you run a backup, so it is now checked only for having crashed.

## 2.8.0 — 12 September 2026

**Evohome radiator valves are watched.** When RAMSES ESP marks a room in error because its valve has gone silent, the room is reported like any other offline device. A heating gateway failure that takes every room with it sends one message, not one per room.

## 2.7.2 — 11 September 2026

The note inside the plugin of where its code lives on GitHub uses the same spelling as other Indigo plugins. Nothing else changed.

## 2.7.1 — 9 September 2026

A Z-Wave node that ignores three status requests in a row is not asked again until it next speaks, and the Event Log says so once. Two repeaters here refused every request, which would have put two errors in the log every few hours for ever.

## 2.7.0 — 9 September 2026

**A dead mains Z-Wave node is noticed.** Once a mains node has been quiet for longer than **Mains device quiet time**, the plugin sends it a status request, and a node that does not answer is reported at the next check. Three nodes here had been off the network for 91, 231 and 629 days without a word, because silence alone cannot tell a dead node from an unused one.

## 2.6.0 — 9 September 2026

**ESPHome devices are watched,** judged on whether ESPHome Bridge shows them connected. A freezer monitor had been off the network all evening with nothing said. An away tolerance on an ESPHome device is measured from the time the device itself last spoke.

## 2.5.2 — 7 September 2026

The help text in the settings dialog wraps, instead of being cut off mid-sentence. No setting or behaviour changed.

## 2.5.1 — 3 September 2026

The watchdog allows DahuaEvents four hours of quiet instead of one. Its cameras only speak when something happens, so a quiet night had been causing restarts of cameras that were working.

## 2.5.0 — 27 August 2026

A plugin whose devices only send, and never hear anything back, can be checked only for having crashed, never for being quiet. Broadlink RF, which drives the living room fire, had been restarted three times on a night nobody used the fire. Humax Aura is treated the same way.

## 2.4.0 — 10 August 2026

**Away tolerance.** A device can be allowed to be switched off for a set time, such as a washing machine plug turned off at the wall between washes, while one that never comes back is still reported. Before, the only choice was to leave the device out altogether, and a dead tumble dryer plug had gone unnoticed for five days on that list. **Show Quiet Devices** lists the tolerances too.

## 2.3.2 — 8 August 2026

The **About** item in the Plugins menu opens this project's page. It went nowhere before.

## 2.3.1 — 27 July 2026

An alert is cleared when its device is deleted, or added to the left-out list by editing the file, so the list of outstanding alerts no longer keeps entries nothing can clear.

## 2.3.0 — 27 July 2026

- **Quiet devices.** A sensor that is quiet by design can be given its own silence limit, or none, in `quiet_devices.json`, without hiding a fault its own plugin reports.
- A device is only marked as reported once the message has actually been sent, so a Pushover failure is retried rather than lost.
- Changes to the watchdog's built-in limits reach an install that already had the rules file.
- A cleared number in the settings no longer stops the plugin loading.

## 2.2.2 — 21 July 2026

The shared helper file inside the plugin was brought up to date. No behaviour changed.

## 2.2.1 — 21 July 2026

Warnings and errors appear in the Event Log as warnings and errors. Before, they all appeared as ordinary lines.

## 2.2 — 19 June 2026

A watchdog limit for a plugin that no longer exists was removed.

## 2.1 — 19 June 2026

The watchdog treats EcoFlow Cloud as wedged after an hour of quiet instead of twelve, now that it checks its devices every few seconds.

## 2.0 — 29 May 2026

- **The plugin watchdog**, which finds the plugins that run your devices and restarts one that has crashed or stopped hearing from its devices, starting in Dry-run.
- Z-Wave devices are judged on whether Indigo has marked them in error, rather than on silence, which had been reporting healthy but unused lights.

## 1.1 — 29 April 2026

The left-out list, and the menu items to manage it.

## 1.0 — 29 April 2026

First release: a check of every device, with one Pushover message for everything found offline.
