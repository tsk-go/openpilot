# The Ford branch

`ford-interceptor`: StarPilot for a 2020 Ford Police Interceptor Utility 3.3L hybrid with a comma 3X. This file holds the
Ford's notes only. The wiring, the settings changed in the car with their old values, the measurements and how to build it
again: `tools/ford_interceptor/README.md`, the scripts used on the car beside it; new results go there too. StarView's and
the Toyota's notes and rules are in `testing`'s CLAUDE.md, and their code is changed there, never here.

# Commits

- Every commit (merges too) is authored and committed as `tsk-go <cmc686@gmail.com>`: `git config user.name tsk-go && git config
  user.email cmc686@gmail.com`.
- Never mention Claude or Anthropic in commits: no `Co-Authored-By` trailer, no session links, no attribution lines.
- Messages short and plain: one simple title, a second line only when really needed. Details go in this file.
- Signed with the Ford chat's key only: `~/.ssh/ford_chat_signing`, fingerprint
  `SHA256:RcEdSRmyd+HRQA3iPBdue+XDr2qJe1+l67wUHiCsmKM`, a Signing Key on the tsk-go account. It never signs on `testing` or any
  other branch. The owner's other signing keys (see `testing`'s file) are fine here too.
  `git config gpg.format ssh && git config gpg.ssh.program ssh-keygen && git config user.signingkey ~/.ssh/ford_chat_signing.pub`
  and `git config commit.gpgsign true`. Before a commit check `ssh-keygen -lf` of the key, after it `git -c
  gpg.ssh.program=ssh-keygen log -1 --format='%G? %GK'`. No key or another one: don't commit, tell the owner.

# This repo is public

Never write the owner's own words here - not in this file, code comments, tests or commit messages. Give the reason instead, in a
few plain technical words. No places, road names, addresses or people, and never the whole VIN.

# How the Ford's code is kept

- Our code in files of our own, upstream's files carry only one-line hooks marked `# fork`, each with a test that it is in place:
  `opendbc/car/ford/starview_interceptor.py`, `opendbc/safety/modes/ford_starview.h`, `ford_starview_key.h` and
  `panda/board/ford_starview_idle.h`. A patch adds its F entry below in the same commit.
- Never put anything of ours into CarParams (flags, safetyParam, alternativeExperience): Always On Lateral refuses what it
  doesn't know.
- The comma never compiles: C / C++ changes do nothing until the binary is rebuilt and committed too (the panda images below).

# Syncing

- Sync = merge `testing` into this branch with a merge commit, then a normal push. No rebase, no force-push. `testing` itself is
  synced with upstream StarPilot on its own, not from here.
- This file: always keep this branch's, nothing from `testing`'s. Any other conflict: stop and ask the owner. The panda images
  always differ: rebuild them.
- Nothing of the Sienna's protected steering limit may change here; its tests must pass before every push after a sync or a
  panda rebuild: `opendbc/car/toyota/tests/test_starview_eps.py`, `test_starview_ramp.py`, `starview/tests/test_eps_limit.py`,
  `opendbc/safety/tests/test_toyota_starview.py`. And the Ford's: `opendbc/car/ford/tests/test_starview_interceptor.py`,
  `opendbc/safety/tests/test_ford_starview.py`, `test_ford_starview_key.py`, `starview/tests/test_ford_idle.py`,
  `test_ford_key.py`, `test_ford_tools.py`, `test_ford_quick.py`, `test_comma_pair.py`, `selfdrive/car/tests/test_starview_interceptor_discovery.py`.
- Dec 30: synced with `testing` `77e9b444d`. Its new driving helpers are the Sienna's only, so none acts in the Ford.

# Panda images

The comma flashes what is in `panda/board/obj` at boot; the 3X with "Use CAN Ignition Only" on (F7) takes
`panda_h7_can_ignition_only.bin.signed`. After any change to the panda or the safety code, and after a sync that touches them:
```
pip install --break-system-packages comma-deps-gcc-arm-none-eabi scons   # arm-none-eabi-gcc 13.2.1
cd panda && PATH=$(python3 -c "import gcc_arm_none_eabi,os;print(os.path.dirname(gcc_arm_none_eabi.__file__))")/toolchain/bin:$PATH \
  PYTHONPATH=$PWD/../opendbc_repo:$PWD/.. scons -j8
git ls-files board/obj | grep bootstub | xargs git checkout -- board/obj/body_h7.bin.signed tests/libpanda/libpanda.so
git add -f board/obj/*.bin.signed board/obj/gitversion.h board/obj/version   # these only, never the folder
```
During a merge take the bootstubs, body_h7 and libpanda.so from `testing` (`git checkout MERGE_HEAD -- ...`).
Size against `testing`'s images: + 112 bytes (F4) / + 204 (H7 and paired) for F5, 80 more in the `*can_ignition_only` ones for F7,
808 more in `panda_h7_can_ignition_only` alone for F8, F10 and F16; and 360 (F4) / 744 (H7) / 784 (paired) more in all of them for F19. Anything else means the source isn't what was built.

# What this branch adds

Started Dec 25 from `testing` `9760c1e5`. Paths are under `openpilot/` or `opendbc_repo/`. Scripts used on the car:
`tools/ford_interceptor/` (what they save, and older copies of them: `/data/forddrive/` on the comma).

F1. The Police Interceptor Utility without a windshield camera and a radar (Dec 25). The owner's 2020 3.3L hybrid has the
    Explorer's own power steering and ABS software (`L1MC-14D003-AL`, `L1MC-2D053-BJ`, both in upstream's Explorer list);
    he turned lane centering on in the PSCM (as-built 730-02-02 `0000 FFFF 0039`). The comma is wired to HS-CAN2 at the
    gateway (comma's developer connector, CAN0 only, nothing on CAN2). `opendbc/car/ford/starview_interceptor.py`: with
    the Explorer picked, its power steering heard on CAN and neither a message nor a firmware answer from a camera (0x706)
    or a radar (0x764) -> `radarUnavailable`, the camera's four messages read as never sent (all zeros: off / OK / normal
    cruise) instead of CAN invalid, and openpilot's gas and brake off whatever Alpha Longitudinal says (this ABS isn't set
    up for ACC; since F6 with Alpha Longitudinal, behind a lock). No flag of ours in CarParams. A real Explorer, any other
    Ford: unchanged. Hooks: interface.py (an import, `apply` last in `_get_params`), carstate.py (an import,
    `cam_messages` in `get_can_parsers`). No panda change. The car must be picked by hand (no camera / radar firmware to
    recognise it by); regular cruise needs Always On Lateral on. Open: whether the PSCM's U023A (it sets while nothing
    sends lane messages) lets lane centering back in once openpilot sends (the empty camera bus: solved in F5). Tests:
    `opendbc/car/ford/tests/test_starview_interceptor.py` (44; also what openpilot sends through the panda's own Ford
    safety). Steering driven Dec 30 (Always On Lateral), once Lane Departure Warning and Lane Keep Assist were turned on
    in the PSCM too: until then its `LaActDeny` (0x3CC) stayed 1 (the "LatCtl... Unavailable" beside it is always 0 on
    these Fords, on comma's Explorer too). Weak in a parking lot, as on comma's Explorer with the same steering software
    (it carries out ~5 % of the path angle at 3 - 8 mph, ~34 % at 12 - 17, ~81 % at 25 - 35, all of it from 35). That is
    StarPilot Controller, the Explorer's default; "BluePilot Curvature" gets 57 - 78 % at the same speeds, slowly (~2 s):
    Ford Controller belongs on it (README section 8, `steer_report.py`). Left
    corrections were held back above 20 mph: the yaw sensor reads -0.0205 rad/s all the time, and openpilot and the panda
    keep the command within 0.002 of what it says (asked left 89 times, 62 went out right or zero). Galaxy's "Use Pinion
    Yaw Sensor" (upstream's) takes the wheel angle instead: on since that day, better on the road. The two blind spot
    modules are in the car (Ford's factory data: 0x7C4, 0x7C6, with serial numbers), switched on in FORScan the same evening; README section 3.
    Dec 30, the first drive with the comma wired in (17 min, no car picked, listening only; wired with comma's Q4 harness,
    its TO CAR plug's CAN0 pair, the developer connector was lost): replayed through this code with the Explorer picked,
    CAN valid in every frame, the panda's Ford checks all good (checksums, counters, quality), and lane messages following
    the wheel all taken by the panda (20111 LMC, none refused). Gear, brake, gas, signals, belt, regular cruise (on, set,
    +, -, resume) read right. The PSCM says lateral control "Unavailable" / "NoModeAvailable" / denied the whole drive -
    no camera talks to it; to be looked at once openpilot sends. The blind spot messages (0x3A6 / 0x3A7) were there but said
    "Disabled" and never changed, always clear (until they were switched on in FORScan late that day: README section 3). The unused
    CAN1 pair (pink / blue), open-ended, picks up ~19000 interrupts a second: panda fault `interruptRateCan2` a few
    seconds after every start, which blocks engaging and Always On Lateral (`starpilot/aol/panda_faults.py`; upstream
    exempts only some Hondas, a Sonata and a Bolt). Fixed in the wiring - 120 ohm between pink and blue - not by an
    exemption (and F5: the OBD wires).
F2. TechStream only in a Toyota (Dec 25; so nothing meant for the Sienna reaches the Ford). Checked against upstream
    `802edc898c`: nothing else of the fork reaches the Ford by itself - the steering limit, the low-speed ramp, Low Speed
    Smoothing and turn_curve / hold / finish / lead are the 4th-gen Sienna's only, the doors, wipers and lock reads live
    in the Toyota controller, and the lane change logic without a tablet is upstream's; only turn_pullaway (patch 111)
    acts on every car, with Automatic Turn Initiation on. But TechStream could be opened in the Ford, and the Sienna
    catalog's 0x730 (power steering) is the Ford's PSCM: a clear or a write would land there. `techstream/car_gate.py`
    `refusal`: DiagSession.enter asks it first, so pandad isn't stopped and the panda isn't opened unless this start's
    CarParams (cleared at every start, never CarParamsPersistent) names a Toyota - no CarParams yet: "Turn the car on
    once" -, and not with a Toyota picked by hand while a firmware answer has Ford's part number form. So after a restart
    with the car off TechStream waits for the car to have been on once, in the Sienna too. No app change (the page shows
    the reason). Tests: `techstream/tests/test_car_gate.py` (11).
F3. The StarView & StarLock pairing code on the comma 3X's screen (Dec 29). `testing`'s entry 68 put the code on the comma
    four's pages only; the big screen (3X) had none, so there it still came from `pair.py` over SSH.
    `comma_pair.add_large` (one hook line and an import in `selfdrive/ui/layouts/settings/device.py`, at the end of
    `_initialize_items`): a row "StarView & StarLock" / "SHOW CODE" after "Pair Device" in Settings › Device. It opens
    `large_page`: upstream's PairingDialog (its X, QR drawing and refresh) with our link, three lines of our own, made
    again every 30 s; upstream's closes once comma connect is paired, ours when the car drives off. Parked or standing
    still, else the note "Stop the car to show the pairing code". Not Ford-specific: `testing` can take it as it is.
    Tests: `test_comma_pair.py` (4 more; one checks upstream's window still has the parts we use). Since the Dec 30 sync
    upstream's window makes its code from `ui_state.prime_state`, so ours makes its own (`_generate_qr_code`). Drawn here
    on an x86 box with the real big UI code: `pip install comma-deps-raylib nanobind jeepney` in a venv,
    `_raylib_extra.so` built from raylib_extra.cc with SConscript's flags (nanobind 3.1.0 matches), Xvfb 2160x1080,
    SCALE=1 BIG=1, and stand-ins for Params, ui_state and messaging - the QR in the picture scans. Not yet seen on the 3X.
F4. The Interceptor's column shifter is an automatic (Dec 30, from the first drive's log). It has no shift-by-wire module
    (0x732) and never sends Gear_Shift_by_Wire_FD1 (0x5A), so upstream took it for a manual: steering from 20 mph only and
    the gear always "drive" (or reverse, by the reverse lights). Its gear is in PowertrainData_10 (0x176, 10 Hz), where
    the Explorer port reads it for its automatics - P, R, N and D all seen in the log. `starview_interceptor.apply` sets
    automatic, no minimum speed and autoResumeSng when 0x176 is heard (without it: upstream's manual, as before); no new
    hook. Tests: `test_starview_interceptor.py` (6 more).
F5. openpilot's lane messages get out, and no panda fault at the start (Dec 30, from the owner's log of the first start
    with the Explorer picked, in Park: 0 lane messages on the bus, `interruptRateCan2` although pink / blue had been quiet
    since the resistor). (1) With the relay open the panda passes the car's ~1900 messages a second on to the camera side;
    nothing is plugged in there, so nobody acknowledges them, that queue stays full (txBufferOverflow, ackError, TEC 128),
    and the panda refuses everything the comma sends while any of its three queues is full (spi.h endpoint 3,
    `can_tx_check_min_slots_free`): 8 lane messages in the first 0.2 s, then none. `opendbc/safety/modes/ford_starview.h`
    `ford_starview_fwd`: no message from the camera side within 50 ms of the safety mode starting -> the car's messages
    aren't passed on until one is heard; then upstream's `ford_aol_fwd` as always. A Ford with a camera: unchanged. Hooks
    in ford.h: the include, the reset first in `ford_init`, `.fwd`. Nothing more may be sent than before. Panda images
    rebuilt (+ 112 / + 236 bytes; the unchanged source rebuilt gave the committed ones but for the version and signature).
    (2) The start's all-brand firmware scan switches CAN1 to the OBD wires (ELM327 param 0), not connected here: ~18600
    errors a second on them, over the panda's 16000. Upstream keeps a picked CAN FD Ford on the car's bus for that very
    reason (`known_ford_bus0`); `starview_interceptor.normal_bus0` does it for a picked Explorer too (car_helpers.py: an
    import and `or ...` in `get_car`). Without a car picked the scan and the fault stay. Replayed on that log: 89 of 89419
    car messages passed on, all 2526 lane messages taken. Tests: `opendbc/safety/tests/test_ford_starview.py`,
    `test_starview_interceptor.py` (2 more), `selfdrive/car/tests/test_starview_interceptor_discovery.py` (the whole start
    with the car's own answers; fails without the line). Confirmed on the car Dec 30 (no fault, 160 lane messages in 8 s).
F6. openpilot's gas and brake, behind a lock (Dec 30). The car was sold with regular cruise; every module has a setting
    for the adaptive one, changed by the owner in FORScan one at a time: ABS "Adaptive Cruise Control" -> 2 - Present
    (done Dec 30), body computer "Cruise Control" -> 4 - Adaptive, Stop&Go (what a civilian Explorer hybrid has: the 5
    bits at 726-16-01 `x188 20` / `x190 60`), dashboard "Adaptive Cruise Control" and its menu, engine computer 7E0-03-04
    `0001` -> `0002` (Ford's file: 7E0-163-04). Never copy a whole module: this ABS says police brakes, column shifter,
    its own tires. `starview_interceptor.py`: Alpha Longitudinal decides (upstream's rule for a Ford without a radar
    openpilot reads: `apply` takes `alpha_long`), with the model's own leads. `AdaptiveCruise` (hook in carstate.py after
    upstream's cruise state) keeps it from engaging (`nonAdaptive`: "Adaptive Cruise Disabled") until the car itself says
    it is set up: the brakes' "adaptive cruise braking disabled" and the parking brake's (DesiredTorqBrk
    `AccBrkDis_B_Actl`, `AccDis_B_ActlEpb`: 1 all through the owner's drive, 0 on comma's Explorer; both went to 0 with
    the ABS setting), and the engine computer's `AccEngStat_D_Actl` "normal" for 1 s under 12 mph (on regular cruise it is
    "standby" under 15 mph, always). The dashboard's own word is upstream's check. Brakes that drop out or refuse
    (`AccBrkDeny_B_Actl`, 0.25 s) while engaged: a cruise fault, the driver told to take over. Replayed: the owner's drive
    with Alpha on never unlocks (3892 engaged frames of regular cruise); comma's Explorer unlocks after 1 s under 12 mph,
    no fault in 15 minutes. After the ABS change alone the brakes refuse and cruise says "Denied" - most likely for want
    of ACCDATA, which the camera sends and openpilot sends only with Alpha on; while cruise is denied Always On Lateral
    doesn't steer either. No panda change. Tests: `test_starview_interceptor.py` (18 more). On the car, Dec 30, parked:
    Alpha on, 50 ACCDATA a second and none blocked, but the brakes refuse (`AccBrkDeny_B_Actl` 1, cruise "Denied" with
    only the ABS changed) and hold ABS U2101:00: Ford's text for it is that the body computer's adaptive cruise /
    collision mitigation setting doesn't match the ABS's. Also in the ABS: U023A:87, U0102:00, U0146:00, U011D:87. With
    the body computer changed (the same evening) all but U023A:87 are gone and the ABS no longer tells cruise to stay off,
    but it still refuses: F8.
F7. The comma goes by the car's own key (Dec 30; the harness's ignition wire is on steady power, so the comma has to tell
    from CAN that the car is off). The comma never went offroad, never shut down parked, and started before the car it
    took the car for one with a camera ("Unknown Vehicle Variant" until its next start). StarPilot has panda images that
    don't look at that wire ("Use CAN Ignition Only", `IgnoreIgnitionLine`, GM's);
    `opendbc/safety/modes/ford_starview_key.h` gives them the Ford's key: Ignition_Status in BodyInfo_3_FD1 (0x3B3, twice
    a second, at most 0.51 s apart in his drives): run / start = on, off / accessory = off at once, unknown = as it was;
    with the key on the speed message keeps it on, so only the car saying so or 3 quiet seconds end a drive. Hooks:
    ignition.h (an include and one line, both only in those images), `panda_wake.supported_keys` (the Explorer gets that
    switch: `starview_interceptor.key_on_can`), a note in `ours.py`. The switch is off by default and needs a restart of
    the comma (it picks the image pandad flashes, `panda_h7_can_ignition_only` on the 3X). The comma asleep wakes as the
    key turns on, by the same rule. The ordinary images are unchanged. Tests:
    `opendbc/safety/tests/test_ford_starview_key.py` (9, compiles the header), `starview/tests/test_ford_key.py` (4).
    Confirmed on the car Dec 30; the comma shutting itself off parked and waking with the key: not seen yet.
F8. The brakes hear a camera from the key on (Dec 30; since the ABS change a cruise fault at every start and a dead cruise
    button). The ABS set to adaptive cruise wants the camera's messages within 3.4 s of the key: measured on the car,
    parked, with `/data/forddrive/brakes.py` and `starts.py` - ACCDATA (0x186) alone: refuses at 3.4 s and until the next
    start; with ACCDATA_2 (0x187) and Image_Processing_Data (0x451) too: accepts at 4.3 s and stays, the car's cruise
    "Off" instead of "Denied"; all three later in the start change nothing; a pause of 0.6 s doesn't matter, of 1 s it
    refuses and comes back 1 s after they resume. openpilot starts ~10 s after the key (and never sends 0x187 / 0x451), so
    the panda sends them by itself: `panda/board/ford_starview_idle.h`, exactly a real Explorer's (0x186: openpilot's own)
    with nothing asked in any of them, on every 0x415 of the ABS (50 Hz) while the key is on - only in
    `panda_h7_can_ignition_only` (the switch of F7 must stay on). openpilot's 0x186 replaces ours at once and ours comes
    back 0.1 s after its last, but not while the car's cruise is engaged (openpilot gone then: the brakes refuse, as they
    always did). A real camera heard: nothing until the panda restarts; its side counts only with the relay open (closed,
    bus 2 hears our own). SILENT (the comma starting or gone): the car's side alone is taken out of bus monitoring while
    the key is on; mode and relay stay. With Alpha Longitudinal off the brakes refuse once cruise is engaged (nobody sends
    0x186): leave it on. Hooks: can_common.h (the include), fdcan.h `can_rx`, can_comms.h (two lines), main.c
    `tick_handler`. The `ours.py` note says it. Replayed: his recorded start gets the first ones 20 ms after the key (140
    ms with the panda silent). Tests: `starview/tests/test_ford_idle.py` (32, compiles the header with the panda faked).
    Whether 0x451 is needed was not tried apart. First run on the car the same evening: the ABS's camera code U023A:87 "not failed this start", but the brakes
    still refused, with U0102:00 (transfer case) failing and U0146:00 (gateway) earlier in that start, and "Unknown
    Vehicle Variant": F9. Confirmed on the car with F9 the same evening: the brakes accept from 4.2 s after the key and
    stay with openpilot running, the car's cruise button works again, the engine computer says "normal" in Park; U0102:00
    is still there and doesn't matter to them. Dec 31: they also refuse, from the first start on, while the all-wheel-drive module is silent (0x261 and 0x41C gone, ABS
    U011D:87 and U0146:00), most likely from a low 12 V battery: not ours to fix, `tools/ford_interceptor/awd.py` shows it (README section 6).
F9. Our panda is no camera (Dec 30; "Unknown Vehicle Variant" on the comma). `starview_interceptor.detected` knows the
    Interceptor by hearing none of the camera's messages, but until openpilot takes over the relay is closed, the camera's
    side is one wire with the car's (his logs: ~1865 of the car's messages a second on it) and hears F8's 0x186 and 0x187
    - so the car became a plain Explorer, whose missing camera makes CAN invalid. Those two no longer count on the
    camera's side; its other four do, and all six on the car's bus, where our own are never heard. No panda change. Tests:
    `test_starview_interceptor.py` (12 more), `test_starview_interceptor_discovery.py` (the whole start with them there),
    `test_ford_idle.py` (what the panda sends against what openpilot leaves out). Confirmed on the car Dec 30.
F10. The dashboard hears "adaptive" (Dec 30; the brakes accepted, but the dashboard's cruise menu was greyed out and
    openpilot still counted the cruise as regular, its gas and brake locked). The camera also remembers the driver's
    choice of normal or adaptive cruise and says it to the dashboard 5 times a second (ACCDATA_3, 0x18A,
    `AccMemEnbl_B_RqDrv`; 1 on every recorded Explorer). openpilot sends none in Park (Always On Lateral owns that
    message), and passes on the missing camera's zero, "normal", when it does; the dashboard then denies adaptive cruise
    (0x430 bit 7), greys out its menu and falls back to "normal" (`AccEnbl_B_RqDrv` 0), which upstream reads as
    `nonAdaptive`. Measured with `/data/forddrive/dash.py`, parked: 1 -> adaptive within 0.2 s, 0 -> normal, with cruise
    on or off, and the denial gone while it comes. Now the panda sends it from the key on (`ford_starview_idle.h`: only
    that bit, nothing else in it), giving way to openpilot's own and back 0.5 s after its last, not while cruise is
    engaged with openpilot gone; and openpilot's own says adaptive when it has the gas and brake
    (`starview_interceptor.dashboard`, one line in carstate.py after `acc_tja_status_stock_values`), with Alpha
    Longitudinal off "normal" as before. 0x18A joins `PANDA_IDLE_ADDRS` (F9). So the dashboard's own Normal / Adaptive
    menu always goes back to Adaptive. Panda images rebuilt (only `panda_h7_can_ignition_only` differs, + 164 bytes).
    Asked about the radar too: every message a real Explorer has on the car's bus and this car lacks is the camera's or
    the gateway's, none a radar's (it talks to the camera on a wire of its own), so there is nothing to send for it, and
    openpilot is never given made-up radar. Tests: `test_ford_idle.py` (2 more), `test_starview_interceptor.py` (3 more),
    the discovery test. Confirmed on the car Dec 30, parked: the dashboard says adaptive, openpilot's gas and brake are
    unlocked. First road test the same evening, 25 minutes, up to 28 mph, End to End on: openpilot had gas and brake for
    826 s, 14 rolling stops to 0, held up to 36 s, off again by itself 4 times. Above 10 mph the car does what is asked
    within 0.1 m/s2 or so, 0.3 - 0.4 s later; under it the brakes give 0.1 - 0.3 more, the gas as much less; the hardest
    end of a stop was -2.87 for an asked -2.0. To look at: it often stops 8 - 16 m behind the car ahead, and the driver
    gave gas often (`report.txt` of `report.py` says when).
F11. Everything of the project that isn't code (Dec 30): `tools/ford_interceptor/`. README.md: wiring, as-built values before
    and after, settings, how to build it again, how each piece was found, the first road test, a CAN cheat sheet, how to run
    the tests on a PC. The scripts are the ones run on the car, only laid out for reading (same program: compared by syntax
    tree), but for `report.py` (all events, and `report.txt`), `start.py` (runs the `check.py` beside it) and the folder they
    save in, made if missing. `read_can.py` is new: signals out of the packed logs. Nothing in openpilot starts any of
    them. No VIN, logs or photos in the repo. Tests: `test_ford_tools.py` (18).
F12. Steering leads in town, with Ford Controller on BluePilot Curvature (Dec 30; the car hardly followed under 20 mph). Two
    causes in the afternoon's log. (1) BluePilot mixes 0.4 of the model's curvature 0.2 s from now into its command; at these
    speeds that is what the car already does: sent = 0.6 asked + 0.4 wheel (R2 0.97 - 0.99), every correction to 0.6. (2) The
    power steering's answer to a curvature command has a time constant of 2 - 4 s under 17 mph. `starview_interceptor.
    QuickSteering` stands in for the library's curvature update (the library is pinned and stays as it is): nothing of the
    model's mixed in up to 15 mph, all of it again from 25; and the command asks for 2 x what the wheel is still short of on
    top, at most 0.01 1/m, up to 15 mph, none from 20 - how quick the power steering is there isn't measured, and with other
    Fords' 0.2 - 0.3 s it would swing. No lead while the driver holds the wheel (over 1 Nm), back over 1 s after. The wheel is
    measured by its angle, whatever "Use Pinion Yaw Sensor" says. BluePilot's limits and the panda's stay as they are, from 25
    mph on the same bytes; a real Explorer, the other controllers: unchanged. One hook (carcontroller.py: an import and a line
    after `self.bp.update`, every frame, as StarPilot swaps in its own object after the start). Simulated with the fitted
    answer, 15 mph: 80 % of a turn after 2 s instead of 38 %; 10 mph: 60 instead of 17. No panda change. Tests:
    `starview/tests/test_ford_quick.py` (the whole chain and the panda's safety around that power steering). Driven once, 6
    minutes at 3 - 12 mph: no better. The numbers above are superseded by F13.
F13. The same, rebuilt on what the power steering really does (Dec 30, from three evening drives, 45 minutes). It isn't slow by
    a time constant: up to 17 mph it turns the wheel at 8 - 9 deg/s (1 in 10 over 10 - 15) however far it is behind, with
    BluePilot's ramp "fast"; small corrections it follows in 0.2 - 0.9 s from 12 mph on, 0.4 - 0.6 s at 17 - 25, 0.2 at 25 - 30.
    There F12's lead goes 30 - 80 % past the turn and back. Now: the ramp "immediately" (LatCtlRampType_D_Rq 3, what comma's
    Explorer had with path angles; the panda doesn't look at it) under 25 mph, the command itself at most 60 deg/s of wheel;
    the lead only beyond 0.002 - 0.003 1/m (6 - 9 deg) of what is missing, gone by 20 mph as before; nothing of the model's
    mixed in up to 30 mph, all of it from 40, where the bytes are BluePilot's. "Immediately" doesn't lift the 8 - 9 deg/s
    (driven the same evening): this car's limit in town. Lead and ramp taken out again in F14. At 17 - 30
    mph it sat 0.3 - 0.8 ft right of the lane's middle, left turns 57 - 60 % carried out, right 87 - 89 (small ones; the wheel's
    own zero not taken off): open.
F14. What F12 and F13 were after, without their lead and ramp (Dec 30, from the drive on F13 with everything recorded; README section 8).
    The power steering keeps a target of its own that creeps toward the command at 7 - 11 deg of wheel a second under 20 mph,
    whatever is asked, and goes on creeping while the driver turns the wheel; after he lets go the car steers to that old target for
    seconds, the wrong way at worst. `TownSteering` (was QuickSteering) now: the wish itself as the command, BluePilot's ramp "fast",
    nothing of the model's mixed in up to 30 mph (as F13), and while the driver turns the car himself (0.3 s on a wheel past 30 deg,
    under 25 mph) at most 5 deg of wheel asked for until he lets go. After a short turn of his own the wheel is within 3 deg 1.5 s
    later instead of 12 - 25 off; replayed on his drives steering the wrong way goes from 4 to 2 % of the time in town. It doesn't make
    the power steering quicker: curves in town stay weak. BluePilot's own release (1.5 s past 45 deg) stays. No panda change. Tests:
    `test_ford_quick.py` (55; with that creeping target).
F15. An empty lot test, done and taken out again with F17 (Dec 30; `069f75d13` has it): does anything in Ford's steering message turn the
    wheel faster than the curvature? Yes, the path angle. 2.5 s each at 5 - 14 mph: curvature alone 10.8 deg/s, with a path angle of 0.25
    rad 24, path angle alone 15, path offset, "comfortable" and LatCtl_D_Rq 2 / 3 next to nothing. README section 8.
F16. The comma no longer thrown off the car's CAN as openpilot disengages (Dec 30; "CAN Bus Disconnected" for a few seconds, then a new
    drive). Read from the recording: openpilot's cancel button and the car's own are the same message (0x083). Started at the same
    instant they destroy each other, both senders try again together, and after 32 errors the comma's CAN controller on the car's side
    was off the bus (bus-off, bit1Error, TEC 248). It has to be started again by hand; upstream's `can_clear_send` does so at that one
    interrupt, but not more than ten times a second for all three sides together, and the empty camera side, which got the same button
    and acknowledges nothing, had just used that up. So 3.9 s without the car, the key rule (F7) ended the drive, and only the next safety
    mode brought it back. (1) `starview_interceptor.sends` (one line at the end of carcontroller.py's update): nothing to the camera's
    side, and 0x083 only within 30 ms after the car's own, which comes every 100 ms. (2) `ford_starview_idle_tick`: a car side found
    stopped (CCCR.INIT) is started again, 8 times a second, once this car has been heard. Only `panda_h7_can_ignition_only` differs (+ 68 bytes).
    A real Explorer: unchanged. Tests: `test_starview_interceptor.py` (5 more), `test_ford_idle.py` (4 more). On the car the same evening: 34 minutes
    without a gap (longest pause 25 ms), but only one disengagement in them: steering by itself (Always On Lateral) sends no button.
F17. Town steering by the power steering's own numbers (Dec 30; README section 8). BluePilot's library has them since v0.4: a table of Ford's
    steering modules read from their calibration, this car's program among them (`L1MC-14D003-AL`, "Explorer 2020-24"). Inside, the power
    steering keeps copies of the curvature and the path angle it is sent, which creep to new values at 0.003 1/m (8.7 deg of wheel) and 0.1
    rad a second, and steers for curvature + K2 * path angle (K2 0.0475 in town). Checked against the owner's recordings: the wheel did 0.85 - 1.1
    of that in 28 minutes at 3 - 28 mph, only its delay fitted. That is F14's "target that creeps", and why path angle by itself (StarPilot
    Controller, BluePilot Angle: 1.3 * speed * curvature) gets a third of a turn at 11 mph. `TownSteering` now does what BluePilot's newer
    "Database Tuning" does: the curvature as before, and what the power steering's copy of it still lacks, or has too much, as a path angle
    (at most 0.25 rad, the panda's limit beside a curvature; at 0.1 rad a second; for turns of up to 3 m/s2; nothing added while the driver holds
    the wheel). While the driver turns the car himself (F14's rule) it isn't asked to steer at all, which empties both copies at once, instead
    of 5 deg. Up to 30 mph, gone by 40, from there BluePilot's bytes. Simulated with those numbers: 40 deg of wheel after 2 s instead of 5 - 6,
    90 deg possible instead of 58, back to straight in 2.5 s; from 20 mph on the way back starts 0.5 s later (the panda's band around the
    measured curvature). The library itself stays at v0.2.1: taking the new one means its panda safety too, and its start bits don't fit
    StarPilot's. No panda change. Tests: `test_ford_quick.py` (105, on a power steering with those numbers). Driven the same evening: clearly
    better, the driver would like it quicker still (F18).
F18. The path angle sent quicker (Dec 30). F17 sent it at the 0.1 rad a second the table gives for the power steering's own copy, but the lot test,
    where it was sent at once, fits 0.16 - 0.2 rad a second better (7 deg off instead of 8 - 12, with a wheel 0.6 s behind it), so F17 held it
    back. Now at 0.4 (`ANGLE_STEP`, the panda takes 1.1 up to 22 mph), and the power steering sets the pace. It can't take the wheel past what is
    wanted: the angle is always what the curvature's copy lacks at that moment. Simulated, 40 deg asked for, after 1 / 1.5 / 2 s: 16 / 29 / 35 instead
    of 10 / 20 / 30 on the lot's fit, the same as F17 if the table is right. More than that takes a larger angle than 0.25 rad beside the
    curvature, which BluePilot's newer panda safety allows and this one doesn't: on the first drive with F17 two street turns ran into that limit after
    2.5 s (README section 8). No panda change. Tests: `test_ford_quick.py` (120). Driven with F19 - F21.
F19. Twice the path angle in town (Dec 30; the owner's decision, told what it means if openpilot is wrong). On the first drive with F17 two street turns
    ran into the 0.25 rad the panda takes beside a curvature. `ford_starview_path_angle` (`opendbc/safety/modes/ford_starview.h`, one line in
    ford.h's 0x3D3 check): up to 0.5 rad, what BluePilot's newer panda check takes for this power steering, if no camera is heard (so no other
    Ford), at most 10 m/s in each of the last six speed samples, curvature + 0.05 * path angle a turn of at most 3.6 m/s2, at most 0.0565 rad from
    message to message (a refused jump asked for again gets there no sooner), in BluePilot's curvature mode only. BluePilot's check, unedited, is
    shown such an angle as 0.25 and decides the rest; everything else reaches it as it is. Random messages through the panda before and after
    (180000): with a camera, or up to 0.25 rad, not one decided differently. `TownSteering`: 0.5 up to 15 mph, 0.25 from 20. Simulated: 90 deg of wheel
    after 4 s instead of 7, 105 - 109 after 5 s of a tighter turn instead of 75, 127 at most; out of that it takes 1 - 1.5 s longer to be straight (4.5 s).
    All panda images rebuilt. Tests: `test_ford_starview.py` (24 more), `test_ford_quick.py` (132). Driven Dec 31, no message refused.
F20. The path angle at full strength up to 35 mph, gone by 45 (Dec 31; F17: 30 and 40, so half of it at 35). Simulated at 35 mph, the hardest turn asked
    for (3 m/s2, 36 deg of wheel) after 2 s: 32 - 34 deg instead of 23 - 25. F19's larger limit stays at 22 mph: from 30 on the hardest turn never needs
    more than 0.25 rad for long, so it would change nothing there (the same to the degree), and a wrong 0.5 rad would be a turn of 5.8 m/s2 and more.
    No panda change. Tests: `test_ford_quick.py` (146). Driven with F21.
F21. Turns begun earlier, and no weak seconds after the driver's own turn (Dec 31, from the drive on F19: two street turns at 9 - 11 mph, openpilot asking for up
    to 144 and 206 deg of wheel, taken over after 6 s in one). (1) The model's plan had both turns 1.2 s before it asked for any of them (its action
    speaks for about half a second ahead). `TownSteering.ahead`: what the plan's curve (yaw rate / speed) grows by from 0.4 s to at most 1.2 s ahead is asked
    for now, less what the wheel can still do until then (28 deg/s after 0.3 s); at most 0.03 1/m more, never more than the plan's own curve, the least
    of the last 4 plans, not in a turn the other way, a lane change, with his hand on the wheel or while slowing down under 6 mph; up to 20 mph, gone by
    30. Replayed on nine drives (22 minutes hands off): it asks for more than anything openpilot asks for in the next 2.5 s in 7 % of the time under 6 mph, 1.3 at
    6 - 12, 0.5 at 12 - 20. (2) F17 stopped asking while the driver turns; after that the power steering did a third to two thirds of what it was sent for
    2 - 4 s (all four times), asked all along nearly all of it at once (35 times). Now it isn't asked for 0.1 s, which empties its copies, then for at most
    5 deg until he lets go; from 20 to 25 mph as F17, where the panda would refuse messages otherwise. Also seen: at 9 - 11 mph the wheel stops at ~85
    deg with both signals at their most, both ways, and goes to 131 only as the car nearly stops. F19's 127 deg is the table's sum, not what this car does
    at that speed, so a street corner (200 deg and more) stays out of reach. No panda change. Tests: `test_ford_quick.py` (168). Driven Dec 31: too slow back out of turns (F22).
    A lane change by itself (signal held, Automatic Lane Changes on, steering only) worked at 22 - 28 mph; `tools/ford_interceptor/lane.py` says why one doesn't start.
F22. Out of a turn quicker (Dec 31, from 5 minutes on F21). The power steering's copies creep back at 22 deg of wheel a second and no faster (at 0.1 rad a second for
    the path angle, as the table says), so the wheel came back ~2 s after openpilot asked for it; not asked to steer it comes back by itself, 80 deg a second from
    80 deg. `TownSteering.lets_go`: once copies and wheel are 8 - 10 deg past what is asked for and that is under 0.6 of the turn (the plan not going on with it a second
    from now), or under 0.75 with the plan at half of it by then, it isn't asked for 0.1 s, which empties both, then for what is wanted as always. Up to 20 mph only (the
    panda, as F21). Replayed on the recordings (20 minutes hands off): more than 20 deg too far round 12 % of the time instead of 19; that turn done 1.3 s sooner; let go 62 times, 4 of them with openpilot
    asking for clearly more again within 1.5 s. (2) From 7 mph on the wheel stops at 83 - 104 deg whatever its copies hold (five turns, the motor doing nothing; ~0.03 1/m, a circle
    of 180 - 230 ft), and what they held past it had to creep back first: over 85 deg never more than 15 past the wheel is asked for. No panda change. Tests: `test_ford_quick.py`
    (194). Not driven yet.
