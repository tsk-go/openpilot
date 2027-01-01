# Commits

- Every commit (including merges) is authored and committed as `tsk-go <cmc686@gmail.com>`. Before committing, run
  `git config user.name tsk-go && git config user.email cmc686@gmail.com`.
- Never mention Claude or Anthropic in commits: no `Co-Authored-By` trailer, no session links, no attribution lines.
- Commit messages (owner, Dec 28): short and plain, the way a person types them - one simple title, a second line only when it's
  really needed. No long explanations; details go in this file.
- Every commit is signed with one of the owner's two SSH signing keys - no other key - so GitHub shows it as Verified.
  Both are Signing Keys on the tsk-go account:
  - main key: private key in the environment variable `GIT_SIGNING_KEY_B64` (base64 of the OpenSSH private key file;
    Claude Code cloud sessions), fingerprint `SHA256:ituxS1NO/VJowXXhvOv/nUdnZQYSQkHbkSL4fQIDC2E`.
  - "StarView chat" key: `~/.ssh/chat_signing` in the owner's claude.ai StarView chat workspace (no environment
    variables there), fingerprint `SHA256:W5HYjuUyKm4g6UWYUJfwsNy6nvXz7n5hdxyj2Xt5iBo`. A new key on Dec 11: the chat's first one
    (`SHA256:98d19r36BEJtwbf8sddMlMqnjrmEf1dEHMqNcT3u9ww`) was lost when its workspace was reset; it no longer signs, and the hook
    keeps its public half in `allowed_signers` so the commits it signed still check. If the workspace loses the key
    again, make a new one there, the owner adds it on GitHub as a Signing Key, and it replaces this one here and in
    both repos' hooks.
  Set it up once per session (in the chat: skip the `printf` line and use `chat_signing` instead of `claude_signing`):
  ```
  mkdir -p ~/.ssh && chmod 700 ~/.ssh
  printf '%s' "$GIT_SIGNING_KEY_B64" | base64 -d > ~/.ssh/claude_signing && chmod 600 ~/.ssh/claude_signing
  ssh-keygen -y -f ~/.ssh/claude_signing > ~/.ssh/claude_signing.pub
  printf 'cmc686@gmail.com %s\ncmc686@gmail.com %s\n' \
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFgAaE174fTZQ1Z9Ks/WMMnBHjM3lUsvrsvamI7ZrNXL" \
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN5cEu1nPKAS5PgmMg8Qh68NwuF4hopwHpSWolky/Swq" > ~/.ssh/allowed_signers
  git config gpg.format ssh && git config gpg.ssh.program ssh-keygen
  git config user.signingkey ~/.ssh/claude_signing.pub && git config gpg.ssh.allowedSignersFile ~/.ssh/allowed_signers
  git config commit.gpgsign true && git config tag.gpgsign true
  ```
  `gpg.ssh.program ssh-keygen` matters: the cloud environment's global git config signs with its own key
  (`/tmp/code-sign`), which GitHub shows as Unverified. Before every commit, check `ssh-keygen -lf` of the key in
  `git config user.signingkey` prints one of the two fingerprints; after it, check `git log -1 --format=%GK` shows that
  same one. If neither key is there or a key doesn't match, don't commit or push: stop and tell the owner (`ssh-keygen`
  comes from `apt-get install -y openssh-client` if it isn't installed).
- `.claude/hooks/session-start.sh` (SessionStart hook in `.claude/settings.json`, cloud sessions only) does that setup
  by itself at every session start - the main key when `GIT_SIGNING_KEY_B64` is set, else `~/.ssh/chat_signing` if it
  is exactly the chat key, `allowed_signers` holding both - and says in the session context which key it uses; with
  neither key, or another one, it blocks commits in the clone (`gpg.ssh.program false`) instead of letting the cloud
  key sign - don't work around that. A session that started in another repo (or the chat) doesn't run it: run
  `CLAUDE_CODE_REMOTE=true .claude/hooks/session-start.sh` by hand. The same script is in tsk-go/starview-data.
  Upstream has no `.claude` folder but its `.gitignore` ignores `.claude/`, so the two files are tracked with
  `git add -f` (like `panda/board/obj`): changes to them need `git add -f` too.

# This repo is public (owner, Dec 29)

Never write the owner's own words here - not in this file, code comments, docs, tests, commit messages or release notes.
Give the reason instead, in a few plain technical words. No places, road names, addresses, coordinates or people either;
made-up ones in tests. The same in tsk-go/starview-data. What he said stays in the chat and the private project docs.

# Protected: the Sienna's steering limit (owner, Dec 14)

Owner, Dec 14: confirmed on the road, don't touch it. The
van's EPS is flashed to take 2250, and openpilot uses it (fork history 55, patches 93 - 95; Dec 13, 11:44 pm drive:
commands at 2250 for 3.7 s, no fault, no fallback, Always On Lateral working). Known good: `63200811` (the
protection itself: the commit after it). Rules for every session:
- Never change any of it unless the owner asks for that change in the same session - no clean-ups, refactors, renames,
  "improvements", moving it, or folding it into upstream code: `opendbc_repo/opendbc/car/toyota/starview_eps.py`
  (LIMITS, DEFAULT 2250, FALLBACKS, the 1500 scale), its hook lines in the Toyota `carcontroller.py` and
  `selfdrive/controls/lib/latcontrol.py`, `TOYOTA_STARVIEW_MAX_TORQUE` (2250) in `safety/modes/toyota_starview.h` and
  its `.max_torque` line in `toyota.h`, Galaxy's row `starview/eps_limit.py`, and the tests' expected values.
- Never put anything of ours into CarParams (flags, safetyParam, alternativeExperience): Toyota AOL refuses what it
  doesn't know - that broke Always On Lateral on Dec 13 (patch 94).
- `opendbc/car/toyota/tests/test_starview_eps.py::test_the_confirmed_setup_is_kept` pins all of it, and upstream's
  limits under it (Toyota STEER_MAX 1500, rates 15 / 25, the 350 allowance, the panda's rt delta 450). If it fails -
  above all after a sync - don't edit it to pass: keep ours, and stop and tell the owner what changed.
- Dec 24, at the owner's word in that session, one addition: the
  force may build 25 a frame instead of 15 at low speed (patch 126, fork history 71). It is part of the protected set
  now: `starview_ramp.py` (FAST 25, 20 / 25 mph, default OFF, its fallback), its two hook lines in the carcontroller,
  the panda's `TOYOTA_STARVIEW_RATE_UP(15)` / `TOYOTA_STARVIEW_RT_DELTA(450)` (25 / 750 only at or under 12.5 m/s by the
  panda's own wheel speeds, SecOC with EPS factor 73) and `test_starview_ramp.py`, run with the three below. The
  2250, the 25 down and the 350 allowance didn't change.
- Every sync and every panda rebuild: `test_starview_eps.py`, `starview/tests/test_eps_limit.py` (AOL's own checks at
  every limit) and `opendbc/safety/tests/test_toyota_starview.py` (the panda at 2250, and its door, lock-state and wiper
  frames) must pass before anything is
  pushed. If upstream touches Toyota's steering limits, `apply_meas_steer_torque_limits`, the Toyota carcontroller's
  torque lines, `latcontrol.py`'s steer_max, AOL's `secoc_qualified` or `toyota_aol.h`, stop and ask the owner first.
- Don't change the setting on the comma (/data/starview/eps_limit) either: the owner chooses it in Galaxy; only the
  fallback writes it by itself (an EPS fault just above 2000 or 1500).

# Staying close to upstream (hooks only)

Owner, Nov 24: keep this fork as close to upstream as possible, so syncs meet few conflicts; fork fixes stay until
upstream fixes them (the owner may ask firestar). So our code lives in files of our own, and upstream's files carry only
hooks - an import and one-line calls, each marked `# fork`:
- StarView under `openpilot/starpilot/system/starview/`: `lanes.py` (lane changes and turns: desire_helper, modeld,
  intent), `car_doors.py` (card), `nav_routes.py` (route_engine, owner, runtime, google_places), `nav_rtk.py` (runtime: off the route by the RTK fix), `nav_away.py` (runtime: driving away from the route's turn), `auto_wipers.py` (starviewd only: the camera's view of the wipers and the rain; the stalk's position from card), `advice.py` (planner,
  Lane Centering), `techstream/pandad_gate.py` (process_config), `encoder_restart.py` (process_config's encoderd),
  `live_hold.py` (webrtcd's teardown), `offline.py` (`through_door` in the model, sound and state map downloads), `ui_export.py` (the replay owner's and render worker's
  hooks for the tablet's video exports), `turn_speed.py` (the longitudinal planner, after the navigation ceiling: slower turns), `steady_foot.py` (the longitudinal planner's publish: small ups and downs of the gas), `stop_first.py` (modeld, and navigation/intent.py's turn_pullaway lines: a stop before the turn), `street_turn.py` (navigation/intent.py's signal_desire: the blinker's turn where the map has a street), `sign_go.py` (enhanced_stop_runtime, after keep_stop: goes by itself after a stop sign), `forced_offroad.py` (the replay owner's authority: Force Offroad is enough), `export_room.py` (export.py's disk_budget and finalize: room on a full comma), `comma_pair.py` (the comma four's Device page and its Settings › Device menu: the pairing code), `nav_drive.py` (modeld and the longitudinal planner: our turn helpers rest while a route is driven), `ours.py` (galaxy/settings.py's `_projection`: the star beside our switches; drawn by galaxy/web/js/starview-ours.js, one tag in galaxy-setting-row.js); `hold_force.py` (controlsd, after LaC.update: the right force at low speed), `smooth_wheel.py` (controlsd, after hold_force: the wheel's own movement damped), `turned_car.py` (radard's main, between its update and publish: a car that turned ahead of us; it asks `standing_car.py`: one that stood there all along), `light_watch.py` (starviewd only: traffic lights, watching); fork fixes in `starview/fixes/` (full_update, parked_restart, offline_uploads, keep_learned, keep_stop); the Toyota car side in
  `opendbc_repo/opendbc/car/toyota/starview_doors.py`, `starview_stalk.py` (the wiper stalk's position: toyota
  carcontroller, card), `starview_ramp.py` (the force builds faster at low speed: toyota
  carcontroller; Galaxy row `starview/fast_ramp.py`) and `starview_eps.py` (the flashed EPS's limit: toyota
  carcontroller, selfdrive/controls/lib/latcontrol.py; its Galaxy row `starview/eps_limit.py` in
  feature_settings_owner); panda safety in `opendbc_repo/opendbc/safety/modes/toyota_starview.h`.
- Our tests in our own files: `starview/tests/`, `opendbc/car/toyota/tests/test_starview_doors.py`, `test_starview_eps.py`,
  `opendbc/safety/tests/test_toyota_starview.py` - on upstream's fixtures where they
  help. Upstream's test files change only where they must fake one of our names (test_uploader_preferences'
  namespace, the modeld startup tests). Each hook has a test that it is in place.
- Still inline (temporary or tied to upstream's loop): fork fixes 1 and 2 in modeld.py (the big model's load and
  warmup), the live-traffic refresh's state in navigation/runtime.py, mapbox_budget.py's shared counting, Low Speed
  Smoothing's Galaxy row. (Tablet mode in ui.py became hook lines on Nov 29; mapd's Go fix, fork fix 7, was dropped
  Dec 9 for upstream's own matching - mapd_repo and the mapd provider are upstream's again.)
- Every new patch follows the same rule: the logic in our file, a hook line in upstream's, a test for the hook.
- A new switch of ours in Galaxy is keyed "starview:..." (its star comes by itself); a patch that changes what one of
  StarPilot's own switches does adds that row to `starview/ours.py` CHANGED with a short note, and takes it out when the
  patch is dropped (fork history 72).
- Native code: the comma never compiles. `prebuilt` is tracked (launch_chffrplus.sh skips build.py when it exists)
  and updates only copy the tree, so the comma runs the aarch64 binaries committed upstream (firestar's "Build"
  commits). A change to C / C++ source (encoderd, camerad, pandad...) does nothing on the device unless that binary is
  rebuilt for the comma and committed too - Dec 2: our encoderd.cc line (patch 87) was pushed without it and never ran.
  Our own native parts are built by us for that reason: the panda images (and the mapd provider until Dec 9).
- On a sync conflict at a hook: keep upstream's lines as they are and put our hook line back beside them (still stop and
  ask the owner first, as below).
Nov 24 the fork's changes to upstream's files went from 41 files / 1641 lines to about 35 files / 400 lines (most of
what is left: mapd's Go fix, fork fixes 1 and 2, the traffic refresh); behaviour unchanged (the whole test set gave the
same results before and after, and the panda images built from the new source are byte for byte the old ones).

# Syncing upstream

"Sync" means: merge https://github.com/StarPilotHQ/StarPilot branch `testing` into this repo's `testing` with a merge commit
(`git fetch https://github.com/StarPilotHQ/StarPilot.git testing && git merge --no-edit -m "Merge upstream StarPilot
testing" FETCH_HEAD`), then a normal push. When GitHub can't be reached, fetch the same branch from firestar's GitLab
mirror instead (`https://gitlab.com/StarPilotHQ/starpilot.git`, same history; Nov 30). Nov 17: upstream renamed `Dom` to `testing` (and `StarPilot` to `stable`);
its `Dom` ends at `2c9a556f5` "Branch-Migration: Dom -> testing", whose `scripts/branch_migration.py` (run by
launch_chffrplus.sh at every start) moves a comma from `Dom` to `testing` - but only when the installed commit is that
exact migration commit, so on our merges it does nothing ("not migration release") and the comma stays on our branch.
Nov 19: the owner renamed this repo's `Dom` to `testing` too (GitHub, same commit `bb205c53b`; now the default branch)
and pointed the comma at it (`UpdaterTargetBranch` = `testing`). The lines below that say `Dom` mean this branch. firestar's repo moved from firestar5683/StarPilot to StarPilotHQ/StarPilot (the old
address still redirects). Oct 29: firestar folded `SecretGoodStarPilot` into `Dom` and deleted it, so this repo's
`Dom` branch was started from `SecretGoodStarPilot_v2` (all our patches through 57) and syncs from `Dom` now;
`SecretGoodStarPilot_v2` and `SecretGoodStarPilot_v2-pre-oct26` are kept as they were and no longer synced.
Nov 1: synced `Dom` up to upstream `195b7000` (230 commits; one conflict, updated.py - see fork fix 3 below; panda
images rebuilt from source).
Nov 3: synced `Dom` up to upstream `ef974ecc6` (168 commits, no conflicts but the panda images, rebuilt from source;
it brings comma's low-speed curvature floor 1.0 -> 2.5 m/s, #39182, and the switch to nanobind raylib - `raylib_nb`
plus the aarch64 `starpilot/ui/native/_raylib_extra.so` - so on an x86 box the tests that import the onroad UI or the
QR code (the slc_action and pairing-QR StarView tests) can't load it; they need the device).
Nov 6: synced `Dom` up to upstream `97a5e15cc` (164 commits; two conflicts, both kept: card.py - upstream's `can_parse` timing mark next to our door-lock reply scan, mark first - and process_config.py - upstream's two-blank-line spacing around our `pandad_run` and `starviewd` entries; panda images rebuilt from source). Brings AGNOS 20.2.2 and parked Auto Learn analysis (`steering_learning` now runs while parked).
Nov 6 (2): synced `Dom` up to upstream `6e0baac46` (6 commits, no source conflicts; panda images rebuilt). Brings `d64fb74c3`: the comma build keeps the authenticated driver-monitoring files (dm_warp_*.pkl, dmonitoring_model_tinygrad.pkl) instead of regenerating them - after AGNOS 20.2.2 the rebuilt ones failed the fingerprint check and dmonitoringmodeld wouldn't start.
Nov 8: synced `Dom` up to upstream `a9a80d34e` (18 commits, no source conflicts; panda images rebuilt - upstream
changed Polestar, Outback and HKG safety). Brings upstream's offroad alert volume preview (`359cb9fda`), which
replaced ours (patch 71, fork history 41), and Galaxy's `previewSound` row field (Galaxy check updated).
Nov 10: synced `Dom` up to upstream `b8d223d6` (100 commits; one source conflict, modeld.py's lane-change call - kept
upstream's `auto_trigger_engaged` (the new "require cruise for automatic lane changes", off by default; when on it
gates the tablet's confirmed lane changes too, through the same `engaged`) with our StarView inputs `navigation_turn`
(route turn or the tablet's "turn"), `starview_lane`, `starview_evidence`, `nudge_torque`; panda images rebuilt from
source - upstream changed fdcan.h and HKG / VW / Tesla safety). Galaxy rows gained `collapsed` (a folded heading); no
row sets it, and the Galaxy check now fails once one does (StarView would have to fold that card too).
Nov 12: synced `Dom` up to upstream `81a9e19e3` (198 commits; four source conflicts, both sides kept: card.py - upstream
removed the card loop's timing sampling (the `can_parse` mark from Nov 6) and added `read_slc_match_on_engage` beside our
`poll_door_request` / `publish_driver_door`, so our door-reply scan stays without the mark; longitudinal_planner.py -
upstream's `faster_takeoffs` with our `mpc_follow` (StarView advice's extra follow time); modeld.py - upstream's Model
Laboratory pair load after our `big_stage = "load"`, and its `turn_models` check before our StarView blinker inputs;
test_modeld_startup_fallback.py - both parametrizations (`cached`, `laboratory`) with our warmup asserts; panda images
rebuilt from source - upstream changed Toyota safety for the stronger Faster Takeoffs). Brings AGNOS 20.5.1. Galaxy's
setting row gained a `compact` mode used only on the FLM page's manual rows (StarView doesn't draw them): parity
fingerprint updated. No fork fix is fixed upstream yet (no phone `GpsSource`; upstream's car-clock time is HKG only).
Nov 16: synced `Dom` up to upstream `064420831` (220 commits; four source conflicts, both sides kept: intent.py -
upstream's Turn Signal Guidance release after a completed stop (`signal_stop_completed`) with our tablet "no street"
check after it; owner.py - upstream's Google map / routes / places (`mapProvider`, `routeProvider`, `googleKey`) and
pooled session with our traffic map styles, our search-row extras (distance, maki, category, now in
`_mapbox_suggestions`) and the tablet relay, which now wraps the pooled session and relays Mapbox hosts only (Google's
requests go straight out; offline mode blocks them, so routing falls back to Mapbox); StarView's route options join
upstream's `routing_fields`; runtime.py - upstream's Google routing, parked-at-destination end, joined-route reroute
rule and Google traffic ETA, with our `route_exclusions`, 5-min refresh (Mapbox routes only now, `keep_road`) and
`fastest_first`; test_downloads.py - both tests; panda images rebuilt from source - upstream changed GM, Subaru and
VW safety and the bootstubs, which follow upstream). Brings AGNOS 20.5.2. Galaxy parity unchanged. No fork fix is
fixed upstream yet (still no phone `GpsSource`).

Nov 18: synced `Dom` up to upstream `testing` `a214a2916` (310 commits, the first sync from `testing`; three source
conflicts, both sides kept: card.py - upstream's `self.RI.v_ego` (Honda Bosch-A radar) after our door-reply scan;
longitudinal_planner.py - upstream's `NAVIGATION_BRAKE_MAGNITUDE` import beside our `Advice`; test_intent.py - upstream's
turn-onset tests and our patch 38 tests; panda images rebuilt from source - upstream changed GM hybrid, Hyundai CAN-FD
AOL / DAW and Volvo CMA safety). Brings AGNOS 20.5.3 and Galaxy's Networks page (Wi-Fi, cellular, hotspot; it reaches
StarView's Tools by itself through catalog.json). Upstream renamed Parked Power's "On" to "Custom limits": starviewd's
`comma_set` follows (it was refused). Galaxy parity: rows gained `learnedValue` (Developer Parameters) and
`acceptedFindingValue` (FLM page only), and the `selected-profile` scale - mirrored in StarView 2.90.1 (GalaxyMirror.kt,
starview-data branch `galaxy-nov18`, waits for the owner's OK). No fork fix is fixed upstream yet.
Nov 18 (2): synced `Dom` up to upstream `testing` `fd052d15f` (72 commits; one source conflict, modeld.py's lane-change
call - kept upstream's forecast-confirmed turn `signal_turn` (Turn Signal Guidance on the model's turn forecast, under
14 m/s and slowing) with our StarView inputs, and `signal_turn` / the route's turn never for a blinker the tablet holds
with "lane" or "exit" (patch 80: at an exit's opening the forecast sees the ramp curve away and would make the move a
turn, the exit missed); the mapd provider rebuilt from the merged source in its own commit (upstream's Canadian map
catalog; our patch 79 kept, `go test` passes, `validate_provider` OK); no panda / safety change). Brings Cheddar as the
shipped default driving model, highway wobble detection in Auto Learn, updater failure details, Canadian offline maps.
Galaxy's settings pages gained a wiki guide link in their header (`wiki-links.js`): mirrored in StarView
(`GalaxyMirror.guide`, starview-data `scene-street`, waits for the owner's OK). Galaxy parity unchanged. No fork fix is
fixed upstream yet.

Nov 20: synced `testing` up to upstream `testing` `6709d6743` (66 commits; no source conflicts - only the panda
images, rebuilt from the merged source: they differ from ours only in the version string and the signature, upstream's
safety changes this time are tests; mapd untouched). Brings Galaxy's Developer page (Longitudinal options and Device
resets folded into it, plus "Speed display adjustment" for the comma's own speed number), the time zone set from GPS,
AGNOS download progress in the updater (stage "agnos" with a percent), phone hotspots joined while driving, and the
comma screen's Connections and JetLink widgets. Galaxy parity unchanged. No fork fix is fixed upstream yet. Tests here:
492 of ours pass; two upstream navigation tests need the compiled longitudinal solver (x86 has none).

Nov 22: synced `testing` up to upstream `testing` `73e593514` (103 commits, then `91683efbf` in a second merge; three source conflicts, both sides kept:
longitudinal_planner.py - upstream's longitudinal developer tuning (`developer_tuning`: delay, stop speed, max accel)
with our `Advice`; intent.py - upstream's new opt-in for automatic turns (`5a88d1c7c`: Galaxy's "Automatic Turn
Initiation", its own saved key `AutomaticTurnInitiation`, off by default, never taken from the old Turn Signal
Guidance setting) with our `tablet` say (patch 38); modeld.py's lane-change call - upstream's route turn now only with
that switch, with our StarView inputs, and by the owner's choice the tablet's "turn" (its blinker at the route's turn)
waits for the same switch (`tablet_route_turn`; before, route turns needed no switch at all) - so with the switch off
the comma makes no automatic turn, ours or upstream's; panda images rebuilt from source - upstream changed GM,
Hyundai, Subaru and VW safety and the bootstubs, which follow upstream; the rebuilt upstream source gives upstream's
image except the version and signature, ours is 216 bytes bigger (the Toyota door frames); mapd untouched). Brings
AGNOS 20.5.4 and version 7.0.1, AGNOS images from Dropbox first with firestar's hosts as fallback - but Dropbox
disabled those shared links within the day ("Link Temporarily Disabled": an HTML page instead of the image) and the
downloader of the code an update replaces only tries the first URL, so commas on older code failed the AGNOS step
(upstream users on Discord, Nov 22); patch 83 put firestar's host first, then upstream's `91683efbf` "Restore the two
Firestar AGNOS mirrors" did the same and dropped Dropbox altogether (the second merge took upstream's manifests), so
patches 82 and 83 were removed before anything was pushed; longitudinal developer tuning and steering controller choices
in Developer Parameters, an optional vehicle-minimum cruise start, speed-limit confirmations kept through map
dropouts, FLM analysis while forced offroad, tici NVMe storage in Galaxy. Galaxy parity: rows gained
`coordinateLocked` / `learningEligible` - the FLM page's manual coordinates again, which StarView doesn't draw, so
only the test's field list changed. StarView: its blinker page named Turn Signal Guidance as the turn switch - now
Automatic Turn Initiation, and "Automatic turn signals" says the comma steers into the turn only with it (starview-data
`scene-street` `af97ebf`, waits for the owner's OK). No fork fix is fixed upstream yet (upstream's controlsd change is Turn Assist's
driver-confirmed turns and Subaru; nothing for the Sienna's stop-and-go wobble). Tests here: the x86 params library in
the scratchpad has to be rebuilt from `common/params_keys.h` when upstream adds a key, and the model tests need
`jetlink_repo` and `tinygrad_repo` on PYTHONPATH.

Nov 24: first the fork was slimmed (see "Staying close to upstream": our code out of upstream's files, hooks only), then
synced `testing` up to upstream `testing` `63fe5bb3e1` (141 commits; four source conflicts, all at our hook lines, both
sides kept: carcontroller.py - upstream's `radar_filter` import; our StarViewDoorLocks is now made right after upstream's
`DoorLocks()` line (local import), so upstream's import block stays its own; desire_helper.py - upstream's
`lane_change_speed` / `waiting_for_lane` and new `route_turn` (natehuby76 `fad5a9faa` "keep nav turns from canceling lane
changes": a route turn at lane-change speed waits for the lane - a lane change toward the turn may start - instead of
blocking it) with our `starview.begin` hook, which now returns both: a "lane" / "exit" hold is neither turn, and the
tablet's "turn" is a route turn, still only with Automatic Turn Initiation; modeld.py - upstream's `waiting_for_lane` in
TurnIntent.select, our after_turn hook after it; longitudinal_planner.py - upstream's slowdown import beside our Advice;
panda images rebuilt from source - upstream changed Hyundai CAN-FD, Subaru, Tesla (speed sync) and Volvo (EUCD) safety and
the bootstubs, which follow upstream; ours are upstream's + the same 216 bytes (toyota_starview.h); mapd untouched).
Brings AGNOS 20.5.5 and 7.0.2, Galaxy's "Turn slowdown distance" (navigation: how early the planner slows for a route
turn), Tesla Model 3/Y wheel controls and dashboard speed, Volvo V60, Subaru HUD / AVH, "Pause highway smoothing while
steering is limited", StarPort's "Wired hands-free", a TEMP gauge unit row. Galaxy parity: rows gained `status` and
`links` - mirrored in StarView (GalaxyMirror.kt: status rows count as available, link buttons under readout rows), and
the turn slowdown distance is on StarView's Tablet › Settings › Navigation map (TurnSlowdown.kt; the comma side: nav_state
options / nav_options carry `turnSlowdownPercent`, parked only like Galaxy) - starview-data `scene-street`, waits for the
owner's OK. No fork fix is fixed upstream yet (upstream's highway smoothing pause is not the Sienna's stop-and-go wobble).

Nov 29: synced `testing` up to upstream `testing` `65bf82f60` (397 commits, Nov 24 - 28; no source conflicts - the trial
`git merge-tree` and the merge agreed - only the files we always rebuild: the panda images, rebuilt from the merged
source (upstream changed Prius / i30 safety and the panda's power saving; ours are upstream's + 212 bytes, and
upstream's own source rebuilt gives upstream's image except the version and the signature), and the mapd provider,
rebuilt from the merged source (upstream's Russian map catalog; fork fix 7 kept, `go test ./...` passes,
`validate_provider` OK). One hook had to change: upstream's `test_borrowed_authority` runs ui.py's main with only the
names upstream uses, and our tablet mode named `device` there - now `StarViewTabletMode(None, ui_state)`, the device
looked up at its first update (fork history 3). Brings AGNOS 20.6.1 and 7.0.3: the comma four's screen refreshed
(night mode, side panel on the left, green wheel when engaged), Crumbly Cheddar as the default model, comma's gentle
slowdown for curves (`GentleCurveSlowdown`, on), more acceleration on the standard / aggressive personalities
(`*PersonalityBoost`), Galaxy's Simple / Advanced (`SettingsAdvanced`, Simple by default: Galaxy hides the settings
marked advanced), Galaxy at galaxy.local, Uniden radar detectors, saving searched places, ARS510 radar cruise on the
RAV4 / C-HR / Yaris and Enhanced BSM on the Prius. Upstream's one Sienna change (`a1084ad63`, less friction near
centre at 34 - 56 mph) is for the 3rd-gen Sienna with a smartDSU, not the 4th-gen. Galaxy parity: rows gained `level`
(Simple / Advanced) and `id` (the row's key) - mirrored in StarView (GalaxyMirror.kt: what Simple hides, the mode chip;
starview-data `galaxy-nov29`, waits for the owner's OK). No fork fix is fixed upstream yet (still no phone `GpsSource`;
updated.py, power_monitoring.py, uploader.py untouched; our big-model cache still fits the bumped tinygrad's
`to_program_cache`, keyed by the runtime's manifest). Tests here: 740 of ours pass; ~150 of upstream's fail here for
the environment (no compiled solver, visionipc, ffmpeg or display) exactly as on pure upstream; the x86 params
library was rebuilt for the new keys. After AGNOS 20.6.1 installs, check the Pico, the RTK receiver, the USB stick
and the tablet's link (20.5.2 dropped the udev rules they needed; starviewd copes since patch 75).

Nov 30: synced `testing` up to upstream `testing` `dbca3b79d0` (45 commits, Nov 28 - 30; one source conflict, both sides
kept: mapd_repo/way.go - upstream's `122d1825e` "Keep the current map road through crossings" (several candidates: keep
the current road when every other one crosses it, alignment >= 0.7, and ours is aligned) in the same lines as fork fix
7's `clearlyNearestWay`: ours decides first on a precise fix, and when it can't tell the roads apart upstream's crossing
rule decides (before, that case was ambiguous at once). Upstream's rule doesn't settle a parallel service road, so fork
fix 7 stays. The mapd provider rebuilt from the merged source in its own commit (`go test ./...` passes - upstream's new
crossing tests and ours - `validate_provider` OK); no panda / safety source change (only a Subaru test), so our images
stand. Brings `ConvergeToSetSpeed` (opt-in End to End convergence to set speed), Traffic Mode blending toward
Aggressive, "Add Extra Boost" (the personality boost's new name), the End to End slowdown on the comma four's rail
(also before engaging), an adjustable border width in Galaxy's onroad layout, removing downloaded sound packs
(`/api/sounds/delete`, parked, never the selected pack), Galaxy recording dates from late GPS fixes, UI text caching.
Galaxy parity unchanged. StarView: its Sound packs list (2.84.1's GalaxyExtras) is now our `SoundPacks` with Remove on
every installed pack (starview-data `galaxy-nov30` `a40bf1d`, waits for the owner's OK). No fork fix is fixed upstream yet (updated.py,
power_monitoring.py, hardwared.py, uploader.py, custom.capnp untouched). Tests here: our set as before; the x86 params
library rebuilt for `ConvergeToSetSpeed`; test_logarchive's no-speed-cap test now counts only its own thread's sleeps
(in a full run another test's background thread slept through the patched `time.sleep`).
Nov 30 (2): synced `testing` up to upstream `testing` `42f875d766` (18 commits, Nov 30) - fetched from firestar's GitLab
mirror, https://gitlab.com/StarPilotHQ/starpilot.git (same history; his GitHub repo couldn't be reached from the session
that evening; his installer install.firestar.link/testing tries GitHub, then that GitLab
mirror). One source conflict, both sides kept: updated.py's imports - upstream's `update_sources` import, our fork fix 3
`full_update` hook line after it. Upstream's `35ee57878` "Keep GitHub primary with GitLab update failover"
(`starpilot/software/update_sources.py`: updated.py and fast_update switch to the GitLab mirror when GitHub doesn't
answer, and refuse a mirror commit that isn't ahead of the installed one) only acts on firestar's own origins
(`official_origin`); this comma's origin is tsk-go/openpilot, so it fetches from our fork as before. No panda / safety /
mapd change. Brings saved Wi-Fi rejoined while parked when NetworkManager stopped trying, StarPort's experimental
"Present as a phone over USB" (off; for cars that never start Android Auto over the comma's USB), StarPort's looser
video ack on shared Wi-Fi and phone audio only with the car on, partial FLM reviews recovered (less FLM work in card),
Bolt steering smoothing, Kia Forte lateral through timing gaps, the analytics' update host (firestar's origins only).
Galaxy parity unchanged; nothing for StarView to port (its new row reaches the tablet by itself). No fork fix is fixed
upstream yet (fork fix 3 still needed: normal_update still ends at "rebooting"). Tests here: as before (the Ford
discovery tests are flaky in a full run).
Dec 1: synced `testing` up to upstream `testing` `4363daf51d` (3 commits, Nov 30 - Dec 1), again from firestar's GitLab
mirror (his GitHub repo still offline; that evening he offered "mayday.firestar.link", an ADB tool that adds his GitLab
mirror to a comma - not for this one: it updates from tsk-go/openpilot, which GitHub still serves, and pointed at his
mirror it would install plain StarPilot). No conflicts (trial `git merge-tree` clean); no panda / safety / mapd change.
Brings Extra Boost resuming after the model coasts briefly (`longitudinal/encouragement.py`), smaller UI font atlases
and glyph images released after load (`system/ui/lib/application.py`, the aarch64 `_raylib_extra.so`), and his support
bot's report-type command (server side). Galaxy parity unchanged; nothing for StarView to port. No fork fix is fixed
upstream yet. Tests here: ours as before; upstream's new / changed tests (test_encouragement, test_application_fonts,
test_presentation, test_raylib_native_extensions) fail here exactly as on pure upstream (no compiled solver, aarch64-only
.so, no display).

Dec 2: synced `testing` up to upstream `testing` `1bc5b7c7af` (32 commits, Dec 1 - 2), from firestar's GitLab mirror
(GitHub asked for a login). No source conflicts; only the panda images, rebuilt from the merged source (upstream
changed GM / Volt camera CC and Chrysler AOL safety and the bootstubs, which follow upstream; ours are upstream's
source built + 212 bytes; upstream's committed images were built before its last GM change, so they differ from its
own source by 80 bytes); mapd untouched. Brings firestar's fix for the live-video encoder crash we reported
(`e4fe937283`, with the rebuilt encoderd), so patch 87 / fork fix 9 was dropped right after; Galaxy's Offroad button
back in Force drive state (StarView's drive state already had offroad), themes editable in Park, StarPort playing
comma alerts through the car's speakers, faster speed-sign reads, the 2018 Volt with conventional cruise. Galaxy
parity unchanged; nothing for StarView to port. No other fork fix is fixed upstream (updated.py, power_monitoring.py,
hardwared.py, uploader.py, custom.capnp, modeld.py, controlsd.py, mapd untouched).

Dec 6: synced `testing` up to upstream `testing` `2e6ddebd95` (124 commits, Dec 3 - 6), from firestar's GitLab mirror.
Three source conflicts, all at our hook lines, both sides kept: card.py - upstream's Hyundai ADAS interceptor AEB
check (`interceptor.emergency_active`) after our `car_doors.update` (our hook stays right after `CI.update`, as
test_car_doors checks); modeld.py - upstream's `loop_started` loop timing before our big-model warmup check, and our
`starview.before_lane_change` hook before upstream's `lane_change_available and ...` in `DH.update`; ui.py - upstream's
replay-safe `pm` and deferred ignition wake (`after_present=device.finish_display_wake`) with our tablet mode lines
(tablet mode's `_set_awake(False)` also clears a pending deferred wake, so the comma's screen stays off). Panda images
rebuilt from the merged source (upstream changed Hyundai CAN-FD / ADAS interceptor and Toyota RAV4 SmartDSU safety and
the bootstubs, which follow upstream; upstream's own source rebuilt gives its committed image byte for byte, ours are
it + 212 bytes); the mapd provider rebuilt from the merged source in its own commit (upstream's faster offline
catalog; fork fix 7 kept, `go test ./...` passes, `validate_provider` OK). Brings upstream's encoderd / loggerd rebuilt,
the testing channel's one-time End to End + Extra Boost enrollment (`testing_driving_defaults.py`, run by the manager -
only for firestar's own origins, so not on this comma; the new param defaults (ExperimentalMode and ConvergeToSetSpeed
on, Traffic jerk 50 %) are only written for keys a comma doesn't have yet), per-personality Boost strength, lead
following over Enhanced Stops, Boost tapering near the set speed, the large onroad HUD refresh, the new status border
(`starpilot/ui/status_edge.py`: gradient roles, the engagement "Slingshot" sweep, the red curve-slowdown pulses and
the green Boost pulse - asked for on the tablet the same night), FLM kept alive through its re-exec, model deadline
misses in route logs, the updater's shallow-history fix. Galaxy parity unchanged. No fork fix is fixed upstream
(still no phone `GpsSource`; updated.py's change is the shallow-history check). Tests here: ours as before; the
new failures (Laboratory, Volt torque, GM / Ford discovery, borrowed authority, device settings) fail the same on
pure upstream here; the x86 params library rebuilt (with `-Icereal/gen/cpp`) for the new keys.

Dec 7: synced `testing` up to upstream `testing` `9c2cf7f51d` (78 commits, Dec 6 - 7), from firestar's GitLab mirror
(GitHub asked for a login). No source conflicts; only the panda images, rebuilt from the merged source (upstream changed
Chrysler / Chrysler AOL safety for Pacifica Hybrid eco pacing, and the bootstubs, which follow upstream; ours are
upstream's + 212 bytes); mapd untouched. Brings AGNOS 20.8 (comma) / 20.8.1 (firestar), comma's longitudinal MPC on
both leads, its measured-accel fallback (also from 0 m/s), cruise accel from the predicted speed, full braking kept for
an unresponsive driver, driver monitoring's always-on sleep policy with a lockout after too many sleep alerts, separate
Always On Lateral / cruise engage chime volumes (`AolEngageVolume`, `AccEngageVolume`), Pacifica Hybrid eco pacing,
StarPort's touch reset, firestar's "Reduce reinforcing steering corrections in shared lane centering", Boost border
smoothing on the comma four, a smoother onroad UI, and two things that needed us: webrtcd's start-up teardown of
IsLiveStreaming (would have cut the tablet's live video every 30 s: patch 90, fork history 52), and fast updates
stopping at untracked files with Galaxy's "Update anyway" (the tablet's Update button does it on the next tap: fork
history 11). The tablet's border follows the new Boost (fork history 51; app 2.92.1, released the same day). Galaxy parity unchanged. No fork fix is fixed upstream (updated.py's change is the
untracked-file retry; modeld.py, power_monitoring.py, hardwared.py, uploader.py, custom.capnp, mapd untouched;
controlsd's change is VW's Chronos). Tests here: our 714 StarView tests pass; the only new failures are the flaky Ford
discovery tests and test_adjacent_radar_schema, which fails the same on pure upstream here; the x86 params library
rebuilt for the new keys. After AGNOS 20.8.1 installs, check the Pico, the RTK receiver, the USB stick and the tablet's
link, as after 20.6.1.

Dec 8: synced `testing` up to upstream `testing` `a7bccb036c` (67 commits, Dec 7 - 8; GitHub answered again). No source
conflicts; only the panda images, rebuilt from the merged source (upstream changed Hyundai / CAN-FD / AOL safety for
MISRA and Kona EV LABEL11 cruise, and the bootstubs, which follow upstream; ours are upstream's + 212 bytes); mapd
untouched. Brings AGNOS 20.8.2 / 20.8.3 (StarPilot's UI on software Raylib, tuned for the high-resolution screens; the
status border's glow now alpha-blended there, as the tablet already does - no app change), AGNOS images from Hugging
Face first with firestar's host as `fallback_urls` (the installed downloader rotates through them, so with offline mode
on the blocked Hugging Face CDN redirect fails once and files.firestar.link, in UPDATE_HOSTS, serves it - no change),
"Match Toyota Dash Distance" (`ToyotaDashDistanceSync`, Galaxy's Vehicle page, off, parked only, next start: on SecOC
Toyotas with openpilot longitudinal - the 4th-gen Sienna - the car's own distance setting from PCM_CRUISE_2 becomes the
personality, far / medium / close = Relaxed / Standard / Aggressive, openpilot stops pressing the distance button and
Galaxy's / the tablet's personality changes don't apply while on; the row reaches the tablet by itself), creeping
turns kept below 2.5 m/s in modeld (all cars; adds the planned turn's curvature, so it doesn't meet Low Speed
Smoothing's small corrections), a smoother release of clipped Lane Centering corrections, SmartDSU (3rd-gen) Sienna
highway smoothing, Big UI speed-limit sign / Horizon cluster changes, Uniden alerts opt-in, Galaxy layout previews and
local routes list, StarPort's GPU car view and SLC, an emergency update source (firestar's origins only), Hyundai / Kona
/ Bolt / Subaru fixes. Our hooks all merged by themselves (card.py, carcontroller.py, modeld.py,
longitudinal_planner.py, updated.py, webrtcd.py; upstream's start-up teardown still there). Galaxy parity unchanged;
nothing for StarView to port. No fork fix is fixed upstream (custom.capnp's change is `toyotaDashGap`, still no phone
`GpsSource`; power_monitoring.py, hardwared.py, uploader.py, controlsd.py, mapd untouched; updated.py's change is the
emergency source). Tests here: our 716 StarView tests pass; the new failures are upstream's new Sienna torque policy and
dash distance tests (no visionipc here), the flaky Ford / Subaru discovery tests and test_onroad_layout's widget colors
test, which fails the same on pure upstream; the x86 params library rebuilt for the new key.

Dec 9: synced `testing` up to upstream `testing` `cb00583273` (43 commits, Dec 8 - 9). One source conflict,
mapd_repo/way.go - upstream's `1979ee9b58` ("Tighten mapd road matching and hand over cleanly at way splits",
`resolveCandidate`) in fork fix 7's lines; by the owner's choice (wrong limits on the highway: upstream's alone) fork
fix 7 was dropped in a commit of its own before the merge
(`b621442410`: way.go, state.go, the provider and its manifest back to upstream's, fork_road_test.go removed), so the
merge took upstream's mapd source and provider as they are (`validate_provider` OK, identical to upstream's). No panda
/ safety change, so our images stand. Brings StarPilot 7.1.0 (testing 7.1.1), mapd's tighter road matching with a clean
handover where a road is split into several map ways, a Big UI toggle to hide the current speed (onroad layout - a
Galaxy tool page, in StarView's Tools by itself), the comma's small navigation card only when needed, closed tips on
the on-road arrows, the car's GPS logged while the comma's own waits for a fix, the Prius radar stop hold
(`toyotaRadarBrakeHold`), Bolt / EV6 / Palisade / Rivian / Subaru fixes, catalog model timing, Bugsink compression and
test cleanup. Our hooks all merged by themselves (card.py, carcontroller.py, modeld.py, controlsd.py,
longitudinal_planner.py, feature_settings_owner.py, the modeld startup test). Galaxy parity unchanged; nothing for
StarView to port. No other fork fix is fixed upstream (no new params; updated.py, power_monitoring.py, hardwared.py,
uploader.py, map_source.py untouched; custom.capnp's change is the Prius hold, still no phone `GpsSource`). Tests here:
our 576 StarView tests pass, the Low Speed Smoothing, modeld startup and Toyota door tests too.

Dec 11: synced `testing` up to upstream `testing` `25cbeeff` (42 commits, Dec 9 - 10). Two source conflicts, both sides
kept: updated.py - upstream's unified software updates (`4e7898a0`: one update record, `operation`, shared by Galaxy,
the comma's screen and the updater, marked failed when the updater restarts while it is pending; Galaxy's scheduled
auto-install, `software/auto_install.py`, removed) with fork fix 3's import and its line at the top of
recover_fast_state - upstream now completes the request itself before the reboot (outcome "restarting"), but the stage
still reads "rebooting" and recover_fast_state still turns it into an error, so fork fix 3 stays; navigation/runtime.py -
upstream's iPhone routes when the comma can't route (`f1a1d0ef`: `phone_trip` / `phone_route` / `phone_dropped`,
`_adopt_phone_trip`) with our live-traffic refresh's state; the refresh now leaves a route the iPhone sent alone
(`self.route is not self.phone_route`: otherwise, once the comma could route again, it would swap the iPhone's trip for
Mapbox's after 5 min). Panda images rebuilt from the merged source (upstream changed GM / GM AOL and Volvo safety; its
Volvo cleanup reached `testing` through a merge after its last Build, so upstream's committed images are 12 bytes
smaller than its own source built; ours are its source built + 212 bytes; the bootstubs follow upstream); mapd
untouched. Brings the shared software update record across Galaxy and the comma's screens (a failed update shows
LastUpdateException), the curve slowdown preview in Always On Lateral and before the first engagement (the comma
four's rail icon only - the status border doesn't read it, so the tablet's border is unchanged), Crumbly Cheddar's
camera input kept on the GPU and fewer calibration copies, CPU / GPU / memory-bus clocks in the logs, Bluetooth
controller fixes, StarPort's Ford toggle and single-finger touch, Wi-Fi history in connection captures, FLM review of
one segment, Corolla (gas) steering / launch / Traffic Mode / radar lead, EV6 / Sportage / i30 / Ioniq 5 PE / Volt /
XT5 / Ford Lightning fixes, the Volvo cleanup and VW's Chronos 1.1. Our hooks all merged by themselves (card.py
untouched; carcontroller.py, longitudinal_planner.py, hardwared.py, owner.py, feature_settings_owner.py,
models/manager.py). Galaxy parity unchanged; nothing for StarView to port (starviewd's Software page reads only fields
upstream kept; the iPhone route is for upstream's iPhone companion). No fork fix is fixed upstream (no new params;
modeld.py, controlsd.py, power_monitoring.py, uploader.py, custom.capnp, map_source.py untouched). Tests here: our 494
StarView tests pass and the same 11 fail as on the unmerged branch (no raylib_nb or compiled solver here); navigation,
updater, uploader, Low Speed Smoothing and modeld start-up tests 665 pass (2 need the solver, the same before); the
Toyota door and door-safety tests pass.

Dec 14: synced `testing` up to upstream `testing` `562193e2` (183 commits, Dec 10 - 13; the first sync under "Protected:
the Sienna's steering limit" - upstream touched protected files, so the owner was asked first: the Toyota AOL panda file
and aol.py's AOL_WORDS gained the Avalon SmartDSU pedal profile 0xBC49 (the 4th-gen Sienna is 0x0849), the Toyota
carcontroller an Avalon pedal ramp (not its torque lines), latcontrol_torque a 2018-Crosstrek-only trim; nothing of
the Sienna's limit, its torque lines, `latcontrol.py` or `secoc_qualified`). One source conflict, both sides kept:
controlsd.py - our Low Speed Smoothing line right after the model's desiredCurvature, then upstream's Prius TSS2 path
reconciliation (`reconcile_prius_path`, Prius only; the two never both apply). Panda images rebuilt from the merged
source (upstream changed Toyota for the Avalon profile, Tesla, GM / Volt and the bootstubs, which follow upstream;
ours are upstream's + 232 bytes: the door frames' 212 and the 2250 ceiling's 20). mapd untouched. Brings speed signs
read on the comma's DSP (a new sign proposal model), less CAN parsing in the driving loop, Extra Boost recovering the
set speed on gentle bends (all cars), new params `OnroadScreenOffMinutes` (an on-road screen-off timer),
`RetainCameraSaturation` (full road-camera colour) and `NAPNoPedalACCEnabled` (pre-AP Tesla), End Navigation in Quick
Select, North Up / Heading Up for the comma's map overlay (StarView's own map has had both), a Bluetooth lateral
disengage action and controller AOL toggles, Galaxy's live camera over WebRTC with an optional Cloudflare relay, route
footage away from home, Sentry's redesigned events page, Theme Maker additions, the comma four's Small UI refresh
("Operation Redshift") and Prius / Avalon / Tesla / Hyundai-Kia / Bolt / Subaru / Ram fixes. Our hooks merged by
themselves (carcontroller.py, card.py, ui.py, webrtcd.py - upstream's start-up teardown still there,
test_live_hold passes - longitudinal_planner.py, feature_settings_owner.py, models/manager.py). Galaxy parity
unchanged; nothing for StarView to port. No fork fix is fixed upstream (custom.capnp's change is controller buttons,
still no phone `GpsSource`; updated.py, power_monitoring.py, hardwared.py, uploader.py, modeld.py untouched;
controlsd's change is the Prius). Tests here: the protected set passes (test_starview_eps with the guard,
test_eps_limit's AOL checks at every limit, test_toyota_starview at 2250), and the guard was re-checked to fail on a
changed panda rt delta, Toyota STEER_MAX or our default; our 502 StarView tests pass with the same 11 environment
failures; the Toyota / lateral / AOL set has 2 new failures (EV6 gain and G70 damping tests) that fail the same on pure
upstream; the x86 params library rebuilt for the new keys. When editing a .py file to check that a test catches it,
run with PYTHONDONTWRITEBYTECODE=1 (or clear its __pycache__): put back within the same second, the stale compiled
copy kept being imported and made the protected tests fail.

Dec 15: synced `testing` up to upstream `testing` `a0020539d` (149 commits, Dec 14 - 15). No source conflicts; only the
panda images, rebuilt from the merged source (upstream changed GM / Bolt CC gate, Honda stock AOL, Hyundai / CAN-FD /
classic AOL, Subaru Alpha limits, Tesla and Tesla Pre-AP pedal / radar safety and safety.h, and the bootstubs, which
follow upstream; ours are upstream's + 300 bytes: the door frames' 212, the 2250 ceiling's 20 and the wipers' 68); mapd
untouched. Nothing of the Sienna's limit was touched (Toyota: only dsu_bypass.py, early Prius with mirrored DSU
traffic; no carcontroller, latcontrol.py, Toyota safety, toyota_aol.h or aol.py): the protected set passes. Brings
StarPilot 7.1.2 / 7.1.3, speed and STOP signs read on the DSP (night confirmation, missed signs recovered), V-ASM on
the DSP and its preferences v2, Crumbly Cheddar renamed Scarab, catalog driving models with road context (modeld then
also reads slcState / radarTracks), Extra Boost behind opening leads and through clear-road coasting, curve speed no
longer set off by a set-speed raise on a clear road, steering-limit warnings while Always On Lateral steers alone
(selfdrived; with the 2250 limit they show at its max), Bluetooth AOL requests and wheel buttons in the logs, less AOL /
CAN work in card, FLM segment reviews from Galaxy, the update bar kept through status gaps, the drive history by local
day, the Tesla Pre-AP Model S pedal + Bosch radar retrofit (new params), Honda cluster displays, Crosstrek / Tucson /
Palisade steering damping, Bolt / Silverado / Malibu / EV6 / Ioniq 5 fixes. Galaxy's Alpha Long and CAN cable locks
(rows `alphaLong`, `cableRequired`, `alphaLongChoices`, laid over each row in settings.py page(), not _projection, so
the parity test missed them; it now also checks page()'s marks, `test_row_marks_starview_reads`): mirrored in StarView
2.95.2 (GalaxyMirror.locks; released the same evening, starview-data `main` `1ad6cb2`). Our hooks merged by themselves
(card.py, modeld.py, controlsd.py, longitudinal_planner.py, hardwared.py, feature_settings_owner.py, models/manager.py).
No fork fix is fixed upstream (custom.capnp's change is controller actions, still no phone `GpsSource`; updated.py,
power_monitoring.py, uploader.py, map_source.py untouched; modeld's change is road context). Tests here: the protected
set passes; our 563 StarView tests pass with the same 11 environment failures; Low Speed Smoothing, modeld start-up,
uploader and navigation 534 pass (2 need the solver); test_low_speed_smoothing_page needs raylib_nb here (it did before
the merge too). In this shell `git log --format=%G?` shows B for every commit unless run with
`-c gpg.ssh.program=ssh-keygen` (verification picks up the global /tmp/code-sign); with it they read G and the key.

Dec 17: synced `testing` up to upstream `testing` `f05cd7aa1` (63 commits, Dec 14 - 17). No source conflicts; only the
panda images, rebuilt from the merged source (upstream changed Ford, GM / GM AOL, Hyundai / CAN-FD / CAN-FD AOL and
Subaru (Gen 2 steering limits) safety and safety.h, and the bootstubs, which follow upstream; ours are upstream's + 300
bytes, as before); mapd untouched. Nothing of the Sienna's limit was touched (the Toyota carcontroller: Avalon SmartDSU
pedal launch and stop lines only; Toyota carstate: the 4th-gen Sienna's pt / cam CAN parsers no longer keep message
history, `store_history=False` - nothing of ours reads it; no latcontrol.py, Toyota safety, toyota_aol.h or aol.py): the
protected set passes. Brings model-guided Enhanced Stops for every car (was the Ioniq 6 only; offset 0, at signs), Loud
Blindspot Alert as one chime for a car in the blind spot on the signalled side, less SecOC / Auto Learn work in the
driving loop, prompt rerouting after leaving a joined route (runtime.py, beside nav_rtk's and turn_finish's hooks;
test_nav_rtk passes), "We'll Always Have WD40" (firestar removed ~5,700 lines of Conditional Mode: manual mode switching
by wheel button, the Experimental release handoff, CEM green-light / stopped-lead release, its lead behaviour, the
planner host - all only active under Conditional Mode), Alpha Longitudinal in Galaxy's Simple mode, StarPort pairing
through an adapter and presenting as a smartphone, the Big UI cruise dial, Ford / Volt / Subaru Gen 2 / Tesla /
Palisade / Avalon / Odyssey (modified EPS firmware) fixes. Galaxy parity: galaxy-setting-row.js keeps Alpha
Longitudinal's paragraph breaks (`gx-row__desc--paragraphs`, pre-line); StarView already shows every description's line
breaks as they are, so only the test's fingerprint changed. Our hooks merged by themselves (card.py,
longitudinal_planner.py, runtime.py, feature_settings_owner.py, models/manager.py). No fork fix is fixed upstream
(modeld.py, controlsd.py, updated.py, power_monitoring.py, hardwared.py, uploader.py, custom.capnp, map_source.py
untouched); no new params. Tests here: the protected set passes; StarView + navigation 1115 pass with the same 13
environment failures (the 11 + the two solver navigation tests); Low Speed Smoothing, modeld start-up, creep turn and
uploader preferences pass; upstream's new blind-spot tests need visionipc / raylib_nb here.

Dec 19: synced `testing` up to upstream `testing` `a23b954b2e` (255 commits, Dec 17 - 19). Four source conflicts, all at
our hook lines, both sides kept: controlsd.py - upstream reads `model_action` once per tick, our Low Speed Smoothing line
right after its desiredCurvature line; desire_helper.py - upstream's `width_dip` parameter (the automatic lane change
countdown pauses through one dip in lane width) in `update`'s signature, our `starview.begin` line under it;
longitudinal_planner.py - upstream's stopped-lead gap (EV6 compensation and its `stoppedLeadGap` log) before the MPC,
our `Advice.mpc_follow` line right before `mpc.update`; modeld.py - upstream's pull-away creep correction
(`5022c74b58`: `previous_curvature = prev_action.desiredCurvature` after filter_action, `creep_departure` cleared in
both else branches), our turn_curve hook now right after `previous_curvature` (still right before `prev_action = action`;
it only changes this frame's action, `previous_curvature` is last frame's) and our turn_finish hook after the whole
creep block - the two hook tests now allow upstream's lines between. Panda: upstream's paired safety (`e8b4647f92`,
`479d98472c`: `PAIRED_SAFETY` on every panda_h7 image and the new panda_paired_* F4 images - a second copy of the safety
code, board/safety_engine.h, built from the same opendbc safety.h, checks each decision before a CAN frame goes out),
so our door, lock-state, wiper and 2250 frames are in both copies. Images rebuilt from the merged source: the F4 ones
upstream's + 300 bytes as before, the paired ones + 612 (H7) / + 580 (F4) - ours compiled twice; upstream's own source
built gives its committed images (panda_h7 435560, panda 217160 bytes); the new panda_paired_* images committed rebuilt;
the bootstubs follow upstream. Nothing of the Sienna's limit was touched (Toyota carcontroller: the Avalon pedal's max
and overshoot only; Toyota safety, toyota_aol.h, aol.py, latcontrol.py untouched; safety.h's change is a VW MQB debug
transform): the protected set passes. Brings Turn Assist on rolling turns without a near-stop (`0bf8cc7a80`,
turn_unlock.py `rolling_turn`: steering active, 1.5 m/s up to its release speed, the measured curve already toward the
signal), Turn Assist eased into signalled departures when the model and its path agree (`fd101b2574`, controlsd's
`turn_unlock.departure_curvature`), steering built sooner pulling away from a crawl on a confirmed turn (modeld above) -
all three beside our turn patches (fork history 61 - 64), to be watched on the next drive; the uploader scanning settled
drives by directory entry metadata (fork fix 5 still needed: with offline mode on it still scans), each route segment
recording the driving settings (loggerd), an optional brake-light mark on the wheel (`WheelBrakeLights`,
`BrakeLightVehicles`), a minimum speed for camera speed limits (`SLCVisionMinimumMPH`), saved destinations on
Bluetooth buttons and wheel navigation shortcuts, live driving status in the driving-mode widget, Galaxy's unified
styles, faster settings navigation, TCP window scaling off while the carrier strips it and the Cloudflare relay's
credentials fetched in the background, Jetlink's Jetson model list, Japanese strings, a long run of CPU savings in
controls, modeld, the planner, radar, sign reading and both UIs, and Hyundai / Volt / Tesla / VW / Honda / Avalon fixes.
Galaxy parity: the compact rows' "What this changes" got a shared class (`gx-disclosure`) - the FLM page's manual rows
only, which StarView doesn't draw - so only the test's fingerprint changed; nothing for StarView to port (the new rows
reach the tablet by themselves). No fork fix is fixed upstream (updated.py, power_monitoring.py, hardwared.py,
custom.capnp, map_source.py untouched; modeld's changes are not the big model's load or warmup). Tests here: the
protected set passes (117); StarView 697 pass with the same 11 environment failures; Low Speed Smoothing, turn_unlock,
auto lane change, uploader preferences, modeld start-up and creep turn pass; navigation 2 need the solver as before. The
x86 params library (/home/claude/x86py, no build script there) was rebuilt for the new keys from openpilot/:
`g++ -std=c++20 -O2 -fPIC -shared -I. -I.. -Icereal/gen/cpp -I$J/include -I$C/include common/params_c.cc common/params.cc
common/swaglog.cc common/util.cc $J/lib/libjson11.a` with J and C the pip packages' json11/install and capnproto/install
(/usr/local/lib/python3.13/dist-packages/...).

Dec 20: synced `testing` up to upstream `testing` `1e4c0da913` (42 commits, Dec 19 - 20; StarPilot 7.1.4 on testing, the
same day firestar announced 7.1.3 on stable - which our Dec 15 / Dec 19 syncs had already brought). No source conflicts;
only the panda images, rebuilt from the merged source (upstream separated the paired safety's IO, kept unused transforms
out of release builds and compiled the F4 transforms only where supported, and changed GM / GM AOL, Hyundai CAN-FD /
common and VW MQB safety and safety.h; the bootstubs follow upstream). Upstream's own source built gives its committed
images byte for byte; ours are it + 612 (H7), + 300 (F4), + 732 (paired F4, ours compiled twice), and the only safety /
panda source difference from upstream is toyota_starview.h and its toyota.h lines. mapd untouched. Nothing of the
Sienna's limit was touched (no Toyota carcontroller / safety, latcontrol.py, toyota_aol.h or aol.py; only Toyota wheel
button and radar-filter tests): the protected set passes. Brings Galaxy's update status and recovery fixes and clearer
update progress (updated.py's metadata check keeps a receipt cache - fork fix 3 still needed), Galaxy's faster settings
(pages built once at start, shared reads, a short reply for an unchanged page when the client sends `known` - StarView
doesn't, so it gets the whole page as before - and gzip for large JSON only when asked: StarView's OkHttp asks and
unpacks it by itself), explanations for disabled settings when tapped (both displays), Turn Assist resuming after a
pause when the live path still agrees and following confirmed tightening arcs on a rolling entry (controlsd's
`turn_unlock.resume_curvature`, only while the curve is still the model's own: beside our turn patches, to be watched),
Enhanced Stop light targets no longer closing faster than the van moves, Extra Boost tapering on grades, Galaxy's lane
change labels, StarPort video output, Ram 2500 / 3500 steering and EV6 / EV9 / Carnival / Palisade / VW MQB / GM / Ford
fixes. Our hooks merged by themselves (card.py, controlsd.py, updated.py, device_layout.py). Galaxy parity: the row
marks are unchanged (`revision`, `alphaLong`, `alphaLongChoices`, `cableRequired`), but page() now builds the view id
after the rows list, so `test_row_marks_starview_reads` reads up to the rows list's end instead of `"view": view_id`;
nothing for StarView to port (new rows reach the tablet by themselves). No new params. No fork fix is fixed upstream
(custom.capnp, uploader.py, power_monitoring.py, hardwared.py, modeld.py, map_source.py untouched; controlsd's change
is Turn Assist). Tests here: the protected set passes; StarView 698 pass with the same 11 environment failures;
controls, lateral, navigation, modeld, updater, uploader preferences, Toyota and Galaxy 2974 pass with the same failures
as pure upstream built here (65 failed, 91 errors), plus test_low_speed_smoothing_page, which needs raylib_nb here.

Dec 22: synced `testing` up to upstream `testing` `4114bdc7bb` (81 commits, Dec 20 - 22; StarPilot 7.1.5 on testing). No
source conflicts; only the panda images, rebuilt from the merged source (upstream changed GM camera ACC pedal, Hyundai
CAN-FD / common and Tesla safety, and the panda / pandad for Tesla co-op takeover reporting; the bootstubs follow
upstream; ours are upstream's committed images + 612 (H7 and paired) / + 300 (F4), and the only safety / panda source
difference from upstream is still toyota_starview.h, its toyota.h lines and its test). mapd untouched. Nothing of the
Sienna's limit was touched: the Toyota carcontroller's one change is the no-lead coast taper (`052f4a665d`: pcm_accel
fades out as a small negative target nears zero, now for every Toyota / Lexus - it was the non-hybrid TSS2 Highlander's
only), interface.py's RAV4 four-byte radar filter (0x2FF) no longer needs torque steering; no latcontrol.py, Toyota
safety, toyota_aol.h or aol.py: the protected set passes. Brings Galaxy's redesign (`e67f103847`: settings pages in
cards with icons, `setting-groups.js` - child rows nested under their switch and hidden while it is off, folded cards,
long descriptions behind "More"; the setting row - a slider's value beside its label with a "Reset" text button, a
filled track with its two ends, an "Adv" badge, a chevron for groups, "Reset" for "Default"), border animations reduced
or off (`e84e86ee37`, Visuals: `ReduceBorderAnimations` - one sweep per change, glows kept - and
`DisableBorderAnimations` - the gradient alone - in OnroadCustomizations), shared Turn Assist through measured rolling
turns (`7af206cf8d`, turn_unlock's `measured_turn` in `resume_curvature`; beside our turn patches, to be watched), a
gentle queue creep with Faster Lead Takeoff, Extra Boost gradual when catching a slower lead and ramping back after a
coast, an optional speed-limit confirmation chime (`SLCConfirmationChime`, new param, Sounds & Alerts), the updater
waiting up to 45 s for a valid clock before a check (good for offline mode's clock), Safe Mode back in Galaxy's
Developer page, V-ASM settings, Big UI's Horizon widget bar and optional camera-bubble highlight, the comma four's side
cameras filling its screen, FLM suggestions bound to the recorded settings, and Volt / Ioniq 6 / EV6 / EV9 / Carnival /
Ram HD / Prius / Odyssey / Clarity / Polestar 2 / Integra / G90 / Lightning / MQB / Tesla fixes. Our hooks merged by
themselves (card.py, controlsd.py, longitudinal_planner.py, intent.py, hardwared.py, updated.py, render.py,
models/manager.py, the Toyota carcontroller). Galaxy parity: the new row and the
folded StarPort experimental-fix headings (device_settings.py) are mirrored in StarView 2.99.0 (GalaxyCards.kt: Galaxy's
cards, settings nested under their switch, folded cards and headings, Reset / slider ends / Adv / More; starview-data
`main` `cbb76ba`, released Dec 22) and recorded in the test: the new presentation fingerprint,
`test_setting_groups_unchanged` (setting-groups.js's CARDS / CHILDREN / BRIEF, which the app copies) and
`test_folded_rows_starview_folds` (was test_no_row_is_collapsed_yet: device_settings.py allowed); the border options
reach the tablet as Galaxy rows and its border follows them (fork history 51). No fork fix is fixed upstream (updated.py's change is the clock
wait, recover_fast_state untouched; custom.capnp's is `teslaCoopTakeover`; hardwared's the Carnival hold;
power_monitoring.py, uploader.py, modeld.py, map_source.py untouched). Tests here: the protected set passes; StarView
697 pass with the same 11 environment failures (the parity checks pass once recorded); controls, lateral, navigation, modeld,
updater, uploader preferences, Toyota and Galaxy 3037 pass with the Dec 20 failures plus upstream's new
test_low_speed_advisory Ram HD test (needs visionipc here); the x86 params library rebuilt for the new key.

Dec 23: synced `testing` up to upstream `testing` `802edc898c` (111 commits, Dec 22 - 23; Stable bumped to 7.1.4). Four
source conflicts: custom.capnp and map_source.py - upstream's own `phone @4` in `MapdOut.GpsSource` and 'phone' in
`GPS_MAX_AGE_NS` (`31e7cbc4ac` "External intents", for its Android / iPhone companion apps; 2.5 s, ours was mapd's
10 s - the RTK handoff is fresh 5x a second), so fork fix 6 / patch 74 was dropped in the merge (upstream's lines taken;
upstream has no test that the source is read, so `test_phone_gps_limits.py` stays, on upstream's lines); modeld.py -
upstream's `LivePersonalityInputs` after our StarView / turn lines; intent.py - the owner was asked first: upstream now
releases the route turn's latch itself when pulling away from a standstill (`stop_completed`, until 3 m/s), patch
106's case, so turn_pullaway's first-second release was removed and its hook (now marked patch 111) sits after upstream's
block; and `fce7a8f833` "Require a matching turn forecast before signaled low-speed model guidance": a turn signalled
without a route (or not the route's) needs the model's own turn forecast at every speed, not only above 20 mph, a plan
not slowing to a crawl, and goes out as one pulse per signal (`signal_hint`, re-armed at a standstill) - the tablet's
"no street there" check stays before upstream's, and patch 111's signal release re-arms the pulse as a standstill does
(else a released turn would never come back). Route turns (Galaxy's / the tablet's navigation) are unchanged. Panda
images rebuilt from the merged source (upstream changed GM / GM camera ACC pedal / CC pedal, Chrysler CUSW (Cherokee),
Hyundai CAN-FD, Rivian stock AOL and Tesla Pre-AP safety; the bootstubs follow upstream; ours are upstream's committed
images + 612 (H7 and paired) / + 300 (F4)). mapd: upstream's new road tracking, navigation matching and offline maps,
its provider as it is. Nothing of the Sienna's limit was touched (no Toyota carcontroller / safety, latcontrol.py,
toyota_aol.h or aol.py). For every Toyota: latcontrol_torque's `driver_limit` (`a62257867e`, TorqueTurnAssist) eases
openpilot's torque against the driver when he steers a slow turn himself with the blinker on (1.5 m/s up to Turn
Assist's release speed, accelerating) - never torque toward the turn, so test_turn_assist_force's fakes only gained a
`brand`. Brings the phone companion apps over Bluetooth (per-phone keys, iPhone notifications, phone turn-by-turn into
the planner's turn slowdown), Wi-Fi in saved order and moving up to a better network while parked, Sentry quiet below
9.8 V, Jetlink recording the model that drove, catalog models that follow the driving personality
(`ModelPersonalityInputs`), "Early Radar Lead (Experimental)" (`ToyotaFarRadarLead`, off, parked, next drive: the
4th-gen Sienna qualifies - slows for radar leads before the camera confirms them at highway speed), an optional
minimum speed for Lane Centering (`LaneCenteringMinSpeedEnabled` / `Mps`; our Advice hook in lane_runtime merged by
itself), a Bluetooth controller accepting speed limits, the Big UI expanding Horizon widget bar, the 2015 - 16 Jeep
Cherokee (Chrysler CUSW),
and Volt / Bolt / EV6 / Ioniq 5 / 6 / Carnival / Odyssey / Honda / Subaru / Golf / Santa Fe / Stinger / Rivian / Tesla
Pre-AP fixes. Our hooks merged by themselves (card.py, controlsd.py, torque_turn_assist.py, owner.py, route_engine.py,
runtime.py, lane_runtime.py, feature_settings_owner.py). Galaxy parity: the advanced rows' "Adv" text became an
animated sliders icon (`3004787aa2`, galaxy.css `.gx-setting-level`); the parity fingerprint doesn't cover it, so it
passed - mirrored in StarView 3.0.2 (`AdvIcon.kt`, `GalaxyCards.kt`, `GalaxyMirror.kt`; released Dec 23, starview-data
`main` `71bc97d`); the new rows
reach the tablet by themselves. No other fork fix is fixed upstream (updated.py, power_monitoring.py, hardwared.py,
uploader.py, program_cache.py untouched). Tests here: the protected set passes (81); StarView 730 pass with the same
11 environment failures; navigation, lateral, modeld, Toyota doors and uploader preferences: the same 70 failures and 5
errors as pure upstream built here; controls, Galaxy, updater, Toyota, replay, speed limits and AOL: the same 232
failures and 307 errors as pure upstream, plus test_low_speed_smoothing_page (needs raylib_nb here, as before); the x86
params library rebuilt for the new keys.

Dec 29 (branch `testing-nav`, not `testing`): synced up to upstream `testing` `a8fb85a7a7` (226 commits, Dec 23 - 29) on a
branch of its own, to try upstream's Experimental Navigation; `testing` stays as it was. Five source conflicts, all at our
hook lines, both sides kept: desire_helper.py - upstream's `status` / `nav_allowed` and new `update` arguments (a route lane
change asked for by the driver's signal), our `starview.begin` first in it; intent.py - upstream split TurnIntent.select
(`select_route`, `held_for_stop`), our two latch lines (111, 138) now at the end of `held_for_stop`, the signal pair before
upstream's stop checks; modeld.py - upstream's StopAhead / SideTurn / TurnReminder (only with Experimental Navigation) beside
our helpers, which get `turn_cp` (fork history 83); runtime.py - upstream's `unroutable` / arrival spot beside our live-traffic
refresh (`phone_dropped` is gone); route_engine.py - imports. Panda images rebuilt from the merged source (upstream changed
Volvo, Tesla, Honda and Hyundai safety and a Prius-only number in `toyota_aol.h`; ours are upstream's + 424 bytes (F4) / + 864
(H7 and paired)). Nothing of the Sienna's limit was touched and the protected set passes. Brings Experimental Navigation
(`NavAutoDrive`, off, next drive: a driving model fed the route's map - Galaxy's "Hairpin" - with downloadable state maps;
it takes the route's turns by itself and asks for the driver's signal before a lane change), "Auto Resume for stopsigns"
(`AutoResumeStopSigns`, off, does what our 82 does after 1 s; ours stays because it needs no switch, and both on is fine),
shorter Enhanced Stops handoffs, networkd instead of NetworkManager (fork history 84), AGNOS 20.8.4, ZeroG modules, a comma
fix far from an accurate phone / RTK fix no longer wins (`phone_overrules`), stricter lane markings for automatic lane
changes, and a tinygrad bump for the bundled small models only: a big model still runs on the pinned older runtime, so our
program cache (fork fix 1) stays valid and fork fixes 1 and 2 stay. Galaxy parity: the new stop sign row in setting-groups.js
and numbers compared as numbers in galaxy-setting-row.js, both mirrored in StarView. No fork fix is fixed upstream. With
Experimental Navigation on and no route, a blinker alone doesn't make a turn (upstream's rule until Dec 30). Tests here: the protected set
passes, StarView passes but the known environment failures, everything else fails exactly as pure upstream does here; the
x86 params library rebuilt for the new keys.

Dec 30: synced `testing-nav` up to upstream `testing` `850d6cdef4` (113 commits, Dec 29 - 30) and then brought `testing` up to
it (it was behind, nothing of its own; the state before Experimental Navigation was `6826e9a082`), so both branches are the
same again. No source conflicts; only the panda images, rebuilt from the merged source (upstream's own source built here gives
its committed images; ours are it + 424 bytes (F4) / + 896 (H7 and paired), the only source difference toyota_starview.h, its
toyota.h lines and its test). Nothing of the Sienna's limit was touched (no Toyota car code, safety, toyota_aol.h or
latcontrol.py); the protected set passes. Brings the blinker's turn back with Experimental Navigation on and no destination
(`cc196c8fb1`, `intent.navigation_idle`; fork history 83 follows it), a drive recap on both displays after parking (Galaxy:
"Disable post drive stats"), the comma's own name in Galaxy's System settings, a drive's distance kept when its recordings are
deleted, cheaper UI and map drawing, Galaxy's bottom bar, small models run from compiled plans with the ordinary build as
fallback, Jetlink 0.12, ZeroG previews / featured repositories / head pose, and Safe Mode retired (cleared at every start:
starviewd's `RETIRED_PARAMS` keeps the tablet's old switch grey). Fork fix 1 stays: the compiled plans are for small models, a
big one still runs on the older runtime. No fork fix is fixed upstream (updated.py, power_monitoring.py, hardwared.py,
uploader.py, controlsd.py untouched). Galaxy parity: setting-groups.js gained the recap's row (starview-data branch
`galaxy-dec30`). The x86 params library rebuilt for `JetlinkFetch`.

Dec 31: synced `testing-nav` up to upstream `testing` `9627c21a64` (123 commits, Dec 30 - 31). Five source conflicts, both sides
kept: desire_helper.py - upstream's `uncrossed_frame` and new `update` arguments, our `starview.begin` first in it;
longitudinal_planner.py - our `Advice.mpc_follow` line, then upstream's `mpc_follow` / `lead_brake_scales` (the Volt's lead gap);
modeld.py - upstream's `following_route` (route turns only), our `before_lane_change` after it; enhanced_stop_runtime.py - upstream's
`previous = self.plan`, our two lines after it, still right before `policy.step`; intent.py - our signal lines, then upstream's check
without `stop_ahead`, which it now weighs later (a slow rolling corner may go on past it). Upstream moved the panda's safety state into
structs (`safety.` and `safety_setup.`, two separate copies in the paired images), so our lines had to follow or nothing builds: the
three conditions in `toyota_starview.h` read `safety_setup.toyota_secoc` / `safety_setup.toyota_dbc_eps_torque_factor`, two lines of
`toyota.h` `safety.relay_malfunction`. Names only - 2250, 25 / 750, 15 / 450, the 25 down and the 350 allowance are the same - and the
guard test expects the new names, agreed with the owner that day (Toyota AOL's own file got the same renaming and nothing else). Panda
images rebuilt from the merged source (upstream's source built here gives its committed images; ours are it + 424 bytes (F4) / + 904
(H7 and paired)); upstream dropped `gitversion.h`, the version is a build define now. The protected set passes.
Brings ZeroG modules with "driving" access without Konik (`cd9f449b0e`; only ones that change the output limits still need it), every
ZeroG package and its branches in Browse, categories, kept private settings, shortcuts of modules on wheel buttons and in Quick Select;
lane changes: the nudge style always waits for the nudge, they work near a route's exit, the countdown goes on through short gaps in a
lane line, a second try by nudge when the first stayed in the lane; Turn Assist taking confirmed rolling turns; turns signalled without
a route recognised sooner on widening approaches; fewer GPS resets; the LKAS button read from a bit the camera flips on every press
(TSS2 and SecOC Toyotas); qlogs uploaded while driving; rednose on nanobind; the Haval H6 GT. No fork fix is fixed upstream (updated.py,
power_monitoring.py, hardwared.py, paramsd.py, card.py's record and the big model's load untouched; the uploader's change is StarPort's).
Galaxy parity: rows gained `confirmOn` (a switch that asks before it goes on: qlog uploads while StarPort shows), mirrored in StarView
(starview-data `galaxy-dec30`), and `tuningReview` (the FLM page only, which StarView doesn't draw). Upstream's new
`test_route_lane_change_styles.py` runs modeld's lane change block by itself and needs our `starview` name faked there.

Jan 1: synced `testing-nav` up to upstream `testing` `29613f0408` (3 commits, Dec 31 - Jan 1). No conflicts, no panda / safety /
Toyota change, so our images stand. Brings ZeroG road cards that can be moved in Onroad Layouts, the blind spot chime only from
12 mph up (it was from standstill, with a switch of its own to mute it there: that row is gone) and a demo module taken out of
Browse. Galaxy parity: setting-groups.js lost that row, StarView too (starview-data `galaxy-dec30`). No fork fix is fixed upstream.

Jan 1: one branch again. `testing` was brought up to `testing-nav` (it was behind, nothing of its own) plus patches 151 - 154; from now on
patches and syncs go to `testing` only. `testing-nav` stays at `dbda126b4c` and is no longer updated.

The repo: since Oct 29 tsk-go/openpilot is a fork in firestar's network (the old sunnypilot-network repo is kept as
tsk-go/openpilot-sunnypilot-old). That matters for Git LFS: a push must not reference LFS files the network lacks,
and the sunnypilot network's LFS budget was used up; in firestar's network every LFS file of his history is already
there, so syncs push without uploading any.
Never rebase or force-push for a sync: the local commits must be kept as they are. On a conflict, stop and ask.

# Panda firmware (ours, not upstream's)

This fork ships its own panda firmware: its Toyota safety lets through the 4th-gen Sienna's UDS door lock / unlock
frames (fork history 29), StarLock's lock-state reads (fork history 33) and one wipe of the front / rear wipers, moving or
not (fork history 57), the read of the wiper stalk's position (fork history 73), and allows a steering command up to
2250, building 25 a frame at or under 28 mph,
on SecOC Toyotas with EPS factor 73 for the flashed Sienna EPS (fork history 55, 71). The app images in `panda/board/obj/*.bin.signed` (and `version`) are built
from this repo's own source, not taken from upstream. The comma flashes whatever is in that folder at boot, so a sync
that lands upstream's images there silently removes the door lock, StarLock's lock state and the wipers (they must
survive every panda update): our frames live
in `toyota_starview.h` and three hook lines of `toyota.h`'s 0x750 block, the images are rebuilt from that source at
every sync that touches the panda or safety, and `test_toyota_starview.py` must pass first - it fails when the door,
lock-state or wiper frames stop getting through.

- On a sync, if the merge touches `opendbc_repo/opendbc/safety/`, `panda/` or `panda/board/obj/`: never keep upstream's
  `*.bin.signed`. After the merge, rebuild the app images from the merged source and commit them:
  ```
  pip install --break-system-packages comma-deps-gcc-arm-none-eabi scons   # arm-none-eabi-gcc 13.2.1
  cd panda && PATH=$(python3 -c "import gcc_arm_none_eabi,os;print(os.path.dirname(gcc_arm_none_eabi.__file__))")/toolchain/bin:$PATH \
    PYTHONPATH=$PWD/../opendbc_repo:$PWD/.. scons -j8
  git ls-files board/obj | grep bootstub | xargs git checkout -- board/obj/body_h7.bin.signed tests/libpanda/libpanda.so   # bootstubs stay
  ```
  (a plain `bootstub.*` also names untracked files the build leaves there, and git then restores nothing.)
  Then commit `panda/board/obj/*.bin.signed` and `version`. Don't change the bootstubs (take upstream's, and its `body_h7.bin.signed`).
  Add exactly those (`git add -f panda/board/obj/*.bin.signed panda/board/obj/version`),
  never the folder: the folder is ignored, and `git add -f panda/board/obj/` also tracks every .elf / .o / main.bin
  the build leaves there (Dec 15, 17 and 20 it did: 99 files, ~69 MB, untracked again Dec 20). Our tracked files in
  panda/board/obj must be upstream's (`comm -3` of `git ls-files` and upstream's `ls-tree` prints nothing).
- Before committing, check the safety change is still in the merged source (`TOYOTA_STARVIEW_DOOR_START` /
  `TOYOTA_STARVIEW_DOOR_RETURN` / `TOYOTA_STARVIEW_WIPER` used in `toyota_tx_hook`'s 0x750 block in
  `opendbc_repo/opendbc/safety/modes/toyota.h`;
  the frame lists are in `toyota_starview.h`, macros so the image is the one built when they sat in toyota.h),
  `TOYOTA_STARVIEW_STALK_TX_MSGS` in `TOYOTA_COMMON_SECOC_TX_MSGS` and `TOYOTA_STARVIEW_STALK` in the 0x7B3 block, and
  `TOYOTA_STARVIEW_MAX_TORQUE(1500)` / `TOYOTA_STARVIEW_RATE_UP(15)` / `TOYOTA_STARVIEW_RT_DELTA(450)` as `.max_torque` /
  `.max_rate_up` / `.max_rt_delta` of `TOYOTA_TORQUE_STEERING_LIMITS` in `toyota_tx_hook`, and that
  `pytest opendbc/safety/tests/test_toyota_starview.py` (from `opendbc_repo`) passes.
- Size, Dec 24 (Dec 31: + 424 / + 904): ours are upstream's images + 428 bytes (F4) / + 864 (H7 and paired; the safety is in them twice): the
  300 / 612 of before, the low-speed ramp's 72 / 140 and the wiper stalk's 56 / 112.
- The build is reproducible: rebuilding unchanged source gives the committed image except the version string and the
  signature. A diff bigger than that means the source isn't what was built.
- The comma four uses `panda_h7.bin.signed`.
After every sync, port to StarView whatever Galaxy gained - new settings, pages, options, features - without asking the
owner first. Galaxy's setting rows already reach the tablet by themselves (StarView draws Galaxy's
catalog) and its tool pages open inside StarView (Tools); what needs porting is what StarView does natively instead of
Galaxy (navigation, the map, search, sharing...). The comma side goes to `testing` like any patch; the app work goes on a
starview-data side branch, and the release itself still waits for the owner's OK.
After the merge, run `pytest openpilot/starpilot/system/starview/tests/test_galaxy_parity.py`. It fails when Galaxy
changed how its settings rows are presented (galaxy-setting-row.js, a new displayScale, new row fields). StarView draws
those rows natively, so tell the owner: the StarView app needs the same change (GalaxyRows.kt / GalaxySettingsView.kt);
record the new fingerprint in the test only after the app matches.

# Fork fixes to drop when upstream fixes them

After every sync, check whether upstream now fixes any of these on its own. If it does, remove our fix in a
normal commit (no revert of history, no force-push) and tell the owner which one was dropped:

1. **Chestnut big model compiles every start** (patches 14 and 16): `openpilot/starpilot/models/program_cache.py`,
   `load_profile.py`, and in `openpilot/selfdrive/modeld/modeld.py` `program_cache.*`, `load_profile.watch`,
   `BIG_MODEL_FIRST_TIMEOUT`, `BIG_MODEL_CACHED_TIMEOUT`. Upstream fixed = the big model's compiled programs survive a
   reboot by themselves (no `do_to_program` codegen at every start), or modeld's load timeout no longer cuts it off.
   Oct 21: upstream `ba6eac26` ("Fix Big Model Cold Startup") keeps its runtime cache on /data and waits 120 s; kept
   until a cold start's log shows that alone loads the big model in time. Oct 29 (Dom sync): upstream `6effaaa3`
   ("Accelerate Chestnut model loading") only pins the loader thread to core 7 - kept ours beside it.
2. **"Driving Model Lagging" right after the big model loads** (patch 22): `openpilot/starpilot/models/warmup.py` and in
   `openpilot/selfdrive/modeld/modeld.py` `big_warmup` (ChestnutLoading stays on until the big model runs steady).
   Upstream fixed = modeld itself waits for the big model's first real passes before clearing ChestnutLoading, or those
   first passes are no longer slow (no `chestnut.warmup` with slow passes / missed frames in the logs).
3. **A full update shows "failed" after its own reboot** (patch 29): `openpilot/starpilot/system/starview/fixes/full_update.py`;
   in `openpilot/system/updated/updated.py` its import and the `full_update.finished(state)` line at the top of
   `recover_fast_state`; `starview/tests/test_full_update_reboot.py` (also checks upstream's normal_update still ends
   with the words the fix matches).
   normal_update's last stage is "rebooting" and the reboot installs it, but recover_fast_state turns every unfinished
   stage into "Update process restarted before completion". Upstream fixed = normal_update ends with stage "complete"
   (like fast_update does) or recover_fast_state accepts a full update's reboot.
   Nov 1 (Dom sync, conflict): upstream rewrote `recover_fast_state` (it keeps the saved state's fields and also ends an
   interrupted metadata check) but still marks the full update's own "rebooting" stage as failed, so the merge took
   upstream's function with our one check at its top (the install reboot -> stage complete). Still needed.
4. **The comma four restarts all night once it shut down while parked** (patch 50):
   `openpilot/starpilot/system/starview/fixes/parked_restart.py`; in `openpilot/system/hardware/power_monitoring.py` the
   import, `self.parked` and the `self.parked.shutdown_now(...)` line at the end of `should_shutdown`; in `hardwared.py`
   `power_monitor.parked.clear()` / `.mark()`; `starview/tests/test_parked_restart.py`. After a parked shutdown the panda's deep sleep wakes on the car's CAN,
   resets and bootkicks (board init sets BOOT_BOOTKICK), and every such start stayed on for MIN_ON_TIME_S (an hour) on a
   battery already below the cutoff - 14 restarts in one night (Oct 27). Upstream fixed = a parked wake no longer stays
   up an hour (the panda stops bootkicking without ignition, or the minimum on time doesn't apply after a parked
   shutdown). Oct 29 (Dom sync): upstream `2567a32f` re-applies the panda's power-save CAN interrupt state after a CAN
   re-init (a CAN wake may have come from that); kept ours until a parked night shows no restarts without it.
5. **The uploader spins while offline mode blocks every upload** (patch 64):
   `openpilot/starpilot/system/starview/fixes/offline_uploads.py`; in `openpilot/system/loggerd/uploader.py` its import
   and the `offline_mode_on()` check beside `network_type == NetworkType.none` in `main`; `offline_mode_on` in the
   namespace of `system/loggerd/tests/test_uploader_preferences.py`; `starview/tests/test_offline_uploads.py`. With StarView's offline mode on nothing can upload, so no route
   ever settles and every step rescans every drive folder (~960 routes, `owns_recording` per file): 63 % of a core over
   a 15-min drive (Nov 3). Upstream fixed = the uploader stops rescanning settled-but-failing routes, or has its own
   "uploads off" switch we can set from offline mode.
8. **The Sienna's steering wheel wobbles in stop-and-go** (patch 81): `openpilot/starpilot/lateral/low_speed_smoothing.py`,
   in `openpilot/selfdrive/controls/controlsd.py` the import, `self.low_speed_smoothing` (made in `__init__`) and the
   `low_speed_smoothing.controls_curvature(...)` line right after the model's `desiredCurvature` is taken, in `openpilot/starpilot/ui/feature_settings_owner.py` the TORQUE page's
   `low_speed_smoothing.rows` and the `starview:low_speed_smoothing` apply line, and the tests
   `starpilot/lateral/tests/test_low_speed_smoothing.py`, `test_low_speed_smoothing_controls.py`,
   `starpilot/galaxy/tests/test_low_speed_smoothing_page.py`. Recorded Nov 16 (owner's bookmarks): 8
   wobbles in 7 minutes, all at 3 - 11 mph, the wheel about 12 degrees each way every 2 s - the model's request and the
   wheel in a loop, the torque command on Toyota's rate limit 85 % of the time (0.6 s late), the model answering the
   van's swing 0.3 s later. Upstream fixed = upstream's low-speed steering itself stops that loop on the Sienna (its
   action floor - comma's #39182 put it at 2.5 m/s - or damping reaching 10 mph, or the Sienna's own tune): test
   with Galaxy's Low Speed Smoothing off in stop-and-go; no wobble -> remove ours, tell the owner patch 81 was dropped.

10. **An update throws away the learned steering** (patch 133): `openpilot/starpilot/system/starview/fixes/keep_learned.py`;
   in `openpilot/selfdrive/car/card.py` its import and the `keep_learned.previous(...)` line in `save_previous_car_params`;
   in `openpilot/selfdrive/locationd/paramsd.py` the `starting_ratio` lines in `retrieve_initial_vehicle_params`;
   `starview/tests/test_keep_learned.py`. The learners load their values only beside CarParamsPrevRoute, a whole CarParams,
   which StarPilot (schema_cache, state_migration) retires at the first start after any update that adds or removes a field
   of CarParams, for whatever car: Nov 24, Nov 29, Dec 19 and Dec 20 the van's learned ratio, delay and torque values were
   lost and it steered 14 % too much (17.8 instead of its own 15.6) until they were learned again. Upstream fixed = the
   learners compare a car's name kept apart from CarParams, or the record is converted instead of retired. The Sienna's
   starting ratio of 15.6 stays ours either way (upstream's CarParams says 17.8).

11. **One frame of a car cancels a stop** (patch 139): `openpilot/starpilot/system/starview/fixes/keep_stop.py`; in
   `openpilot/starpilot/longitudinal/enhanced_stop_runtime.py` its import and the `keep_stop.through(...)` line before
   `self.policy.step(...)`; `starview/tests/test_keep_stop.py`. Enhanced Stops drops its whole stop when radarState shows any
   car within 75 m, even for one frame and far behind the stop line (Dec 29, two bookmarks: a red light and a stop sign).
   Upstream fixed = `test_upstream_alone_drops_the_stop` fails.

# Fork history

Everything this fork changes on top of upstream StarPilot, and why. Keep it current: every new patch adds a line here
in the same commit; a patch that is dropped (merged upstream, fixed upstream, abandoned) moves to "No longer carried".
Paths are under `openpilot/` unless noted.

**StarView (the tablet UI; stays, upstream won't replace it)**
1. StarView bridge: `starpilot/system/starview/` (starviewd, pairing, log archive, external storage, TechStream). Its
   `compat.py` keeps the tablet's wire format working on 7.0.
2. Automatic blinker: `starview/blinker_signal.py`; `starview/lanes.py` (a lane change confirmed on the tablet starts
   without a nudge; since Nov 24 all of StarView's lane-change and turn logic), hooked into
   `selfdrive/controls/lib/desire_helper.py` (4 lines) and `selfdrive/modeld/modeld.py`; tests `starview/tests/test_lanes.py`.
3. Tablet mode + terminal pairing: `starview/tablet_mode.py` hooked into `selfdrive/ui/ui.py` (an import, `StarViewTabletMode(None,
   ui_state)` - the UI's `device` is looked up at its first update, so main names nothing of ours: upstream's
   `test_borrowed_authority` runs that main with only upstream's names and failed on our `device` - and the `update`
   call in the loop; `test_tablet_mode_and_pair.test_ui_hook_in_place`); `starview/pair.py`.
4. One local Galaxy session: `starview/galaxy_local.py` reuses its cookie (Galaxy keeps 64 sessions).
5. Drive replay: `starview/replay.py` + starviewd hooks.
6. Replay fixes and 7.0 cards (patch 8).
7. In-app navigation, Waze removed (patches 9-12): `starview/nav_link.py`; `starpilot/navigation/` owner, runtime,
   route_engine, mapbox_budget (alternatives, traffic refresh, lanes, spoken directions, place search, saved places);
   `navigation/relay.py` sends Mapbox requests through the tablet when the comma has no internet (since Nov 16 it wraps
   upstream's pooled session; Google's requests never go through the tablet, its relay passes Mapbox only). Since Nov 24
   our additions to upstream's route_engine / owner / runtime / google_places are in `starview/nav_routes.py`, called
   from one-line hooks; runtime.py keeps the live-traffic refresh's state in its update loop (since Dec 11 never on a route
   upstream's iPhone companion sent).
8. GPU icon state + quiet mode while the big model loads (patch 13): starviewd `ChestnutState`, `gpu_quiet_tick`.
9. Satellite reports for the tablet's GPS card (patch 15): `starview/compat.py` passes only `ubloxGnss.satReport`.
10. Lane-change nudge strength from the tablet (patch 18): `starview/nudge.py`, applied by `starview/lanes.py`
    (`LaneInputs.pre_lane_change`; Toyota only; no file = stock rule).
11. Update from the tablet on 7.0 (patches 19, 23): starviewd `software_status` / `software_fast` (7.0's software owner;
    action "update" like Galaxy's Update button: fast when allowed, else the full update). Dec 7 sync: a fast update
    now stops when it would overwrite untracked files and Galaxy offers "Update anyway" (back them up, go on;
    `canUpdateAnyway`); the tablet's page shows `UPDATE_ANYWAY_TEXT` ("Tap Update again ...") instead of upstream's
    error, and its next Update tap sends "update-anyway" (same branch only). No app change. Test: `test_software.py`.
15. RTK receiver on the hub (patch 25): `starview/rtk.py` reads a u-blox (ZED-F9R) for the tablet's GPS card (params "k")
    and writes the RTCM corrections the tablet fetches from an NTRIP caster (`rtk_rtcm`). Not used for localization.
16. RTK position for navigation (patch 27): `starview/rtk.py` `handoff_fix` / `_hand_off` write the receiver's fix (5 Hz,
    3D fix within 25 m only) to upstream's phone GPS handoff file (`starpilot/gps/phone.py`, /dev/shm). With Galaxy's
    default GPS source "backup", navigation, the comma's map, map speed limits and place search use it only while the
    comma's GPS and the car's have no fix (the comma's GPS can take minutes after a reboot with no internet). Galaxy
    then shows the source as "phone". If upstream's companion phone uplink is ever used too, both write the same file.
17. Route preview before the destination is set (patch 28): `starview/nav_link.py` `preview` / `go` (starviewd actions
    `nav_preview`, `nav_go`). Galaxy sets a destination at once; StarView 2.55 shows the routes and each one's directions
    first. preview asks Mapbox once from the tablet's origin, else the RTK/phone handoff fix, else the saved position;
    go sets the destination (a Mapbox search place stays temporary) and `state()` then chooses the offered route most
    like the one looked at (same "via", closest length/time), once.
18. RTK tools and the car's speed for the receiver (patch 31): `starview/rtk.py` `action` (starviewd action `rtk_action`:
    hot/warm/cold restart, reset the mount alignment, factory reset then our settings back to flash, save to flash,
    speed feed on/off), full ESF-STATUS and MON-VER in the status. The speed feed sends starviewd's carState vEgo as
    UBX-ESF-MEAS 10x a second (only while the tablet's carState stream is open: no new carState reader); its choice is
    in /data/starview/rtk.json and its CFG-SFODO settings go to the receiver's RAM only. RTCM goes out in whole frames
    so a UBX message never lands inside one. Output on UART1 / UART2 / I2C is switched off (nothing is wired there;
    UART1's backlog filled the receiver's send memory and it dropped ESF-STATUS on USB).
19. RTK calibration view (patch 32): `starview/rtk.py` `Calibration` (status "calibration": timeline of every change in
    the fusion's start-up with its time, turns left/right counted from NAV-PVT heading at >= 3 m/s and how many at
    >= 30 km/h, longest stop, time above 30 km/h, share of ESF-STATUS reports with "bad measurements" on the speed),
    ESF-ALG pitch/roll/errors. Speed feed: vEgoRaw on a fixed 0.1 s grid, CFG-SFODO-QUANT_ERROR left to the receiver.
20. RTK fix to the tablet 10x a second (patch 33): starviewd's data socket sends `rtk.Rtk.fast()` as a text frame
    {"type": "rtk", seq, lat, lon, hAccM, headingDeg, fixType, rtk, fusion...} on every new NAV-PVT (the params
    snapshot carries it once a second). For the tablet's lane locator and map arrow.
21. Tablet battery saver (patch 34): `starview/tablet_saver.py`, control action "tablet_saver" {"on", "force"} /
    {"status"}. Over the auto-tether adb pairing: other apps force-stopped, RUN_ANY_IN_BACKGROUND=ignore and the
    "restricted" standby bucket (user apps + a list of heavy preinstalled ones; never StarView, the keyboard, home,
    speech/voice services, Termius, /data/starview/saver_keep), Wi-Fi/BLE scanning off, StarView on the deviceidle
    allow list. The old values in /data/starview/tablet_saver.json are put back on "off". StarView itself is unchanged.
22. RTK mount kept (patch 35): `starview/rtk.py`. The fusion settings (CFG-SFCORE-USE_SF, CFG-SFIMU-AUTO_MNTALG_ENA,
    IMU_MNTALG_YAW/PITCH/ROLL) are no longer written at every connect: VALGET at connect, only what differs is written
    (RAM+BBR+flash). Once ESF-ALG says "fine" with steady angles for 2 min they go into flash with learning off and into
    /data/starview/rtk.json "mount"; realign / factory turn learning back on and forget them. status() "mountKept".
25. StarView's street map in Turn Signal Guidance (patch 38, redone at the Oct 23 sync on upstream's guidance):
    `starview/blinker_turn.py` (starviewd action `turn_intent` {side: left/right/none/null} -> /dev/shm/starview_turn,
    1.5 s old = no say); `starview/lanes.py` sets `TurnIntent.starview_no_turn`, read in `navigation/intent.py`'s
    `signal_desire` (2 lines). Upstream turns any blinker under 20 mph into a turn (Galaxy: Turn Signal Guidance, the on/off). With
    StarView's switch on and our street on its map, the tablet says whether there's a street to turn into on that side
    within 250 ft (OSM: not a one-way coming at us, not service): "none" -> no turn (pulling over). No say -> upstream.
    Since the Nov 22 sync all of it only with Galaxy's Automatic Turn Initiation on (upstream's own switch, off by
    default): Turn Signal Guidance, the route's turn and the tablet's "turn" (`lanes.py` `LaneInputs.begin`). Since the
    Nov 24 sync the tablet's "turn" is a route turn like upstream's (`route_turn`: at lane-change speed it waits for the
    lane, and a lane change toward the turn may start).
    Dec 17 (the owner's drive: turns from a red light not taken): the tablet looks for the street only with a GPS heading
    (above 4.5 mph), so a blinker put on at a stop or crawling behind cars got "none" and the comma held its turn back
    until 4.5 mph (the turn desire came at 4.8 and 5.1 mph, already in the intersection). StarView 2.96.0
    (`BlinkerHold.kt`, released Dec 17, starview-data `main` `637ba1d`): the last heading seen moving is kept while
    the van stands (within 15 m), and with no heading at all the tablet says nothing instead of "none". No comma change.
26. Advice from StarView's New ideas (patch 39): `starview/advice.py` (starviewd action `advice` {cap, follow, offset,
    why} -> /dev/shm/starview_advice, read at most every 0.25 s, 1.5 s old = none). Only ever gentler: the planner's
    v_cruise lowered to `cap` (never below 10 mph, never raised; `Advice.cruise`, one line in `longitudinal_planner.py`
    after the navigation ceiling), up to 0.6 s added to the follow time (`Advice.mpc_follow`, one line before
    `mpc.update`), Lane Centering's offset shifted by up to 0.3 m (`Advice.lane_settings`, in
    `lane_runtime.LaneCenteringHost.sample`). Everything that decides (speed bumps, potholes, cut-ins, lights...) runs
    on the tablet (StarView 2.67).
27. Big UI's cards on the tablet (patch 43): starviewd action `slc_action` {kind accept/reject/adopt, session, decision,
    presentation, speed} sends the same datagram as the car screen's speed-limit taps (`starport/projection_slc_action.py`
    SlcActionSender; the folder was android_auto/ until upstream renamed it Oct 28) to /tmp/starpilot-projection-slc.sock; the native UI checks it against the live slcState and
    publishes it. Only while started. Not imported from there (it pulls in the onroad UI); `SLC_ACTION_KINDS` /
    `SLC_ACTION_SOCKET` are checked against it by a test. UI_PARAMS_PERSISTENT also carries the PIPPreview* settings so the
    tablet draws Big UI's cabin-camera side views itself (StarView 2.74).
28. Log archive follows StarPilot 7's drive state (patch 44): `starview/logarchive.py` (copies finished drives to the
    EXTDATA USB stick while parked) read only `IsOnroad`, which 7.0 no longer sets, so it thought the car was always parked
    and a copy kept running into a drive, flooding the USB link the eGPU shares (Chestnut fell back). It now goes by
    `IsOffroad` (unknown = car on), stops within 1 MB when the car starts, and copies at most 20 MB/s.
    Patch 45: while a copy runs, its progress (phase, bytes and files done of total, MB/s, time left) is in
    `/dev/shm/starview_logarchive_progress.json` (RAM only); starviewd's `/storage` adds it as `stick.progress` (ignored
    once its pid is gone) and the auto copy's last start as `stick.auto_last`, for StarView's Storage page.
    Patch 73 (Nov 12): the archive fell ~36 GB behind and lost the Nov 9 evening drive (deleted on the comma before
    it reached the stick): starviewd checked only every 5 min, so after parking it often started just as the hub (and
    the stick on it) switched off 5 min later, and it copied at most 20 MB/s (~40 min of driving per stop). Now
    starviewd `ArchiveDue` starts it 15 s after openpilot goes offroad - car off or forced offroad, the same here - then
    every 5 min while offroad (one param read every 5 s); no speed cap (`MAX_BYTES_PER_S = 0`: offroad only, the eGPU
    is idle); `plan()` copies every drive's rlog / qlog / qcamera first, oldest drive first (by time: route counters
    restart and segment numbers aren't zero-padded), the full-size videos after; and `hub_power` keeps the hub on
    past its delay while a copy runs (`busy`, at most 20 min more; a low battery still turns it off at once). Watch:
    key fob presses during a copy (the radio dongle streams ~5 MB/s on the same hub).

29. Door lock / unlock while running (patch 46): the 4th-gen Sienna's Main Body module (0x750, sub-address 0x40)
    refuses StarPilot's KWP door command (`7F 30 11`) and takes Toyota's UDS active test instead (GTS+ "Door Lock" DID
    2810, "Door Unlock" 2811). `opendbc/car/toyota/starview_doors.py` `StarViewDoorLocks.manual` (upstream's DoorLocks
    plus ours; the Toyota CarController makes one) runs it over openpilot's own link:
    10 03 -> 0.1 s -> 2F 28xx 03 01 80 -> 1 s -> 2F 28xx 00 80 -> 0.1 s -> 10 01, only in Park, stopped, no gas,
    handing back at once if that changes. Panda safety (`opendbc/safety/modes/toyota_starview.h`, used in toyota.h's
    0x750 block) allows
    those exact frames: the start frames behind the existing stationary gate, the hand-back frames always (relay OK).
    Trigger: `/dev/shm/starview_door_request` ("lock" / "unlock"), read by `starview/car_doors.py` (`CarDoors`, one call
    in `selfdrive/car/card.py` right after `CI.update`) every 50th frame; answer in `/dev/shm/starview_door_result`; starviewd action `door` for the
    tablet. Pausing pandad for the same test (TechStream's way) faulted the Sienna's cruise onroad, so never do that.
    Rebuilt panda firmware ships with it (see "Panda firmware"). Touches upstream card.py and carcontroller.py (hook
    lines only since Nov 24): re-check after each sync. Confirmed on the car Oct 27 (both lock and unlock, every step answered positively).
    Patch 47: the answer-back - the horn (2F 2802) chirps once for lock, twice for unlock, inside the same session;
    the request can say "horn" (default), "none" or "buzzer" (the wireless buzzer 2F 284A is allowed too, but on the
    Sienna it ignores "return control" and sounds until the session ends). Panda safety allows those exact on frames
    behind the stationary gate and their off frames always. The answer goes back as soon as the doors move; card checks
    for a request 4x a second (20x while one runs).
    Patch 48: the answer is the car's own confirmation - while a request runs, card hands the Main Body module's
    replies on 0x758 to `StarViewDoorLocks.response`; its "done" (6F 28 1x 03) gives "lock: confirmed", a 7F gives "refused by
    the car (code xx)", none within 0.3 s gives "sent, no answer from the car". starviewd's `door` is ok only when
    confirmed.
    Patch 49: StarLock's own horn pattern - `door` takes optional `beeps` [n 1-5, ms on 30-1000, ms between 50-1000] (a
    list so the BLE request stays inside one 244-byte write; BLE passes it through); starviewd writes it to card as frames ("unlock horn 3x15x30"). `schedule` places one output per
    frame (a clash moves to the next free frame), adds tester present (40 02 3E 00, already a return frame) every 1.5 s
    in a long pattern, and ends the session 0.1 s after the last beep. No firmware change.
30. StarLock, the phone's Lock / Unlock (patch 47): `starview/ble_door.py` advertises one Bluetooth LE GATT service
    (bluez over dbus-python, GLib loop via ctypes) only while openpilot is started; same pairing key and proofs as the
    tablet (pairing.py, peer "ble"), then starviewd's `door` action. The phone also tries Wi-Fi (starviewd /hello,
    /auth, `door` over /data) at the same time; whichever reaches the comma first does it. Off with
    /data/starview/no_ble_door. The app's source is in the StarView repo (module `starlock`).
32. StarLock auto-lock / auto-unlock (patch 51): `starview/autolock.py`. card (`starview/car_doors.py`) publishes the driver's door (Toyota
    `CarState.driver_door_open` from BODY_CONTROL_STATE DOOR_OPEN_FL), any door and Park to /dev/shm/starview_driver_door
    only on a change, with a count of driver's-door closes. A close in Park with the phone connected arms it for 60 s;
    the comma's own reading of the phone (`sudo -n btmgmt con` / `conn-info`, 2x a second while armed) below the lock
    line, or the phone dropping off, locks through `door`. Auto-unlock (optional, only after an auto-lock, within
    unlock_min): the phone must go below the walk-away line first, then come back above the unlock line. Any door opening
    or leaving Park disarms. Settings in /data/starview/autolock.json (StarLock writes them: BLE op `autolock` with the
    pairing proof, or starviewd action `autolock`); live reading: BLE op `rssi` / action `autolock_rssi`. Idle cost: two
    stat() calls every 0.5 s while started.
    Patch 52: ble_door sends the registration paths as dbus.ObjectPath. Untyped, dbus-python only sent "o" when its
    introspection of hci0 had finished; on some boots it hadn't, and bluez refused every registration ('Method
    "RegisterApplication" with signature "sa{sv}" ... doesn't exist'), so the phone connected and found no service.
    The proxies are also made fresh per call and it registers again when org.bluez changes owner (a bluetoothd
    restart). starviewd stops within 2 s (aiohttp shutdown_timeout) so the watcher's restart doesn't fall back.
    Also: btmgmt gets a stdin pipe held open (under the service stdin is /dev/null and btmgmt quit before printing, so
    every reading was None), and StarLock's live reading (BLE op `rssi`, action `autolock_rssi`) answers from the last
    reading while a fresh one is taken in the background - btmgmt never runs inside the Bluetooth callback.
    Also: auto-lock tells StarLock what it did (`ble_door.announce`: {"op":"auto","cmd","ok","done","result"} pushed
    on the TX characteristic, queued from any thread and sent from the Bluetooth loop via g_idle_add), and StarLock
    sends its current answer-back and horn patterns (`autolock` set) whenever they change and on every connect.
33. StarLock's real lock state and hold-to-close windows (patch 53).
    Lock state: on the 4th-gen Sienna (`StarViewDoorLocks.read_locks`, on for TOYOTA_SIENNA_4TH_GEN)
    `starview_doors.py` reads the Main Body module every 2 s - UDS 22 101A (driver), 1019
    (passenger), 101B / 101C (sliding doors), 101E (back door), one request per frame, default session, 00 = locked /
    01 = unlocked (found on the car Oct 28) - never while a lock / unlock runs, and 0.5 s after one ends; a lock /
    unlock asked right after a read waits 50 ms for its reply. card hands it
    the 0x758 replies only while `StarViewDoorLocks.listening` (a request running, or 0.3 s after a burst) and writes
    /dev/shm/starview_locks on a change (and once at start, all unknown, so a drive never shows the last one's). Panda safety allows those five exact read frames like the return frames
    (rebuilt firmware). starviewd `lock_state` / action `locks`; BLE op `locks`, and `locks_watch` pushes
    {"op":"locks","d":{dr,pa,s1,s2,bk: L/U/?},"live"} to StarLock on every change (one stat() a second).
    Windows: relay 3 of the Pico relay box (GP4 -> IN3, COM3 / NO3 across the driver's door key switch, lock side) is
    the key held to lock - with the car off the Sienna closes every window and the sunroof with its own anti-pinch (and
    locks). The Pico program (`starpilot/tools/pico/main.py`, loaded with `pico/load.py`) takes 'W' for it; latched
    blinkers no longer close relay 3. `PicoBlinker.window` holds it while asked (1.2 s keep); starviewd `window_close`
    (action `window` {hold}) refuses while openpilot is started; BLE op `window`: the first request carries the
    pairing proof and gets a key, the 250 ms keep-alives only the key, `stop` always works. StarLock's Bluetooth now
    stays up for 30 min after the car turns off (`Hub.ble_wanted`), and starviewd follows deviceState.started in its
    1 s openpilot check too - before, `started` only updated while a tablet was connected, so StarLock's Bluetooth,
    auto-lock and lock / unlock depended on the tablet. `blink.py window [SECS]` holds relay 3 by hand.
34. Comma offline mode and the download door (patch 54): `starpilot/system/starview/offline.py` (standard library only).
    The comma's kernel has no nf_tables, so it's policy routing: rule 9000 lets GitHub's ranges (updates) and Amazon
    CloudFront's (Mapbox: maps, routes, live traffic - refreshed from ip-ranges.amazonaws.com at "on", saved in
    /data/starview/offline_cloudfront) use the normal routes, 9050 the download door, 9100 every non-default route
    (USB tablet, hotspot, Wi-Fi's own network), 9200 everything else unreachable; IPv6 the same or switched off.
    /data/starview/offline remembers it; the sv-offline boot service (`offline.py install`, runs this file before
    openpilot) puts it back. starviewd action `offline` {on} (installs the service), `offline_door` {close} /
    {autoClose}, and a 30 s `offline_tick` (closes a door held too long; car off, puts back a missing or old boot
    service - AGNOS updates remove it). The door: the model manager (`_work`) and sound downloads (`_run`) run inside
    `offline.download_door` (`offline.through_door`, one decorator line each), and their default opener is `offline.urlopen` - with offline mode on, Hugging Face
    (huggingface.co redirects every file to rotating plain-Amazon us.aws.cdn.hf.co) is let through at its current
    addresses before every request, after every redirect and every 20 s while a download runs; after the last one it
    closes, or with "close after downloads" off (/data/starview/offline_door.json) stays open until "Close now" or 1 h.
    State in /dev/shm/starview_offline_door.json (jobs by pid, monotonic times). Nothing runs without a download.
35. Doors & belts (patch 55): `starpilot/system/starview/doorbelt.py`. Every door and seat-belt switch, checked after
    each drive from that drive's rlogs - nothing extra runs while driving. Standard bits: BODY_CONTROL_STATE 0x620 bus
    0 (driver's / passenger / both sliding doors, driver's belt). The rest come from the tablet's Learn (car on, in
    Park): `CanWatch` reads the "can" socket only while the tablet asks, keeps bit changes (counters dropped after 40
    changes), and per switch picks the bit that changed at least twice inside its step and more there than everywhere
    else (so the dome light and "a door is open" drop out); saved in /data/starview/doorbelt/bits.json, learned wins.
    starviewd `doorbelt_thread`: car off and new finished segments (last 7 days) -> `python3 -m ...doorbelt scan` at
    nice 19 / ionice idle; the rlog is streamed (capnp framing by hand, a few MB), stops when the car turns on, and
    writes events.jsonl (time, speed, fast = within 3 s of the last change, moving); scanned.json holds the read
    segments, per-drive lines (also when nothing changed) and the events file's size, saved after every segment, so a
    killed scan never repeats a change (flock: one scan at a time). A new Learn starts the history over. Learn's
    "elsewhere" counts only the other steps and the first 5 s (walking through a door between steps is fine); "Again"
    forgets the earlier try. Action `doorbelt` {op: status | live |
    begin | start | done | skip | save | cancel}; live and Learn need the car on in Park, standing still.
    Patch 57: change times come from the `clocks` messages (the latest before each change, carried across segments);
    loggerd writes the route's first initData into every segment, so a clock set mid-drive left a whole drive on the
    old time and the list out of order. The tablet's list is sorted by time; SCAN_VERSION in the state key makes a
    new version read the last week again.
36. The clock in offline mode (patch 56): offline mode blocked the time servers, so parked without a GPS fix the clock
    fell months behind (Oct 29: July 28) and every TLS connection failed ("certificate is not yet valid": updates,
    Mapbox). `offline.py`: rule 9030 lets the time servers through - what `timedatectl show-timesync` lists plus
    TIME_HOSTS, and Google's / Cloudflare's fixed anycast addresses (TIME4, also at boot) - NTP only (`ipproto udp
    dport 123`; a kernel that refuses that gets the whole address); timesyncd is restarted when it isn't synced yet.
    `clock_fix` sets the clock from GitHub's Date header (read without the certificate check) when it's > 60 s off.
    starviewd `offline_tick` runs both in a thread of its own every 30 min (1 min after a failure, 5 min while the car
    is on; the clock only with the car off - driving, GPS sets it). `offline.py clock` does it by hand.
37. Car on keeps the tablet where it was (patch 59): starviewd's `tablet_power_thread` woke the tablet and ran `am start`
    of StarView's MainActivity at every ignition on. MainActivity is singleTask, so that closed every StarView screen
    above it (Settings, Doors & belts...) even with the tablet on and showing StarView. `_tablet_wake` now asks
    `dumpsys window` which app is in front (mFocusedApp, then mCurrentFocus) and starts StarView only when it isn't.
38. The key fob while the car runs (patch 61): an RTL-SDR dongle (Nooelec NESDR, 0bda:2838) on the comma's hub hears
    the Sienna's fob. `fob_radio.py` (rtl_sdr 313.22 MHz at 2.56 MS/s | python, both nice 10 - it only runs parked, ~1.5 % of the comma):
    the fob alternates press by press between 312.099 and 314.349 MHz, 2-FSK +-14.3 kHz, 2860 chips/s Manchester,
    256-bit frames x4 per press; bits 200-235 are the fob's fixed ID (normal or inverted), the rest is encrypted, so
    Lock and Unlock look the same. One FFT per 10 ms: each channel against the bands beside it (the van is full of
    wideband hash near 312.3-312.6 MHz that a noise-floor detector took for presses and queued decodes behind -
    3-5 s delays); bursts under 0.5 s and the tuner's first second are ignored, each channel tracked on its own, a
    decode that waited > 3 s is dropped; a worker decodes the first 0.8 s (~0.5 s on the comma: two-tone energy,
    chip clock from the flips, repeats added). Bursts that aren't a learned fob are only counted ("others"), not
    logged; fob.json is re-read when it changes. `fob.py` FobWatch in starviewd (`start_fob`): car on in Park (card's
    DRIVER_DOOR) - a press flips the locks as soon as it's decoded (tries 0.25 s and 0.4 s in - the ID template finds
    even one frame - the full one at 0.6 s if neither matched; ~0.9 s press -> car confirmed, was 3-5 s) through
    `_door` with
    StarLock's sound settings: the opposite of the comma's own last command within 10 s, else by the driver's door
    (lock_state lags up to 2 s; "any door unlocked" locked twice in a row); a refusal (7F right after starting) is
    tried once more. A press within 5 s of the last one does nothing (logged "already ..."): from farther away the
    owner pressed Unlock again while the first was on its way, and the toggle locked it back. Car off within StarLock's 30 min (and card's last word Park, so openpilot stopping while driving
    never counts) - a button held 2.5 s holds relay 3 (`window_close`, which locks too) for 15 s from a thread of its
    own, also after letting go: the fob stops sending after ~5 s whatever, and holding the relay only while it sent
    gave the van ~1 s - it closed the windows once in 9. A short press of a learned fob (new code), the car starting
    or leaving Park stops it; holding again keeps it closing (a hold stopping it read as "try a few times") - not just any burst: a hold that fades for a moment comes back as a "new" burst with the
    same code (ignored quietly within 10 s), and stopping on any burst ended the windows before they began. Any held button counts (they all look alike); the 2.5 s keeps slide-door / panic holds out. Driving - radio
    off. Each logged press carries heard_ms (press start -> decided), decode_ms, lag_ms (reader behind the radio, from
    the best second of the last 10 - samples dropped as the car turns off read as a steady 1.5 s otherwise), door_ms,
    db (how far the channel stood above its sides: ~18 near the van, decoding still works a good way below 6) and the
    learned fob's frame (to look for a plain button code). Learned IDs only (/data/starview/fob.json); a code already heard is ignored (/data/starview/fob/seen.json,
    last 500, also codes heard switched off or learning) - that stops verbatim replays, not forged frames (the ID is
    in the clear). Presses logged to /data/starview/fob/events.jsonl. rtl_sdr comes from
    /data/tools/rtl_build.sh (not in the repo); without it or the dongle it stays off. Action `fob` {op: status | set
    | learn | forget | history}; StarView 2.79.0 Device > Driving > Key fob. Off for good: /data/starview/no_fob.
39. Offline mode lets AGNOS updates through (patch 62): the Nov 3 update stopped with "Maximum retries exceeded" -
    `Network is unreachable` on commadist.azureedge.net, the AGNOS image host, blocked by offline mode's 9200 rule
    (only GitHub and Mapbox were let through). `offline.py` `update_hosts()`: UPDATE_HOSTS (commadist.azureedge.net,
    files.firestar.link, files-east.firestar.link) plus every host the AGNOS manifest
    (`system/hardware/tici/agnos.json`) names; resolved with GitHub's and Mapbox's when offline turns on, and
    `update_allow()` adds new CDN addresses (PRIO_ALLOW, /32) with the time-server refresh in starviewd's
    `_offline_time` (every 30 min; its own try, so a failed lookup never moves the clock check).
    Patch 63: commadist.azureedge.net is Azure Front Door and changed address within a minute (150.171.109.118, then
    .72), so per-address rules never kept up; its anycast blocks UPDATE4 (150.171.0.0/16, 13.107.0.0/16) are let
    through whole, like CloudFront's for Mapbox.
    Patch 120 (Dec 20; updates and their check failed): offline mode let
    GitHub through only by its four big blocks (GITHUB4) and the addresses its hosts had when offline turned on, but
    GitHub also publishes ~60 single front ends on Azure (api.github.com/meta "web", "git", "api"; US ones in 172.182.252,
    4.249.131, 48.202 / 48.204) and github.com moves between them: the update to `parallax` and its check stopped with
    "Failed to connect to github.com port 443 after 6 ms" (rule 9200), and the same fetch worked by hand a minute later
    on 140.82.113.4. GITHUB4 is now GitHub's whole list of 2026-10-21; "on" fetches the current one from
    api.github.com/meta (`github()`, saved in /data/starview/offline_github for the boot, like CloudFront's); and the
    30-min `update_allow` looks up GITHUB_HOSTS too. Tests: `test_offline.test_github_moves_between_its_published_front_ends`,
    `test_githubs_list_is_fetched_saved_and_kept`.
40. USB hub power follows the car (patch 65): with the car off the hub's own supply is off, so the hub ran on the
    comma's USB-C 5 V - tablet charging, radio dongle, RTK, Pico - from the car battery until the comma's low-voltage
    shutdown, and again after every wake. The comma switches its port's 5 V itself: the PMIC OTG regulator
    `/sys/kernel/debug/regulator/smb2-vbus/enable` (root; comma's `system/hardware/chestnut/flash.py` uses it to
    power-cycle the eGPU). Tested Nov 5: "0" -> 43 USB entries down to 15 (only the comma's own modem `1-1` and root
    hubs), the hub went dark; "1" -> all back. `hub_power.py` HubPower from starviewd's `hub_power_thread`
    (pandaStates conflated, 0.5 s car off / 1 s on; `can` only read with the car off): car on (ignition or started) ->
    on at once, never off while on; car off after a drive -> off after the delay (tablet 1 min - 5 h, default 5 min,
    /data/starview/hub_power.json); the comma woke with the car already off -> off after min(delay, 60 s); port off
    and CAN traffic after >= 30 s of quiet (unlocked, door) -> on early, off again after the delay; pandaStates stale
    10 s -> on; StarView start -> on; the port in USB device mode (StarPort, a PC) -> left alone. The fob's after-park
    window and StarLock's window close need the hub (dongle, Pico), so they last as long as the delay
    (`hub.hub_powered()` gates the fob). Action `hub_power` {op: status | set, on, delay_min}; StarView 2.81.0 Device >
    System > USB hub power. Possible race to watch: a car start while the port is off means the hub enumerates
    while modeld starts (wait_for_chestnut 10 s) - the eGPU powers up from the hub's supply at ignition anyway.
    Auto-tethering (already in starviewd, now `tether.py` TetherWatch): the tablet drops to charging-only when its
    cable comes back, so the comma turns USB tethering on over adb (`svc usb setFunctions rndis`; adb key in
    /data/starview/adbhome, off: /data/starview/no_auto_tether) - REMEMBER THIS EXISTS, don't ask the owner to set the
    tablet's default USB mode. Nov 5: right after the port came back the tablet said rndis but no link came, until a
    replug; now a tablet saying rndis with no link for 30 s gets its USB reset like a replug (functions none, 2 s,
    rndis, in one detached shell), then again after 60 s, then every 5 min. Idle while the hub is off.
    Patch 66: starviewd runs as the comma user (service.py `--uid`), and debugfs is root-only, so patch 65 could never
    switch the port ("can't switch" on the tablet): reads and writes now fall back to `sudo -n cat` / `sudo -n tee`
    (as offline mode does for ip rules). Battery low: car off and the panda's voltage (pandaStates, smoothed 10 s)
    below the comma's own cutoff + 0.2 V for 60 s -> hub off at once, delay or not (the hub is the big load; the
    comma's cutoff is Parked Power's when On, else stock 11.8 V). The tablet page became Device > System > Power
    management (StarView 2.81.1): the hub and the comma's own Parked Power (Galaxy's OffroadPowerPreferences
    through its PowerOwner - parked only, compare-and-set; action `hub_power` op `comma_set` {enabled, hours, volts})
    on one page. With Parked Power on Stock the comma stays up to 30 h parked and stops only at 11.8 V.
    Patch 84 (Nov 29): the hub went off a minute after parking, not after the 5 min set ("battery low (11.8 V)" on
    the tablet, the battery at 12.5 V). The owner's comma, parked: hub off 12.55 V at 0.17 A, hub on 11.78 V at
    1.14 A - the hub's ~1 A through ~0.8 ohm of wiring between the battery and the comma reads 0.77 V low, under the
    hub's 12.0 V line and under the comma's own 11.8 V shutdown too (left on, the comma itself would have shut down
    at 5 min). `starview/hub_drop.py`: the battery rule and the comma's own low-voltage shutdown judge the reading the
    comma would have without the hub - reading + ohm x (current - the comma's own current with the hub off), at most
    1 V more. The comma four's panda measures its input current (cuatro; pandaStates / peripheralState `current`).
    `HubPower` learns the ohms at each switch-off with the car off (readings 4 s before, 3-8 s after; kept in
    /data/starview/hub_drop.json, a new one moves it halfway) - the first park after the update still goes off after a
    minute and learns it - and publishes them in /dev/shm/starview_hub_drop.json only while the hub is on with the car
    off; hardwared (an import and one line before `power_monitor.calculate`) adds the lift from there (stale after
    15 s, missing, hub off or car on: the reading as it is). A comma 3 / 3X (no current measured) never learns
    anything. The tablet's "Battery now" is the hub-free value (status also `battery_read_v`, `hub_drop_v`,
    `wiring_ohm`). Tests: `starview/tests/test_hub_drop.py` (also the hardwared hook). Confirmed on the car Nov 29
    (seeded with /data/starview/hub_drop.json {"ohm": 0.79, "base_ma": 170}).
41. Sound preview (patches 68-70, Nov 6) - REMOVED in patch 71 (Nov 8) for upstream's own: `359cb9fda` "Add offroad
    alert volume previews to Galaxy" (starpilot/audio/preview.py, POST /api/sounds/preview {key}, a play button on
    each volume row, offroad only, not with Driver Camera open). Ours played automatically on any volume change,
    onroad too, through soundd; the owner chose to stay on upstream. soundd.py, sounds_owner.py,
    setting_descriptions.py, description-key-inventory.json and test_sounds_settings.py are upstream's again; the
    Sound Preview switch (/data/starview/sound_preview_off) is gone. StarView 2.81.3 calls upstream's
    /api/sounds/preview by itself when a volume slider is let go (quiet when onroad - forced offroad with the car on
    works). Ours is in the history (patches 68-70) if onroad previews are ever wanted back.
42. StarView back on the tablet when it disappears while driving (patch 72): StarView 2.85.8 updates itself as soon
    as a new version is published (owner's choice, Nov 11 - also while driving; a switch in its Settings turns it
    off), and Android closes an app to replace it without opening it again. starviewd `Hub._reopen_check` (from
    `tablet_flag_tick`, every second): car on (started), tablet mode, a tablet connected within the last 5 min, then
    no data client for 8 s -> in a thread, `adb shell pidof com.starpilot.starview`; no process -> `_tablet_wake`
    (screen on, StarView started only if it isn't in front). Every 20 s, 5 tries per drop. A running process (the
    driver switched to another app - the connection drops then too) is left alone, and it never pops up over another
    app: only when the tablet shows its home screen, the lock screen or nothing adb can tell (`_may_cover`:
    `_tablet_front()` against the launcher from `cmd package resolve-activity`); another app in front -> looks again
    20 s later, within the 5 min. Also brings StarView back after a crash. Test: `starview/tests/test_reopen.py`.
44. StarView's devices after AGNOS 20.5.2 (patch 75, Nov 16): AGNOS 20.5.2 dropped the udev rules that opened serial
    and USB nodes to the comma user (upstream fixed only its modem, `1c1a3c033` "Recover modem ports after AGNOS udev
    removal"), so starviewd got "Permission denied" on the Pico relay box (/dev/ttyACM*) and the RTK receiver showed
    "not connected". `starview/devperm.py`: before opening one of its own devices starviewd hands that node to its own
    user (`sudo -n chown` + `chmod u+rw`, only when access() says it can't use it, at most every 5 s per node): the Pico
    (`PicoBlinker._open`), the u-blox (`rtk._open`), the fob radio's RTL-SDR (`fob.Radio`, 0bda:2838) and the tablet's
    adb interface (`_adb`, auto-tether; at most every 10 s). AGNOS 20.5.2 also stopped making the /dev/serial/by-id
    links, which the RTK reader looked for: `rtk._find` now also takes a /dev/ttyACM* whose USB vendor is u-blox (1546),
    as the Pico finder always did. And NetworkManager leaves the tablet's USB tethering link "strictly unmanaged" (the
    tablet said rndis, usb1 (rndis_host) stayed DOWN; `nmcli dev set managed yes` is refused): auto-tether, while
    there is no USB link, reads the tablet's own tethering address over adb (`ip -4 -o addr show`, rndis* / ncm* /
    usb*) and `devperm.address_tether_links` puts host .200 of that network on the first rndis_host / cdc_ncm link
    without an IPv4 address and brings it up (`sudo -n ip`; no default route - Mapbox keeps using the tablet's relay).
    Test: `starview/tests/test_devperm.py`. Drop when AGNOS does all this by itself again.
    Patch 77: no udev also means no /dev/disk/by-label links, and starviewd's /storage looked only for
    /dev/disk/by-label/EXTDATA, so the tablet's Storage page said "USB stick: not connected" with the stick in
    (the copy itself already fell back on `sudo -n blkid -L EXTDATA`). `logarchive.stick_cached()`: the link, else
    blkid at most once a minute, again at once when a USB disk comes or goes, never with no /sys/block/sd* at all.
    Patch 78: AGNOS 20.5.2's /usr/lib/systemd/system/service.d/background.conf caps every service at 128 MB;
    starviewd alone is ~110 MB, so the memory cgroup killed its jobs each time one started - the log copy and the
    doors & belts scan (~40 MB each; dmesg "Memory cgroup out of memory ... sacrifice child", the scan's empty
    warning lines) - since the morning update. `service.memory_dropin()` writes
    /run/systemd/system/starview.service.d/zz-starview.conf (MemoryMax=320M; drop-ins apply in file-name order,
    so it comes after background.conf; system.slice is 512 MB) before systemd-run, and `set-property --runtime`
    sets the running unit. Test: `starview/tests/test_service.py`.
45. Galaxy's Google navigation on the tablet (patch 76, Nov 16 sync): `starview/nav_link.py` action `nav_google` {op:
    status | set {mapProvider, routeProvider, googleKey} | test {key}} (owner.configure / test_google_key, usage and
    failures; the key itself never goes back to the tablet); tile styles `trafficGoogleLight` / `trafficGoogleDark`
    (Map provider Google: one 512-pixel tile from Google's four 256-pixel tiles one zoom deeper via upstream's
    `fetch_tile` - its budget, store and 10-minute life - joined with Pillow; Mapbox's traffic map for a minute when
    Google can't); `nav_preview` routes with Google when Route provider is Google (`_fetch_routes`, like
    `RouteRuntime._fetch_google`); `nav_share_parse` {text} reads a shared link with upstream's `share.py` (Waze,
    Google short links, coordinates) for StarView's share target. `navigation/google_places.py` autocomplete sends
    `origin` and keeps `distanceMeters` / maki / category for the tablet's search list. Tests:
    `starview/tests/test_nav_google.py`. The app side: StarView 2.89.0.
47. The route's exit taken from our own lane (patch 80, Nov 18): many exits have no exit lane - the ramp opens off the
    edge lane for ~150 ft before the gore (the owner's exit: under 3 s at 34 mph). StarView (2.90.7) signals ~5 s
    before the opening and lets openpilot move only inside it (RTK + map + the camera's road edge opening). For the
    signal before the opening the tablet holds the blinker with why "exit" (`starview/blinker_signal.py` WHYS,
    PicoBlinker.WHYS; the blink action's answer lists them in "whys" so the app knows this comma has it):
    `lanes.py` (`LaneInputs.pre_lane_change`) lets no automatic lane change start on it (with Galaxy's automatic lane
    changes on, a held blinker would otherwise start one after its delay - onto the shoulder), and modeld treats it
    like "lane": never a turn (Turn Signal Guidance), the lane change helper's desire. At the opening the tablet says
    "lane" on the same hold (the usual confirm: adjacent lane seen, blind spot clear, 0.5 s settle). The driver's own
    nudge still starts a change at any time. Since the Nov 18 (2) sync modeld also keeps upstream's forecast turn
    (`signal_turn`) and the route's turn away from a "lane" / "exit" hold. Tests: `test_lanes.test_exit_signal_is_a_signal_only`,
    `test_blinker.test_why_is_published_while_held_and_cleared_on_release`.
49. Video recording back after the video chip crashes mid-drive (patch 85, Dec 1): two minutes into a drive the
    live-video encoder started (stream_encoderd, which StarView turns on for the tablet's camera view and the Scene
    view's car detector), the recording stopped at that moment and 18 s later the kernel's msm_vidc reported
    SYS_ERROR; both encoderds kept running on dead sessions - no video in the drive's files (from segment 2 on), no
    camera video on the tablet - until the owner went offroad and back onroad (fresh encoders worked at once). Sep 24
    the same, also as the live video started. Suspect: upstream's Nov 28 `d832394fe` "encoderd: no wait on live stream
    encoder" (#39220: the live encoders start encoding at once, no subscriber wait / sync) - found Dec 2 and fixed
    upstream the same day (see "No longer carried": patch 87). `starview/encoder_restart.py`: starviewd's video health stall (road frames, no narrowRoadEncodeData for
    10 s) -> live video off at once (IsLiveStreaming, no 10 min hold), then at the first moment openpilot isn't
    steering (in Park by card's DRIVER_DOOR, or the tablet's fresh carControl neither enabled nor latActive /
    longActive, without it hardwared's IsEngaged and the AOL check; `Hub._steering_now`, no new carControl reader) /dev/shm/starview_encoder_restart is
    held 3 s: encoderd's should_run is `and_(only_onroad, encoderd_run)` (process_config, one hook), so the manager
    stops it the normal way and starts a fresh one - shouldBeRunning goes false with it, so no "Process Not Running"
    (a killed native process is never restarted by the manager: that alert would last the whole drive). loggerd puts
    the restarted encoderd's video into the segment it is on (its "this can happen if you restart encoderd" branch,
    checked by a test). Video back -> the live video may start again after 30 s of clean recording; a second crash in
    the same drive: recovered the same way, live video off until the car turns off; no video 20 s after a restart: one
    more try, then "failed" (reboot when parked). starviewd's "i" block carries `encFix` (waiting / restarting /
    failed / live_off) for the tablet's banner (StarView 2.91.1, starview-data `encoder-fix`, waits for the owner's OK). Tests: `starview/tests/test_encoder_restart.py` (also the manager's
    stop / start without a driving failure, with a real NativeProcess).
    Patch 86 (same day): 7.0 no longer writes `starpilotCarState.alwaysOnLateralEnabled`, so `Hub._aol_steering` - the
    guard that keeps the tablet's actions that stop or restart openpilot (drive state, restarting settings) from
    running while Always On Lateral steers - never saw AOL on 7.0. It now goes by the tablet's own carControl stream
    (`latActive` while disengaged; GUARD_SERVICES carControl instead of starpilotCarState) and else one conflated
    aolAxisState socket (selfdrived publishes it only while AOL runs; `lateralActive`; none within 0.25 s = no AOL).
    Tests: `test_starviewd_control.test_aol_state`, `test_aol_from_the_tablets_carcontrol`.
    Patch 88 (Dec 2): it happened again mid-drive, at 19 mph with cruise not set, and the restart waited - most likely
    Always On Lateral steering, whose latActive counts as steering; with AOL on all drive it would wait for Park. `_steering_now`
    now lets AOL alone (not enabled, not longActive) through while the van stands still (the tablet's fresh carState:
    standstill or under 0.3 m/s; no speed -> wait): at a stop AOL has nothing to steer. Engaged, a stop still waits
    (openpilot holds the van there). The tablet's banner text (2.91.1) still says "disengage, or shift to Park".
    Test: `test_encoder_restart.test_always_on_lateral_alone_lets_it_restart_at_a_stop`. The cause itself: fixed
    upstream Dec 2 (`e4fe937283`; patch 87 dropped).

51. The comma's new status border on the tablet (patch 89, Dec 6): upstream's Dec 3 - 6 border
    (`starpilot/ui/status_edge.py`) pulses
    red / orange / yellow five times when a curve slowdown starts and green while Extra Boost pushes; the tablet draws the
    border itself, so `starview/border_cues.py` works out the comma's cue from what starviewd already relays to the tablet
    (slcState, starpilotLongitudinalPlan, longitudinalPlan, carState, carControl, selfdriveState - no new reader):
    "curve" = the curve controller's glow (configured + glow) while openpilot drives the pedals, or Conditional Mode's
    curve hold more than 1 m/s under the set speed; "boost" = End to End, Extra Boost >= 0.08 m/s2 while the plan
    accelerates, no gas override, not Traffic Mode, no CEM stop; a curve wins; an alert or anything stale = none
    (upstream's onroad_curve / onroad_conditional / runtime_snapshot rules, without its plan timestamp pairing).
    starviewd `edge_tick` (relay loop, 10x a second) -> `edge` in the "i" block; the params pusher now wakes every 0.1 s
    and sends a fresh snapshot at once when the cue changes (else once a second as before). The app side: StarView
    2.92.0 (`EdgeMath.kt` / `StatusEdge.kt`, AGSL; Settings › Effects › "New border animations"), released Dec 6
    (starview-data `main` `0d4d54d`). Test: `starview/tests/test_border_cues.py`.
    Dec 7 sync: upstream smoothed Boost on the comma four (onroad_conditional `BoostDisplay`: on after 1.25 s at
    >= 0.12 m/s2, off after 0.5 s under 0.06, off at once when not valid; one breath a second, the breath under way
    finished when Boost ends but not when it isn't allowed; personality / drive-mode / bookmark notices no longer stop
    the border). `border_cues.Cues` keeps BoostDisplay between ticks (copied: that module imports raylib; a test
    checks it is still upstream's) and sends "off" when Boost isn't allowed (the tablet stops a breath at once) and ""
    when it is but none shows (the tablet finishes the breath); upstream's slowdown display rules (a stop, a slower
    lead, a plain slowdown at -0.45 m/s2 or held at -0.30 for 0.75 s) and the steering / brake presses count too.
    StarView 2.92.0 treats "off" like "". The app's breath timing: StarView 2.92.1, released Dec 7 (starview-data
    `main` `99e992d`).
    Dec 9: the comma four's frame is thick and round - stroke
    round(7 x borderWidth %) of its 240-pixel-high road view (onroad_border.compact_border, Galaxy's onroad layout
    "Border width", 80 by default), outer corner 36.53 pixels (pip_shaders.COMPACT_CORNER_FRACTION) - and since the
    Dec 7 software renderer its glow is laid over with alpha |pulse| x amount (status_edge._glow_tile); the tablet had
    the old 6 dp line, 29 dp corners and a 1.6x glow. starviewd now sends `edgeW` (that border width, read from
    OnroadCustomizations every 5 s, `border_cues.BorderWidth`; not through onroad_customization, which imports raylib)
    and StarView 2.92.2 scaled the comma four's frame to the tablet by height with the comma's glow (released Dec 9,
    `9ea0ef8`) - too thick and round there - so
    2.92.3 (released the same hour, `2ce282e`) has the tablet's own 6 dp border and 29 dp corners again, with the comma
    four's glow strength. `edgeW` is still sent; the tablet doesn't use it. Test:
    `test_border_cues.test_border_width_for_the_tablets_frame`.
    Patch 118 (Dec 18; the tablet's border back after 2.97.0 took it away, in the comma's colours): the tablet picked
    its border's colour
    itself (orange whenever End to End was on); the comma four's comes from upstream's onroad.py `displayed_edge_color` /
    `axis_status_color`. `border_cues.Cues` now works that colour out too, from what starviewd already relays plus one
    conflated aolAxisState socket (`Hub._aol_axis_tick`, only while started): engaged green, Always On Lateral teal,
    openpilot on the pedals only pink, the driver's gas grey (and upstream's hand-over rules), Traffic Mode red, orange only
    while slowing down (`SlowdownRule`: a stop, a slower lead, the curve controller applied, a speed-limit ceiling, a plain
    slowdown at -0.45 m/s2 or held at -0.30 for 0.75 s), alerts and notices as upstream (`axis_color`, COLORS read
    against onroad.py's own by a test). Sent as `edgeC` ("rrggbb", "" with stale inputs) in the "i" block beside `edge`;
    a replay gets it from the replayed messages. The tablet draws it in its own 6 dp frame with the comma's gradient,
    sweeps and pulses, and no border without a colour from the comma (StarView 2.98.0, Settings › Effects › "Status
    border", released Dec 18, starview-data `main` `2f430ff`). Tests: `test_border_cues.py` (21).
    Dec 22 sync: upstream's Visuals rows "Reduce border animations" (one
    sweep per change, the curve / Boost glows kept) and "Turn off border animations" (the gradient alone: no sweep, no
    glow; it wins over Reduce), saved as `reduceBorderAnimations` / `disableBorderAnimations` in OnroadCustomizations
    beside `borderWidth`. `border_cues.BorderWidth` now reads both from the same layout every 5 s (`motion_of`,
    `motion_for`) and starviewd sends `edgeM` ("reduce" / "off" / "") in the "i" block beside `edgeW`; the tablet's
    border does the same with them (StarView 2.99.0, released Dec 22, starview-data `main` `cbb76ba`). Test:
    `test_border_cues.test_border_animations_for_the_tablet` (also checks upstream's row, field and draw names).
52. The tablet's live video kept on against webrtcd (patch 90, Dec 7 sync): StarView's camera view and the Scene view's
    car detector use the comma's live encoder through starviewd (IsLiveStreaming, livestream*EncodeData; no WebRTC),
    and the manager starts webrtcd on the same param. Upstream's Dec 6 `12cd7385a9` (#39526, "webrtcd: tear down a
    livestream nobody asked for") makes webrtcd clear IsLiveStreaming 30 s after it starts when no WebRTC stream
    connected - with the tablet that is always, so its video would stop every ~30 s (starviewd asks again a second
    later, webrtcd starts again, the encoder restarts each time). `starview/live_hold.py`: starviewd renews
    /dev/shm/starview_live_hold once a second while it has the live video on (`openpilot_tick`), and webrtcd's
    teardown (`schedule_teardown`'s clear: an import and a two-line early return) leaves IsLiveStreaming alone while
    the hold is under 5 s old; starviewd gone, it acts as upstream's. Drop it if upstream's start-up teardown goes (the
    test checks for it). Test: `starview/tests/test_live_hold.py` (upstream's own teardown on a real event loop).
53. The tablet's Always On Lateral colours (patch 91, Dec 9; owner: with cruise on but not set the comma has a border,
    the tablet none): the tablet shows its teal AOL border (with upstream's teal gradient and sweep), the AOL path and
    wheel colours only from `starpilotCarState.alwaysOnLateralEnabled`, which 7.0 still has in its schema but never
    writes - so with AOL steering the tablet showed the dark "off" border while the comma four's was teal (onroad.py
    `axis_status_color`: latActive without longitudinal = teal; green only for stock cruise). `compat.Translator`
    notes the newest carControl (`latActive and not enabled`, what controlsd sets while AOL steers) and sets the flag in
    the starpilotCarState it relays while that holds (fresh within 0.5 s; otherwise the message goes out as it is; a
    replayed 7.0 drive the same). No app change. Test: `test_compat.test_always_on_lateral_reaches_the_tablets_border`.
54. The comma four's model confidence on the tablet (patch 92, Dec 9; a widget of its own, not a ball):
    `starview/confidence.py` works out what the comma four's rail ball shows
    (runtime_snapshot `_model_confidence`, copied line for line: (1 - max brake disengage) x (1 - max steer override) of
    modelV2; engaged = selfdriveState.enabled or carControl.latActive; overriding = preEnabled / overriding; the 0.5 s
    filter sinking to -0.5 when not engaged; mici's colours: over 0.5 green, over 0.2 yellow, else red, grey off, white
    overriding) from what starviewd already relays (modelV2, selfdriveState, carControl), 10x a second in `edge_tick`,
    and sends `confLv` (hi / mid / lo / off / over, "" = no drive) and `conf` (0 - 1) in the "i" block. starviewd's
    params pusher now lays the fast fields (`Hub.live_info`: edge, confLv, conf) over the cached snapshot at every push
    - a new border cue or colour at once, the value at most twice a second when it moves 0.02 - instead of rebuilding
    the snapshot (~150 param reads) as the border cue did. The tablet draws it as its own screen-editor widget "Model
    confidence" - a smooth bar in a pill, the owner's pick of the mock-ups (StarView 2.93.0, released Dec 9,
    starview-data `main` `8df9b47`). Tests:
    `starview/tests/test_confidence.py` (also that upstream's lines are still the copied ones, and a real data socket).
55. The flashed Sienna EPS's steering limit (patch 93, Dec 13; the EPS flashed from 1500 to 2000; first drive straight
    at 2000, his choice over
    1600 -> 1800 -> 2000). The van's EPS (8965B4509100) had both LKA caps at 2000, its over-limit fault at 2000
    (claude/sienna-steering-torque-limit.md); before, openpilot at 2000 made the stock EPS fault (LKA_STATE 25) and drop
    steering for 2 s (Oct 28). Driven the same day: commands up to 2000 for 11.9 s, no fault, and at the same wheel speed
    the EPS's own torque reading 25 - 37 % above a 1500 command (all of the extra third: both caps raised, not only the
    fault). Patch 95 (Dec 13 evening; without breaking AOL, the EPS reflashed to 2250 by the owner): 2250 everywhere
    below. `opendbc/car/toyota/starview_eps.py`: the limit
    (1500 / 1600 / 1800 / 2000 / 2250) is /data/starview/eps_limit, no file = 2250, TOYOTA_SIENNA_4TH_GEN with torque
    steering only; card's CarController and controlsd's lateral controller each read it once as they start, and nothing
    goes into CarParams (patch 94, the same day: it first rode in CarParams.flags bits 29 - 30, and Toyota AOL's
    `aol.secoc_qualified` refuses any flag bit it doesn't know - AOL only engaged after SET; the test
    `test_eps_limit.test_always_on_lateral_still_qualifies` runs that check and AOL's whole
    `aol.qualified` at every limit and with no setting). The scale stays 1500 = 1.0 torque (every tune, learned torque,
    FLM and Auto Learn record keeps its meaning): `latcontrol.py` gets `steer_max` = limit / 1500 (1.5 at 2250), the
    Toyota carcontroller's torque limiter gets `starview_eps.Limits` (its params with STEER_MAX = the limit) - the scaling
    lines stay upstream's; rates 15 up / 25 down and the 350 allowance over the EPS's measured torque unchanged (2250
    takes 1.5 s from 0). Fallback (patch 95: stepped): a temporary steering fault, as it starts, within 0.2 s of a command
    above one of the EPS's known levels (`FALLBACKS`: 2000, then 1500) with the wheel under 90 deg/s (the over-limit
    fault fires on the command alone) -> that level for the rest of the drive, the setting written back to it and
    /data/starview/eps_limit_fault.json (`back_to`) for Galaxy's row. The command rises at most 15 a frame, so 1500 ->
    2000 takes 34 frames: an EPS back on the 2000 flash faults just above 2000 and steps back to 2000; a stock one (a
    dealer update) faults just above 1500, before 2000, and goes to 1500. One step per fault. Galaxy: Driving controls ›
    Steering & Torque, "Steering force limit" (Stock (1500) / 1600 / 1800 / 2000 / 2250) under Low Speed Smoothing,
    `starview/eps_limit.py`, parked only, from the next start; the tablet draws it from Galaxy's catalog. Panda:
    `TOYOTA_STARVIEW_MAX_TORQUE` in toyota_starview.h, 2250 for SecOC Toyotas with EPS factor 73 (RAV4 Prime, Yaris
    SecOC, 4th-gen Sienna) - the panda can't tell the Sienna by its safety param, and an alternative-experience bit would
    end AOL (toyota_aol.h wants exactly 32; 124 exact checks in Python too); openpilot only goes above 1500 on the
    Sienna. Untouched: the LTA path, Low Speed Smoothing's thresholds, torqued (it learns from |torque| <= 0.5), FLM's
    assist (it skips frames above 1.0; GM / Ioniq only). The tablet's torque shading (OverlayView / LaneTracks) still
    reads full at 1500. More force turns the wheel faster in sharp corners: the EPS's own hands-off fast-steering check
    (> 100 deg/s) is met by upstream's one-frame request cut after 17 frames at 100 deg/s, unchanged. Tests:
    `opendbc/car/toyota/tests/test_starview_eps.py`, `starview/tests/test_eps_limit.py`, the two SecOC torque classes in
    `opendbc/safety/tests/test_toyota_starview.py` (upstream's whole motor-torque set at 2250 - it fails with the panda
    at 2000 - and 1500 for another EPS factor). 2250 not yet driven.
56. Navigation on the RTK fix (patch 96, Dec 14; owner: the route stayed on a service road while he drove the parkway
    beside it, the tablet kept asking for the route's lane, and it must reroute sooner). Upstream
    counts the car off the route only 40 - 100 m from the line (75 m and 8 s below 5 m/s): the drive's log (navcheck)
    had the car 30 - 50 m from the route for 4.6 minutes before it rerouted. On the route the RTK fix stayed within
    8 m of the line, the comma's GPS up to 29 m (36 m when bad), so only the RTK fix can tell side-by-side roads
    apart. `starview/nav_rtk.py`: the receiver's handoff fix (rtk.py writes `starview_rtk_handoff.json` beside the
    handoff file with its stamp, so a phone's fix in the same file never counts), fresh (1 s) and precise (<= 3 m),
    more than 20 m from the route line while moving (>= 2.5 m/s once it was within 10 m of this route, else >= 5 m/s:
    lots and garages) -> off the route, upstream's "before joining" rule skipped, and the reroute after 2 s at any
    speed; new routes are planned from that fix; after one of its own reroutes, a new route that still starts more
    than 20 m away is left to upstream's rules (no reroute loop). Distance over the whole line with numpy (upstream's
    own progress is pure Python). Hooks in `navigation/runtime.py`: the import, `nav_rtk.origin` before the route
    request, `nav_rtk.progress` after upstream's progress, `nav_rtk.hold` after upstream's hold. No RTK fix: upstream
    alone. Tests: `starview/tests/test_nav_rtk.py` (the drive in miniature through the real RouteRuntime, the hooks).
    Not yet driven.
57. One wipe from the comma (patch 97, Dec 14; the first step of the owner's auto wipers: front and rear, parked and
    driving).
    The Main Body module (the door locks' module) takes TechStream's "Front Wiper Lo / Hi Operation" (2F 2862 / 2863)
    and "Rear Wiper Operation" (2F 2867) - the owner's test in Park Dec 14: Lo, Hi and rear all work, and a short "on"
    is one full wipe (the motor finishes it and parks the blade by itself, whenever control goes back; held, it keeps
    wiping). `opendbc/car/toyota/starview_doors.py`: a request "wipe front" / "wipe fast" / "wipe rear" (DOOR_REQUEST,
    the doors' path through `car_doors.py`) runs extended session -> 0.1 s -> on -> 0.3 s -> back to the module ->
    0.1 s -> default session (`wipe_schedule`), any gear and speed, only car data needed; the module's reply
    (6F 28 6x 03) confirms it, a 7F is "refused by the car". The lock-state reads pause for it like for a door.
    Held (one Hi wipe alone looks like a Lo one): "wipe
    fast 3" holds the output 3 s (0.3 - 10, `parse_wipe`), tester present every 1.5 s, and the wipers keep going at
    that speed with no pause between wipes; let go, the motor finishes its wipe and parks. starviewd action `wipe`
    {wiper: front (default) / fast / rear, seconds}, while openpilot is on (`_ask_card`, shared with `door`). Panda safety: `TOYOTA_STARVIEW_WIPER` in toyota_starview.h - the extended session and the three wiper
    "on" frames, exact, allowed moving or not with the relay fine (in toyota.h's 0x750 block beside the return
    frames); their "back to the module" frames are in TOYOTA_STARVIEW_DOOR_RETURN; the door, horn and buzzer "on"
    frames stay behind the stationary gate, and the module's washer / power-relay / nozzle-heater outputs stay blocked.
    Panda images rebuilt (68 bytes more: ours are now upstream's + 300). Not yet tried moving (whether the module
    takes it at speed is the open question); no tablet button yet (the app waits for a picture and the owner's OK);
    the camera's rain detection comes after. Tests: `test_starview_doors.py` (wipes parked and driving, confirmed,
    refused, bad, busy, the reads), `test_toyota_starview.py` (the wiper frames moving, the doors still stationary),
    `test_starviewd_control.test_wipe_asks_card_parked_or_driving`, `test_car_doors.test_request_is_handed_over_once`.
58. Automatic wipers: watch only, then Auto (patches 98 - 100, Dec 14 - 15). The
    van has no rain sensor; the comma's road camera is inside the wipers' sweep. Found on the owner's van the same
    night (low-res road video): a blade crossing dims one part of the picture 2 - 10 % for a frame or two, parked or
    driving, day or night - the way up starts at the bottom, the way back at the top; Lo is one wipe every 1.47 s
    (41 a minute), Hi one every 1.0 s (60; 0.9 s in a heavy-rain drive), a single wipe one Lo cycle; parked in light
    rain at night the lit parts of the picture lost ~40 % of their sharpness in 45 - 60 s and a wipe brought it back,
    but a car's lights on wet glass blur it too (glare). `starview/auto_wipers.py`: BladeWatch (5 parts of a 1/8 copy
    of the brightness plane, each against its 5-frame median; a pass that starts at the bottom is a new wipe; wipes a
    minute from the middle gap), GlassMeter (sharpness of the lit tiles of a 1/4 copy, 4x a second, against the same
    1.5 s right after the last wipe; samples with the bright share over 1.5x that are glare and don't count), Shadow
    (would wipe at 25 % wetter for 1 s; how fast the glass filled picks single wipes / Lo / Hi, one step slower at a
    stop; nothing while the wipers run anyway) and a per-second log in /data/starview/wipers/YYYY-MM-DD.jsonl (speed,
    sharpness, wetness, glare, wipes seen, what it would do; capped at 30 MB, no GPS, no pictures). starviewd's
    `auto_wipers_thread` runs it as its own process (nice 10, the little cores) only while openpilot is started and
    not replaying; /data/starview/auto_wipers "off" stops it. It never wipes: step 2 sends patch 97's wipe requests
    once rainy drives' logs set the thresholds (and the van's stalk, if found on CAN, or wipes the comma didn't ask
    for, always win). Replayed through the same code: the Lo / Hi test's 10 wipes exactly, all 12 of the parked rain
    test (4 comma wipes, 2 washer runs of 3 + the drip wipe) plus 4 false ones from lights moving, ~80 % of the
    heavy-rain drive's wipes at the right 0.9 s. Tests: `starview/tests/test_auto_wipers.py` (synthetic pictures only).
    Patch 99 (Dec 15; a widget on the tablet; Auto wipes right away and is tuned from rainy drives' logs): modes off /
    watch / auto in /data/starview/auto_wipers.json (the
    tablet's widget sets them; the old plain "off" file still wins; no file = watch), each value checked. `Controller`
    (auto): the glass must look wet (sensitivity 1 - 10 -> how much sharpness it may lose, 0.45 - 0.10) for 0.5 s to
    start anything; levels idle, single wipes every 20 / 12 / 7 / 4 s, Lo, Hi - faster when the glass fills before
    the next wipe (how soon after the blade cleared it: under 2.5 s Lo), no wipe and one step slower when it is still
    clear (under half the line) when due, a wipe on schedule when the camera can't tell; Lo / Hi as 10 s holds
    ("wipe front 10" / "wipe fast 10"), each followed by a pause to see how fast the glass fills (under 1.2 s Hi, 2.5 s
    Lo, else every 4 s; nothing by 2.5 / 4 s -> a step slower); after each wipe its wetness doesn't count until the
    camera has seen the blade clear the glass (at most 4 s); standing still one step slower, above 50 mph one step
    faster, never Hi with "fastest LO"; a rear wipe every 2 / 4 / 6 front wipes; a wipe the camera sees that it didn't
    ask for (the stalk, the washer) -> hands off for 30 s after the last one; the car refusing -> 60 s; card busy (a
    door) -> asked again after 1 s. Its requests go through their own file (/dev/shm/starview_wiper_request, answers in
    starview_wiper_result; card's `car_doors.py` reads it after DOOR_REQUEST, so they never land on a door request and
    their answers never reach the tablet's), and in `starview_doors.py` a lock / unlock asked during a wipe takes over:
    the wipe hands back at once (the motor finishes its wipe), the door runs right after (`pending`; answers go to who
    asked, `result_source`). Status for the widget in /dev/shm/starview_wipers.json once a second and on every change
    (removed when the watcher stops); starviewd lays it over the "i" block as `wip` {m, st, lv, iv, wet, thr, wpm, would}
    (`Hub._wipers_status`, a new state pushed at once) and answers action `auto_wipers` {op status | set {mode, sens,
    rear, stopSlow, hwyFast, max, tap}}, allowed while driving. The app: StarView 2.94.0's "Wipers" widget (starview-data
    `main` `3fcd5c2`, released Dec 15). Tests: `test_auto_wipers.py` (the controller's ladder, blocks,
    speed rules, stalk, retries, rear, settings, status), `test_starview_doors.test_a_door_request_takes_over_from_a_running_wipe`,
    `test_car_doors.test_automatic_wipers_ask_through_their_own_file_and_get_their_own_answers`,
    `test_starviewd_control.test_auto_wipers_widget_settings_and_status`. Not yet run on the comma; whether the module
    takes a wipe while moving is still untried.
    Patch 100 (Dec 15, after the first rainy drive in Auto, 9:30 - 10:00 am, stop-and-go; it missed rain and was slow to
    speed up; the module took every wipe, moving too): the
    sharpness measure read daylight rain as dry - in daylight a drop is a soft light blob that leaves the picture as
    sharp as it was - so Auto sat idle for minutes (once 3.5 min at a light with the glass covered), and it had no
    clean-glass reference before a drive's first wipe; its four 30 s "stalk" backoffs were the beams of an elevated
    railway passing overhead (1 - 2 frame dips of 2 - 5 %). Now: BladeWatch counts only passes of at least 3 frames and
    3 % (the blade: 3 - 7 frames, 10 - 50 % by day, 3 - 10 % at night), and a wipe not ours is the stalk only with its
    way back seen (a pass of 2 frames 0.35 - 1.2 s later). `DropMeter` replaces GlassMeter and Shadow: standing still,
    a 1 s mean of the 1/4 picture is the reference once the blade has cleared the glass or the van has settled (only
    from a still picture), zeroed once its second has nothing in common with the reference (two seconds of the same
    still picture already differ by 0.02 - 0.05); W = the share of steady lit pixels whose drop-scale detail (a 3 px box
    against an 11 px one) changed by more than 3, without solid patches (a car that came or went) or pixels that moved
    within the last second, its reading-to-reading steps capped at 3 x their median (a lone jump hardly counts); no
    reading while moving (~14 ms per reading on x86, twice a second, standing still only). `Controller` (auto, and
    watch without sending): times how fast the glass reaches the sensitivity's wipe point at stops (TARGETS 0.14 -
    0.025, x 1.5 standing with "slower when stopped") and wipes there standing still; driving, every target / (rate x
    (1 + v / 10 m/s)) s - single wipes up to 45 s apart, Lo under 2.8 s, Hi under 1.3 s, in 10 s holds; each timing
    moves the rate half the way, it fades with a 10 min half-life while driving and is kept 20 min for the next drive
    (/data/starview/wipers/state.json); from idle, only a stop where the glass reached the wipe point within 40 s
    (slower is drift) or the driver's stalk starts it; the stalk: hands off until 30 s after the driver's last wipe,
    then the driver's pace (a run under 7 s - the washer's - teaches nothing). Replayed on that drive (open loop): the
    3.5 min stop gets a wipe after ~16 s, light rain single wipes 5 - 25 s apart, the heavy rain at the end Lo, no false
    stalk; on the night tests the false blade passes from moving lights are gone. The widget's fields are the same
    (`wet` is W against the wipe point, drawn at the 0.25 mark; null while driving). Limit: driving without stops it
    goes by the last stop's timing and the speed - rain picking up on a highway needs the stalk once. Tests:
    `test_auto_wipers.py` (41: the meter on synthetic drops, a car leaving, a creeping van; the controller's timing,
    speed, holds, pauses, stalk, washer, fade and kept rate; the stricter blade).
    Patch 104 (Dec 15 evening, from the 11:20 - 12:17 rain drive, the first on patch 100: the owner's rain_day_1.tar -
    the day's wiper log and the drive's low-res video; no stalk used): two misses. (1) Hi for 3 minutes at 20 mph in
    light rain (11:26 - 11:29; the owner switched Auto off for a minute and set the sensitivity from 10 to 7): one stop
    timing set the rate 2.4 x too high - the van creeping as the traffic ahead moved, its speed still reading 0, shifts
    the whole picture and W jumped 0.03 - 0.07 within a second at six stops (seen in the video; all just before the van
    inched up or pulled away). `DropMeter` now also takes each reading's detail correlation with the reference (0.95 -
    0.98 still, falling ~0.005 a second as drops land); a fall of 0.035 in one reading, or 0.01 with W up 0.02, is the
    picture moving: a new reference, the water so far carried over (`carry`), the age still from the first zero. Replayed
    on the drive it catches the six, and on the morning drive's rain at stops it fires only just before the van moved.
    And one timing may raise the rate at most 2 x (`RISE_MAX`; lower at once as before). (2) The highway got too slow:
    17 minutes of steady rain without a stop faded the rate to 30 % (FADE_S 600 s), wipes 3 s -> 7 s apart, the glass
    visibly wet before each (11:46 and 11:59 frames); the owner put the sensitivity back to 10 at 11:47. FADE_S is now
    1800 s (68 % after 17 minutes: ~3 s apart at 45 mph there, which looked right at 11:50). The per-second log adds
    `corr` and `mv` (creeps noticed). No app change. Tests: `test_auto_wipers.py`
    (`test_the_van_creeping_adds_nothing_and_the_count_goes_on`, `test_rain_landing_is_not_taken_for_the_van_moving`,
    `test_one_timing_raises_the_rate_at_most_twice`).
59. The torque wheel's full scale (patch 101, Dec 15): starviewd sends `epsMax` in the "i"
    block - the most this drive's car controller may send: on the 4th-gen Sienna the flashed EPS's setting
    (`starview/torque_scale.py` reads `starview_eps.limit` / `fault_note` only - nothing protected changes), any other
    car 1500. While the car is on it stays the value the drive started with (Galaxy's row applies from the next start);
    only a fallback note from this drive lowers it at once. Read at most every 5 s. The tablet's numbers come from what
    it already gets: carOutput.actuatorsOutput.torque x 1500 (the command sent), carControl.actuators.torque x 1500
    (asked). The app: StarView 2.95.0's LED torque wheel in place of the wheel button, released Dec 15 with 2.94.1's
    wipers words (starview-data `main` `57b23ae`). Test: `starview/tests/test_torque_scale.py`.
60. Turn Assist up to 2250 (patch 102, Dec 15; it capped the force at 1500 where 2250 is allowed). Upstream's Turn
    Assist (`starpilot/lateral/torque_turn_assist.py`, Galaxy's "Turn
    Assist", on by default for torque cars) runs in a signalled turn openpilot took (controlsd's `turn_admitted`) and
    uses the Ioniq 6's low-speed angle assist, which clips its result to +-1.0: below ~15 mph every such turn pulled the
    Sienna's command back to 1500 (asked 1800 -> sent 1500, less than with Turn Assist off). `starview/turn_assist_force.py`
    is upstream's function line for line with that clip at the controller's limit (1.5 at 2250); its constants come from
    ioniq6_policy, its tune (how much it adds, its taper near full force) is upstream's. Hook: an import and
    `turn_assist_force.reach(...)` after upstream's call in torque_turn_assist.py; a limit of 1.0 (every other car)
    keeps upstream's result. Nothing protected changes (starview_eps is not read: the limit comes from the controller).
    Tests: `starview/tests/test_turn_assist_force.py` (also re-derives the copy from upstream's source: if it fails
    after a sync, copy upstream's function again). Both torque laws call it (latcontrol_torque.py and
    hkg_torque_policy.py, through `apply_turn_assist`), so both are covered. Not yet driven.
61. The whole curve in slow turns (patch 103, Dec 15; in tight corners the plan gives up). modeld turns the model's push
    (action = lateral acceleration)
    into a curve over max(2.5 m/s, speed) squared since comma's #39182 (our Nov 3 sync): below 5.6 mph the van steers
    only part of what the model asks - 68 % at 4.6 mph, 51 % at 4 mph - and upstream's creep-turn correction adds back
    at most 0.016 / m (~50 degrees of wheel), slowly. `starview/turn_curve.py`: on the 4th-gen Sienna, while modeld gives
    the model a turn desire (Automatic Turn Initiation, the route's turn, the tablet's turn), 0.3 - 2.5 m/s, steering
    active, hands off, gear drive: the push over the real speed squared (floored at 1 m/s, comma's MIN_SPEED as before
    #39182), toward the turn only; eases in / out over 0.5 s (toward the same side), equal to upstream's at 2.5 m/s. It
    only acts when upstream's curve is exactly that push over max(2.5, v) squared (the shipped model, catalog v15 / v16;
    LAT_SMOOTH_SECONDS 0, no filter), so other models are untouched. Not gated on the brake: these turns start with the
    driver's foot on it (Turn Assist's turn_admitted is). Hooks in modeld.py: the import, `turn_curve = TurnCurve(CP)`
    after StarViewLanes, `turn_curve.update(action, model_output, v_ego, desire, sm)` between `filter_action` and
    `prev_action = action` (so the model's prev_action input is its own push again). Galaxy: Driving controls › Steering
    & Torque, "Full curve in slow turns" under the steering force limit (rows / apply hooks in feature_settings_owner,
    `torque` authority: changeable while driving), default On; Off = /data/starview/turn_curve_off, read once a second
    from modeld's `turn-curve` thread. It doesn't change the model's own fall in the tightest corners (the note's 11:23:42
    turn): that needs the rlog's desire and shouldStop. Tests: `starview/tests/test_turn_curve.py` (also loads modeld's
    get_action_from_model the way upstream's test_creep_turn does, and the catalog's, to check the form it expects). Not
    yet driven.
    Patch 108 (Dec 16 evening, found while building patch 109): patch 103 had the turn's side backwards. openpilot's
    curvature is positive to the RIGHT (controlsd: `-VM.calc_curvature`), the wheel angle positive to the left; the
    owner's logged turns: a left turn -0.086 / m at +209 degrees of wheel, a right turn +0.078 / m at -194. Patch 103
    took left as positive, so it never lifted a curve toward the turn - it lifted pushes away from it (the end of a
    turn, a correction), up to 6 times at 1 m/s, below 5.6 mph with a turn desire on and the driver's hands off. Fixed
    (`SIDES`, right = +); the tests now use the logged turns' signs (`test_the_sides_of_the_owners_logged_turns`, also
    checks controlsd's sign) and fail on the old mapping. turn_hold's `TURNS` is the wheel's side and was right.

62. Keep turning through a stop (patch 105, Dec 16; after a few seconds stopped in the middle of a turn the model forgot
    the turn and straightened the wheel). The model gets a turn as one pulse (modeld feeds the desire on its
    rising edge) and keeps it in its desire history, ~5 s (the catalog's 25 samples x frame skip 4); upstream's
    TurnIntent drops the route / signal turn while the planner wants to stop (its stop latch, until a full stop) and at
    a standstill, so a longer stop in the middle of the turn leaves the model with no turn and creeping or pulling away
    it straightens the wheel (under 0.3 m/s modeld holds the curve). Upstream re-pulses a held turn only for its Chronos
    models (`turn_repulse`). `starview/turn_hold.py` (4th-gen Sienna, like turn_curve): once a turn desire went out with
    the blinker on that side, while that blinker stays on and the wheel is 45 degrees or more toward the turn (kept down
    to 20), the turn desire stays on through slowing, stopping and creeping; a stop before the turn (wheel straight)
    holds nothing, so upstream's latch still keeps a turn from starting at a red light. Ends with the blinker (either
    side), the tablet's "lane" / "exit" hold, 20 mph, leaving drive or 60 s held; pauses with the wheel under 20 degrees
    or steering off while moving. And while the van is stopped or creeping (under 1.5 m/s) with the wheel still turned
    toward a turn that is on, one frame without it every desire-history length - 2 frames (Chronos's own rule), so the
    model never loses it, plus one as it pulls away (unless the last pulse is under 1 s old); Chronos itself is left
    alone. Logs `starview.turn_hold` start / end / remind in the rlog. Hooks in modeld.py: the import, `TurnHold(CP, log_event=cloudlog.event)`,
    `turn_hold.update(desire, sm, turn_models, starview.why)` right after StarView's after_turn (turn_curve gets the
    held turn too) and `turn_hold.remind(vec_desire)` after the desire vector is made. Galaxy: "Keep turning through a
    stop" under "Full curve in slow turns" (rows / apply hooks in feature_settings_owner, `torque` authority), default
    On; Off = /data/starview/turn_hold_off. The tablet's side: StarView 2.95.3 (`TurnStop`, released Dec 16,
    starview-data `main` `4710a94`) no longer lets the route turn's blinker go at a stop in the middle of the
    turn - before, a stop 55 - 65 degrees in counted as the turn done and the blinker (so the comma's turn) went with it.
    Tests: `starview/tests/test_turn_hold.py` (14: the model's history through a 10 s stop with and without, a stop
    before the turn, what ends it, the reminder, upstream's premises, Galaxy, the hooks). Not yet driven.
    Patch 107 (Dec 16 evening; after a turn it steered toward a parked car): patch 105 first reminded the model every
    4.9 s while any turn desire was on, moving too. In
    that drive (on patch 105) a right turn the owner signalled himself, driven at 6 - 11 mph, was reminded 5 s in, so
    the model kept a fresh "turn right" about 2 s past the turn's end (the blinker off); in those seconds it steered
    right at 9 mph toward a van parked at the curb, taking the parking lane for its lane on a narrow unlined street,
    until the owner braked (whether the reminder made the difference can't be proven). Now reminders only while
    stopped or creeping in the middle of the turn, the case they were for, and once more pulling away; that turn would
    have had none (never under 5.7 mph). The model taking the parking lane is the model's own. Tests: 18 (no reminder
    driving through a turn - that drive in miniature - reminders standing and creeping, none with the wheel straight,
    the pull-away pulse, a long stop then driving on).
    Patch 110 (Dec 17; owner's drive, AOL steering, him on the pedals: four of five route turns not taken; the comma on
    247740f5 with patches 105 - 109): the model got the turn as one pulse when the blinker
    came on (Turn Signal Guidance's path; the tablet's blinker is ~260 ft before the corner) and had forgotten it 5 -
    6.5 s later, before the corner, while TurnIntent still said turn - the same desire, so no new pulse; patch 107 had
    just taken away the moving reminders that would have kept it. One log line shows it: a "remind" at 11:29:08.9 with
    the desire still "turn right" while the model's own read of it was already 0. Now, before the wheel turns in (under
    20 degrees toward the turn and never 45 since this desire began), the turn desire is reminded every history length
    - 2 frames at any speed, stopped included: while the route's instruction is a turn on that side within 150 m
    (`intent.current_instruction`, upstream's own lookup, modeld's monotonic clock), or without one (no destination, no
    tablet) for the first 120 m driven since the desire began (waiting
    doesn't count). As the wheel turns in (20 degrees) one fresh pulse if the last is over 2 s old - a 4.9 s old one
    would be gone ~1 s into the turn. After that the patch 107 rule (no reminders while moving). Logs `remind` with
    why "approach" / "turn in". Tests: 23 (the missed turn in miniature: forgotten with upstream alone, kept with it;
    none once the wheel turned in; only a turn on that side close ahead goes past 120 m; a queue; without a route for
    120 m; a broken lookup acts as no route).

63. The route's turn when pulling away (patch 106, Dec 16; a left turn from a red light it didn't finish). Upstream's
    TurnIntent holds a route turn back while the model or the
    planner says stop (`stop_hold`, set while moving with the blinker on, cleared only at a standstill), but both flags
    lag the standstill: the van left the light at 18:45:41.38 and they cleared 0.18 / 0.20 s later, so the latch set in
    that moment and held the turn back for the whole turn - the model began the turn on its own guess and got its turn
    desire only from patch 105's hold 8 s later, a second into the turn (wheel past 45 degrees); 52 degrees into the 90
    it then unwound the wheel itself (225 -> 105 degrees, its own desiredCurvature, with the turn desire on; torque had
    been at the 2250 limit 3.5 s, the van following 93 % of the curve asked) and the owner finished it. Upstream releases
    the same lag on signal-only turns (`signal_stop_completed`), not on the route turn. `starview/turn_pullaway.py`: a
    latch set within the first second after leaving a standstill is let go as soon as neither the model nor the planner
    says stop; a stop request lasting past that second (a real stop ahead) and any latch set later while moving stay
    upstream's. Hook in `navigation/intent.py` TurnIntent.select (the import, `turn_pullaway.after_latch(...)` right after
    upstream's latch). Galaxy: "Start the turn when pulling away" under "Keep turning through a stop" (rows / apply hooks
    in feature_settings_owner, `torque` authority), default On; Off = /data/starview/turn_pullaway_off (read at most
    once a second). Logs `starview.turn_pullaway` when it lets a latch go. Whether the model still lets go halfway once
    it has the turn from the start is the next drive's question (if so: hold the curve until the van points down the
    new street, on its own switch). Tests: `starview/tests/test_turn_pullaway.py` (9: through upstream's real
    TurnIntent - the red light, upstream alone, a real stop ahead, a later stop, no standstill, the switch, upstream's
    premises, Galaxy, the hooks). Not yet driven.
    Patch 111 (Dec 17; waiting in a line of cars): upstream's latch also sets while rolling in a line of cars (the
    stopped car ahead is the planner's
    "stop") and stayed until a full standstill, so a line moving on before the van quite stopped, or a light turning
    green as it rolled up, held the turn back through the corner. Now any route latch goes once neither the model nor
    the planner has said stop for a full second while moving (a stop coming back sets it again; the first-second rule
    stays), and the same for turns signalled without a route: upstream's signal path has its own latch
    (`signal_stop_hold`, let go only after a completed stop), released by `turn_pullaway.after_signal_latch` - one more
    hook line in `intent.py`'s signal_desire after upstream's latch. Same switch; its description now says both. Logs
    `released` with why "pulling away" / "cleared" (path "signal"). Tests: 10 (through the real TurnIntent: a line of
    cars that moves on, a real stop ahead held while it lasts then let go a second after it clears, the signal path's
    line of cars, upstream alone for both).
    Dec 23 sync: upstream's TurnIntent now lets the route turn's latch go itself when pulling away from a standstill
    (`stop_completed`: held only until the stop request clears, until 3 m/s) - patch 106's case - so the first-second
    release was removed from turn_pullaway (the switch's description now says what is left: a second after the stop ahead
    clears while rolling); its hook line, now marked patch 111, follows upstream's block. Upstream's signal path now needs
    the model's turn forecast and gives the turn as one pulse per signal (`signal_hint`, re-armed at a standstill), so
    `after_signal_latch` re-arms it when it lets the latch go. Tests: 10 (upstream's own release after a stop, ours on and
    off; a stop while moving above 3 m/s, held by upstream until a second clear; the signal path's line of cars with the
    forecast agreeing; upstream's new premises).

64. Finish route turns (patch 109, Dec 16 evening; part 2 of the 18:46 fix, default off). In that left turn the model
    itself straightened 52 degrees into the 90-degree corner (its own curve, turn
    desire on, torque fine). `starview/turn_finish.py`, 4th-gen Sienna, route turns only: the navigation side
    (`route_turn`, hooked after nav_rtk.progress in `navigation/runtime.py`; only while the switch is on, at most 5
    writes a second) works out the instruction's corner from the route line - its direction 10 - 40 m before the
    maneuver against 10 - 40 m after - into /dev/shm/starview_route_turn.json. modeld (`TurnFinish.update`, right after
    turn_curve on the action): at a turn desire with the wheel within 30 degrees of straight, a fresh (3 s) left / right /
    sharp corner of 45 - 165 degrees on that side within 150 m starts it; how far the van has turned comes from
    controlsState.curvature x speed; from 20 degrees turned, the largest curve it followed (0.3 s smoothed) is a floor
    for the model's curve toward the turn - full until 15 degrees before the corner's angle, gone by 5 before it. Ends at
    once on the driver's steering or brake, steering off, the gear, another desire, 20 mph or the turn done; fades over
    0.5 s after 12 s of turning; no 20 degrees within 2 s of the desire ending = nothing; no new start for 5 s after a
    turn. Galaxy: "Finish route turns" under "Start the turn when pulling away" (rows / apply hooks in
    feature_settings_owner, `torque` authority), default OFF; On = /data/starview/turn_finish_on. Logs
    `starview.turn_finish` start / hold / end. In a simulated van (4 m/s, 0.25 s lag) the 18:46 shape ends at 90 degrees
    instead of 63, a turn the model finishes itself is untouched, a 70-degree corner ends near 72. Risk: a turn onto
    another street than the route's would be held to the route's angle (the driver's hands end it). Tests:
    `starview/tests/test_turn_finish.py` (16). Not yet driven.
    Patch 114 (Dec 17; that day's drive without a route: a right turn behind a car at 2 - 4 mph whose wheel the model
    unwound at about 110 degrees, a 120-degree left at 8 mph asked for a quarter of its curve; now also turns he signals
    himself): when no fresh route turn on the desire's side is there (no route, or the driver
    turning somewhere else) the corner is taken as `SIGNAL_ANGLE` 85 degrees (held in full to 70, gone by 80; the model
    finishes the rest). Same switch, renamed "Finish turns" (key unchanged), still default OFF. `start` logs `source`
    route / signal. Simulated: no route, the 18:46 shape ends at 88 degrees (63 alone); the 12:33 crawl (1.5 m/s, the
    model letting go 35 degrees in) at 81 (39 alone). Risk: an angled street (60 degrees) is held ~10 degrees past;
    a signal turn into a driveway too - the driver's steering or brake ends it. Tests: 18.
    Patch 115 (Dec 17 evening; the owner's 19:01 left turn from a red light, AOL steering, him on the pedals, Finish turns
    off: it gave up twice in the middle of the turn; the fix mustn't need the tablet). The logs (the first bookmark zip
    with the comma's logs inside) showed three hold-backs: (1) the
    model's own planned path (modelV2.position) bends far more than its steering ask in every logged turn - at the first
    give-up plan 0.115 / m against an ask of 0.028 (the model halved its push in one frame, the van at 2.6 mph, 1 degree
    turned), at the second 0.147 against 0.086 (the wheel overshot to 264 degrees, the torque reversed, and with the
    rate limits it sat near zero for a second while the wheel spun back to 160); the same at 12:31 (0.109 / 0.042) and
    12:34 (0.118 / 0.027); (2) Finish turns ended on the brake (he brakes into turns) and on the steering's one-frame
    "pressed" readings while the wheel spins fast (four 20 ms blips in that turn); (3) its floor began only at 20 degrees
    turned. Now: the floor is also the plan's curve (upstream's `_plan_dual_probe` 1.3 s ahead, 4 - 14 m and 3 m beyond,
    as its Ioniq 6 turn lead uses it) x 0.85, at most 0.15 / m, smoothed 0.2 s, from the turn desire on and through the
    turn, only toward the turn, from a plan reaching 7 m, not before the turn while the model steers the other way; the
    corner's angle no longer ends it while the plan still turns (a 120-degree corner is followed); the brake doesn't end
    it; the driver's steering only when held 0.25 s; the floor of the curve followed begins at 20 degrees turned or the
    wheel 90 degrees toward the turn. The hook moved after upstream's creep-turn correction, onto the modelV2 modeld
    sends (`turn_finish.update(modelv2_send.modelV2, v_ego, desire, sm)`), so the model's prev_action stays its own.
    Replayed open loop on the 19:01 turn: give-up 1 asked 0.104 instead of 0.028, give-up 2 0.123 instead of 0.086, the
    turn-in half a second sooner, ended by his hand at 58.4; on the 12:28 - 12:36 drive it acts only in the turns
    (the good 12:36 right turn: 0.083 instead of 0.058 at 9 mph, done at 102 degrees). Same switch, still default OFF.
    Tests: 24 (the plan followed, a 120-degree corner, the plan only toward the turn and from 7 m, the wheel turned in
    hard, the brake and blips, the probe's sign, the hook after the creep correction).
    Patch 116 (Dec 17 night; the owner's first drive with Finish turns on, two near misses: 20:51 toward a pole, 20:53
    toward a parked car). Both were the floor
    of the curve followed (patch 109) holding the tightest curve reached after the model's own plan had left it.
    20:51: the model turned right about 23 m before the route's corner (the route's distance at the take-over), the
    wheel reached 96 degrees (begun by patch 115's wheel rule), the plan went straight (0.000 / m: no street there) and
    the floor held 0.036 / m toward the curb for 1.5 s until the owner steered. 20:53: a full 104-degree right turn whose
    plan eased out (0.148 -> 0.105 -> 0.076 / m) while the floor kept 0.17 - 0.19 / m, too tight toward the parked cars,
    until the owner braked. Now no floor of the curve followed at all: the floor is only 0.85 x the plan (as patch 115),
    only once the turn has begun (20 degrees turned or the wheel 90 degrees in; nothing on the way in), and on a route
    only within `CORNER_NEAR_M` 20 m of its corner - the instruction's distance read twice a second and counted down with
    the speed; the instruction moving on (another maneuver or side, its distance jumping up 15 m, no fresh route) means
    the corner is behind. `hold` logs `corner_m`. Replayed open loop: at 20:51 the new floor adds nothing during that
    hold; at 20:53 it asks at most 0.85 x the plan (0.12 -> 0.08 / m at the end, where the hold kept 0.17 - 0.19) and
    nothing before the corner was 20 m ahead. Same switch, still default OFF. Tests: 29 (both near misses in miniature,
    nothing on the way in, the corner's distance and a new maneuver, the old ones now with a plan to follow).

65. A red light before the route's last turn is not arriving (patch 112, Dec 17; the same drive: waiting at a red light
    15 m before the last turn, the destination 27 m on). Upstream counts stopped within 100 m of the destination
    (runtime.py, STOPPED_RADIUS_M) and the route engine's within 40 m of the route's end as arriving: `controlValid`
    went false at once - no route turn for the model, it got the turn only from the blinker path 2.7 s after pulling
    away, already in the intersection - status "arrived" after 5 s and the route ended at the light 9 s later.
    `starview/nav_routes.py` `stopped_arrival`: while the instruction is still a turn (left / right / sharp / slight /
    uturn, not "arrive") before the route's end, stopping there isn't arriving; the route still ends once that turn is
    taken, or when the drive ends nearby (upstream's parked rule). Hook in `navigation/runtime.py`: the import and
    `arriving = stopped_arrival(progress, arriving)` right after upstream's `arriving`. Tests:
    `starview/tests/test_nav_arrival.py` (5, through the real RouteRuntime: guiding through 20 s at the light, arrived
    at the destination after the turn, upstream alone ending it, no turn ahead = upstream's arrival, the hook).

66. The comma's logs in StarView's bookmark export (patch 113, Dec 17; one zip, fewer taps).
    `starview/bookmark_logs.py`, starviewd action `bookmark_logs` {times: [unix ms]} -> for each bookmark the
    one-minute segments from 90 s before it to 15 s after (a segment's end = its log file's time, as replay takes it),
    rlog, else qlog, from /data/media/0/realdata: {name "<route>--<n>--rlog.zst", path, size}. The tablet downloads
    them through the files API (/fs/get) into that bookmark's folder in the zip. Refused while openpilot is started
    (`carOn`): the download shares the USB hub with the eGPU (fork history 28); the tablet then exports as before and
    makes a second zip with the logs by itself once the car is off. Read-only (no params resend). Not from the USB
    stick copy (it is only mounted while the archive copies). The app side: StarView 2.96.0 (`BookmarkLogs.kt`,
    released Dec 17, starview-data `main` `637ba1d`). Tests: `starview/tests/test_bookmark_logs.py`.

67. Videos with the comma's screen for the tablet (patch 117, Dec 18; the comma's or the tablet's screen, each piece on
    or off). Galaxy's exporter (Routes > Replay with UI > Export: the replay owner plays the drive at normal speed and
    draws
    the comma's screen over the road camera into an MP4, parked only) made for the tablet with the pieces the owner ticks:
    `starview/ui_export.py`. starviewd action `ui_export` {op: pieces | start | status | cancel | clear | allow_record}
    (car off only; start pauses the tablet's own replay): pieces = the comma's onroad layout widgets for its screen size
    (PROFILES, upstream's labels, "on" = the comma's layout now) plus path, lane lines and road edges, lead car and stop
    markers, alerts, border; start writes /dev/shm/starview_ui_export.json (its own client id, the pieces left out, a
    window) and asks the owner over its socket (export-start, the window's segment); status gives the progress and, when
    ready, the file's path for the tablet's /fs/get; allow_record sets StarView's PROJECT_MEDIA app op over adb (the
    tablet's recordings of its own screen). Hooks: owner.py `_run` right after its display snapshot,
    `ui_export.claim(...)` - a request with the export's client id (fresh, 60 s) writes the session's choice and lays the
    layout's on / off over the session's copy of OnroadCustomizations (and PIPPreviewEnabled for the side camera); the
    comma's own layout never changes, Galaxy's exports never match; render.py: `ui_export.apply(self)` at the end of
    Compositor._new_view (every new camera / view after a seek: the model renderer's path / lanes / markers drawn as
    nothing, alerts blanked, the status edge not drawn), `ui_export.window(exporter, status)` after ExportVideo is made
    (a bookmark's 90 s before to 15 s after: the tablet's drive time, segment n at n x 60 s, mapped onto the owner's
    segmentRanges, gaps left out) and `ui_export.lead_in(...)` before `exporter.advance` (the export starts paused at its
    segment's start and plays only after its first frame: a window starting later gets one seek there). replay.py's
    status carries `wall0` (the drive's wall time at drive time 0) for the tablet's bookmarks. StarView 2.98.0 (released Dec 18,
    starview-data `main` `2f430ff`). Tests: `starview/tests/test_ui_export.py` (21: the pieces, the claim and what it
    leaves alone, apply on fakes, the window mapping, a bookmark's part through upstream's own ExportVideo - stuck paused
    without the lead-in, filmed with it - starviewd's action, the hooks). Not yet run on the comma.

    Patch 121 (Dec 22; Galaxy's own layout with a preview, in a tab of its own): StarView 3.0.0's Routes tab is Galaxy's
    own Routes page on the tablet (Galaxy's record-history.js /
    route-workspace.js / replay.js, loaded from the comma with Galaxy's origin), so its previews and exports go
    through Galaxy with Galaxy's own client ids (replay_http.actor), which `claim` can't match. The tablet arms the
    next one first: starviewd `ui_export` {op: arm, route, purpose: view | export, off} writes ARMED
    (/dev/shm/starview_ui_arm.json, `Exports.arm` checks the drive name, purpose and pieces), and `claim` - after a
    starviewd export's own request, which still wins - lays an arm over the next Galaxy-web session (target web) of
    that drive and purpose within ARM_FRESH_S (30 s), once; another drive, a native replay or a stale arm is left as
    Galaxy made it. A changed piece is a new arm and a new start (the tablet restarts Galaxy's preview where it was).
    No hook changed (owner.py's claim line is the same). The app side: StarView 3.0.0 (released Dec 23,
    starview-data `main` `8dbb78f`). Tests: `test_ui_export.py` (10 more: a preview and an export armed, once; other drives,
    purposes, native, stale; a starviewd export before an arm; starviewd's checks).
    Patch 122 (Dec 23; no MP4 link, and refused with the car on though it was offroad): both were upstream's
    replay owner, which runs a replay or an export only with the comma offroad AND the car's ignition off
    (`LiveAuthority.allowed`, parked_evidence `fresh_parked`: "Turn off the vehicle before replaying a drive") - with
    Force Offroad and the car on, Export segment was refused, and Galaxy's page clears its own error at once (its
    export client's `finally` refresh), so nothing showed: no progress, no MP4 link. Galaxy's parked-only settings
    already take Force Offroad with the ignition on (`fresh_offroad`). `starview/forced_offroad.py` `Authority` wraps
    upstream's: its answer first, and when that is no and Galaxy's Force drive state is Offroad (the manager's record,
    not a moment of Auto), upstream's same checks with `fresh_offroad` (`_allowed_offroad`, upstream's lines with that one
    name changed; every panda noOutput with no controls, not engaged, no shutdown / reboot / uninstall, fresh
    deviceState not started, IsOffroad). The owner asks it all through a replay or an export, so leaving Force Offroad
    stops it as the car turning on did. Hook: `replay/owner.py` main, the import and `authority =
    forced_offroad.Authority(authority, params)` right after `LiveAuthority(params)`. The app side: StarView 3.0.1 shows
    a refusal Galaxy hides (routes.html; released Dec 23, starview-data `main` `27bd8ec`). Tests: `starview/tests/test_forced_offroad.py` (11: upstream's own evidence,
    the ignition on with and without Force Offroad, openpilot able to drive never enough, upstream's other checks, the
    drive-state record, the copy re-derived from upstream's source - if it fails after a sync, copy it again - the hook).
    Patch 123 (Dec 23; still no MP4 with the car off; his comma: 9.5 GB
    free of 94.5 GB, an export's room 6 MB, one segment needs 29 MB; 5 GB kept free for exports): upstream's
    export budget (`replay/export.py` `disk_budget`) keeps max(5 GB, 10 %) free and gives an export half of what is
    above, and the comma's deleter deletes old drives only below that same max(5 GB, 10 %) - so a comma that filled up
    once sits on the line and Export segment was refused ("Not enough free recording storage", `storage_low`) every
    time, hidden by Galaxy's page like the car-on refusal. `starview/export_room.py` `reserve`: the export keeps the
    deleter's own floor, 5 GB (deleter MIN_BYTES), never more than upstream's reserve - on that comma ~2 GB of room;
    while it writes below 10 % the deleter deletes the oldest drives back to it, about the video's size sooner (the
    exported drive is leased; upstream's `disk_budget(...) <= 0` stop checks unchanged). Hook: export.py, the import and
    `reserve = export_room.reserve(usage, reserve)` right after upstream's reserve in `disk_budget` (the owner and the
    render worker both call it). Worth telling firestar: every full comma hits it. Tests:
    `starview/tests/test_export_room.py` (the owner's numbers, a small disk unchanged, the floor is the deleter's, the hook).
    Patch 124 (Dec 23, the first export on patch 123: no download link, the page: "Replay export failed: Not enough free
    storage to finalize replay"): the segment rendered, then upstream's
    `ExportVideo.finalize` checked the 10 % line again on its own (inline: free minus the video's bytes - the copy
    ffmpeg makes packing the MP4 - under max(5 GB, 10 %)); with the video on the disk his comma was ~10 MB short.
    `export_room.finalizing` lifts the free space finalize reads by the difference between that line and the 5 GB
    floor, so upstream's own check and message stay as they are and compare against the floor. Hook: export.py
    finalize, `usage = export_room.finalizing(usage)` right after its disk_usage. Upstream's two space rules are now
    both ours: `disk_budget` (start, writing) and finalize. Tests: `test_export_room.py` (finalize on the owner's
    numbers fails without it and packs with it, the floor still holds, a small disk unchanged, both hooks).

68. The StarView & StarLock pairing code on the comma four again (patch 118, Dec 18; it was missing). StarPilot 6's
    settings had a "starview" page with the code; StarPilot 7's
    compact UI left it out and pairing went to `pair.py` over SSH. `starview/comma_pair.py`: a button "starview &
    starlock / scan to pair" right after the comma four's own pairing button on its Device page (one hook line in
    `selfdrive/ui/mici/layouts/settings/device/device_layout.py`, and its import), offroad only, opening a page with
    the pairing link (`pairing.pairing_uri`: the key, the port, the dongle id, the comma's addresses now) as a QR code as
    tall as the screen, made again every 30 s (addresses change), and two lines on what scans it. The tablet can show the
    same code for a phone: starviewd action `pair_link` gives the link only to a tablet that proved the key on this
    connection (`DataClient.keyed`, `pairing.session_valid`; never on the bare USB link with "usb needs key" off), read
    only (no params resend). The app side: StarView 2.98.0 (released Dec 18; `TabletPair`: Settings › Device › "Pair this tablet" asks:
    scan the comma's code, or show the code for a phone). Tests: `starview/tests/test_comma_pair.py` (the link, the
    button's place and offroad gate, the page's refresh, no UI, `pair_link` only with the key, the hook). The comma
    four's page itself is drawn with raylib, which this x86 box lacks: not yet seen on the comma.
    Patch 119 (Dec 18; it wasn't where he looked for it): the comma four's own menu (StarPilot's umbra settings,
    `starpilot/ui/umbra/settings.py` GROUPS) shows that Device page only as Settings › Device › System › Device tools,
    our button on its last card. `comma_pair.umbra` (one hook line after upstream's `cls._render, ... = render, press,
    release` in its install, and the import) adds a "StarView & StarLock" card after System in Settings › Device (its
    own third page, the pairing glyph of "pair a device") and takes taps on it before upstream's release (the same hit
    test for one card: no swipe, not the page dots) to open the code page; SOURCE sends it to the Device page should a
    tap ever reach upstream's release, which only knows its own cards. Both the card and the Device page's button show
    the code parked or with the car standing still (`parked`: offroad, or carState.standstill), else the menu's notice
    "Stop the car to show the pairing code". Tests: `test_comma_pair.py` (9: the card's taps, swipes, other folders and
    the dots left to upstream, driving, a menu without a release, the hook).

70. Start turns sooner (patch 125, Dec 24; more steering at low speed without more torque - this and the next entry; the
    EPS's own fast-steering check stays as it is). In 81 logged slow turns
    (Dec 16 - 20) the wheel ran a median 0.74 s behind the ask; the model is told to allow 0.44 s. `starview/turn_lead.py`,
    4th-gen Sienna: while modeld gives the model a turn desire and the van's curve (controlsState.curvature) is behind
    the ask, what the model's own plan (orientationRate / velocity) grows toward the turn from 0.4 s ahead to the chosen
    0.2 / 0.35 / 0.5 s further on is added to the ask: smoothed 0.1 s, at most 0.03 / m, never less than the ask, never
    against the turn, nothing while the ask falls (the model straightening out), with the driver's hand on the wheel (two
    frames in a row), steering off, another gear, under 0.5 m/s; in full to 20 mph, gone by 25. Hook in modeld.py right
    BEFORE turn_finish's line (its floor then meets the moved ask instead of adding to it), after prev_action and the
    creep correction, so the model's own input stays its own. Galaxy: "Start turns sooner" under "Finish turns" (Off / A
    little (0.2 s) / Medium (0.35 s) / More (0.5 s); `torque` authority, changeable while driving), default Off;
    /data/starview/turn_lead holds the seconds. Logs `starview.turn_lead` once per turn (side, lead, peak, frames).
    Replayed open loop on 39 turn-ins: the ask 0.11 / 0.20 / 0.31 s sooner, more than 0.02 / m above both the ask then
    and the ask that much later in 0 / 0.3 / 0.9 % of the frames. Risk: a turn can be cut short on the inside (start with
    A little). Tests: `starview/tests/test_turn_lead.py` (30, with the next entry's row). Not yet driven. (69 is comma's Parallax, on the `parallax` branch only.)
71. The steering force builds faster at low speed (patch 126, Dec 24; the owner's go for a protected value, see
    "Protected"). In those 81 turns openpilot was still building the force at its 15 a frame in 53 % of the time the wheel
    was behind (37 % at 2250 already). `opendbc/car/toyota/starview_ramp.py` wraps starview_eps's limits (unchanged):
    STEER_DELTA_UP 25 up to 20 mph, a straight line back to 15 at 25 mph (the faster of vEgo / vEgoRaw; no speed = 15),
    so 0 - 2250 takes 0.9 s instead of 1.5; the EPS allows about twice that change per message. 25 down, the 350 allowance
    and the cap stay. Fallback: a temporary steering fault within 0.2 s of a step above 15 with the wheel under 90 deg/s
    ends it for the drive, switches it off and leaves a note for the row. Panda (toyota_starview.h): 25 a frame and 750 in
    250 ms at or under 12.5 m/s (28 mph) by the highest of its own last six wheel speeds, SecOC with EPS factor 73 only -
    also with the switch off, the panda can't know it (nothing goes into CarParams); above, upstream's 15 / 450. Images
    rebuilt. Galaxy: "Build steering force faster at low speed" (`starview/fast_ramp.py`) under the steering force limit,
    default Off, parked only, from the next start; On = /data/starview/fast_ramp_on, read when card starts. FLM's replay
    of the torque ramp still assumes 15: such frames count as limited and are skipped, as those above 1500 already are.
    Tests: `opendbc/car/toyota/tests/test_starview_ramp.py`, `test_toyota_starview.py` (upstream's torque set at 25 / 750
    standing, at 15 / 450 above 28 mph, another EPS factor always 15 / 450, openpilot's own ramp through the panda frame
    by frame at several accelerations), `test_turn_lead.py` (the row, AOL still qualifies). Not yet driven.

72. Our star beside the switches that are ours (patch 127, Dec 24). `starview/ours.py`: Galaxy's rows (`_projection`)
    carry `ours` {kind, note} - "added" for every
    key starting "starview:", "changed" for StarPilot's own rows our code changes (CHANGED: Turn Assist, Automatic Turn
    Initiation, Allow lane changes, Automatic Lane Changes, Lane Centering and its offset, each personality's two follow
    distances, Turn Off Comma Screen, Parked Power and its voltage, Always Allow Uploads), with a note of a few words.
    Galaxy draws StarView's logo after the name, solid or hollow, a tap shows the note in the lock explanation's bubble:
    `galaxy/web/js/starview-ours.js`, hooked into galaxy-setting-row.js (the import, the component, one tag inside the
    label). The rows' order, texts and values are unchanged; the parity fingerprints too (`ours.mark` adds no field to
    `_projection`'s own list). StarView 3.0.3 draws the same (`OursStar.kt`, released Dec 24, starview-data
    `main` `46c5b1c`); older apps ignore the field. Not on the comma's own screen. Tests: `starview/tests/test_ours.py` (6: which
    rows, our prefix on every row we make, the StarPilot rows named still exist - if that fails after a sync, follow the
    rename - the hooks); Galaxy's own web tests pass.

73. The wiper stalk turns Auto on (patch 128, Dec 24). The
    stalk isn't on a bus the comma hears (his parked test; no bit of 956 logs ticks with the wipers). The steering angle
    sensor (0x7B3) reads it, as Toyota's data list says for other cars: UDS 22 1001 answers FE80 F800 FCpp FEll - pp 80
    OFF / 40 first click / 20 second / 10 third, ll 10 / 08 / 04 / 02 the ring's four levels (his van, every position
    twice, the same both times). By Toyota's order the clicks are INT, LO, HI. `opendbc/car/toyota/starview_stalk.py`
    `WiperStalk` (4th-gen Sienna only; made by StarViewDoorLocks, one hook line in the Toyota carcontroller) asks twice a
    second: `03 22 10 01`, then `30 00 00` after the answer's first frame (11 bytes, two frames), nothing else; the
    first click counts from the second read in a row (the stalk passes it on the way to the others); no answer for 2 s =
    unknown, then asked every 10 s. Off: /data/starview/no_wiper_stalk. card (`car_doors.py`) hands it the 0x7BB frames for
    0.3 s after a read and writes /dev/shm/starview_wiper_stalk {pos, level, at} on a change. `auto_wipers.py`
    `effective`: on the first click the mode is Auto whatever the tablet's is, unless the tablet picked a mode since
    (starviewd notes it in /dev/shm/starview_wiper_pick): the last one touched wins; OFF or unknown = the tablet's mode,
    which is never changed. On the first click the van also wipes on its own timer: those wipes count as clean glass (`van_wipe`),
    not as the driver taking over (before, 30 s hands off after each), and Auto adds what the rain needs beyond them;
    with no rain rate known it starts at a wipe every 20 s. LO / HI: hands off while there (30 s more when turned OFF
    from there), nothing learned. Moving the stalk ends an automatic wipe under way at once (`_stalk_moved`). The van's own
    timer can't be held back (untried: the wiper output's active test with "off"). Panda (toyota_starview.h): those two
    exact frames to 0x7B3, moving or not, SecOC Toyotas' lists only; images rebuilt. No app change (the widget shows AUTO by
    itself). Tests: `opendbc/car/toyota/tests/test_starview_stalk.py`, `starview/tests/test_wiper_stalk.py`,
    `test_toyota_starview.py` (every one-bit change of the two frames refused, other buses, other modules, writes, other
    Toyotas). Not yet run on the van.

74. Long pastes in StarView's terminal (patch 129, Dec 27; the owner pasted a 40-line script and the shell got it cut off in
    the middle of a line): starviewd's `TermSession.write` wrote once to the pty, which takes about 4 KB at a time, and
    dropped the rest. What doesn't fit now waits (`typed`, tried again every 10 ms, 4 MB at most); ^C while a paste waits
    gives the rest up and empties the shell's input first. No app change. Tests: `starview/tests/test_terminal_paste.py`.

75. The right steering force at low speed (patch 132, Dec 28). 47 minutes of his logs (Dec 16 - 20) and 31 other 4th-gen
    Siennas: the EPS follows the command in 0.03 - 0.06 s and Lane Centering moves the wheel 1 - 3 degrees, neither is it.
    openpilot takes the force a curve needs from the van's sideways acceleration alone; below 20 mph the wheel is held back
    by its own angle (tyre scrub, about with its square root), so the formula has half of what it takes or less (0.40 needed
    at 55 degrees and 7 mph, 0.13 expected; 0.94 at 195 degrees, 0.43 expected; 1.0 = 1500). StarPilot's correction has to
    find the rest: 0.7 s late, 75 - 90 % of the angle, and jumpy. `starview/hold_force.py`, on the finished command
    (controlsd, one line after LaC.update; an import and the object in __init__): 60 % of the missing force from a map of
    speed and angle (at most 0.45, toward the curve only), StarPilot's low-speed correction (lsf) at 60 %, Turn Assist giving
    back what is added; full to 16 mph, gone by 25, nothing with the driver's hand on the wheel, never past the controller's
    own limit. The protected set isn't read or touched: the ramps, 2250 and the panda come after it. Its table of results is in
    the file. 80 % overshot more; without the faster ramp (71) it does little for big turns, and the ramp alone does most of
    them: the two belong together, with "Start turns sooner" and "Finish turns" off (their work is mostly done). Galaxy:
    "Right steering force at low speed" under "Build steering force faster at low speed" (`torque` authority, changeable
    while driving), default Off; On = /data/starview/hold_force_on. carControl's torque minus torqueState.output in an
    rlog is what it added. FLM skips such frames (its replay of the controller doesn't match); it learns above 33 mph,
    where nothing is added. Tests: `starview/tests/test_hold_force.py` (the logged forces, signs, limits, the driver's hand,
    Turn Assist, turns by the real controller in a small simulated van, the real controlsd). Not yet driven.

76. The learned steering stays through updates (patch 133, Dec 28; fork fix 10 above): a note of the car
    (/data/starview/last_car.json) stands in for the record an update puts aside, and with nothing learned the 4th-gen
    Sienna starts from its measured ratio 15.6. Tests: `starview/tests/test_keep_learned.py`.

77. Shorter logs for the bookmarks the tablet makes by itself (patch 134, Dec 28): StarView 3.1.0 saves a bookmark
    whenever he takes the wheel while openpilot steers, about one a minute
    around town. `bookmark_logs` (66) takes `short`, those of the times: from 20 s before instead of 90. An older app doesn't
    send it. Test: `test_bookmark_logs.test_one_made_by_itself_needs_less_before_it`.

78. No route turn when driving away from it (patch 135, Dec 28; a near miss): he had made
    the route's last left turn, turned around and come back out the other way. Upstream places the car on the route by the
    nearest point alone and looks at its direction only from 8 m/s, so the route said "turn left" at the corner beside him
    while the distance grew (2.8, 4.2, 6.3 ... 100 m); the tablet signalled left, the model got the route's turn and at 13 mph
    the van turned left where there is no street. 20 s until a reroute (none within 300 m of the destination: upstream's
    rule). `starview/nav_away.py`: the way left along the route has grown 4 m while the car (2 m/s or more) heads 110 degrees
    or more off it, and no part of the route within 25 m runs its way -> off the route: no turn for the model (controlValid),
    no slowing for it, a reroute after upstream's 2 s at any speed. A new route that points backwards again before it was ever
    followed is not asked for over and over; its turn is only kept from the model. Hooks in `navigation/runtime.py`: the
    import, `nav_away.progress` right after nav_rtk's, `nav_away.hold` after nav_rtk's. Replayed on that drive: flagged from
    the turnaround on, 40 s before the near miss, and nowhere else. The tablet's own check (the distance must come down before
    its blinker goes on): StarView 3.1.1 `TurnAway.kt`. Tests: `starview/tests/test_nav_away.py` (12, through the real
    RouteRuntime; one shows upstream alone still keeps the turn: when that fails, drop it). Not yet driven.
    Same drive, the 2:45 pm right turn he had to finish himself: the model let go halfway (its ask 0.05 - 0.07 / m, its own
    plan 0.16 - 0.18); replayed open loop, "Finish turns" (64) asks 0.10 - 0.15 there and adds nothing in the near miss.

79. Slower, sooner turns (patch 136, Dec 28; a right turn taken too fast, close to a pole). Upstream slows to 14 mph for
    every plain left / right of a route,
    whatever "Turn slowdown distance" says (that only moves where the braking starts), and the limit is the instruction's: it
    moved on 32 degrees into that 90-degree corner and the van went from 8 to 10 mph at full force, 2 - 2.6 m outside the
    model's own plan (0.5 m in that evening's good turn). He drives such corners himself at a median 6.4 mph, out of them at
    7.4 - 8.4 (32 turns in his logs); openpilot did 8 (right) and 10 - 11 (left). `starview/turn_speed.py` (planner, one line
    after upstream's navigation ceiling, as part of that target - so its gentle braking of at most 1 m/s2 - an import and the
    object): upstream's slowdown done 15 m earlier, then with the blinker on for that turn 8 mph at the corner (7 from 110
    degrees, up to 12 at 45), and with the blinker on, below 25 mph, the speed for 1.2 m/s2 sideways on the tightest of the
    van's curve, the ask and the plan 1.3 s ahead, let go slowly: no speeding up until the van is around. Without the blinker
    never below 14 (the tablet holds it back when the van isn't in a turning lane). The same switch lets Finish turns (64),
    if on, begin at a route's corner within 17 m once the plan turns 0.035 / m and the ask 0.01 / m for 0.2 s, at 0.6 of the
    plan until really turned in. Galaxy: "Slower, sooner turns" under "Finish turns" (`torque` authority, changeable while
    driving), default Off; On = /data/starview/turn_speed_on. Logs `starview.turn_speed` start / end, `starview.turn_finish`
    "early". Replayed on 74 minutes: acts only in turns; the early start changes only that turn, neither Dec 17 near miss.
    The real planner on that corner: 14 mph off, 7.4 - 7.9 on. Tests: `starview/tests/test_turn_speed.py` (27, one with the
    real planner). Not yet driven.
    Also new: the longitudinal planner runs on an x86 box: `pip install --target DIR comma-deps-acados` (its casadi and acados
    on PYTHONPATH, not its numpy), compile c_generated_code's C files against its include / lib into
    libacados_ocp_solver_long.so and acados_ocp_solver_pyx.so (rpath $ORIGIN), put those over the tracked aarch64 files for
    the test run only, `git checkout` them after. Upstream's planner tests run here with it.
    Patch 140 (Dec 29, his first drive with it: a right turn slowed too late and was missed, a left one ended on the
    wrong side): the model starts a turn ~3 s after it gets the desire, wherever
    the van is, so the speed decides where. Left turns at 5 - 8 mph all ended 0.5 - 1.7 m left of the new street's middle, one
    at 11 - 13 mph on the right side: left turns are upstream's 14 mph again on the way in, no early start, and in the turn
    2.0 m/s2 sideways instead of 1.2. Right turns: 12 mph where the blinker comes on (one that came at 14 began 10 m before the
    corner and missed it, the good one 14 m), and within 13 m a plan of 0.022 / m alone starts it (11.4 m instead of 8.7 m
    before the corner there; the other logged turns unchanged). Not yet driven.

80. Steady foot (patch 137, Dec 29; cruising felt like gas, brakes, gas). 114 minutes of logs: the van does what it is
    asked; the ask goes up and down - the car ahead's every small
    change, on an empty road the model's own speed drifting 1 - 2 mph every ~12 s. `starview/steady_foot.py`: the published
    aTarget goes through an 8 s filter at most 0.22 m/s2 away from the planner's; the band closes for a small gap, closing in,
    the car ahead braking, real braking or a push wanted, low speed, the blinker, a stop, a slowdown or curve in the model's
    plan; off at once for the pedals, a stop, FCW. The planner's own state never sees it. Hook: one line in publish after
    upstream's aTarget, the import, the object. The real planner in a loop behind the cars he followed: 3.7 -> 1.3 swings a
    minute; a car ahead braking 1 - 4 m/s2 or stopping: same closest distance, same hardest brake; at 0.5 m/s2 the gap 1.75 s
    instead of 1.86, creeping at 0.15 1.6 s instead of 2.0. Galaxy: Long Planner, "Steady foot" under "Add Extra Boost" (`long`
    authority, changeable while driving), default Off; On = /data/starview/steady_foot_on. Tests:
    `starview/tests/test_steady_foot.py` (36, some with the real planner). Not yet driven.

81. Stop first, then turn (patch 138, Dec 29; it dropped its stop at a red light before a left turn). At 8 mph the model
    planned to stop 11 m ahead, 30 m before the corner; the
    blinker gave it the turn and 0.2 s later its plan went on through at 13 mph (6 of 7 logged times since Dec 17: the model takes
    a turn as "go"). Upstream holds a turn back only on shouldStop, the last moment of a stop. `starview/stop_first.py`: with
    openpilot on the pedals the turn waits while the model's own plan stops 6 m or more before the route's corner (within 30 m;
    25 m without a route), or while Enhanced Stops is stopping (starpilotLongitudinalPlan's episode), through upstream's own
    latches: given as the van pulls away, or a second after the stop clears while rolling (turn_pullaway). Not with the wheel 45
    degrees in, the driver on the pedals, his gas. Always on, no switch. Hooks: modeld.py (import, object, `saw` on the plan
    sent), navigation/intent.py (`stop_first.route` / `.signal` feed the turn_pullaway lines). Replayed on every logged turn: only
    the ones with a real stop before them are held. With it fork fix 11 (patch 139). Logs `starview.stop_first`. Tests:
    `starview/tests/test_stop_first.py`, `test_keep_stop.py`. Not yet driven.

82. Goes by itself after a stop sign (patch 141, Dec 29; no tap on the gas, the driver watches for cars from the sides).
    Upstream's Enhanced Stops lets a red light go by itself but holds at a sign until the gas or RES; with fork
    fix 11 he would meet that hold every time. `starview/sign_go.py`: after 2 s standing, once the driving model itself wants to
    go for 0.3 s (no stop asked, 0.05 m/s2 or more, a plan of 30 m or more), the hold is let go like a tap does (the same sign
    isn't stopped for again for 10 s). It never pushes: a model that doesn't want to go keeps the van there and the tap works as
    before. Not with "Always Hold Enhanced Stops" on; red lights stay upstream's. Hook: `longitudinal/enhanced_stop_runtime.py`,
    an import and one line after keep_stop's. No switch; the Enhanced Stops row has our star's note (`ours.py`). Logs
    `starview.sign_go` hold / go / driver with the seconds stood. Tests: `starview/tests/test_sign_go.py`. Not yet driven.

83. Our turn helpers rest with Experimental Navigation on and a destination set (patch 142, Dec 29; by the destination since
    patch 147, Dec 30): that drives the route's turns itself, and two systems on one turn would add up. Without a destination
    upstream gives the model the blinker's turn again, so the helpers work again too: Full curve in slow turns, Keep turning
    through a stop, Finish turns, Start turns sooner, Slower, sooner turns and Stop first, then turn, each by its own switch.
    `starview/nav_drive.py` `TurnHelpers` asks upstream's `intent.navigation_idle` every frame and changes only a second after
    it changed and never in a turn (no blinker and the wheel within 20 degrees for 3 s); a route that is loading, lost or late is
    a destination. Experimental Navigation off: as before. The RTK and away-from-the-route fixes, the pull-away latch, the
    steering force, Steady foot and the stop fixes stay on in both. Logs `starview.turn_helpers`. Hooks: modeld.py and the
    longitudinal planner, one line after the helpers are made and one before they are used. Tests: `starview/tests/test_nav_drive.py`.

84. The tablet's Wi-Fi page on networkd (patch 143, Dec 29): upstream took NetworkManager off (#39719), so starviewd's nmcli
    calls all failed. `starview/wifi.py` answers the same actions the same way (no app change) through upstream's
    `networkd_client.py`; the modem service follows the cellular settings by itself. Also the state maps' downloads
    (navigation/nav_maps.py) go through offline mode's download door like the models' (one import, two decorators). Tests:
    `starview/tests/test_wifi.py`, `test_offline_downloads.py`.

85. Follow StarPilot's prompts (patch 144, Dec 29): `starview/route_prompts.py`, off by default, switched from the tablet
    (starviewd action `route_prompts`, /data/starview/route_prompts_on). Upstream's own `turn_cue` says what its navigation
    asks for. A lane prompt ("Move left for route"): a short nudge of the wheel that way puts the blinker on as "lane" (a lane
    change confirmed on the tablet) until the change is over; no nudge, nothing. A turn: the blinker by itself 105 ft before the
    corner until the van is around. Never toward a car in the blind spot, and lane prompts to the oncoming side only where the map says
    one-way (upstream's own condition). The other blinker or steering away calls it off. While it holds the blinker the tablet's
    automatic ones wait; a held button wins. The tablet draws the prompt from the "i" block's `rp`. Tests:
    `starview/tests/test_route_prompts.py`. Not yet driven.

86. Smooth wheel (patch 145, Dec 29; the first drive with Experimental Navigation: a wobble of 10 degrees each way every 1.3 s
    for 18 s, stop-and-go at 12 - 16 mph). A loop: the driving model steers against the van's own sway, the force sits on Toyota's
    ramp (93 % of the time), the wheel comes late. Hairpin answers a sway with 0.65 of it at about one a second, Springbock 0.10,
    Fairytale 0.24: the models before it never kept it going, and N16 steers the same as Hairpin. `starview/smooth_wheel.py`, on
    the finished command (controlsd, one line after hold_force's; an import and the object): 0.012 of force per degree/s against
    the wheel's own speed, plus 0.06 toward the wanted angle while the wheel stands still (it sticks and jumps, 25 times a minute
    at low speed); together at most 0.15 (225), full to 27 mph, gone by 33 (Auto Learn and torqued learn above), not from 40 - 60
    degrees of wheel or with the wanted angle moving fast, nothing with a hand on the wheel or a blinker on. In a simulated van
    with a sticking wheel and such a model: wobbles after a jerk at 16 mph in half the runs, with it in none, and one already
    going stops; jumps a minute 22 -> 14 and 19 -> 11; same place in the lane, big turns the same. The protected set isn't read
    or touched. Galaxy: "Smooth wheel" under "Right steering force at low speed" (`torque` authority, changeable while driving),
    default Off; On = /data/starview/smooth_wheel_on. carControl's torque minus torqueState.output in an rlog is what this and
    hold_force added. Tests: `starview/tests/test_smooth_wheel.py` (the wobble itself with the real controller, and without it the
    test van wobbles). Not yet driven.

87. The car ahead that turned first (patch 146, Dec 30; a right turn in the dark that came within 2 m of a standing car). The
    van followed a car that turned ahead of it; the radar (18 degrees to each side) and then the camera lost it, and the van went
    on at 9 mph. When the camera found it again, 9 m ahead and standing, it said the car drove as fast as the van: the
    camera can't be trusted with a standing car's speed there. `starview/turned_car.py` (radard's main, two lines between
    its update and publish, and the import; 4th-gen Sienna; no switch, off with /data/starview/no_turned_car) keeps a car the radar
    saw driving ahead of us for 1 s on the ground, through the turn: first by the radar, then by where the camera sees it (never by
    the camera's speed), else as a guess on the van's own path for 2.5 s, for which the van only eases off (1 m/s2). It goes into
    radarState.leadTwo, so upstream's leadOne is untouched and the planner can only be slower. Parked cars never become one. Replayed
    with the real radard and planner: the van stops 5 m behind the car, braking 1 m/s2 (alone it reaches the car at 6 mph), and in 84
    variations with noise it never comes nearer than 3 m; in the other 29 minutes of slow driving it acts 11 times, 5 of them slower by
    0.2 - 3 m/s for some seconds, nowhere braking harder than 1.2 m/s2. Logs `starview.turned_car` start / end. Tests: `starview/tests/test_turned_car.py`. Not yet driven.

88. The blinker makes a turn where the map has a street (patch 148, Dec 31; without a destination a blinker still made no turn).
    Since the Dec 23 sync upstream gives the model a turn signalled without a route only once the model forecasts that turn itself
    on three horizons; in most of 49 logged turns it agreed only after it had been given the turn. `starview/street_turn.py`: the
    comma's own map answers instead (`CommaMap`: mapdOut's navigationBranches, a street 35 - 150 degrees to the blinker's side
    within 250 ft, one-ways coming at us left out; kept until the van is past the corner, one turn a blinker), and so does the
    tablet's when it is there (patch 38; its "no street" still means never). Yes -> the turn at once, as upstream did for every
    blinker until Dec 23; no say -> upstream's forecast. Replayed with the comma alone on the 31 turns since mapd sends the
    streets: the right street in 28, the turn given 1.5 s or more before the wheel has to be in for 20 (upstream alone 4; most of the
    others wait for a stop), nothing given in the three blinkers that were no turn. Still held by the stop latch (stop_first,
    turn_pullaway), a standstill, the blind spot on that side and 20 mph, and with openpilot on the pedals by upstream's looks ahead
    for a stop (StopAhead, a plan ending in a crawl); with the driver on the pedals those only see him brake into the corner. A
    blinker for a lane change under 20 mph just before a side street can be taken for a turn, as before Dec 23. No switch of its own
    (Automatic Turn Initiation). Hooks: `navigation/intent.py` signal_desire (the import, two lines; our "no street" check moved up
    beside it), lanes.py's before_turn. Logs `starview.street_turn` (say: the tablet, comma: the comma's map, held = why not).
    Tests: `starview/tests/test_street_turn.py` (`test_upstream_alone_waits_for_the_model` fails when upstream does it by itself
    again). Not yet driven.

89. Traffic lights, watching only (patch 149, Dec 31): upstream has no rule for an orange light, and following a truck the van
    drove on through 4 s of orange and 0.9 s of red, with room for a gentle stop the whole time; the model's plan never
    hesitated, so the light itself has to be read. `starview/light_watch.py` reads it and writes it down, nothing else (no
    message, no param; `test_it_only_watches`): spots in a lamp's colors in the camera's color plane (red, orange and green lie
    far from sky and trees there), followed by the van's speed, turning and tilt (deviceMotion; without the tilt a far light's
    distance is twice off when the nose lifts), height and distance from its climb, and YOLOX-Nano (`starview/assets/`,
    Apache 2.0, input cut to 128 pixels) for "is this a light"; at night, when it can't see the housing, a spot that hung still
    at a light's height for 22 m counts too. On the full-quality clip of that light: orange and red at the exact frame, 37 m read
    for 39 measured, 2 ms a look on x86. On six low-quality minutes at night: the real ones found from 40 - 50 m, a lit
    pedestrian sign and roadwork lamps taken for lights (`score`, `by` and the cut-outs show them); left arrows flash orange there
    after red ("may turn after yielding"), marked "*" / `flash`: a rule must not take that for an orange about to turn red. The
    small video (qcamera) loses the colors beyond ~30 m: clips to test on have to be cut from fcamera.hevc. starviewd runs it as its own
    process while openpilot is started (little cores, nice 15, under 12 % of a core, first to go when memory runs out;
    starviewd's own memory limit 400 MB instead of 320). /data/starview/lights/YYYY-MM-DD.jsonl: "light" (first sure), "color",
    "gone" (its color as the van went past), "see" once a second, "no" / "maybe" (what it left out), "alive" once a minute (ms a
    look); the changes also in the rlog (`starview.light`). Off: /data/starview/no_light_watch. Stopping for a light is the next
    step, only once a few days of this show how often it is wrong. Tests: `starview/tests/test_light_watch.py`. Not yet run on the
    comma.

90. The next lane has to be there again (patch 150, Dec 31): a lane change confirmed on the tablet or by a nudge at a prompt (2, 85)
    starts only once the camera has seen the lane beside the van for half a second. Since the Dec 19 sync that was always "yes":
    upstream's `auto_evidence` answers with a name (`LaneEvidence`) instead of yes / no, and every name counts as true in Python, also
    UNAVAILABLE. `lanes.py` now asks for AVAILABLE. The blind spot check, the nudge and upstream's own lane changes were not affected.
    Test: `test_lanes.test_only_a_lane_that_is_there_counts` (every answer upstream can give).

91. A car standing in the turn (patch 151, Jan 1; a right turn after a green light that ended 2 m behind a car standing in the new
    street). 87 only remembers a car the radar saw turn ahead of us. Here nobody had turned: for half a second the camera had the car
    at about the right place but only 15 - 27 % sure, the radar had a standing point 3 m beside that place, and then the camera took
    it for a car driving 10 mph, so the van sped up until the radar held it. `starview/standing_car.py`, asked by turned_car.py (no
    hook of its own): in a slow turn with the blinker on, both of them unsure at one place four frames in a row = a standing car; the
    camera alone, or a point that drives, is none. Into radarState.leadTwo like 87's: braking about 1.5 m/s2 for it, 2.5 once the
    camera is half sure, 1 while nobody has just seen it. With the real radard and planner the van stops 4 - 5 m behind that car
    instead of 2, braking no harder; in 27 other minutes of slow driving it acts in 5 turns, at most 0.6 m/s slower, never harder on
    the brake. Logs `starview.turned_car` with kind "standing". Off with 87's /data/starview/no_turned_car. Tests:
    `starview/tests/test_standing_car.py`. Not yet driven.

92. No speeding up in a turn on the way to a destination either (patch 152, Jan 1): in that turn the van went from 6 to 10 mph. 83
    lets "Slower, sooner turns" (79) rest while Experimental Navigation drives a route; now only its way in rests (`way_in`). In the
    turn it holds the speed: 79's speed for the curve, or the slowest the van has gone since the turn began when that is more, so it
    never slows a turn upstream drives. By 79's switch. That turn: 8 mph at most; with 91 it stops as far behind the car and brakes
    1.5 instead of 1.8 m/s2. Tests: `test_turn_speed.test_while_upstream_drives_the_turn_it_only_holds_the_speed`, `test_nav_drive.py`.
    Not yet driven.

93. The blinker for a route's turn sooner (patch 153, Jan 1; one turn was taken without it): 85 put it on 32 m before the corner and
    only while upstream's turn_cue asked; the wheel went in at 35 m there (3 - 35 m in 37 logged turns) and from 30 degrees of wheel
    on upstream asks no more. Now `route_prompts.py` reads the route's turn itself: 50 m before, also standing, and at once when the
    wheel goes in toward that turn without it (then also with a car in the blind spot); 32 m as before when the comma's map has
    another street to that side before the corner. Until upstream itself would turn there the
    relay box is told "exit" (a signal only, 47): no lane change and no early turn from it. Tests: `test_route_prompts.py`. Not yet
    driven.

94. The light reader keeps up (patch 154, Jan 1): on the comma a look (89) cost 110 ms, four fifths of it the network, so it looked once
    a second instead of five times. The network runs in a thread of its own now (`Beside`, at most 8 % of a core, one spot at a time,
    none farther than 120 m or 14 m to the side), the spots are found in half the time; the looks should cost about 15 ms. Replayed
    with a network as slow as the comma's: the orange light of 89 with the same times, the night's real lights still there. "alive"
    lines also say `nets` and `net_ms`. Still watching only.

**Fixes to upstream behaviour (drop when upstream fixes them; see the section above)**
12. Chestnut big model compiles every start (patches 14, 16): `starpilot/models/program_cache.py`, `load_profile.py`,
    modeld timeouts.
14. "Driving Model Lagging" seconds after the big model loads (patches 22, 24): `starpilot/models/warmup.py`; modeld keeps
    ChestnutLoading (no engaging, drops not counted) until 1 s of normal passes, at most 15 s.
18. A full update shows "failed" after its own reboot (patch 29): `system/updated/updated.py` `recover_fast_state`.
31. The comma four restarts all night after a parked shutdown (patch 50): a marker in /data/starview from the parked
    shutdown makes a CAN wake with no drive since shut down again after 2 minutes instead of an hour; a drive clears it.
48. Low Speed Smoothing (patch 81, Nov 19; fork fix 8): in stop-and-go the Sienna's wheel swung back and forth
    (stop-and-go only). The model asks for the same small sideways push at every
    speed (about 0.01 m/s2 when calm) and the curvature for it grows as 1 / speed squared, so at a crawl it needs big
    wheel angles; the Sienna's torque may only grow 1500 units a second (panda), so the wheel came 0.6 s late, overshot,
    and the model answered the swing. 4th-gen Sienna only (torque steering, steering possible): from the model's
    `desiredCurvature`, corrections under 0.004 / m (an 820 ft radius) are halved below 10 mph, the halving fading out
    by 15 mph and toward 0.012 / m (270 ft; intersection turns are 0.05 - 0.15) - a bigger request never comes out
    smaller; nothing with a blinker on or during a lane change; a change eases in over 0.5 s. Galaxy's Driving
    controls page has the switch "Low Speed Smoothing" under Highway Smoothing (StarView draws it by itself), default
    On, changeable while driving. Not a param (the comma's list is compiled in): Off = /data/starview/low_speed_smoothing_off,
    which controlsd looks at once a second from a thread of its own (`low-speed-smoothing`). Export tool for steering
    data: starview-data `docs/tools/steer/sv_steer_export.py`. Not yet driven.

**No longer carried**
- Map speed limits with the phone GPS handoff (patch 74, fork fix 6, fork history 43; dropped Dec 23 at the sync):
  `MapdOut.GpsSource` `phone @4` in custom.capnp and a 'phone' age in map_source's `GPS_MAX_AGE_NS` (10 s, mapd's
  `phoneFixMaxAge`), so mapd's matches made on the RTK fix (it writes GpsSourcePhone, 4) reached the speed-limit side
  instead of every frame being dropped (Nov 11). Upstream's `31e7cbc4ac` "External intents" added both itself for its
  phone companion apps (the age 2.5 s; the RTK handoff is fresh 5x a second). `starview/tests/test_phone_gps_limits.py`
  stays and checks the RTK handoff with upstream's lines.
- The map speed limit beside service roads and at stops on the RTK fix (patch 79, fork fix 7, fork history 46; dropped
Dec 9 at the sync: wrong limits on the highway): `clearlyNearestWay` in mapd_repo/way.go (on a fix within 10 m the
  nearest road won when every other one was at least max(6 m, 3 x accuracy) farther - a boulevard and its service road
  were ambiguous otherwise), `unknownBearing` / `holdStoppedRoad` in state.go (a phone-handoff fix without heading under
  1 m/s kept the matched road), `fork_road_test.go`, and our own mapd provider build. Upstream's `1979ee9b58` ("Tighten
  mapd road matching and hand over cleanly at way splits": `resolveCandidate` - the one aligned road when every other
  one crosses it, a road matched only past its end yields to one covering the fix, a new road across crossings only
  moving with a reliable heading; a way split continues the same road) rewrote the same lines. Two roads side by side
  are still ambiguous upstream, and a stop without a heading still loses the road; if the map limit goes missing
  beside service roads or at stops again, the patch is in the history (`clearlyNearestWay`, `holdStoppedRoad`).
- A live video started mid-drive crashed the video chip (patch 87, fork fix 9, Dec 2): comma's Nov 28 `d832394fe`
  (#39220) let the live encoders skip `sync_encoders`, the only thing that set `start_frame_id`, so a live video
  started N minutes after the cameras closed and reopened every live chip session N times on back-to-back frames.
  Reproduced in Park, tablet offline, only IsLiveStreaming set by hand: 3+ min after the car came on the recording
  stopped within 1 s and the live encoder never put out a frame (msm_vidc "Failed STOP Streaming"; patch 85 brought
  the recording back at 21 s); 15 s after, same code, both at 20 fps. Our line set `start_frame_id` at the first
  live frame, but only in encoderd.cc - the comma runs the committed prebuilt binary, so it never ran. Reported to
  firestar; his `e4fe937283` "encoderd: skip segment rotation for livestreams" (`!live` in the rotation check, with
  the rebuilt binary) came the same day and our line was removed at the Dec 2 sync. Patches 85 and 88 stay.
  Confirmed on the car that evening on `a87da2bca8`: the same Park test, live video started 3+ min after the car
  came on - recording and live video both at 20 fps for 45 s, the live segment steady at 0, no msm_vidc errors.
- AGNOS downloads from Dropbox (patches 82 and 83, Nov 22, never pushed): upstream `0db704125` put Dropbox first for
  the AGNOS boot and system images and Dropbox disabled those links the same day ("Link Temporarily Disabled"); 82 let
  Dropbox's block (162.125.0.0/16) through offline mode, 83 put files.firestar.link first. Upstream `91683efbf`
  "Restore the two Firestar AGNOS mirrors" went back to firestar's two hosts only, so both were removed.
- Lane Centering with one line (patch 37, with StarView's one-line tile and blue lines): dropped by the owner at the Oct 26
  sync for upstream's own single-line tracking (firestar `d59a37d3` "Track single lane lines with smooth transitions and
  predicted clearance", `8a5fbf0b`, `35f62c3c`, `8807d791`). /data/starview/lane_one_line is no longer read.
- A route turn forgotten after a long stop (patch 36: turn desire pulsed again every 5 s, stop latch let go after
  pulling away): reverted by the owner at the Oct 23 sync, when upstream added Turn Signal Guidance (`navigation/intent.py`
  `signal_desire`); patch 38 now sits on upstream's TurnIntent as it is.
- AOL on the SecOC Sienna (patch 6): merged upstream (firestar `79fdeb4`, rebuilt panda/pandad `337bb0754`).
- Waze bridge and split screen (patch 3): replaced by the in-app map (patch 9).
- Hash the big model file while modeld waits (patch 17): written, then skipped by the owner.
- Updates refused offroad + parked with the ignition on (patch 20): fixed upstream ("Allow Forced Offroad Updates",
  firestar `defaf64c`: an update forced offroad no longer needs live carState/selfdriveState); `park_marker.py` removed.
- steerlearnerd memory on long drives (patch 26, never pushed): fixed upstream ("Bound FLM replay memory", firestar
  `0b01007a`, which also restarts steerlearnerd when it exits).
