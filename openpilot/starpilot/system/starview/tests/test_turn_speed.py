"""Slower, sooner turns (patches 136, 140): below upstream's 14 mph at a route's right turn, no speeding up while the van is
still turning, and Finish turns beginning a little earlier. Off by default; only ever slower."""
import json
import math
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.starpilot.navigation import intent
from openpilot.starpilot.system.starview import turn_finish as tf
from openpilot.starpilot.system.starview import turn_speed as ts
from openpilot.starpilot.system.starview.tests.test_turn_finish import _l_route

OPENPILOT = Path(__file__).resolve().parents[4]
MPH = CV.MPH_TO_MS
NOW = 20_000_000_000
FRAME = 50_000_000
DEG = 1 / 111_195.


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, long=True):
  cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
  cp.openpilotLongitudinalControl = long
  return cp


def model(curve=0.0, ask=0.0, reach=30.):
  """A plan that turns `curve` (1/m, right +) from here on, at most 80 degrees of it."""
  s = [min(reach, 1.4 / abs(curve) if curve else reach) * (i / 32) ** 2 for i in range(33)]
  x = [math.sin(curve * d) / curve if curve else d for d in s]
  y = [(1 - math.cos(curve * d)) / curve if curve else 0. for d in s]
  zero = [0.] * 33
  return NS(position=NS(x=x, y=y, z=zero, t=[10. * (i / 32) ** 2 for i in range(33)]), action=NS(desiredCurvature=ask),
            velocity=NS(x=[5.] * 33, y=zero, z=zero, t=zero), orientationRate=NS(x=zero, y=zero, z=zero, t=zero),
            orientation=NS(x=zero, y=zero, z=zero, t=zero))


def make_sm(v_mph=12., dist=30., modifier="right", blinker="right", curve=0.0, ask=0.0, plan=0.0, now=NOW, maneuver="turn"):
  class SM(dict):
    pass
  turn = NS(maneuverType=maneuver, maneuverModifier=modifier, distanceMeters=dist)
  nav = NS(enabled=True, controlValid=True, status="guiding", sessionId="s", revision="r", frameMonoTime=now, startedMonoTime=10**10,
           locationMonoTime=now, instruction=turn, nextManeuver=NS(maneuverType="arrive", maneuverModifier="", distanceMeters=900.))
  nav.version = 2
  sm = SM(starpilotNavigation=NS(navigation=nav), deviceState=NS(started=True, startedMonoTime=10**10), modelV2=model(plan, ask),
          controlsState=NS(curvature=curve), carControl=NS(latActive=True, longActive=True),
          carState=NS(canValid=True, canTimeout=False, gearShifter="drive", vEgo=v_mph * MPH, standstill=False, leftBlinker=blinker == "left",
                      rightBlinker=blinker == "right", gasPressed=False, brakePressed=False))
  sm.valid = dict.fromkeys(sm, True)
  sm.alive = dict(sm.valid)
  sm.logMonoTime = dict.fromkeys(sm, now)
  return sm


def limiter(tmp_path, on=True, angle=None, modifier="right", cp=None, percent=50, events=None):
  on_path, route = tmp_path / "on", tmp_path / "route.json"
  if on:
    on_path.write_text("on\n")
  if angle is not None:
    route.write_text(json.dumps({"t": NOW, "dist": 30., "angle": angle, "type": "turn", "mod": modifier}))
  return ts.TurnSpeed(cp or _cp(), percent, on_path=str(on_path), route_path=str(route),
                      log_event=None if events is None else lambda name, **kw: events.append((name, kw)))


def target(limit, sm, navigation_target="upstream", v_cruise=40 * MPH, active=True, now=NOW):
  if navigation_target == "upstream":
    navigation_target = intent.cruise_ceiling(sm, limit.cp, now, v_cruise)
  out = limit.target(navigation_target, sm, v_cruise, active, now)
  return None if out is None else out / MPH


def test_the_corners_speed():
  assert [ts.corner_mph(a) for a in (90., -90., 75., 110., 160., 45.)] == pytest.approx([7.571, 7.571, 8., 7., 7., 12.], abs=.01)
  assert ts.corner_mph(60.) == pytest.approx(10.) and ts.corner_mph(44.) is None and ts.corner_mph(float("nan")) is None
  assert ts.curve_speed(.11) / MPH == pytest.approx(7.4, abs=.05) and ts.curve_speed(.07) / MPH == pytest.approx(9.3, abs=.05)
  assert ts.curve_speed(.2) == ts.MIN_SPEED and ts.curve_speed(.02) is None and ts.curve_speed(float("nan")) is None
  speeds = [ts.curve_speed(k / 1000) for k in range(30, 200)]
  assert all(a >= b for a, b in zip(speeds, speeds[1:], strict=False)) and speeds[0] / MPH < 14.2


def test_below_upstream_only_with_the_blinker(tmp_path):
  """The good and the bad corner: upstream is at 14 mph from 20 m on; ours goes to the corner's speed with the signal on."""
  limit = limiter(tmp_path, angle=89.6)
  upstream = target(limiter(tmp_path / "x", on=False), make_sm(dist=17.))
  assert upstream == pytest.approx(14.)
  assert target(limit, make_sm(dist=17.)) == pytest.approx(ts.corner_mph(89.6))
  assert target(limit, make_sm(dist=17., blinker="")) == pytest.approx(12.)      # not signalled (not in a turning lane)
  assert target(limit, make_sm(dist=17., blinker="left")) == pytest.approx(12.)  # the other way
  # the way there: never more than upstream's, reaching 12 where the blinker comes on, at ~30 m
  assert target(limit, make_sm(dist=30., blinker="")) == pytest.approx(12.) and target(limit, make_sm(dist=40., blinker="")) > 13.
  for dist in range(5, 150, 5):
    for blinker in ("", "right"):
      ours = target(limit, make_sm(dist=float(dist), blinker=blinker))
      assert ours <= target(limiter(tmp_path / "x", on=False), make_sm(dist=float(dist), blinker=blinker)) + 1e-9
  gap = target(limit, make_sm(dist=30., blinker="")) - target(limit, make_sm(dist=30., blinker="right"))
  assert 0. <= gap < .5                                                           # no step when the blinker comes on


def test_a_left_turn_is_left_to_upstream_on_the_way_in(tmp_path):
  """Slower than that the van cut the corner: three left turns ended on the wrong side of the new street (patch 140)."""
  for modifier in ("left", "sharpLeft"):
    limit, upstream = limiter(tmp_path, angle=-90., modifier=modifier), limiter(tmp_path / "x", on=False)
    for dist in range(3, 150, 7):
      for blinker in ("", "left"):
        sm = make_sm(dist=float(dist), modifier=modifier, blinker=blinker)
        assert target(limit, sm) == target(upstream, sm)


def test_the_corners_angle(tmp_path):
  assert target(limiter(tmp_path, angle=60.), make_sm(dist=10.)) == pytest.approx(10.)
  assert target(limiter(tmp_path, angle=30.), make_sm(dist=10.)) == pytest.approx(14.)        # a bend: upstream's
  assert target(limiter(tmp_path / "none"), make_sm(dist=10.)) == pytest.approx(ts.corner_mph(ts.NORMAL_ANGLE))    # not known
  assert target(limiter(tmp_path / "none"), make_sm(dist=5., modifier="sharpRight")) == pytest.approx(7.)
  assert target(limiter(tmp_path, angle=-30., modifier="left"), make_sm(dist=10.)) == pytest.approx(ts.corner_mph(ts.NORMAL_ANGLE))  # another turn's
  for maneuver, modifier in (("arrive", ""), ("turn", "slightRight"), ("off ramp", "right"), ("roundabout", "right"), ("turn", "uturn")):
    sm = make_sm(dist=10., maneuver=maneuver, modifier=modifier)
    assert target(limiter(tmp_path, angle=90.), sm) == target(limiter(tmp_path / "x", on=False), sm)


@pytest.fixture(autouse=True)
def _folders(tmp_path):
  for name in ("x", "none"):
    (tmp_path / name).mkdir()


def drive(limit, frames, sm_of, start=NOW):
  out = []
  for i in range(frames):
    now = start + i * FRAME
    out.append(target(limit, sm_of(i, now), now=now))
  return out


def test_no_speeding_up_while_the_van_still_turns(tmp_path):
  """The pole turn: the route moves on 32 degrees into the corner; upstream's limit is gone, ours holds until the van is
  around."""
  limit = limiter(tmp_path, angle=89.6)
  gone = lambda i, now: make_sm(v_mph=8.2, dist=400., modifier="left", curve=.09, ask=.11, plan=.13, now=now)
  held = drive(limit, 60, gone)
  assert intent.cruise_ceiling(gone(0, NOW), limit.cp, NOW, 40 * MPH) is None
  assert all(6. <= s <= 7. for s in held[10:])
  # the model eases for a moment: let go slowly, not at once
  eased = drive(limit, 10, lambda i, now: make_sm(v_mph=8., dist=400., modifier="left", curve=.09, ask=.05, plan=.05, now=now), NOW + 60 * FRAME)
  assert max(eased) < 7.5
  # out of the turn: free again within ~3 s, without the blinker too
  out = drive(limit, 80, lambda i, now: make_sm(v_mph=10., dist=400., modifier="left", blinker="", now=now), NOW + 70 * FRAME)
  assert out[0] < 8. and out[-1] is None


def test_while_upstream_drives_the_turn_it_only_holds_the_speed(tmp_path):
  """Experimental Navigation with a destination (nav_drive.py, patch 152): nothing on the way in, no slowing in the turn, no
  speeding up before the van is around."""
  limit = limiter(tmp_path, angle=90.)
  limit.way_in = False
  for dist in (60., 30., 17., 5.):
    assert limit.target(6.25, make_sm(dist=dist), 20., True, NOW) == 6.25 and limit.target(None, make_sm(dist=dist), 20., True, NOW) is None
  turning = lambda v: lambda i, now: make_sm(v_mph=v, dist=400., modifier="left", curve=.1, ask=.1, plan=.1, now=now)      # noqa: E731
  held = drive(limit, 20, turning(11.))
  assert held[-1] == pytest.approx(11.)                          # fast into it: not slowed (7.8 would be this turn's speed)
  assert drive(limit, 20, turning(12.), NOW + 20 * FRAME)[-1] == pytest.approx(11.)
  assert drive(limit, 20, turning(5.), NOW + 40 * FRAME)[-1] == pytest.approx(7.75, abs=.1)     # slow into it: up to that
  assert drive(limit, 20, turning(9.), NOW + 60 * FRAME)[-1] == pytest.approx(7.75, abs=.1)
  out = drive(limit, 80, lambda i, now: make_sm(v_mph=7.5, dist=400., modifier="left", blinker="", now=now), NOW + 80 * FRAME)
  assert out[0] < 8.5 and out[-1] is None and limit.slowest is None                             # around: free, and a new turn starts anew


def test_a_wide_turn_is_faster_and_a_road_curve_or_lane_change_is_left_alone(tmp_path):
  far = dict(dist=2000., modifier="left")
  assert drive(limiter(tmp_path), 20, lambda i, now: make_sm(v_mph=12., curve=.05, ask=.05, plan=.05, now=now, **far))[-1] == pytest.approx(11., abs=.1)
  assert drive(limiter(tmp_path), 20, lambda i, now: make_sm(v_mph=12., curve=.02, ask=.025, plan=.02, now=now, **far))[-1] is None
  assert drive(limiter(tmp_path), 20, lambda i, now: make_sm(v_mph=12., blinker="", curve=.08, ask=.08, plan=.08, now=now, **far))[-1] is None
  assert drive(limiter(tmp_path), 20, lambda i, now: make_sm(v_mph=26., curve=.05, ask=.05, plan=.05, now=now, **far))[-1] is None
  assert drive(limiter(tmp_path), 20, lambda i, now: make_sm(v_mph=12., blinker="left", curve=.08, ask=.08, plan=.08, now=now, **far))[-1] is None
  # the plan ahead turns: slower before the wheel does, a left turn less (patch 140)
  for side, blinker, speed in ((1, "right", 7.75), (-1, "left", 10.)):
    assert drive(limiter(tmp_path), 20, lambda i, now, s=side, b=blinker: make_sm(v_mph=12., blinker=b, plan=.1 * s, now=now, **far))[-1] == pytest.approx(speed, abs=.3)


def test_only_ever_slower_and_never_under_six(tmp_path):
  limit = limiter(tmp_path, angle=120.)
  for upstream in (None, 4., 10.):
    for curve in (0., .05, .3, 5., float("nan"), float("inf")):
      out = limit.target(upstream, make_sm(dist=5., curve=curve, plan=.15), 20., True, NOW)
      assert out is not None and out >= min(ts.MIN_SPEED, upstream or 99.) - 1e-9 and (upstream is None or out <= upstream)
  assert limit.target(None, make_sm(dist=5.), 2., True, NOW) is None              # the set speed is lower already


@pytest.mark.parametrize("change", ["off", "gas", "brake", "not on the pedals", "not eligible", "no can", "stock long", "another car"])
def test_nothing_when_it_shouldnt(tmp_path, change):
  sm = make_sm(dist=10., curve=.1, plan=.1)
  cp = _cp(long=change != "stock long") if change != "another car" else _cp(CAR.TOYOTA_RAV4_PRIME)
  limit = limiter(tmp_path, on=change != "off", angle=90., cp=cp)
  if change == "gas":
    sm["carState"].gasPressed = True
  elif change == "brake":
    sm["carState"].brakePressed = True
  elif change == "not on the pedals":
    sm["carControl"].longActive = False
  elif change == "no can":
    sm["carState"].canValid = False
  for i in range(5):
    assert limit.target(6.25, sm, 20., change != "not eligible", NOW + i) == 6.25 and limit.target(None, sm, 20., change != "not eligible", NOW + i) is None


def test_bad_data_leaves_upstreams(tmp_path):
  limit = limiter(tmp_path, angle=90.)
  for key in ("carState", "carControl", "modelV2", "controlsState"):
    sm = make_sm(dist=10.)
    del sm[key]
    assert limit.target(6.25, sm, 20., True, NOW) == 6.25
  sm = make_sm(dist=10., now=NOW - 5 * 10**9)                                       # an old route: only the curve part
  assert limit.target(None, sm, 20., True, NOW) is None
  (tmp_path / "route.json").write_text("{")
  assert target(limiter(tmp_path), make_sm(dist=10.)) == pytest.approx(ts.corner_mph(ts.NORMAL_ANGLE))


def test_the_switch_takes_effect_within_a_second_and_it_is_logged(tmp_path):
  events = []
  limit = limiter(tmp_path, on=False, angle=90., events=events)
  assert target(limit, make_sm(dist=10.)) == pytest.approx(14.)
  (tmp_path / "on").write_text("on\n")
  assert target(limit, make_sm(dist=10., now=NOW + 10**9), now=NOW + 10**9) < 8.
  target(limit, make_sm(dist=10., now=NOW + 10**9), now=NOW + 10**9 + 1)
  sm = make_sm(dist=10.)
  sm["carState"].gasPressed = True
  target(limit, sm, now=NOW + 10**9 + 2)
  assert [(name, kw["what"], kw["why"]) for name, kw in events] == [("starview.turn_speed", "start", "corner"), ("starview.turn_speed", "end", "corner")]


def test_the_route_side_writes_the_angle_for_this_switch_too(tmp_path):
  path, early = str(tmp_path / "turn.json"), tmp_path / "early"
  route = _l_route(90.)
  progress = route.progress((0., 200 * DEG), 8.)
  tf._writer.__init__()
  kw = dict(path=path, on_path=str(tmp_path / "no"), early_path=str(early))
  tf.route_turn(route, progress, 10**9, **kw)
  assert not Path(path).exists()
  early.write_text("on\n")
  tf.route_turn(route, progress, 10**9, **kw)
  assert tf.read_route_angle(10**9, path) == (pytest.approx(90., abs=1.), "right")
  assert tf.read_route_angle(10**9 + tf.ROUTE_FRESH_NS + 1, path) is None and tf.read_route_angle(10**9, path + "x") is None


# --- Finish turns beginning earlier ---

def _finish(tmp_path, early=True, corner=16., angle=90.):
  paths = {name: tmp_path / name for name in ("finish_on", "early_on", "route")}
  paths["finish_on"].write_text("on\n")
  if early:
    paths["early_on"].write_text("on\n")
  clock, events = [NOW], []
  fin = tf.TurnFinish(_cp().as_reader(), live=False, on_path=str(paths["finish_on"]), early_path=str(paths["early_on"]), route_path=str(paths["route"]),
                      log_event=lambda name, **kw: events.append(kw), clock=lambda: clock[0])

  def step(ask, plan, v=4., wheel=0., desire=log.Desire.turnRight, dist=corner):
    clock[0] += FRAME
    if dist is not None:
      paths["route"].write_text(json.dumps({"t": clock[0], "dist": dist, "angle": angle, "type": "turn", "mod": "right" if angle > 0 else "left"}))
    m = model(plan, ask)
    sm = {"carState": NS(steeringAngleDeg=wheel, steeringPressed=False, canValid=True, canTimeout=False, gearShifter="drive"),
          "carControl": NS(latActive=True), "controlsState": NS(curvature=ask)}
    fin.update(m, v, desire, sm)
    return m.action.desiredCurvature
  return fin, step, events


def test_the_turn_begins_earlier_at_a_routes_corner(tmp_path):
  fin, step, events = _finish(tmp_path)
  asks = [step(.02, .07) for _ in range(20)]
  assert asks[0] == .02 and asks[-1] == pytest.approx(tf.EARLY_SCALE * .07, rel=.05) and not fin.turned_in
  assert [e["what"] for e in events] == ["start", "early", "hold"] and events[1]["corner_m"] <= tf.EARLY_M
  assert step(.02, .07, wheel=-95.) == pytest.approx(tf.PLAN_SCALE * .07, rel=.05) and fin.turned_in   # really in it: as before


@pytest.mark.parametrize("case", ["switch off", "too far", "plan straight", "model steers straight", "no route"])
def test_not_begun_early(tmp_path, case):
  fin, step, _ = _finish(tmp_path, early=case != "switch off", corner=22. if case == "too far" else 16.)
  ask, plan = .005 if case == "model steers straight" else .02, .02 if case == "plan straight" else .07
  dist = None if case == "no route" else (22. if case == "too far" else 16.)
  assert all(step(ask, plan, v=.5, dist=dist) == ask for _ in range(30)) and not fin.begun


def test_close_to_the_corner_the_plan_alone_is_enough(tmp_path):
  """Dec 29, 0:33 am, the right turn it missed: the plan turned from 12 m on, the model's ask only from 8.7 m on (patch 140)."""
  _, step, _ = _finish(tmp_path, corner=11.5)
  assert [step(.002, .035, v=.5, dist=11.5) for _ in range(20)][-1] == pytest.approx(tf.EARLY_SCALE * .035, rel=.05)
  for ask, plan, dist in ((.002, .035, 14.), (.002, .015, 11.5), (-.01, .035, 11.5)):       # farther, a plan too straight, the ask the other way
    fin, step, _ = _finish(tmp_path, corner=dist)
    assert all(step(ask, plan, v=.5, dist=dist) == ask for _ in range(30)) and not fin.begun


def test_a_left_turn_never_begins_early(tmp_path):
  fin, step, _ = _finish(tmp_path, angle=-90.)
  assert all(step(-.02, -.07, v=.5, desire=log.Desire.turnLeft, dist=12.) == -.02 for _ in range(30)) and not fin.begun


def test_an_early_start_the_plan_leaves_adds_nothing_and_ends(tmp_path):
  """Dec 17, 20:51: the model turned before the corner, then its plan went straight. Nothing may keep it turning."""
  fin, step, events = _finish(tmp_path)
  for _ in range(15):
    step(.02, .07)
  assert fin.begun
  later = [step(.0, .0) for _ in range(20)]
  assert later[-1] == pytest.approx(0., abs=1e-3) and all(b <= a + 1e-9 for a, b in zip(later, later[1:], strict=False)) and later[12] < .003
  for _ in range(45):
    step(.0, .0, desire=log.Desire.none)
  assert events[-1]["what"] == "end" and events[-1]["why"] == "no turn"


# --- in the real planner (needs its compiled solver: on the comma, or an x86 build of it) ---

def test_the_real_planner_takes_the_pole_corner_slowly(tmp_path, monkeypatch):
  planner_module = pytest.importorskip("openpilot.selfdrive.controls.lib.longitudinal_planner", exc_type=(ImportError, OSError))
  from openpilot.cereal import messaging
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import DRIVE, Frame
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import NOW as FRAME_NOW
  from openpilot.starpilot.navigation.wire import navigation_envelope
  monkeypatch.setattr(tf, "ROUTE_FILE", str(tmp_path / "route.json"))

  def run(on):
    monkeypatch.setattr(ts, "ON_FILE", str(tmp_path / ("on" if on else "off")))
    (tmp_path / "on").write_text("on\n")
    cp = _cp()
    v, travelled, planner, speeds = 11 * MPH, 0., planner_module.LongitudinalPlanner(cp, init_v=11 * MPH), {}
    for tick in range(500):
      now = FRAME_NOW + tick * FRAME
      dist, turned = 40. - travelled, 0. if travelled < 30. else min((travelled - 30.) / 14., 1.)
      curve = .11 if 0. < turned < 1. else 0.
      frame = Frame()
      cs = frame["carState"]
      cs.vEgo, cs.gearShifter, cs.vCruise, cs.rightBlinker = v, "drive", 48., dist < 32. and turned < 1.
      frame["controlsState"].curvature = curve
      frame["modelV2"].action.desiredCurvature = curve
      frame["modelV2"].action.desiredAcceleration = .8                      # End to End would speed up through the turn
      frame.logMonoTime = dict.fromkeys(frame, now)
      ahead = {"maneuverType": "turn", "maneuverModifier": "right", "distanceMeters": dist} if dist > 0 else \
              {"maneuverType": "turn", "maneuverModifier": "left", "distanceMeters": 400. + dist}
      nav = messaging.new_message("starpilotNavigation")
      nav.starpilotNavigation = navigation_envelope({"enabled": True, "controlValid": True, "status": "guiding", "sessionId": "s", "revision": "r",
                                                     "frameMonoTime": now, "startedMonoTime": DRIVE, "locationMonoTime": now, "instruction": ahead})
      frame["starpilotNavigation"] = nav.starpilotNavigation
      frame.logMonoTime["starpilotNavigation"] = now
      frame.valid["starpilotNavigation"] = frame.alive["starpilotNavigation"] = True
      planner.update(frame, now_ns=now)
      assert planner.output_a_target >= -1.3 or not on                        # gentle, as upstream's own
      v = float(max(v + planner.output_a_target * .05, 0.))
      travelled += v * .05
      speeds.setdefault("in" if curve else "before" if turned == 0. else "after", []).append(v / MPH)
      if travelled > 75.:
        break
    return speeds

  without, with_it = run(False), run(True)
  assert min(without["in"]) > 10. and max(without["in"]) > 12.                  # upstream: through the corner at 11 - 14
  assert max(with_it["in"]) < 9. and min(with_it["in"]) > 6.
  assert with_it["after"][-1] > with_it["in"][-1] + 3.                          # and off it goes once it is around


# --- Galaxy's row and the hooks ---

class Owner:
  def __init__(self, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, long=True):
    self.cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
    self.cp.openpilotLongitudinalControl = long
    self.cp.secOcRequired, self.cp.secOcKeyAvailable = True, True

  def vehicle_params(self):
    return self.cp.as_reader()

  def vehicle_fingerprint(self):
    return str(self.cp.carFingerprint)

  def authority(self, group):
    return group in ("preferences", "torque")


def test_galaxys_row(tmp_path, monkeypatch):
  monkeypatch.setattr(ts, "ON_FILE", str(tmp_path / "on"))
  owner = Owner()
  (row,) = ts.rows(owner, True)
  assert (row.key, row.label, row.value, row.default_value, row.available, row.choices) == ("starview:turn_speed", ts.LABEL, "Off", "Off", True, ("Off", "On"))
  request = lambda row, value, **kw: NS(**({"key": row.key, "value": value, "expected": row.source, "vehicle_fingerprint": owner.vehicle_fingerprint(),
                                            "capability": row.capability, "related_source": None, "dependencies": (), "display_unit": "", "direction": 0} | kw))
  assert ts.apply(owner, request(row, "On")) and ts.switched_on()
  (row,) = ts.rows(owner, True)
  assert row.value == "On" and not ts.apply(owner, request(row, "Off", expected=b"0")) and ts.switched_on()
  assert ts.apply(owner, request(row, "Off")) and not ts.switched_on()
  assert ts.rows(Owner(CAR.TOYOTA_RAV4_PRIME), True) == () and ts.rows(Owner(long=False), True) == ()


def test_the_hooks_are_in_place():
  planner = (OPENPILOT / "selfdrive/controls/lib/longitudinal_planner.py").read_text()
  assert "from openpilot.starpilot.system.starview.turn_speed import TurnSpeed  # fork" in planner
  assert "    self.starview_turn_speed = TurnSpeed(CP, navigation_slowdown_percent, log_event=cloudlog.event)  # fork\n" in planner
  # part of upstream's navigation target: right after it, before it lowers the set speed
  assert ("                         if profile_eligible else None)\n" +
          "    self.starview_turn_helpers.update(sm, sample_now_ns)  # fork: rests while Experimental Navigation drives a route\n" +
          "    navigation_target = self.starview_turn_speed.target(navigation_target, sm, v_cruise, profile_eligible, sample_now_ns)  # fork: slower turns\n" +
          "    if navigation_target is not None:\n      v_cruise = min(v_cruise, navigation_target)\n") in planner
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "      rows.extend(turn_speed.rows(self, configurable))  # fork\n" in owner
  assert '    if key == "starview:turn_speed":  # fork' in owner and "      return turn_speed.apply(self, request)  # fork\n" in owner
  # upstream's numbers this stands on
  assert intent.TARGET_MPH["right"] == intent.TARGET_MPH["left"] == 14. and intent.NAVIGATION_BRAKE_MAGNITUDE == 1.
