# Home Assistant support for Tuya BLE devices

## Overview

This integration is an amalgamation of a number of community maintained forks. It should be considered **unstable** quality at this time.

See full list of forks:
https://github.com/ha-tuya-ble/ha_tuya_ble/issues/1


_Inspired by code of [@redphx](https://github.com/redphx/poc-tuya-ble-fingerbot) & forked from https://github.com/PlusPlus-ua/ha_tuya_ble_ 

_Original HASS component forked from https://github.com/PlusPlus-ua/ha_tuya_ble_

_This forks base is from https://github.com/markusg1234/ha_tuya_ble_


## Installation

Place the `custom_components` folder in your configuration directory (or add its contents to an existing `custom_components` folder). Alternatively install via [HACS](https://hacs.xyz/).

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ha-tuya-ble&repository=ha_tuya_ble&category=integration)

## Usage

After adding to Home Assistant integration should discover all supported Bluetooth devices, or you can add discoverable devices manually.

With **Keep BLE connection open** enabled, the integration checks the held link
every 30 seconds. After detecting a lost link, it marks entities unavailable
following the existing ten-minute disconnect grace period. The last readings
remain in history. BTH08 thermometers become unavailable immediately when a
disconnect is detected, without that grace period; a missed disconnect callback
is detected by the next 30-second link check. The idle disconnect delay applies
only when **Keep BLE connection open** is disabled. These availability checks
inspect the connection state reported by Home Assistant, including when using a
Bluetooth proxy; they do not expire a connected device merely because its
readings are unchanged.

The integration works locally, but connection to Tuya BLE device requires device ID and encryption key from Tuya IOT cloud. It could be obtained using the same credentials as in the previous official Tuya integration. To obtain the credentials, please refer to official Tuya integration [documentation](https://web.archive.org/web/20231228044831/https://www.home-assistant.io/integrations/tuya/) [[1]](https://github.com/home-assistant/home-assistant.io/blob/a4e6d4819f1db584cc66ba2082508d3978f83f7e/source/_integrations/tuya.markdown)

Newer protocol-v2 devices require a matching 16-character `localKey` and
`secKey`. If Tuya IoT OpenAPI omits `secKey`, setup asks whether the device is
owned by **Smart Life** or **Tuya Smart**, signs in to that mobile service once,
and imports both keys atomically. Mobile session tokens are not stored, and the
integration never logs in to the mobile API in the background.

Tuya's mobile API is private and its versioned application profiles can expire.
Interactive captcha, MFA, social, and QR logins are not automated. If automatic
retrieval fails, the existing manual setup form is prefilled with the OpenAPI
device data so the key pair can be completed from another trusted source.
Classic devices that genuinely do not use `secKey` can leave it empty.

## Supported devices list

See a device marked Experimental you have? We could use real world testing feedback (send in a pull request with testing notes, or open an issue for gaps)

<table>
  <thead>
    <tr>
      <th>Category</th>
      <th>Category ID</th>
      <th>Device / Model</th>
      <th>Product ID</th>
      <th>Notes</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td rowspan="9"><strong>Fingerbots</strong></td>
      <td rowspan="9"><code>szjqr</code></td>
      <td>Fingerbot</td>
      <td><code>ltak7e1p</code>, <code>y6kttvd6</code>, <code>yrnk7mnn</code>, <code>nvr2rocq</code>, <code>bnt7wajf</code>, <code>rvdceqjh</code>, <code>5xhbk964</code></td>
      <td>Original device, first in category, powered by CR2 battery.</td>
    </tr>
    <tr>
      <td>Adaprox Fingerbot</td>
      <td><code>y6kttvd6</code></td>
      <td>Built-in battery with USB type C charging.</td>
    </tr>
    <tr>
      <td>Fingerbot Plus</td>
      <td><code>blliqpsj</code>, <code>ndvkgsrm</code>, <code>yiihr7zh</code>, <code>neq16kgd</code>, <code>mknd4lci</code>, <code>riecov42</code>, <code>bs3ubslo</code>, <code>6jcvqwh0</code>, <code>h8kdwywx</code></td>
      <td>Almost same as original, has sensor button for manual control. See programming note below.</td>
    </tr>
    <tr>
      <td>CubeTouch 1s</td>
      <td><code>3yqdo5yt</code></td>
      <td>Built-in battery with USB type C charging.</td>
    </tr>
    <tr>
      <td>CubeTouch II</td>
      <td><code>xhf790if</code></td>
      <td>Built-in battery with USB type C charging.</td>
    </tr>
    <tr>
      <td>Tuya BLE Switch Robot (SB02)</td>
      <td><code>4ctjfrzq</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Tuya BLE Fingerbot SM-FB-01B</td>
      <td><code>gnpbj0bq</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Nedis SmartLife Finger Robot</td>
      <td><code>yn4x5fa7</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Finger Robot CBF02V2</td>
      <td><code>bo25vaxy</code></td>
      <td>Click and Switch modes, hold time, 0-30 position controls, battery and reported charge status. Invert switch status adjusts the on/off indication without moving the arm.</td>
    </tr>
    <tr>
      <td rowspan="6"><strong>Temperature and humidity sensors</strong></td>
      <td rowspan="6"><code>wsdcg</code>, <code>zwjcy</code></td>
      <td>Soil moisture sensor</td>
      <td><code>ojzlzzsw</code>, <code>gpkyrocn</code>, <code>gvygg3m8</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>SRB-PM01 Soil Moisture Sensor</td>
      <td><code>jabotj1z</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Temperature Humidity Sensor</td>
      <td><code>jm6iasmb</code>, <code>tr0kabuq</code>, <code>iv7hudlj</code>, <code>vlzqwckk</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Temperature Humidity Sensor SS302</td>
      <td><code>6lbesej0</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>TH05 Temperature Sensor</td>
      <td><code>vyfoip9h</code>, <code>1jvidcsf</code></td>
      <td>Experimental</td>
    </tr>
    <tr>
      <td>Soil Thermo-Hygrometer</td>
      <td><code>tv6peegl</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td><strong>Meat thermometers</strong></td>
      <td><code>swtz</code></td>
      <td>BTH08 Smart Meat Thermometer</td>
      <td><code>o3nnpkat</code></td>
      <td>Six probes with target temperatures, countdown controls and per-probe alarms; battery status, temperature unit and a Silence alarm button.</td>
    </tr>
    <tr>
      <td><strong>CO2 sensors</strong></td>
      <td><code>co2bj</code></td>
      <td>CO2 Detector</td>
      <td><code>59s19z5m</code>, <code>wmb2xzj6</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td rowspan="28"><strong>Smart Locks</strong></td>
      <td rowspan="28"><code>ms</code>, <code>jtmspro</code></td>
      <td>Smart Lock</td>
      <td><code>ludzroix</code>, <code>isk2p555</code>, <code>gumrixyt</code>, <code>uamrw6h3</code>, <code>sidhzylo</code>, <code>mqc2hevy</code>, <code>7a4xvbtt</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Primebras Athenas Lock</td>
      <td><code>6fibxtph</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Foxgard Smart Fingerprint Door Lock</td>
      <td><code>99gv5nmz</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Guard Dog Security Smart Lock (BS_PLD01)</td>
      <td><code>wgv4haro</code></td>
      <td>Experimental</td>
    </tr>
    <tr>
      <td>Pulido PLD_P130 Smart Lever Lock</td>
      <td><code>0qxp5u7s</code></td>
      <td>Fingerprint and BLE unlock. DP 33 (<code>automatic_lock</code> in the Tuya cloud) is exposed as Free passage mode.</td>
    </tr>
    <tr>
      <td>HU06 Smart Lock</td>
      <td><code>stugc8dl</code></td>
      <td>Experimental</td>
    </tr>
    <tr>
      <td>Raybuke K7 Pro+</td>
      <td><code>xicdxood</code></td>
      <td>Supports BLE unlock and other small features.</td>
    </tr>
    <tr>
      <td>Fingerprint Smart Lock</td>
      <td><code>k53ok3u9</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>T55D</td>
      <td><code>bvclwu9b</code></td>
      <td>Battery &amp; Door status.</td>
    </tr>
    <tr>
      <td>Gimdow A1 Pro Max</td>
      <td><code>rlyxv7pe</code></td>
      <td>Experimental.</td>
    </tr>
    <tr>
      <td>A1 Ultra-JM</td>
      <td><code>hc7n0urm</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>LA-01 Smart lock</td>
      <td><code>oyqux5vv</code></td>
      <td>Experimental.</td>
    </tr>
    <tr>
      <td>B16</td>
      <td><code>ajk32biq</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>CS-9 Smart Fingerprint Lock</td>
      <td><code>pyawczjj</code></td>
      <td>Experimental.</td>
    </tr>
    <tr>
      <td>Smart Cylinder Lock</td>
      <td><code>z7lj676i</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>TEKXDD Fingerprint Smart Lock</td>
      <td><code>okkyfgfs</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Orion Smart Door Handle Lock</td>
      <td><code>a6nttc41</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Smart Cylinder Lock (LVD11_BK)</td>
      <td><code>hs21i377</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Smart Lock</td>
      <td><code>kholoaew</code></td>
      <td>Partial.</td>
    </tr>
    <tr>
      <td>CentralAcesso</td>
      <td><code>ebd5e0uauqx0vfsp</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Drawer Lock CTL20H / CTL20H_8018 SmartLock</td>
      <td><code>y2yaegze</code>, <code>qcrilcpr</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Drawer Lock CTL20 SmartLock</td>
      <td><code>tkbdvrzr</code></td>
      <td>Unlock button via DP71; needs the <code>ble_unlock_check</code> value from the cloud (unlock once from the app, then reload credentials) or entered in the options</td>
    </tr>
    <tr>
      <td>Gainsborough Liberty BLE Lock (GGC01HA)</td>
      <td><code>yfqp0shy</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>BSTUOKEY Invisible Lock</td>
      <td><code>kpn4zaf7</code></td>
      <td>Invisible induction lock.</td>
    </tr>
    <tr>
      <td>XCase NX-4964 Lock Box</td>
      <td><code>qicggi0m</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>EL605A Knob Lock</td>
      <td><code>2hmqh0ty</code></td>
      <td>BLE unlock via DP71. Requires the FD50 device-info handshake.</td>
    </tr>
    <tr>
      <td>Smart Lock C-014S</td>
      <td><code>djrqe0q6</code></td>
      <td>Experimental. BLE unlock via DP71, lock via DP46, state from DP47 (no separate unlock button; the lock entity covers it). FD50 device-info handshake enabled. Battery, alarm, unlock-method counters, auto-lock, volume, double verification and doorbell exposed.</td>
    </tr>
    <tr>
      <td>8052F66 Smart Lock</td>
      <td><code>dappsdq4</code></td>
      <td>Experimental. Lock/unlock via DP33, momentary BLE open via DP71, battery, alarm, last-used user IDs, auto-lock delay, volume and double verification.</td>
    </tr>
    <tr>
      <td>Example Product Securosmart lock</td>
      <td><code>uyf1ewof</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td rowspan="3"><strong>Climate</strong></td>
      <td><code>wk</code></td>
      <td>Thermostatic Radiator Valve</td>
      <td><code>drlajpqc</code>, <code>nhj2j7su</code>, <code>zmachryv</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td><code>wkf</code></td>
      <td>Thermostatic Radiator Valve</td>
      <td><code>llflaywg</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td><code>qn</code></td>
      <td>MaXpeedingRods Diesel (parking) Heater</td>
      <td><code>vmdizama</code></td>
      <td>Experimental. On/off (DP1) and set point (DP2) via climate; heat exchanger temperature (DP3, blank while off), mode (DP4), level (DP5, settable 1-3) and work state (DP11). The heater ignores level while in its thermostat mode.</td>
    </tr>
    <tr>
      <td><strong>Smart water bottle</strong></td>
      <td><code>znhsb</code></td>
      <td>Smart water bottle</td>
      <td><code>cdlandip</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td rowspan="3"><strong>Irrigation computer</strong></td>
      <td rowspan="3"><code>ggq</code>, <code>slj</code></td>
      <td>Irrigation computer</td>
      <td><code>6pahkcau</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>2-outlet irrigation computer</td>
      <td><code>hfgdqhho</code>, <code>fnlw6npo</code>, <code>qycalacn</code>, <code>jjqi2syk</code>, <code>jntxv3q4</code></td>
      <td>Also known as: SGW02, SGW08, YZD02B, MOES BWV-YC02-EU-GY, Kogan SmarterHome KASMWATMRDA / KASMWTV2LVA.</td>
    </tr>
    <tr>
      <td>RESTMO BT Water Meter (FML026A)</td>
      <td><code>mqqna0px</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td rowspan="7"><strong>Covers</strong></td>
      <td rowspan="7"><code>cl</code></td>
      <td>Moes Roller Blind Motor</td>
      <td><code>4pbr8eig</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Amazon HeyBlinds</td>
      <td><code>vlwf3ud6</code>, <code>v3fzfd2y</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Tuya Smart Curtain Robot</td>
      <td><code>kcy0x4pi</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Curtain Robot (rechargeable)</td>
      <td><code>cq7xquhj</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Blinds Drive</td>
      <td><code>qqdxfdht</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>LY Curtain Motor Robot</td>
      <td><code>ulughw4g</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>AOK AM24 Venetian Blinds Motor</td>
      <td><code>dy4dh1q0</code></td>
      <td>Experimental.</td>
    </tr>
    <tr>
      <td>Roller Blind Robot RSH-MC27</td>
      <td><code>ousymtkt</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td rowspan="9"><strong>Water valve controller</strong></td>
      <td rowspan="9"><code>sfkzq</code></td>
      <td>Water valve controller</td>
      <td><code>nxquc5lb</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>NOUS L11 Bluetooth Smart Garden Water Timer</td>
      <td><code>46zia2nz</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>WT-03W Diivoo Smart Water Timer for Garden Hose</td>
      <td><code>1fcnd8xk</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>ZX-7378 Smart Irrigation Controller</td>
      <td><code>ldcdnigc</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Rainpoint TTV102B</td>
      <td><code>e1poaiwa</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Valve controller</td>
      <td><code>svhikeyq</code>, <code>0axr5s0b</code>, <code>d4vpmigg</code></td>
      <td>Also known as YZD05 water valve/irrigation timer.</td>
    </tr>
    <tr>
      <td>HCT-611 Water Timer</td>
      <td><code>tqzkwarw</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Unistyle WT-04W Water Timer</td>
      <td><code>ojrvmfkk</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>MoistenLand Water Timer</td>
      <td><code>8t5hebn0</code></td>
      <td>Experimental</td>
    </tr>
    <tr>
      <td rowspan="6"><strong>Lights</strong></td>
      <td rowspan="6">Multiple (e.g. <code>dd</code>, <code>dj</code>)</td>
      <td>Strip Lights / Magiacous RGB light bar</td>
      <td><code>nvfrtxlq</code></td>
      <td rowspan="4">Most BLE light products should be supported as the Light class tries to get device description from the cloud when they are added. But only Strip Lights (category_id 'dd') Magiacous RGB light bar (product_id 'nvfrtxlq') has been tested.<br><br>See note on Bluetooth Mesh light compatibility below.</td>
    </tr>
    <tr>
      <td>Magiacous Floor Lamp</td>
      <td><code>umzu0c2y</code></td>
    </tr>
    <tr>
      <td>Comfamoli Sunset Lamp</td>
      <td><code>6jxcdae1</code></td>
    </tr>
    <tr>
      <td>RGB Strip Light</td>
      <td><code>0qgrjxum</code></td>
    </tr>
    <tr>
      <td>LED BULB B509Z2</td>
      <td><code>bpqbwf8y</code></td>
      <td>Experimental</td>
    </tr>
    <tr>
      <td>MiBoxer BS64 Stair Light Controller</td>
      <td><code>c2twgywo</code></td>
      <td>Experimental. The light switches the controller between On and Off mode (Auto, sensor triggered, reads as off) and sets brightness and colour temperature. Mode and auto effect selects, step time and light off delay numbers. Uses legacy key derivation even when a secKey is issued.</td>
    </tr>
    <tr>
      <td><strong>Wireless switches</strong></td>
      <td><code>wxkg</code></td>
      <td>Arlec Smart Button</td>
      <td><code>kpzc6pm8</code>, <code>ja5osu5g</code></td>
      <td>Single/Double click and Long press support via events.</td>
    </tr>
    <tr>
      <td rowspan="3"><strong>Battery</strong></td>
      <td rowspan="3"><code>dcb</code></td>
      <td>Parkside Performance Smart Battery 4Ah</td>
      <td><code>z5ztlw3k</code>, <code>vllfabvs</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Parkside Performance Smart Battery 8Ah</td>
      <td><code>ajrhf1aj</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td>Parkside Performance Smart Battery 12Ah</td>
      <td><code>fay1puxy</code></td>
      <td>—</td>
    </tr>
    <tr>
      <td><strong>Humidifier</strong></td>
      <td><code>jsq</code></td>
      <td>Dituo DT-T2190A Aroma Diffuser</td>
      <td><code>if1nolcm</code></td>
      <td>Experimental</td>
    </tr>
    <tr>
      <td><strong>Robot mowers</strong></td>
      <td><code>gcj</code></td>
      <td>Parkside Robot Mower PAMRC 250 A1 (BT) City</td>
      <td><code>9hdajpiw</code></td>
      <td>Lawn mower entity (start / pause / dock), command and schedule buttons, battery, activity, warning, error and work logs, schedule and zones, running time, rain delay, rain mode, hedgehog protection and blade stop. Experimental</td>
    </tr>
    <tr>
      <td rowspan="2"><strong>Cooking thermometers</strong></td>
      <td rowspan="2"><code>swtz</code></td>
      <td>Lidl GRILLMEISTER Bluetooth Cooking Thermometer</td>
      <td><code>iv13iqhf</code></td>
      <td>Two probe temperatures and battery. An unplugged probe reads 0 °C.</td>
    </tr>
    <tr>
      <td>Lidl GRILLMEISTER Grill Thermometer GTGT 2.4 A2 (BBQ-SHUNKANG)</td>
      <td><code>3rzngbyy</code></td>
      <td>Two probe temperatures and battery. An unplugged probe reads 0 °C.</td>
    </tr>
    <tr>
      <td><strong>Smart toilets</strong></td>
      <td><code>mt</code></td>
      <td>TopToilet Luxe Silver Connect V2 (any <code>mt</code> product uses the same mapping)</td>
      <td><code>axcgw2ox</code></td>
      <td>Power, night light, deodorization, economy mode, automatic lid; seat temperature level (off, low, medium, high), water temperature level (off, 33, 37, 40 °C) and current temperatures. Legacy key derivation. Experimental</td>
    </tr>
  </tbody>
</table>

### BTH08 Meat Thermometer

Saved devices load even when powered off or outside Bluetooth range. Entities
remain unavailable until a connection is established; a new advertisement
wakes the initial connection attempt.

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

Target temperatures use whole-degree steps (1 °C), matching the device and
official app. Temperature datapoints retain their Tuya scale of 1.
Targets and countdowns show unknown until their datapoint is received or a
setting is written. The minimum allowed target (-30 °C) is not a default
reported by the device. Reports may arrive incrementally after reconnecting.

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

The **Silence alarm** button sends `false` to DP44 to acknowledge a sounding
countdown or temperature-target alarm. Hardware tests confirmed that this can
stop the buzzer without muting subsequent alarms. The thermometer did not
report DP44 in response to remote writes or a physical button press, so DP44
does not indicate whether the alarm is enabled or how it was silenced. This
replaces **Alarm switch (unverified)**. Update any dashboard controls or
automations to use the new button (`button.press`) and remove the old switch
entity if it remains listed as unavailable.

Six countdown-alarm binary sensors decode DP22's bitmap, with bits 0–5
corresponding to probes 1–6. Hardware tests verified slots 1 (`01`), 4 (`08`),
5 (`10`) and 6 (`20`). Both the physical button and the DP44 command
clear the active alarm bit; a change to `00` does not identify which button was
used. When slots 5 and 1 expired a couple of seconds apart, the thermometer
reported their bits in succession, not together. Simultaneous alarm bits and
whether one button press clears more than one alarm are unverified. These
sensors track the reported alarm independently of probe presence.

Six target-temperature alarm binary sensors decode DP23's bitmap, also using
bits 0–5 for probes 1–6. Hardware tests verified slot 4 (`08`) and slot 5
(`10`) while DP22 stayed clear. The sensors follow the thermometer's alarm
report, not a comparison of the current and target temperatures. For example,
slot 5 cleared after the Silence alarm command while still above target, then
reported a new alarm when warmed again after cooling.

Both sets of alarm sensors become unavailable when the held BLE connection
is lost. After reconnecting, each set remains unknown until its own bitmap
is reported again.

### Fingerbots Programming Note
All features available in Home Assistant, programming (series of actions) is implemented for Fingerbot Plus.
For programming exposed entities: 'Program' (switch), 'Repeat forever', 'Repeats count', 'Idle position' and 'Program' (text). Format of program text is: `position[/time];...` where position is in percents, optional time is in seconds (zero if missing).

### Lights Compatibility Note
Note that some light products are using Bluetooth Mesh protocols and not BLE and so aren't compatible with this integration. That's probably the case if your product isn't at least found (even if non-working) by this integration.

## Note that the original hasn't been updated in a long time, still, Support original developer @PlusPlus-ua:

I am working on this integration in Ukraine. Our country was subjected to brutal aggression by Russia. The war still continues. The capital of Ukraine - Kyiv, where I live, and many other cities and villages are constantly under threat of rocket attacks. Our air defense forces are doing wonders, but they also need support. So if you want to help the development of this integration, donate some money and I will spend it to support our air defense.
<br><br>
<p align="center">
  <a href="https://www.buymeacoffee.com/3PaK6lXr4l"><img src="https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png" alt="Buy me an air defense"></a>
</p>
