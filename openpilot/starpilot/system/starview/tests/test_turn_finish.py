"""Finish turns (patches 109, 114): in a turn (a route turn or one signalled without a route), the curve the van was following is a floor for the model's curve
until the van has turned as far as the route's corner, so the model straightening early doesn't leave the turn half
done. Off by default; route turns only."""
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.starpilot.navigation.route_engine import NavigationRoute
from openpilot.starpilot.system.starview import turn_finish as tf

OPENPILOT = Path(__file__).resolve().parents[4]
NONE, LEFT, RIGHT = log.Desire.none, log.Desire.turnLeft, log.Desire.turnRight
DEG = 1 / 111_195.            # degrees of latitude per metre
WHEEL_PER_CURVE = -math.degrees(3.06 * 17.8)   # the Sienna's wheel for a curve (curve right +, wheel left +)


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  return interfaces[fingerprint].get_non_essential_params(fingerprint).as_reader()


# --- the corner's angle from the route ---

def _l_route(turn_deg: float, leg=300.):
  """A route north `leg` metres, then `turn_deg` to the right (negative: left) for `leg` metres."""
  a = math.radians(turn_deg)
  corner = (0., leg * DEG)
  end = (corner[0] + math.sin(a) * leg * DEG, corner[1] + math.cos(a) * leg * DEG)
  modifier = "right" if turn_deg > 0 else "left"
  steps = [{"distance": leg, "duration": leg / 5, "maneuver": {"type": "depart"},
            "bannerInstructions": [{"primary": {"text": "Next St", "type": "turn", "modifier": modifier}}]},
           {"distance": leg, "duration": leg / 5, "maneuver": {"type": "turn", "modifier": modifier},
            "bannerInstructions": [{"primary": {"text": "Destination", "type": "arrive"}}]},
           {"distance": 0., "duration": 0., "maneuver": {"type": "arrive"}}]
  return NavigationRoute({"distance": 2 * leg, "duration": 2 * leg / 5, "legs": [{"steps": steps}],
                          "geometry": {"coordinates": [[0., 0.], list(corner), list(end)]}})


def test_the_corners_angle_from_the_route_line():
  for turn in (90., -90., 45., -120., 160.):
    route = _l_route(turn)
    assert tf.corner_angle(route.points, route.cumulative, 300.) == pytest.approx(turn, abs=1.)
  route = _l_route(90.)
  assert tf.corner_angle(route.points, route.cumulative, 20.) is None          # too near the start
  assert tf.corner_angle(route.points, route.cumulative, 590.) is None         # ... or the end
  assert tf.corner_angle(route.points, route.cumulative, 100.) == pytest.approx(0., abs=.5)   # a straight bit


def test_the_navigation_side_writes_the_instructions_corner(tmp_path):
  """Through the real route and its progress: 200 m before a right turn, then 30 m before it."""
  path, on = str(tmp_path / "route_turn.json"), tmp_path / "on"
  route = _l_route(90.)
  tf._writer.__init__()
  progress = route.progress((0., 100 * DEG), 8.)
  tf.route_turn(route, progress, 10**9, path=path, on_path=str(on))
  assert not Path(path).exists()                                       # switched off: nothing written
  on.write_text("on\n")
  tf.route_turn(route, progress, 10**9, path=path, on_path=str(on))
  value = json.loads(Path(path).read_text())
  assert value["mod"] == "right" and value["dist"] == pytest.approx(200., abs=2.) and value["angle"] == pytest.approx(90., abs=1.)
  tf.route_turn(route, route.progress((0., 270 * DEG), 8.), 10**9 + 10**8, path=path, on_path=str(on))
  assert json.loads(Path(path).read_text())["t"] == 10**9                # at most 5 writes a second
  tf.route_turn(route, route.progress((0., 270 * DEG), 8.), 2 * 10**9, path=path, on_path=str(on))
  value = json.loads(Path(path).read_text())
  assert value["dist"] == pytest.approx(30., abs=2.) and value["angle"] == pytest.approx(90., abs=1.)
  assert tf.read_route_turn(2 * 10**9, path) == pytest.approx((90., 30.), abs=1.)
  tf.route_turn(None, progress, 3 * 10**9, path=path, on_path=str(on))  # no route: nothing new, never raises
  tf.route_turn(route, SimpleNamespace(instruction={}), 4 * 10**9, path=path, on_path=str(on))


def _route_file(tmp_path, angle=-90., dist=20., mod="left", t=0, name="route_turn.json"):
  path = tmp_path / name
  path.write_text(json.dumps({"t": t, "dist": dist, "angle": angle, "type": "turn", "mod": mod}))
  return str(path)


def test_which_route_turns_count(tmp_path):
  now = 10**9
  assert tf.read_route_turn(now, _route_file(tmp_path, t=now)) == (-90., 20.)
  assert tf.read_route_turn(now, _route_file(tmp_path, t=now - 4 * 10**9)) is None        # older than 3 s
  assert tf.read_route_turn(now, _route_file(tmp_path, t=now, dist=200.)) is None         # the corner too far
  assert tf.read_route_turn(now, _route_file(tmp_path, t=now, mod="slightLeft")) is None  # not a turn
  assert tf.read_route_turn(now, _route_file(tmp_path, t=now, angle=-30.)) is None        # too slight
  assert tf.read_route_turn(now, _route_file(tmp_path, t=now, angle=None)) is None
  assert tf.read_route_turn(now, str(tmp_path / "missing.json")) is None


# --- modeld's side: a van following the curve ---

class Van:
  """At 4 m/s; the curve follows the asked one with a 0.25 s lag (the wheel and the EPS); controlsd's curvature is the
  van's; turned = degrees toward the turn."""
  def __init__(self, side, v=4.0):
    self.side, self.v, self.k, self.turned = side, v, 0.0, 0.0
    self.pressed = self.brake = False

  def sm(self):
    cs = car.CarState.new_message(vEgo=self.v, steeringAngleDeg=self.k * WHEEL_PER_CURVE, canValid=True,
                                  gearShifter="drive", steeringPressed=self.pressed, brakePressed=self.brake)
    return {"carState": cs, "carControl": car.CarControl.new_message(latActive=True),
            "controlsState": log.ControlsState.new_message(curvature=self.k)}

  def step(self, asked):
    self.k += (asked - self.k) * tf.DT / 0.25
    self.turned += math.degrees(self.k * self.side * self.v * tf.DT)


def model_ask(van, phase, *, lets_go_at=52., finish_at=78.):
  """The model's curve toward the turn: straight for 2 s, into the turn (0.083 / m, a 12 m radius), and either letting
  go at `lets_go_at` degrees (straight within 0.7 s, as at 18:46) or keeping it to `finish_at` and then straightening
  over 0.8 s."""
  if phase["t"] < 2.0:
    return 0.0
  if phase.get("let_go") is None and van.turned >= lets_go_at:
    phase["let_go"] = phase["t"]
  if phase.get("finish") is None and van.turned >= finish_at:
    phase["finish"] = phase["t"]
  ask = min(0.083, 0.083 * (phase["t"] - 2.0))
  if phase.get("let_go") is not None:
    ask = max(0.0, 0.083 - 0.126 * (phase["t"] - phase["let_go"]))
  if phase.get("finish") is not None:
    ask = max(0.0, 0.083 - 0.104 * (phase["t"] - phase["finish"]))
  return ask


def drive(tmp_path, *, on=True, side=-1.0, desire=LEFT, angle=-90., lets_go_at=52., finish_at=78., seconds=10.,
          route=True, cp=None, events=None, during=None):
  clock = [10**9]
  on_path = tmp_path / "turn_finish_on"
  if on:
    on_path.write_text("on\n")
  elif on_path.exists():
    on_path.unlink()
  route_path = _route_file(tmp_path, angle=angle, t=clock[0]) if route else str(tmp_path / "none.json")
  finish = tf.TurnFinish(cp or _cp(), live=False, on_path=str(on_path), route_path=route_path,
                         log_event=(lambda name, **kw: events.append((name, kw))) if events is not None else None,
                         clock=lambda: clock[0])
  van = Van(side)
  phase = {"t": 0.0}
  while phase["t"] < seconds:
    if during is not None:
      during(phase["t"], van)
    ask = model_ask(van, phase, lets_go_at=lets_go_at, finish_at=finish_at)
    action = log.ModelDataV2.Action.new_message(desiredCurvature=side * ask)
    finish.update(action, van.v, desire if ask > 0 or phase["t"] < 2.0 else NONE, van.sm())
    van.step(action.desiredCurvature)
    clock[0] += int(tf.DT * 1e9)
    phase["t"] += tf.DT
  return finish, van


def test_a_turn_the_model_lets_go_of_is_finished(tmp_path):
  """The 18:46 shape: the model lets go 52 degrees into a 90-degree left turn. Alone the van ends ~25 degrees short;
  with the floor it ends within a few degrees of the corner, and not past it."""
  _, alone = drive(tmp_path, on=False)
  finish, van = drive(tmp_path)
  assert alone.turned < 72
  assert 84 <= van.turned <= 95 and finish.lifts > 0 and not finish.side          # done and let go
  _, van = drive(tmp_path, side=1.0, desire=RIGHT, angle=90.)                      # the same to the right
  assert 84 <= van.turned <= 95


def test_a_turn_the_model_finishes_is_left_alone(tmp_path):
  _, alone = drive(tmp_path, on=False, lets_go_at=999.)
  finish, van = drive(tmp_path, lets_go_at=999.)
  assert finish.lifts <= 2 and van.turned == pytest.approx(alone.turned, abs=1.)


def test_the_corners_own_angle_decides(tmp_path):
  """A 70-degree corner: held to 55, fading out by 65 - the van ends near 70, not at 90."""
  _, van = drive(tmp_path, angle=-70., lets_go_at=40., finish_at=60.)
  assert 64 <= van.turned <= 76


def test_nothing_with_the_switch_off_or_on_another_car(tmp_path):
  for kw in ({"on": False}, {"cp": _cp(CAR.TOYOTA_RAV4_PRIME)}):
    finish, van = drive(tmp_path, **kw)
    assert finish.lifts == 0 and van.turned < 72


def test_a_turn_without_a_route_is_finished_to_most_corners_angle(tmp_path):
  """Patch 114: no route (or the route's corner on the other side - the driver turning elsewhere): the corner is taken
  as 85 degrees - held in full to 70, gone by 80, the model's own straightening finishes it."""
  for kw in ({"route": False}, {"angle": 90.}):              # no route; the route's corner to the right, the turn left
    _, alone = drive(tmp_path, on=False, **kw)
    finish, van = drive(tmp_path, **kw)
    assert alone.turned < 72
    assert 80 <= van.turned <= 92 and finish.lifts > 0 and not finish.side


def test_the_right_turn_behind_a_car_the_model_unwound(tmp_path):
  """Dec 17, 12:33 in miniature: a right turn signalled without a route, crawling at 1 - 2 m/s behind a car; the model
  let go about 35 degrees in (the wheel back from 110 to 45 degrees). With the floor the van keeps turning to ~80."""
  def crawl(t, van):
    van.v = 1.5
  _, alone = drive(tmp_path, on=False, side=1.0, desire=RIGHT, route=False, lets_go_at=35., seconds=25., during=crawl)
  finish, van = drive(tmp_path, side=1.0, desire=RIGHT, route=False, lets_go_at=35., seconds=25., during=crawl)
  assert alone.turned < 55
  assert 78 <= van.turned <= 92 and finish.lifts > 0


def test_the_driver_ends_it(tmp_path):
  def steer(t, van):
    van.pressed = 4.0 <= t
  finish, van = drive(tmp_path, during=steer, events=(events := []))
  assert not finish.side and van.turned < 72
  assert [kw["why"] for _, kw in events if kw["what"] == "end"] == ["driver steering"]

  def brake(t, van):
    van.brake = 4.0 <= t
  finish, van = drive(tmp_path, during=brake)
  assert not finish.side and van.turned < 72


def test_never_starts_in_the_middle_of_a_turn(tmp_path):
  """A turn desire that comes with the wheel already turned (a stop in the middle of a turn) starts nothing: counting
  from there would hold the curve a whole corner too long."""
  on = tmp_path / "on"
  on.write_text("on\n")
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                         clock=lambda: 10**9)
  van = Van(-1.0)
  van.k = -0.03                                                   # about 90 degrees of wheel to the left
  finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=-0.05), 4.0, LEFT, van.sm())
  assert not finish.side
  van.k = 0.0
  finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=-0.05), 4.0, LEFT, van.sm())
  assert finish.side == -1.0 and finish.target == 90.


def test_a_desire_that_never_turns_ends_it_and_a_turn_done_rests_5_s(tmp_path):
  clock = [10**9]
  on = tmp_path / "on"
  on.write_text("on\n")
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                         clock=lambda: clock[0])
  van = Van(-1.0)
  for i in range(80):                                             # 1 s with the desire, 3 s without, never turning
    finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=0.0), 4.0, LEFT if i < 20 else NONE, van.sm())
    clock[0] += int(tf.DT * 1e9)
  assert not finish.side and finish.lifts == 0
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                         clock=lambda: clock[0])
  van = Van(-1.0)
  finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=-0.05), 4.0, LEFT, van.sm())
  finish.heading = 30.
  finish._end("done")
  clock[0] += 10**9
  finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=-0.05), 4.0, LEFT, van.sm())
  assert not finish.side                                          # within 5 s
  clock[0] += 5 * 10**9
  Path(finish.route_path).write_text(json.dumps({"t": clock[0], "dist": 20., "angle": -90., "mod": "left"}))
  finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=-0.05), 4.0, LEFT, van.sm())
  assert finish.side == -1.0


def test_ends_on_other_desires_speed_and_steering_off(tmp_path):
  def run(change):
    on = tmp_path / "on"
    on.write_text("on\n")
    finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                           clock=lambda: 10**9)
    van = Van(-1.0)
    finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=-0.05), 4.0, LEFT, van.sm())
    assert finish.side
    sm, desire, v = change(van.sm())
    finish.update(log.ModelDataV2.Action.new_message(desiredCurvature=-0.05), v, desire, sm)
    return finish.side
  assert not run(lambda sm: (sm, log.Desire.laneChangeLeft, 4.0))
  assert not run(lambda sm: (sm, LEFT, 21 * 0.44704))
  assert not run(lambda sm: ({**sm, "carControl": car.CarControl.new_message(latActive=False)}, LEFT, 4.0))
  assert run(lambda sm: (sm, NONE, 4.0))                          # the desire ending alone doesn't end a turn


def test_a_long_turn_fades_out_after_12_s(tmp_path):
  """A corner that never gets done (the van slower than the floor needs): after 12 s of turning it lets go over 0.5 s."""
  on = tmp_path / "on"
  on.write_text("on\n")
  clock = [10**9]
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, angle=-160., t=10**9),
                         clock=lambda: clock[0])
  van = Van(-1.0, v=0.4)
  floors = []
  for i in range(int(30 / tf.DT)):
    ask = 0.083 if i < 400 else 0.01
    action = log.ModelDataV2.Action.new_message(desiredCurvature=-ask)
    finish.update(action, van.v, LEFT, van.sm())
    floors.append(finish.last_floor)
    van.step(action.desiredCurvature)
    clock[0] += int(tf.DT * 1e9)
  assert not finish.side and max(floors) > 0.05 and floors[-1] == 0.


def test_logs_start_hold_end(tmp_path):
  events = []
  drive(tmp_path, events=events)
  whats = [kw["what"] for name, kw in events if name == "starview.turn_finish"]
  assert whats == ["start", "hold", "end"]
  start = next(kw for _, kw in events if kw["what"] == "start")
  assert start["side"] == "left" and start["target"] == 90. and start["source"] == "route"
  events = []
  drive(tmp_path, events=events, route=False)
  start = next(kw for _, kw in events if kw["what"] == "start")
  assert start["source"] == "signal" and start["target"] == 85. and start["dist"] is None
  assert next(kw for _, kw in events if kw["what"] == "end")["why"] == "done"


def test_upstreams_premises():
  """The curve's sign (controlsd: right positive), the instruction's distance being to the end of the current step
  (its banner's maneuver) and modeld's action order. If upstream changes any of these, look at turn_finish again."""
  controlsd = (OPENPILOT / "selfdrive/controls/controlsd.py").read_text()
  assert "self.curvature = -self.VM.calc_curvature(" in controlsd
  engine = (OPENPILOT / "starpilot/navigation/route_engine.py").read_text()
  assert "remaining = max(0., step.end - along)" in engine and "'distanceMeters': remaining" in engine
  assert tf.SIDES == {LEFT: -1.0, RIGHT: 1.0}


def test_galaxy_row(tmp_path, monkeypatch):
  monkeypatch.setattr(tf, "ON_FILE", str(tmp_path / "turn_finish_on"))

  class Owner:
    def __init__(self, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
      cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
      cp.secOcKeyAvailable = True
      self.cp = cp.as_reader()

    def vehicle_params(self):
      return self.cp

    def vehicle_fingerprint(self):
      return str(self.cp.carFingerprint)

    def authority(self, group):
      return group in ("preferences", "torque")

  def request(owner, row, value):
    return SimpleNamespace(key=tf.KEY, value=value, expected=row.source, vehicle_fingerprint=owner.vehicle_fingerprint(),
                           capability=row.capability, related_source=None, dependencies=(), display_unit="", direction=0)

  owner = Owner()
  (row,) = tf.rows(owner, True)
  assert (row.key, row.label, row.value, row.available, row.default_value) == (tf.KEY, tf.LABEL, "Off", True, "Off")
  assert tf.apply(owner, request(owner, row, "On")) and tf.switched_on()
  (row,) = tf.rows(owner, True)
  assert row.value == "On"
  assert not tf.apply(owner, request(owner, row, "Maybe"))
  assert tf.apply(owner, request(owner, row, "Off")) and not tf.switched_on()
  assert tf.rows(Owner(CAR.TOYOTA_RAV4_PRIME), True) == ()


def test_the_hooks_are_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  assert "from openpilot.starpilot.system.starview.turn_finish import TurnFinish  # fork" in modeld
  assert "  turn_finish = TurnFinish(CP, log_event=cloudlog.event)  # fork\n" in modeld
  assert ("      turn_curve.update(action, model_output, v_ego, desire, sm)  # fork: the whole curve in slow turns\n" +
          "      turn_finish.update(action, v_ego, desire, sm)  # fork: finish route turns\n" +
          "      prev_action = action\n") in modeld
  runtime = (OPENPILOT / "starpilot/navigation/runtime.py").read_text()
  assert "from openpilot.starpilot.system.starview import turn_finish  # fork" in runtime
  assert ("    progress = nav_rtk.progress(self, progress, now_ns)  # fork\n" +
          "    turn_finish.route_turn(self.route, progress, now_ns)  # fork\n") in runtime
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "      rows.extend(turn_finish.rows(self, configurable))  # fork\n" in owner
  assert "      return turn_finish.apply(self, request)  # fork\n" in owner
