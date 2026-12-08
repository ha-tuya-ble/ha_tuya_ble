# BTH08 Smart Meat Thermometer

[Supported devices](../../README.md#supported-devices-list) · Category `swtz` · Product `o3nnpkat`

## Controls and readings

- Six probe temperatures and target temperatures in °C. Targets range from
  −30 to 300 °C with a 1 °C setting step.
- Six countdowns in minutes, from 0 to 1440 with a one-minute setting step.
  Zero means expired or stopped; absent probes make their countdowns unavailable.
- Battery percentage, battery state, and a °C/°F display-unit selector.
- Targets and countdowns remain unknown until reported or set.

## Availability

Saved devices can load while offline and connect when an advertisement arrives.
Probe availability follows DP16's presence bitmap: bits 0–5 identify slots 1–6.
Before its first report, a temperature report makes that probe available;
malformed presence data makes probes unavailable. Cached readings are retained.

With **Keep BLE connection open** enabled, a detected disconnect makes the
thermometer unavailable immediately. After 30 seconds without datapoint reports,
the integration checks the BLE link and recovers a lost connection. Unchanged
temperatures alone do not make a connected device unavailable.

## Alarms

| Datapoint | Purpose | Hardware-verified slots |
| --- | --- | --- |
| DP22 | Countdown alarm bitmap | 1, 4, 5, 6 |
| DP23 | Target-temperature alarm bitmap | 4, 5 |
| DP44 | Silence alarm command: write `false` | Countdown and temperature alarms |

Each bitmap has six binary sensors, with bits 0–5 corresponding to slots 1–6.
Sensors follow the device's alarm reports, not a local temperature comparison.
After a held-link disconnect, they remain unknown until their bitmap is reported
again. Acknowledging an alarm can clear it while the probe is still above target.

**Silence alarm** stops the current buzzer without preventing a later alarm.
DP44 is not a reported switch state or a physical-button event; an alarm clearing
does not identify how it was acknowledged. Replace uses of the old **Alarm switch
(unverified)** with `button.press`, and remove its unavailable entity if needed.

## Limitations

Other alarm slots use the inferred bit layout. Simultaneous alarms and whether
one command clears multiple alarms are unverified. Reported countdown values
above 1440 remain unexplained and are not clamped. Countdown controls were not
found in the official app used during testing.
