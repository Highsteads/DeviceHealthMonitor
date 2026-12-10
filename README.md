# Device Health Monitor

**Tells your phone when a device in Indigo stops answering, and restarts a plugin that has stopped working.**

**Version:** 2.18.0 | **Author:** CliveS & Claude | **Needs:** Indigo 2022.1 or later and the Pushover plugin

**[Read the full guide](https://highsteads.github.io/DeviceHealthMonitor/)** — setting up, what everything means, and what to do when something goes wrong.

---

## What it does

This plugin keeps an eye on the devices in [Indigo](https://www.indigodomo.com) that talk to the house over a network or a radio, and sends a message to your phone through Pushover when one of them goes quiet. It has no devices of its own — you install it, check a few settings, and it works in the background.

- **Checks your devices every 10 minutes,** or every 5, 15 or 30, using the right test for each kind of device.
- **Sends one message for everything found offline** in a check, and tells you about each outage once, not at every check.
- **Asks a mains Zigbee light or Z-Wave node whether it is there** before calling it offline, because a light nobody has used for a while is quiet but perfectly healthy.
- **Lets a device be quiet or away on purpose.** A cupboard door sensor can be allowed days of silence, and a washing machine plug switched off at the wall can be allowed to be away for a fortnight, while one that never comes back is still reported.
- **Tracks batteries.** One report in the plugin menu lists what is low, what has stopped reporting, which cell each device takes, and what to buy, added up by cell type. A Pushover message for low batteries is available and starts off.
- **Watches the plugins themselves** and can restart one that has crashed or stopped hearing from its devices. It starts in a trial mode where it only tells you what it would restart.

## What it watches

| Your devices | Through |
|---|---|
| Zigbee lights, plugs and sensors | Zigbee2MQTT Bridge |
| Shelly Plus, Pro, Gen 3 and Gen 4 | Shelly Direct |
| Shelly Gen 1 relays and plugs | Shelly Gen 1 |
| Z-Wave devices | Indigo's own Z-Wave |
| Ecowitt weather sensors | Ecowitt Weather Station |
| ESPHome devices | ESPHome Bridge |
| Evohome radiator valves | RAMSES ESP |

The plugin watchdog works with almost any plugin that runs devices.

## Installing

1. Go to the [Releases page](https://github.com/Highsteads/DeviceHealthMonitor/releases/latest) and download `DeviceHealthMonitor.indigoPlugin.zip`
2. Unzip the downloaded file — you will get `DeviceHealthMonitor.indigoPlugin`
3. Double-click `DeviceHealthMonitor.indigoPlugin` — Indigo will install it automatically

## Setting it up

1. Make sure the Pushover plugin is installed and sends messages to your phone.
2. Open **Plugins → Device Health Monitor → Configure**, look over the settings, and click **Save**. The ones it starts with suit most houses.
3. Choose **Plugins → Device Health Monitor → Scan Devices Now**. Anything already offline appears in the Event Log and in a Pushover message.
4. Give any device that is quiet or switched off on purpose its own allowance, as the guide explains.

The [full guide](https://highsteads.github.io/DeviceHealthMonitor/) goes through each step, explains every setting, and covers what to do if something does not work.

## What's new

**v2.18.0** — Battery tracking. **Show Battery Report** in the plugin menu lists low batteries, devices that are not reporting, the cell each one takes (from the bundled Battery Notes library, or what you set yourself) and what to buy. It notices a changed battery. A Pushover message for low batteries is in Configure and starts off, so a house with its own battery messages does not get them twice. The cell types come from a library and are not yet proven on every make.

**v2.17.3** — No change to how the plugin works: a note in its code and the guide's table now say that Shelly Direct 4.7.0 marks a Shelly that stops answering with an error in Indigo.

**v2.17.2** — A plugin that is quiet for more than twelve hours a day is no longer restarted three times and paged every night: once its long quiet has outlasted the restarts and it has spoken by itself, the next one gets a single restart, unless it goes on a quarter longer than the one before (counted as a day at most), when it is treated as a plugin that has gone quiet, so a death soon after a long outage is still paged within a day and a half. A plugin with a long time limit of its own gets one restart a day once restarts are not helping, as the message says. A stopped plugin's **needs attention** is always high priority, and a plugin first seen stopped just before another's second look gets its own ninety seconds on.

**v2.17.1** — A plugin that stops running is restarted about a minute and a half after it is first seen stopped, not at the next check ten minutes later, and one that is running again by then is left alone. A plugin that writes to its devices as it starts, and whose limit had been stretched to fit long quiet spells, no longer takes days to raise a high-priority message when it really dies. An outage followed by a wedge on the same day brings one high-priority message, not two.

**v2.17.0** — Includes 2.16.0, which was not released by itself. A quiet plugin is restarted up to its daily limit as before, and once a whole day's restarts have brought nothing back it gets one restart a day and one message a week, until one of its devices is heard from. A plugin whose devices are quiet for long spells has its limit stretched to fit them, for as long as the spells last. Devices of a plugin that has stopped are not reported while the watchdog is looking after it, Add Offline Devices to Exclusions keeps your notes in the file, the Configure dialog refuses a setting the plugin cannot use, and a Pushover outage is logged once.

**v2.16.0** — The plugin watchdog no longer restarts a quiet plugin night after night: if a restart brings nothing back, it stops restarting it for being quiet and says so once. Its messages are in plain English, it works with the 30-minute scan interval, and a mistake in its rules file no longer brings back restarts the file was stopping. A device held back while someone is out is no longer announced as recovered.

**v2.15.2** — Housekeeping only: nothing changes in how the plugin works. The long version history at the top of plugin.py now lives only in the changelog.

**v2.15.1** — A Pushover message that could not be sent is explained in plain words in the Event Log, such as "the Pushover plugin could not send it, most often because the internet is down". Nothing else changes.

**v2.15.0** — Messages are in plain English with the device named in the title, such as "Twigs Plug has stopped answering". A device that keeps dropping out sends one message saying so once it has gone more than three times in a week, then stays quiet until it has settled for two days, and a drop that lasts three hours is always sent. The daily reminder says when each device was last heard from, and waits until a device has been offline for 12 hours.

**v2.14.2** — The time a Zigbee or ESPHome device was last seen is read in every format they use, and if one still cannot be read the Event Log says so, rather than that device's "not seen for" check quietly stopping.

**v2.14.1** — A watched device that is disabled in Indigo no longer drops out in silence. The Event Log says when one is disabled and when it is enabled again, and a device re-enabled while still offline is reported again.

**v2.14.0** — An alert that Pushover refused is no longer lost for good. Once a day (9 am by default) one message lists every device still offline, so a lost alert reaches you within a day. A Pushover plugin that has stopped running now counts as a failed send, and the alert is retried.

**v2.13.1** — Three plugin-watchdog fixes. A restart that keeps failing no longer sends an urgent message at every check. The "needs attention" message is retried if Pushover could not send it. The watchdog waits 10 minutes after the plugin starts, or after the Mac has slept, before judging any plugin.

**v2.13.0** — A device that goes out with the household is not reported offline while someone is away. A car battery monitor drops off the network whenever the car is driven, so it was reported on every trip. You name the device in a file you write yourself; see the guide.

**v2.12.0** — An Ecowitt gateway or sensor that stops sending is reported. The plugin judged Ecowitt devices on when a device last changed, and Ecowitt updates its gateway every minute even when no reading arrives, so a dead gateway was never reported.

**v2.11.0** — A Shelly Gen 1 device that stops answering is reported, the auto-discovered stale threshold setting works after the first run, and a dry run no longer sends a message at every check.

**v2.10.2** — A Zigbee device is treated as battery-powered if Zigbee2MQTT says it runs on a battery, so a sleeping device is no longer asked a question it cannot answer.

**v2.10.1** — While the plugin waits for a Zigbee device to answer, it no longer announces the device as recovered.

Every version is listed in the [version history](https://highsteads.github.io/DeviceHealthMonitor/changelog.html).

## Acknowledgements

The battery types come from the [Battery Notes](https://github.com/andrew-codechimp/HA-Battery-Notes) library by Andrew Jackson, used under its MIT licence. The licence text ships with the plugin as `BATTERY_NOTES_LICENSE.txt`.

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
