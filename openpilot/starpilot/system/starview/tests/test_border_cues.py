"""The status border's pulse for the tablet (border_cues.py): upstream's curve-slowdown and Boost cues (Dec 6 - 7)."""
from pathlib import Path

from openpilot.cereal import messaging
from openpilot.starpilot.system.starview import border_cues as bc, starviewd

NOW = 100.0


def ev(service, fill=None, t=NOW):
  m = messaging.new_message(service)
  if fill is not None:
    fill(getattr(m, service))
  return (t, m.to_bytes())


def base(*, t=NOW, long_active=True, experimental=True, alert="none", alert_type="", alert_status="normal", gas=False,
         steering=False, brake=False, v_ego=20.0, v_cruise_kph=100.0):
  def sd(s):
    s.experimentalMode = experimental
    s.alertSize = alert
    s.alertType = alert_type
    s.alertStatus = alert_status

  def cc(c):
    c.longActive = long_active
    c.latActive = long_active
    c.enabled = long_active

  def cs(c):
    c.gasPressed = gas
    c.steeringPressed = steering
    c.brakePressed = brake
    c.vEgo = v_ego
    c.vCruise = v_cruise_kph
  return {"selfdriveState": ev("selfdriveState", sd, t), "carControl": ev("carControl", cc, t), "carState": ev("carState", cs, t)}


def plans(raw, *, t=NOW, boost=0.3, a_target=0.5, should_stop=False, version=1, source="cruise"):
  def lp(p):
    p.version = version
    p.extraBoostMps2 = boost

  def plan(p):
    p.aTarget = a_target
    p.shouldStop = should_stop
    p.longitudinalPlanSource = source
  raw["starpilotLongitudinalPlan"] = ev("starpilotLongitudinalPlan", lp, t)
  raw["longitudinalPlan"] = ev("longitudinalPlan", plan, t)
  return raw


def slc(raw, *, t=NOW, glow=False, configured=True, reason="", status_code=0, choice="conditionalExperimental", traffic=False):
  def fill(s):
    c = s.curve
    c.version, c.sessionId, c.sequence = 1, "abc", 5
    c.observedMonoTime, c.validUntilMonoTime, c.modelMonoTime = 2_000_000_000, 2_050_000_000, 1_990_000_000
    c.configured, c.documentValid, c.glow = configured, True, glow
    c.comfortAccel = 2.0
    c.reason, c.plannerStatus, c.persistenceStatus = "x", "y", "z"
    m = s.conditionalMode
    m.choice = choice
    m.reason = reason
    m.statusCode = status_code
    s.trafficMode.effective = traffic
  raw["slcState"] = ev("slcState", fill, t)
  return raw


def run(cues, make, start, seconds, step=0.1):
  """Tick the cue keeper 10x a second like starviewd; the cue at each tick."""
  out = []
  t = start
  while t < start + seconds - 1e-9:
    out.append(cues.update(make(t), t))
    t = round(t + step, 6)
  return out


def boosting(t, **kw):
  return plans(base(t=t), t=t, **kw)


def test_nothing_without_the_drive():
  assert bc.Cues().update({}, NOW) == bc.OFF
  assert bc.Cues().update(base(long_active=False), NOW) == bc.OFF


def test_boost_shows_after_a_steady_push_and_goes_after_a_steady_lull():
  cues = bc.Cues()
  first = run(cues, boosting, NOW, 1.2)
  assert set(first) == {bc.NONE}                                   # under 1.25 s at 0.12 m/s2 and more: not yet
  assert run(cues, boosting, NOW + 1.2, 0.3)[-1] == bc.BOOST
  weak = run(cues, lambda t: boosting(t, boost=0.05), NOW + 1.5, 0.7)
  assert weak[0] == bc.BOOST and weak[-1] == bc.NONE               # under 0.06 m/s2 for 0.5 s: off
  # between 0.06 and 0.12 nothing changes either way
  cues = bc.Cues()
  assert set(run(cues, lambda t: boosting(t, boost=0.1), NOW, 3.0)) == {bc.NONE}


def test_boost_ends_at_once_when_it_isnt_valid():
  cues = bc.Cues()
  run(cues, boosting, NOW, 1.5)
  assert cues.update(boosting(NOW + 1.5, a_target=-0.1), NOW + 1.5) == bc.NONE        # the plan stops pushing
  run(cues, boosting, NOW + 1.6, 1.5)
  assert cues.update(boosting(NOW + 3.1, boost=0.0), NOW + 3.1) == bc.NONE
  run(cues, boosting, NOW + 3.2, 1.5)
  assert cues.update(plans(base(t=NOW + 4.7, brake=True), t=NOW + 4.7), NOW + 4.7) == bc.NONE


def test_not_allowed_stops_a_breath_at_once():
  for raw in (plans(base(gas=True)), plans(base(steering=True)), plans(base(alert="small", alert_type="x/warning")),
              plans(base(long_active=False)), slc(plans(base()), traffic=True),
              slc(plans(base()), reason="cem_hold", status_code=8),
              plans(base(), a_target=-0.2, source="lead0"), plans(base(), should_stop=True)):
    assert bc.Cues().update(raw, NOW) == bc.OFF


def test_chill_has_no_boost_but_no_stop_either():
  assert set(run(bc.Cues(), lambda t: plans(base(t=t, experimental=False), t=t), NOW, 3.0)) == {bc.NONE}


def test_notices_keep_it_going():
  cues = bc.Cues()
  run(cues, boosting, NOW, 1.5)
  for kind in ("personalityChanged/warning", "driveModeChanged/warning", "userBookmark/permanent"):
    raw = plans(base(t=NOW + 1.5, alert="small", alert_type=kind), t=NOW + 1.5)
    assert cues.update(raw, NOW + 1.5) == bc.BOOST
  raw = plans(base(t=NOW + 1.6, alert="small", alert_type="personalityChanged/warning", alert_status="critical"), t=NOW + 1.6)
  assert cues.update(raw, NOW + 1.6) == bc.OFF


def test_a_plain_slowdown_counts_when_deep_or_long():
  cues = bc.Cues()
  soft = run(cues, lambda t: boosting(t, a_target=-0.35), NOW, 1.0)
  assert soft[0] == bc.NONE and soft[-1] == bc.OFF                # -0.30 m/s2 for 0.75 s
  assert bc.Cues().update(boosting(NOW, a_target=-0.5), NOW) == bc.OFF
  # above the set speed, slowing to it is no slowdown shown
  assert bc.Cues().update(plans(base(v_ego=30.0), a_target=-0.5), NOW) == bc.NONE


def test_curve_glow_and_cem_curve():
  assert bc.Cues().update(slc(base(), glow=True), NOW) == bc.CURVE
  assert bc.Cues().update(slc(base(), glow=True, configured=False), NOW) != bc.CURVE
  assert bc.Cues().update(slc(base(long_active=False), glow=True), NOW) == bc.OFF
  # Conditional Mode holding for a curve, under the set speed by more than 1 m/s
  assert bc.Cues().update(slc(base(v_ego=20.0, v_cruise_kph=100.0), reason="cem_hold", status_code=3), NOW) == bc.CURVE
  assert bc.Cues().update(slc(base(v_ego=27.5, v_cruise_kph=100.0), reason="cem_hold", status_code=3), NOW) != bc.CURVE
  assert bc.Cues().update(slc(base(), reason="cem_curve"), NOW) == bc.CURVE
  assert bc.Cues().update(slc(base(gas=True), reason="cem_curve"), NOW) == bc.OFF


def test_curve_wins_over_boost_and_ends_it():
  cues = bc.Cues()
  run(cues, boosting, NOW, 1.5)
  assert cues.update(slc(boosting(NOW + 1.5), t=NOW + 1.5, glow=True), NOW + 1.5) == bc.CURVE
  assert cues.update(boosting(NOW + 1.6), NOW + 1.6) == bc.NONE   # Boost starts over after a curve


def test_stale_or_unreadable_inputs_give_off():
  raw = plans(base())
  raw["carControl"] = (NOW - 5, raw["carControl"][1])
  assert bc.Cues().update(raw, NOW) == bc.OFF
  raw = plans(base())
  raw["carState"] = (NOW, b"\x00garbage")
  assert bc.Cues().update(raw, NOW) == bc.OFF


def test_boost_display_is_upstreams():
  """Our copy of upstream's BoostDisplay (onroad_conditional imports raylib, so it can't be imported here)."""
  src = Path(__file__).parents[5].joinpath("openpilot/starpilot/ui/onroad_conditional.py").read_text()
  theirs = src[src.index("class BoostDisplay:"):]
  theirs = theirs[:theirs.index("\n\n\n")]
  ours = Path(bc.__file__).read_text()
  ours = ours[ours.index("class BoostDisplay:"):]
  ours = ours[:ours.index("\n\n\n")]
  body = lambda s: s[s.index("  def __init__"):]  # noqa: E731
  assert body(theirs) == body(ours)


def test_starviewd_sends_the_cue():
  """10x a second from the relay loop into the params snapshot's \"i\" block, pushed at once when it changes."""
  src = Path(starviewd.__file__).read_text()
  assert "self.edge_tick(now)" in src
  assert "self.edge_cues = border_cues.Cues()" in src
  assert 'cues.update(getattr(self, "replay_raw", {}) if replaying else self.last_raw, now)' in src
  assert '"edge": getattr(self, "edge_cue", border_cues.NONE)' in src   # live_info, in the "i" block ...
  assert "**self.live_info()," in src
  assert "live = hub.live_info()" in src                               # a new cue goes out at once ...
  assert 'snap = dict(snap, i=dict(snap["i"], **live))' in src          # ... laid over the cached snapshot
  assert set(bc.SOURCES) <= set(starviewd.compat.BUILT["starpilotPlan"]) | {"longitudinalPlan", "carState", "carControl",
                                                                              "selfdriveState", "aolAxisState"}


class FakeParams:
  def __init__(self, path):
    self.path = path

  def get_param_path(self, key):
    assert key == bc.LAYOUT_KEY
    return str(self.path)


def test_border_width_for_the_tablets_frame(tmp_path):
  """Galaxy's onroad layout "Border width" goes to the tablet ("edgeW"); unset or odd values give the comma four's 80."""
  path = tmp_path / "OnroadCustomizations"
  params = FakeParams(path)
  assert bc.BorderWidth.read(params) == 80                      # no layout saved
  path.write_text('{"version": 4, "borderWidth": 60}')
  assert bc.BorderWidth.read(params) == 60
  for bad in ('{"borderWidth": 62}', '{"borderWidth": 120}', '{"borderWidth": "70"}', 'not json', '{}'):
    path.write_text(bad)
    assert bc.BorderWidth.read(params) == 80
  keeper = bc.BorderWidth()
  path.write_text('{"borderWidth": 100}')
  assert keeper.get(params, now=10.0) == 100
  path.write_text('{"borderWidth": 50}')
  assert keeper.get(params, now=12.0) == 100                    # read at most every 5 s
  assert keeper.get(params, now=15.1) == 50
  assert bc.width_for(object()) == 80


def test_border_animations_for_the_tablet(tmp_path):
  """Galaxy's Visuals "Reduce border animations" / "Turn off border animations" (Dec 22) go to the tablet ("edgeM"):
  "reduce", "off" (off wins, as in status_edge.draw), "" for full animations or anything unreadable."""
  path = tmp_path / "OnroadCustomizations"
  params = FakeParams(path)
  assert bc.BorderWidth.read_motion(params) == ""                # no layout saved
  for raw, motion in (('{"borderWidth": 60}', ""), ('{"reduceBorderAnimations": true}', "reduce"),
                      ('{"disableBorderAnimations": true}', "off"),
                      ('{"reduceBorderAnimations": true, "disableBorderAnimations": true}', "off"),
                      ('{"reduceBorderAnimations": "true"}', ""), ('{"disableBorderAnimations": 1}', ""),
                      ('not json', ""), ('[1, 2]', "")):
    path.write_text(raw)
    assert bc.BorderWidth.read_motion(params) == motion, raw
  keeper = bc.BorderWidth()
  path.write_text('{"borderWidth": 70, "reduceBorderAnimations": true}')
  assert keeper.motion_of(params, now=10.0) == "reduce"
  assert keeper.get(params, now=10.5) == 70                      # one read gives both
  path.write_text('{"disableBorderAnimations": true}')
  assert keeper.motion_of(params, now=12.0) == "reduce"          # read at most every 5 s
  assert keeper.motion_of(params, now=15.1) == "off"
  assert keeper.get(params, now=15.2) == 80
  assert bc.motion_for(object()) == ""
  # upstream's names for them: the Visuals rows, the saved layout and the border's own reading
  root = Path(__file__).parents[5] / "openpilot/starpilot/ui"
  owner = (root / "appearance_owner.py").read_text()
  assert '"ReduceBorderAnimations": ("reduceBorderAnimations"' in owner
  assert '"DisableBorderAnimations": ("disableBorderAnimations"' in owner
  edge = (root / "status_edge.py").read_text()
  assert 'animate = not (customization and customization.get("disableBorderAnimations"))' in edge
  assert 'elif customization and customization.get("reduceBorderAnimations"):' in edge


def test_starviewd_sends_the_border_width():
  src = Path(starviewd.__file__).read_text()
  assert "self.edge_width = border_cues.BorderWidth()" in src
  assert "edgeW=border_cues.width_for(self)" in src
  assert "edgeM=border_cues.motion_for(self)" in src
  # upstream's comma four border: its width setting and default (onroad_border.compact_border)
  upstream = Path(__file__).parents[5].joinpath("openpilot/starpilot/ui/onroad_border.py").read_text()
  assert 'round(7 * document.get("borderWidth", 80) / 100)' in upstream


# ------------------------------------------------------------------------------------------ the border's colour
def colour(raw, cues=None, now=NOW):
  cues = cues or bc.Cues()
  cues.update(raw, now)
  return cues.color


def car(raw, *, t=NOW, lat=True, long_active=True, enabled=None, state="enabled", gas=False, steering=False,
        experimental=True, alert="none", alert_type="", alert_status="normal", v_ego=20.0, v_cruise_kph=100.0,
        cruise_enabled=True):
  enabled = long_active if enabled is None else enabled

  def sd(s):
    s.experimentalMode = experimental
    s.enabled = enabled
    s.state = state
    s.alertSize = alert
    s.alertType = alert_type
    s.alertStatus = alert_status

  def cc(c):
    c.latActive = lat
    c.longActive = long_active
    c.enabled = enabled

  def cs(c):
    c.gasPressed = gas
    c.steeringPressed = steering
    c.vEgo = v_ego
    c.vCruise = v_cruise_kph
    c.cruiseState.enabled = cruise_enabled
  raw.update(selfdriveState=ev("selfdriveState", sd, t), carControl=ev("carControl", cc, t), carState=ev("carState", cs, t))
  return raw


def aol(raw, latched=True, t=NOW):
  def fill(a):
    a.desiredLateral = latched
    a.lateralActive = latched
  raw["aolAxisState"] = ev("aolAxisState", fill, t)
  return raw


def test_the_colours_are_upstreams():
  """The comma four's own colours (onroad.axis_status_color), read from upstream's source."""
  src = (Path(bc.__file__).parents[3] / "starpilot/ui/onroad.py").read_text()
  for name, (r, g, b) in bc.COLORS.items():
    assert f"rl.Color({r}, {g}, {b}, 255)" in src, name


def test_engaged_green_aol_teal_pedals_pink_off_dark():
  assert colour(car({})) == bc.rgb("engaged") == "167f40"
  assert colour(aol(car({}, long_active=False, enabled=False))) == bc.rgb("aol")
  assert colour(car({}, long_active=False, enabled=False)) == bc.rgb("aol")          # latch unknown counts as latched
  assert colour(aol(car({}, long_active=False, enabled=False), latched=False)) == bc.rgb("off")
  assert colour(car({}, lat=False)) == bc.rgb("long")
  assert colour(car({}, lat=False, long_active=False, enabled=False)) == bc.rgb("off")
  assert colour({}) == ""                                                             # car off / nothing fresh
  assert colour(car({}, t=NOW - 5)) == ""


def test_orange_only_while_it_shows_a_slowdown_not_for_end_to_end_itself():
  """2.97.0's tablet border was always orange with End to End on; the comma four's is orange only while slowing."""
  assert colour(plans(car({}), a_target=0.3)) == bc.rgb("engaged")
  assert colour(plans(car({}), a_target=-0.2, should_stop=True)) == bc.rgb("slow")
  assert colour(plans(car({}), a_target=-0.2, source="lead0")) == bc.rgb("slow")
  assert colour(plans(car({}), a_target=-0.5)) == bc.rgb("slow")                      # a plain slowdown, deep
  cues = bc.Cues()
  raw = plans(car({}), a_target=-0.35)
  assert colour(raw, cues, NOW) == bc.rgb("engaged")                                  # shallow: only once it lasts 0.75 s
  raw = plans(car({}, t=NOW + 0.8), a_target=-0.35, t=NOW + 0.8)
  assert colour(raw, cues, NOW + 0.8) == bc.rgb("slow")
  # coming down to a lower set speed is no slowdown, a speed limit ceiling is
  assert colour(plans(car({}, v_ego=30.0, v_cruise_kph=72.0), a_target=-0.5)) == bc.rgb("engaged")
  def ceiling(x):
    x.hasCeiling, x.effectiveCap = True, 25.0
  raw = plans(car({}, v_ego=30.0, v_cruise_kph=120.0), a_target=-0.2)
  raw["slcState"] = ev("slcState", ceiling)
  assert colour(raw) == bc.rgb("slow")                                                # held down by the limit: at once
  # AOL alone never shows the pedals' slowdown
  assert colour(plans(car({}, long_active=False, enabled=False), a_target=-0.5, should_stop=True)) == bc.rgb("aol")


def test_override_grey_but_not_the_first_moments_of_a_hand_over():
  assert colour(car({}, steering=True)) == bc.rgb("override")
  assert colour(car({}, gas=True, state="overriding")) == bc.rgb("override")
  cues = bc.Cues()
  assert colour(car({}, lat=False, long_active=False, enabled=False, gas=True), cues) == bc.rgb("off")
  # cruise engages with the gas already down: not the override grey while it stays down
  raw = car({}, t=NOW + 0.1, gas=True)
  assert colour(raw, cues, NOW + 0.1) == bc.rgb("engaged")
  raw = car({}, t=NOW + 0.2)
  assert colour(raw, cues, NOW + 0.2) == bc.rgb("engaged")
  raw = car({}, t=NOW + 0.3, gas=True)
  assert colour(raw, cues, NOW + 0.3) == bc.rgb("override")                        # pressed again later: grey


def test_traffic_mode_red_while_openpilot_drives_the_pedals():
  raw = slc(car({}), traffic=True)
  assert colour(raw) == bc.rgb("traffic")
  raw = slc(car({}, long_active=False, enabled=False), traffic=True)
  assert colour(raw) == bc.rgb("aol")


def test_alerts_dark_except_notices_and_aol_or_override_keep_theirs():
  assert colour(car({}, alert="small", alert_type="steerSaturated/warning")) == bc.rgb("off")
  assert colour(car({}, alert="small", alert_type="personalityChanged/warning")) == bc.rgb("engaged")
  assert colour(car({}, alert="small", alert_type="turnLeft/info")) == bc.rgb("engaged")
  raw = aol(car({}, long_active=False, enabled=False, alert="small", alert_type="steerSaturated/warning"))
  assert colour(raw) == bc.rgb("aol")                                              # AOL latched keeps its colour ...
  raw = aol(car({}, long_active=False, enabled=False, alert="full", alert_type="x"))
  assert colour(raw) == bc.rgb("off")                                              # ... not under a full-screen one
  raw = aol(car({}, long_active=False, enabled=False, alert="small", alert_type="x", alert_status="critical"))
  assert colour(raw) == bc.rgb("off")


def test_starviewd_sends_the_colour_and_follows_a_replay():
  src = Path(starviewd.__file__).read_text()
  assert '"edgeC": getattr(self, "edge_color", "")' in src
  assert 'self.edge_color = getattr(cues, "color", "")' in src
  assert "self.replay_raw[name] = (now, raw)" in src
  hub = object.__new__(starviewd.Hub)
  hub._edge_t = 0.0
  hub.started = True
  hub.last_raw = car({})
  hub.replay_raw = {}
  hub.replay = None
  hub.edge_cues = bc.Cues()
  hub.conf_state = type("C", (), {"update": lambda self, raw, now: ("", None)})()
  hub._wipers_t = NOW
  hub.ops = type("O", (), {"car_params": lambda self: None})()
  hub._edge_aol_sock = type("S", (), {"receive": lambda self, non_blocking=False: None})()
  hub.edge_tick(NOW)
  assert hub.edge_color == bc.rgb("engaged") and hub.live_info()["edgeC"] == "167f40"
  hub.replay = type("R", (), {"active": True})()
  hub.replay_raw = car({}, lat=False)
  hub.edge_tick(NOW + 0.2)
  assert hub.edge_color == bc.rgb("long")                                        # the recorded drive's, not the live one
