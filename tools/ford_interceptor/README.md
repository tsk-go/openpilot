# The Police Interceptor on openpilot, from A to Z

A 2020 Ford Police Interceptor Utility, 3.3L hybrid AWD, driven by a comma 3X on branch `ford-interceptor`. It was sold without the
windshield camera and the cruise radar, with regular cruise only, and with its blind spot modules switched off. This file holds what
the code can't show: the wiring, the settings changed in the car with their old values, what was measured, and how to build it again. What each patch does
in the code is in `CLAUDE.md` (F1, F2, ...).

The car's identity is left out on purpose (this repo is public): no VIN, no raw drive logs, no photos.

## Where it stands (Dec 30, 2026)

| | |
|---|---|
| Steering | Works, no minimum speed. Good on open road from ~17 mph, with Ford Controller on **BluePilot Curvature**. In town it was weak: the power steering follows the curvature at 9 deg of wheel a second only. Since F17 the path angle does the rest (22 deg/s or more, up to ~90 deg of wheel): clearly better on its first drive. It stops at ~85 deg of wheel at 10 mph (section 8). Corners at an intersection stay the driver's |
| Gas and brake, stop and go | Works. First road test Dec 30, up to 28 mph |
| Car's own cruise button | Works |
| Comma goes on and off with the key | Works. Shutting itself off parked and waking with the key: not seen yet |
| Blind spot warning | Works since Dec 30, settings only (section 3). On the comma: both modules "on", a car seen on the left for 2 s and openpilot with it; none passed on the right yet |

"CAN Bus Disconnected" for a few seconds as openpilot disengages, then a new drive (Dec 30, once in 13 minutes): not the wiring but two equal
messages at once, F16. `errors.py` shows such things.

Keep on, always: **Alpha Longitudinal** (off: the brakes refuse as soon as the cruise is set) and **Use CAN Ignition Only** (off: the brakes
hear no camera at the start, refuse, and the cruise button is dead).

## 1. The car

| Module | Address | Software | Note |
|---|---|---|---|
| Power steering (PSCM) | 0x730 | `L1MC-14D003-AL`, calibration `L1MC-14D004-BL`, part `L1MC-3F964-BL` | In upstream's Explorer list |
| Brakes (ABS) | 0x760 | `L1MC-2D053-BJ`, part `L1MC-2C219-CD`, calibration level `L1MC-2C219-CH` | In upstream's Explorer list. Police brakes, column shifter |
| Engine computer (PCM) | 0x7E0 | `LB5A-14C204-FRB` | Police calibration. Not reachable from the comma's bus |
| Body computer (BdyCM) | 0x726 | | Not reachable from the comma's bus |
| Dashboard (IPC) | 0x720 | | Not reachable from the comma's bus |
| Blind spot, left and right (SODL, SODR) | 0x7C4, 0x7C6 | `LB5T-14D368-CC` / `-DC`, parts `LB5T-14C689-CD` / `-DD` | In the car from the factory; Ford's police option "Perimeter Alert" uses them too |
| Camera, radar | 0x706, 0x764 | | Not in the car |

## 2. Wiring

comma's Ford Q4 harness, cut at the **TO CAR** plug (the big one with metal pins inside), four wires. comma's drawing:
`harness/v3/Ford_Q4_Harness.pdf` in `commaai/hardware`.

| Wire | TO CAR pin | Harness box pin | Goes to |
|---|---|---|---|
| Orange, CAN0 high | 8 | 4 | Gateway connector C2431 pin 18 (green / orange wire), HS-CAN2 |
| Green, CAN0 low | 7 | 6 | Gateway connector C2431 pin 17 (gray / blue wire), HS-CAN2 |
| Black, ground | 9 | 1 | Bare metal |
| Brown, ignition | 11 | 2 | **Steady 12 V**, so the comma has to tell from CAN that the car is off (F7) |

- Tap the gateway wires, don't cut them. The brakes and airbags are on this bus too: battery off first, then measure between orange
  and green: about 60 ohm.
- The TO MODULE plug has the same colors and is the wrong side. Nothing is plugged in there.
- **Pink and blue (CAN1) need 120 ohm across them** (brown, red, brown, gold). Left open they pick up noise, ~19000 interrupts a
  second, over the panda's 16000: a fault that keeps openpilot from engaging. Both pinks are one wire inside the box, both blues
  too, so one resistor does it: pins 20 and 19 of either big plug.
- Every other loose wire taped by itself. The other brown has 12 V on it.
- The normal wiring for brown is fuse 36 (on with the ignition), through a fuse tap. Not needed since F7.

## 3. Settings changed in the car (FORScan)

One at a time, by name where FORScan has a name. Never copy a whole module from another car.

| Module | Setting | As found | Now | Why |
|---|---|---|---|---|
| PSCM | Lane Centering, Traffic Jam Assist: line `730-02-02` | `0000 0000 003B` | `0000 FFFF 0039` | openpilot stays in dashcam mode without it |
| PSCM | Lane Departure Warning, Lane Keep Assist (the first `0000` of that line) | Disabled | Enabled | Until then the PSCM denied lane control (`LaActDeny` 1) |
| ABS | Adaptive Cruise Control | 1 - Not Present | 2 - Present | The brakes said "adaptive cruise braking disabled" |
| BdyCM | Cruise Control | 2 - Cruise Control | 4 - Adaptive Cruise control, Stop&Go | The ABS set U2101:00: its setting has to match the body computer's |
| IPC | Adaptive Cruise Control, and its Menu | Disabled | On, by what the dashboard shows and says on CAN | The cruise menu, "adaptive" on CAN |
| PCM | Line `7E0-03-04` | `0001 0000 00EF` | Not read back | Leave it. The engine computer says adaptive cruise is "normal" |

With LDW and LKA on too, `730-02-02` should read `FFFF FFFF 0037` (a civilian Explorer hybrid has exactly that). Not read back.

**Undo gas and brake:** ABS back to 1 - Not Present, BdyCM back to 2 - Cruise Control, Alpha Longitudinal off. The car's own cruise
should then work as from the factory (not tried). **Undo steering:** `730-02-02` back to `0000 0000 003B`.

**Blind spot.** Works in the car since the evening of Dec 30. The two modules came with the police option "Perimeter Alert" (IPC "Boundary Alert" Enabled, SOD `-15-01`
`78xx`), blind spot itself off. Changed Dec 30: IPC "Blind Spot Monitoring System" Disabled -> Enabled (the menu entry appears, grey),
BdyCM "Network Configuration - SODL" and "- SODR" Not Available -> Available (still grey). The IPC then held U0533:56 and
U0534:56, "incompatible configuration" of the two modules, and CAN still said disabled; then their own setting, which did it: "BLIS and
CTA Configuration" to both enabled, or line 01-01 as below (not noted which). Factory lines:
SODL `7C4-01-01` `3006 03`, SODR `7C6-01-01` `3006 05`; a civilian Explorer with blind spot and cross traffic on has `B400 81` and
`B400 83`, nearly all the rest is the same (only the VIN lines and `-15-01` differ). FORScan shows `3006` as "BLIS enabled CTA disabled",
CAN says both are off. openpilot needs nothing more: it reads 0x3A6 / 0x3A7 already, and counts everything but "nothing there" as a car.
Working Fords say 2 ("on") in the top three bits of the second byte, these said 3. `blindspot.py` shows them live.

BdyCM's choices for Cruise Control: 1 without, 2 regular, 3 adaptive, 4 adaptive Stop&Go, 6 adaptive brake limit 2, 7 adaptive
Stop&Go brake limit 2, 8 adaptive with ACC to CC toggling, 9 Stop&Go with toggling, 16 = 6 with toggling, 17 = 7 with toggling.

<details><summary>As-built lines before any change</summary>

The first ABS block is the VIN and is left out. Ford's own factory file is not a valid backup for this ABS: its software was updated
since, and three lines differ.

```
PSCM  730-01-01 FF00 0000 023A   730-01-02 0002 FF00 003B   730-01-03 0000 0000 003B   730-01-04 0000 0000 003C   730-01-05 0000 0000 3D
      730-02-01 FFFF FF00 FF36   730-02-02 0000 0000 003B   730-02-03 0000 0000 003C   730-02-04 0000 0000 003D   730-02-05 0000 0000 3E
      730-03-01 FF00 FF01 003A   730-03-02 00FF 0000 003B   730-03-03 0000 0000 003D   730-03-04 0000 0000 003E   730-03-05 0000 0000 3F
ABS   760-02-01 0403 0201 0377   760-02-02 0101 0502 0175
      760-03-01 0001 0101 016F   760-03-02 0101 0001 006F   760-03-03 0102 0101 0173   760-03-04 0101 0070
      760-04-01 0102 0102 0072   760-04-02 0100 0100 006F   760-04-03 0000 0021 6BFA   760-04-04 0000 0000 006F
PCM   7E0-02-01 00FE 00FE 6F55   7E0-02-02 0122 0010 001E   7E0-02-03 to -06 0000 0000   7E0-02-07 0000 F0
      7E0-03-01 3000 0000 011C   7E0-03-02 0111 45AE DDCE   7E0-03-03 0004 0100 00F2   7E0-03-04 0001 0000 00EF
      7E0-03-05 0000 0000 00EF   7E0-03-06 0000 0000 00F0   7E0-03-07 0000 F1
      7E0-05-01 0100 0101 4A3A   7E0-05-02 42D7 495E 00AE   7E0-05-03 0003 9600 0088   7E0-05-04 3EDD 0A72 D55C   7E0-05-05 2800 0000 19
```

In Ford's factory files the PCM's 7E0-0N is called 7E0-16(N-1). The cruise line of the body computer there, `726-16-01`:
`C110 4188 20FE` here, `C110 4190 6046` on a civilian Explorer hybrid with adaptive cruise (whose PCM line is `0002`).

</details>

## 4. Settings on the comma

| Setting | Value |
|---|---|
| Settings > Vehicle Settings > Vehicle selection | Ford > Ford Explorer Mk6 (by hand: there is no camera to recognise it by) |
| Always On Lateral | On |
| Alpha Longitudinal | **On** |
| Use CAN Ignition Only | **On**, then restart the comma (it picks the panda's image) |
| Ford Controller (Galaxy, Steering & Torque) | **BluePilot Curvature**. StarPilot Controller, the Explorer's default, hardly steers in town (section 8) |
| Use Pinion Yaw Sensor (Galaxy, BluePilot Controller Options) | On. The car's yaw sensor is off by -0.0205 rad/s all the time |
| End to End | On in the first gas and brake test |

The dashboard's own Normal / Adaptive menu always goes back to Adaptive by itself. That is F10.

## 5. From nothing to driving

1. FORScan: save every module first. Then the PSCM lines of section 3. Clear the codes, turn the key off and on, read them back.
2. Wire it as in section 2, with the resistor.
3. FORScan: ABS, body computer, dashboard, one at a time, the key off and on in between.
4. Install `tsk-go/ford-interceptor` on the comma (`installer.comma.ai/tsk-go/ford-interceptor`).
5. Settings > System > Force Drive State > Offroad, then section 4. Restart the comma. It goes back to Auto by itself.
6. Car off, count to 20, car on, in Park. After 20 seconds, on the comma:
   `python3 /data/openpilot/tools/ford_interceptor/lock.py`
   Wanted: 1 yes, 2 yes, 3 no, 4 normal, 5 adaptive, 8 open.
7. First drive on an empty road, foot over the brake.

If it doesn't come out right:

| What you see | Most likely |
|---|---|
| Unknown Vehicle Variant | The car wasn't picked, or something answers as a camera (F9) |
| Cruise fault at every start, cruise button dead | The brakes hear no camera: Use CAN Ignition Only off, or the comma not restarted since (F8) |
| "Adaptive Cruise Disabled" | The lock of F6. `lock.py` says which condition |
| Dashboard menu greyed out, "regular" | No 0x18A from the panda (F10) |
| A panda fault a few seconds after the start | The resistor on pink and blue (`steer_check.py`) |
| The comma never goes offroad | Use CAN Ignition Only off (F7) |

## 6. How the pieces were found (Dec 30)

| Measured | Result | Patch |
|---|---|---|
| First drive, listening only, 17 min | All messages the Explorer port needs but the shifter's. Gear is in 0x176 | F4 |
| First start with the Explorer picked | 0 lane messages out: the empty camera side fills the panda's queue | F5 |
| Lane control denied by the PSCM | Gone with LDW and LKA enabled | |
| ABS set to adaptive cruise | Brakes ready but refusing, cruise "denied", code U2101:00 | F6 |
| Body computer set to Stop&Go | U2101 and three more codes gone, U023A:87 (no camera) left, still refusing | |
| `brakes.py`, `starts.py` | The brakes decide in the first 3.4 s after the key. All three of 0x186, 0x187, 0x451 there by then: accept at 4.3 s. 0x186 alone: refuse until the next start. Later in the start: too late. A pause of 0.6 s is fine, of 1 s they refuse, and come back 1 s after | F8 |
| Same start with F8 | Unknown Vehicle Variant: openpilot heard our own panda as a camera | F9 |
| `start.py` | Panda sends 0.02 s after the key, brakes accept at 4.2 s, engine computer "normal" at 6.2 s, openpilot takes over at 10.2 s without a gap | |
| `lock.py` | All ready but the dashboard, which says "regular" | |
| `dash.py` | The dashboard follows bit 36 of 0x18A within 0.2 s: 1 adaptive, 0 regular. None at all: menu greyed out, adaptive denied | F10 |
| `lock.py` | Everything ready, gas and brake open | |

**No radar needed.** Compared with recordings of five Ford models that have one: every message on the car's bus that this car lacks comes
from the camera or the gateway, none from a radar (it talks to the camera on a wire of its own). Nothing waits for it. openpilot is
never given made-up radar.

**The missing gateway message** 0x40A (its configuration broadcast) was never sent by this car, before the changes either.

Trouble codes left in the ABS, all harmless so far: U0102:00 (transfer case, still set), U023A:87 and U0146:00 (old).

**The brakes refuse again though the comma sends everything** (Dec 31, every start from 01:35 on). ABS: U011D:87 (all-wheel-drive module), U0146:00 (gateway)
and U0102:00 all "now", the camera's U023A:87 "old". `changed.py` against the last good minutes: two messages gone, 0x261 and 0x41C, 20 a second each -
the all-wheel-drive module's (0x261 is `AWD_4x4_Data` in an older Ford list). They were missing on the first drive with the comma too (Dec 30, noon), before anything
in the ABS was changed. The 12 V battery at the same starts: down to 10.4 - 12.2 V, 12.0 - 13.4 at the good ones; the module had P0562 (voltage low) stored
the evening before. Most likely it doesn't come up when the battery is low. FORScan has a "Module Reboot" for it.

## 7. First road test of gas and brake (Dec 30, with F10)

25 minutes, End to End on, set speed 20 - 34 mph, up to 28 mph. openpilot had gas and brake for 826 s in 80 stretches.

| Asked (m/s2), 10 - 30 mph | Got 0.5 s later |
|---|---|
| +1.49 | +1.35 |
| +0.98 | +0.87 |
| +0.60 | +0.52 |
| -0.40 | -0.41 |
| -0.59 | -0.66 |
| -0.85 | -0.89 |
| -1.14 | -1.08 |

- The brakes come on within 0.1 s of the request. The car follows best with 0.3 - 0.4 s of delay.
- Under 10 mph the brakes give 0.1 - 0.3 more than asked, the gas 0.1 - 0.3 less.
- 14 rolling stops to 0, 9 of them with no car seen ahead. Held up to 36 s without creeping. Off again by itself 4 times.
- Hardest end of a stop: asked -2.0, got -2.87.

To look at next:

1. **Stops far back:** often 8 - 16 m (26 - 54 ft) behind the car ahead, by the camera's estimate.
2. **Why each stretch ended.** By the speeds in between, ~46 times the driver's gas (32 of them while openpilot slowed or held) and
   ~20 times his brake. The events, and any fault, are in `report.txt` of `report.py`; not looked at yet.
3. **The last 6 mph of a stop**, where the brakes bite harder than asked.

## 8. Steering: the two methods (Dec 30, afternoon, before the pinion setting)

How much of the asked turn the car carried out, hands off the wheel, `steer_report.py` on two drives:

| mph | StarPilot Controller (path angle) | BluePilot Curvature | Curvature, left / right |
|---|---|---|---|
| 3 - 8 | 11 % | 65 % | 50 / 80 % |
| 8 - 12 | 19 % | 57 % | 57 / 60 % |
| 12 - 17 | not driven | 78 % | 63 / 103 % |

- comma's own Explorer with the same steering software, path angle: 34 % at 12 - 17 mph, 46 % at 17 - 25, 81 % at 25 - 35, all of it above.
  Curvature on a Focus and an Escape of the same years: ~80 % at 20 - 25, 82 - 107 % at 25 - 30, all of it above. So curvature is
  the stronger one at every speed below 35 mph and no weaker above.
- With a command held still, path angle stays at 10 - 20 %. Curvature gets there, but takes ~2 s under 17 mph.
- The yaw sensor's error isn't what slows or weakens the power steering itself: what the wheel does doesn't depend on it (fitted).
- Ford's curvature message ends at 0.02 1/m, a circle of 164 ft radius. Tighter turns (corners at an intersection) are the driver's,
  with either method. In town the model asked for more than that 15 - 40 % of the time under 17 mph.
- **Why it was slow** (F12): what went out was 0.6 of what openpilot wanted + 0.4 of what the wheel already did (BluePilot mixes in the
  model's near future), and the power steering takes 2 - 4 s to follow. Fitted, per second: 5 mph `0.25 command - 0.54 wheel`, 10 mph
  `0.16 - 0.13`, 15 mph `0.41 - 0.40`. Those were big turns; the evening showed it is a limit, not a delay:

| mph | Wheel speed when more than 20 deg behind, half the time / 1 in 10 | Small corrections: answer (to command / back), after |
|---|---|---|
| 3 - 8 | 3 / 15 deg/s | 0.20 / 0.59, 1.4 s |
| 8 - 12 | 8 / 10 | 0.42 / 1.51, 1.6 s |
| 12 - 17 | 9 / 14 | 0.77 / 1.16, 1.2 s (another drive: 3.5 / 3.9, 0.4 s) |
| 17 - 20 | | 1.72 / 1.86, 0.6 s |
| 20 - 25 | | 2.58 / 2.77, 0.6 s |
| 25 - 30 | | 4.34 / 4.35, at once |

- F12's lead overshoots a power steering that answers this quickly to small corrections; F13 didn't, and asked for the ramp
  "immediately" instead of "fast".

**What it really does** (Dec 30, late evening, 6.6 minutes on F13 with everything recorded, compared with two drives before):

- "Immediately" changes nothing: more than 20 deg behind, the wheel turns at 7 / 8 / 6 deg/s (half the time) at 8 - 12 / 12 - 17 / 17 - 25 mph.
- The power steering has a target of its own that creeps toward the command at 7 - 11 deg/s, however far away the command is, and the
  wheel follows that target. It goes on creeping while the driver turns the wheel himself; after he lets go the wheel first goes to
  that old target. How far the wheel was from three guesses, 1.5 - 3 s after he let go: that target 9 deg, the command itself 20 deg,
  a target that starts again at the wheel 35 deg. At one place openpilot asked for 58 deg to the left and the wheel went 17 deg to the right.
- So a command ahead of what is wanted can't make it quicker. Replayed on the three drives, F13's lead, no lead and twice the lead are
  the same to within 0.1 deg; only a quicker power steering would help (twice as quick: a third less error).
- From 17 to 28 mph, hands off, it does what openpilot asks: 0.15 - 0.25 s later, within 1 - 3 deg. On three straight stretches at
  20 - 24 mph the car moved at most 0.5 ft from side to side.
- He took the wheel 22 times in 4.7 minutes: about a third his own turns, a quarter tighter than Ford's message can say, a third
  with the wheel behind what openpilot asked. No right lane line was seen in any of it: town streets with parked cars.
- F14: no lead, BluePilot's own ramp again, and hardly anything asked while the driver turns.
- Not tried: slowing down for curves so that the wheel gets there.

**The empty lot** (Dec 30, F15: 22 steps of 2.5 s at 5 - 14 mph, hands off, left and right; the script is in `069f75d13`):

| Asked for | Wheel, deg/s | Turned in 2.5 s |
|---|---|---|
| Curvature 0.02 1/m alone (as until then) | 10.8 | 17 deg |
| with a path angle of 0.25 rad | 23.9 | 40 |
| with a path offset of 1 m | 13.2 | 20 |
| with both | 25.1 | 49 |
| Path angle 0.25 rad alone | 15.1 | 28 |
| Path angle 0.5 rad alone (BluePilot's angle mode) | 29.2 | 49 |
| "Comfortable" / LatCtl_D_Rq 2 and 3 | 11.2 / 12.1 | 18 / 23 |

**What the power steering does inside.** BluePilot's library has a table of Ford's steering modules, read from their own calibration
(github.com/BluePilotDev/bluepilot-lateral, v0.6.0, `core/module_tables.py`), and this car's is in it: program `L1MC-14D003-AL`, "Explorer 2020-24".

- It has its own copies of the two signals. The copy of the curvature creeps to what is sent at 0.003 1/m a second, 8.7 deg of wheel; the
  copy of the path angle at 0.1 rad a second. Not asked to steer (LatCtl_D_Rq 0): both are zero at once.
- It steers for curvature + K2 * path angle. K2 goes by how far ahead it looks, 85 - 140 m: 0.0475 up to ~38 mph. So 0.25 rad is 35 deg of wheel, 13.8 deg/s.
- Put next to the owner's drives (28 minutes hands off, only the delay fitted): the wheel does this much of that sum, 0.1 - 0.2 s later:

| mph | of the sum | of the curvature sent alone |
|---|---|---|
| 3 - 8 | 0.94 | 0.34 |
| 8 - 12 | 0.96 | 0.37 |
| 12 - 17 | 0.85 | 0.32 |
| 17 - 22 | 0.99 | 0.40 |
| 22 - 28 | 1.11 | 1.08 |

- Not explained: 0.5 rad alone on the lot turned the wheel twice as quickly as this says. The lot's steps fit best with the path angle's copy at
  0.16 - 0.2 rad a second and the wheel 0.6 s behind it: 7 deg off, the table's 0.1 8 - 12. So F18 sends it quicker than either.
- It also explains the table at the top: path angle by itself (StarPilot Controller, BluePilot Angle) sends 1.3 * speed * curvature, which
  times 0.0475 is a third of the turn at 11 mph and all of it from 36.
- F17 sends the curvature as before and the path angle for what its copy still lacks. Simulated, 40 deg of wheel asked for:

| after | 1 s | 1.5 s | 2 s | 3 s | 5 s |
|---|---|---|---|---|---|
| Before | 6 deg | 10 | 14 | 23 | 39 |
| F17 | 15 | 26 | 37 | 41 | 41 |

- **First drive on F17** (Dec 30, 7 minutes, 4 of them standing): hands off the wheel is 1 - 2 deg from what openpilot asks half the time. Two
  turns into another street were left to it, both 5 - 14 mph, openpilot asking for up to 207 and 138 deg of wheel:

| | 0.5 s | 1 | 1.5 | 2 | 2.5 | 3 | 3.5 | 4 |
|---|---|---|---|---|---|---|---|---|
| The wheel in the second, deg | 10 | 23 | 35 | 47 | 55 | 61 | 67 | 70, then the driver took it |
| The table's numbers say | 6 | 16 | 27 | 38 | 50 | 57 | 62 | 67 |

  After 2.5 s the path angle was at its 0.25 rad and only the curvature's 9 deg/s was left. With 0.5 rad, which the panda takes up to 22 mph since
  F19, it would be 84 - 99 deg after 4 s: 1.2 - 1.4 times as far. The most this power steering can be asked for is 127 deg; a corner at an intersection takes 200 and more.

- **First drive on F19** (Dec 31, 4 minutes), two street turns left to it at 9 - 11 mph with both signals at their most from 1 - 2 s on:

| | 1 s | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| Asked for, deg | 96 | 144 | 121 | 120 | 126 |
| The wheel | 17 | 42 | 65 | 79 | 83 |
| Asked for in the other | 137 | 206 | 185 | 102 | |
| The wheel | 33 | 58 | 73 | 86 | |

  It stops at about 85 deg, a circle 225 ft across; only under 4 mph it went on to 131. The table's sum would be 112 - 127. The driver's own
  turns there took 230 - 600. So corners stay his; what can be better is when it begins (the plan had both turns 1.2 s earlier) and how strong it is
  after he lets go (it was weak for 2 - 4 s when it hadn't been asked to steer meanwhile): F21.

- **On F21** (Dec 31, 5 minutes). Where the wheel stops, hands off, its copies at 105 - 127 deg by the table's numbers, the motor at 0 A:

| mph | 7.5 | 8 - 13 | 10 - 15 | 10 (Dec 30, F19) |
|---|---|---|---|---|
| The wheel, deg | 104 | 95 | 87 - 90 | 83 |

  So it is a limit of its own, about 0.03 1/m. And a turn it was left alone with at the end (6 mph):

| | 0 s | 0.5 | 1 | 1.5 | 2 | 2.5 | 3 | 3.5 |
|---|---|---|---|---|---|---|---|---|
| Asked for, deg | 62 | 32 | 28 | 11 | 4 | 3 | 2 | 3 |
| The wheel | 86 | 77 | 65 | 52 | 41 | 27 | 16 | 2 |
| Simulated, F21 | 80 | 73 | 63 | 51 | 40 | 29 | 18 | 7 |
| Simulated, F22 | 80 | 73 | 37 | 18 | 12 | 3 | -6 | -6 |

  Its copies only creep back, 22 deg a second. When the driver lets go of a turn and hardly anything is asked for, the wheel comes back by itself as
  if on a spring: 147, 119, 81, 62, 43, 23, 10 deg every 0.25 s. After the 0.1 s without being asked (F21) it had 50 - 90 % of its strength at once.

- BluePilot's own version of this ("Database Tuning", on by default there) comes with its own panda safety. StarPilot has v0.2.1 without it.
  Once StarPilot takes a newer one, F17 can go.

## 9. CAN cheat sheet (HS-CAN2, the comma's bus 0)

| Message | From | What is used |
|---|---|---|
| 0x213 DesiredTorqBrk | ABS | byte 5: bit 4 adaptive braking disabled, bit 3 braking for cruise, bit 2 refuses, bit 7 cruise must stay off. Byte 4 bit 0: parking brake side disabled |
| 0x165 EngBrakeData | PCM | byte 1 bits 0-2 cruise: 0 off, 1 denied, 2 standby denied, 3 ready, 4 and 5 active. Byte 0 bits 0-2 adaptive cruise: 0 normal, 1 waiting, 2 not allowed |
| 0x430 Cluster_Info1 | IPC | byte 4 bit 3: 1 adaptive, 0 regular. Byte 0 bit 7: denies adaptive |
| 0x186 ACCDATA | camera | gas and brake, 50 Hz. Idle: `1408000000000000`. Byte 6 bit 7: brake asked |
| 0x187 ACCDATA_2 | camera | 50 Hz. Idle: `CS 14 08 00 00 N0 01 00`, N counts up every 5th, CS = E3 - N |
| 0x451 Image_Processing_Data | camera | 1 Hz. Idle: `0024100000000000` |
| 0x18A ACCDATA_3 | camera | 5 Hz. Bit 36: the driver's choice, 1 adaptive. Idle: `0000000010000000` |
| 0x3D3 LateralMotionControl | camera | steering, 20 Hz |
| 0x3CC Lane_Assist_Data3 | PSCM | `LaActDeny_B_Actl`: 1 denies lane control |
| 0x3B3 BodyInfo_3 | BdyCM | byte 0 high half, the key: 1 off, 2 accessory, 4 run, 8 start |
| 0x415 BrakeSysFeatures | ABS | bytes 0-1 speed, 0.01 km/h, 50 Hz |
| 0x176 PowertrainData_10 | PCM | byte 3 low half, the gear: 0 is Park |
| 0x083 Steering_Data | SCCM | cruise buttons. On / off is bit 38 |

## 10. The scripts here

On the comma: `python3 /data/openpilot/tools/ford_interceptor/<name>`. What they save goes to `/data/forddrive/`.

| Script | For | Sends? |
|---|---|---|
| `lock.py` | Is gas and brake open, and if not, why | No |
| `check.py` | Status and trouble codes | Reads codes only |
| `button.py` | The cruise button | No |
| `start.py` | A whole start with times | Reads codes only |
| `blindspot.py` | What the blind spot modules say, live | No |
| `steer_check.py` | Car picked, panda faults, power steering | No |
| `report.py` | What gas and brake did in the last drive | No |
| `steer_report.py` | What steering did in the last three drives | No |
| `pack_drive.py`, `pack_steer.py` | The last drive as a file for a computer | No |
| `awd.py` | Does the all-wheel-drive module talk, the 12 V battery, do the brakes accept | No |
| `awd_starts.py` | The same for every start of the last 12 hours, from the recordings | No |
| `changed.py` | When the brakes began to refuse adaptive cruise, and what is different on the car's CAN since | No |
| `lane.py` | Why a lane change did or didn't start, last 10 minutes | No |
| `errors.py` | What went wrong in the last 20 minutes (`errors.py 60`: 60): alerts, CAN, panda, restarts | No |
| `pack_model.py` | The last 5 minutes (`pack_model.py 30`: 30) as `pack_steer.py`, with what the driving model saw, the calibration and the settings | No |
| `read_can.py` | For a computer: reads those files | No |
| `brakes.py`, `starts.py`, `dash.py` | The parked experiments of section 6. Done, kept for the record | **Yes, parked only** |

"Panda disconnected" on the screen while one of them holds the car is normal. openpilot comes back by itself.

## 11. Running the tests on a PC

`PYTHONPATH=<repo>:<repo>/opendbc_repo:<repo>/panda python3 -m pytest <test>` with capnp, zstandard and the raylib package
installed. The repo's `openpilot/common/libparams_c.so` is the comma's (aarch64): build one for the PC in a **copy** of the repo, never
over it. msgq isn't built on a PC either; this stand-in is enough, as a pytest plugin (`-p fakemsgq`):

```python
import sys, types
class M(types.ModuleType):
  def __getattr__(s, n):
    if n.startswith('__'): raise AttributeError(n)
    return type(n, (Exception,) if n.endswith('Error') else (object,), {'__init__': lambda s, *a, **k: None})
sys.modules['msgq'] = M('msgq'); sys.modules['msgq.visionipc'] = M('msgq.visionipc')
```

Which tests, and how to build the panda images: `CLAUDE.md`.
