# BTH08 Smart Meat Thermometer

[Back to supported devices](../../README.md#supported-devices-list)

- Tuya category: `swtz`
- Product ID: `o3nnpkat`

## Connection and availability

Saved devices load even when powered off or outside Bluetooth range. Entities
remain unavailable until a connection is established; a new advertisement
wakes the initial connection attempt.

With **Keep BLE connection open** enabled, the thermometer becomes unavailable
immediately when a disconnect is detected, without the usual ten-minute grace
period. A missed disconnect callback is detected by the next 30-second link
check. The last readings remain in history.

## Probe temperatures

Probe temperature availability follows the DP16 raw presence bitmap, rather
than the last reported temperature: unplugged probes retain cached readings.
Runtime captures show `00` with no probe, `08` with a probe in slot 4 and
`20` with a probe in slot 6.
Bits 0–5 correspond to slots 1–6, confirmed by runtime captures including `01`
for slot 1, `02` for slot 2 and `14` for slots 3 and 5 together.
Before DP16 first arrives after startup,
a temperature report received by the integration makes that probe available.
Once DP16 arrives, its bitmap takes precedence over cached temperatures;
malformed presence data leaves probes unavailable. Existing entity keys and
temperature history are preserved.

## Target temperatures

Target temperatures use whole-degree steps (1 °C), matching the device and
official app. Temperature datapoints retain their Tuya scale of 1.
Targets and countdowns show unknown until their datapoint is received or a
setting is written. The minimum allowed target (-30 °C) is not a default
reported by the device. Reports may arrive incrementally after reconnecting.

## Countdowns

The six countdown controls display minutes, with a range of 0–1440 and a
one-minute setting step. DPs 24, 25, 26, 27, 40 and 41 use whole minutes,
matching the Tuya schema. Runtime captures about 74 seconds apart show every
countdown decrementing by one, including DP40 changing from `60` to `59`.
This supersedes the earlier interpretation of raw values as seconds.
Reads and writes use minutes directly: a one-minute setting sends `1`,
and a five-minute setting sends `5`. Countdown states are
published only when the displayed minute or availability changes; zero is
reported at expiry. Countdown controls are unavailable for absent probes,
using the same presence check as their temperatures. Previously observed raw
values above the schema's 1440-minute maximum remain unexplained and are not
silently clamped. One-minute writes, expiry reports of zero and physical
countdown alarms were verified on slots 1, 4, 5 and 6. A countdown control has
not been found in the official app used during runtime testing.

## Silence alarm

The **Silence alarm** button sends `false` to DP44 to acknowledge a sounding
countdown or temperature-target alarm. Hardware tests confirmed that this can
stop the buzzer without muting subsequent alarms. The thermometer did not
report DP44 in response to remote writes or a physical button press, so DP44
does not indicate whether the alarm is enabled or how it was silenced. This
replaces **Alarm switch (unverified)**. Update any dashboard controls or
automations to use the new button (`button.press`) and remove the old switch
entity if it remains listed as unavailable.

## Alarm sensors

### Countdown alarms (DP22)

Six countdown-alarm binary sensors decode DP22's bitmap, with bits 0–5
corresponding to probes 1–6. Hardware tests verified slots 1 (`01`), 4 (`08`),
5 (`10`) and 6 (`20`). Both the physical button and the DP44 command
clear the active alarm bit; a change to `00` does not identify which button was
used. When slots 5 and 1 expired a couple of seconds apart, the thermometer
reported their bits in succession, not together. Simultaneous alarm bits and
whether one button press clears more than one alarm are unverified. These
sensors track the reported alarm independently of probe presence.

### Target-temperature alarms (DP23)

Six target-temperature alarm binary sensors decode DP23's bitmap, also using
bits 0–5 for probes 1–6. Hardware tests verified slot 4 (`08`) and slot 5
(`10`) while DP22 stayed clear. The sensors follow the thermometer's alarm
report, not a comparison of the current and target temperatures. For example,
slot 5 cleared after the Silence alarm command while still above target, then
reported a new alarm when warmed again after cooling.

### Availability

Both sets of alarm sensors become unavailable when the held BLE connection
is lost. After reconnecting, each set remains unknown until its own bitmap
is reported again.
