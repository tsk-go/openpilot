"""Finish turns (patches 109, 114 - 116): in a turn (a route turn or one signalled without a route) the curve of the
model's own planned path (x 0.85) is a floor for the model's curve once the turn has begun - on a route only at its
corner - so the model asking less than its own path doesn't leave the turn half done; it never asks more than that
path and eases out with it (patch 116: no floor of the curve followed any more). Off by default."""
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

def msg(curve, plan_k=0.0, reach=40.0):
  """modelV2 as modeld sends it: the action's curve, and a planned path bending `plan_k` / m (right +) through 90
  degrees, then straight (openpilot's frame: x ahead, y to the right)."""
  m = log.ModelDataV2.new_message()
  m.action.desiredCurvature = curve
  xs, ys = [], []
  arc = math.pi / 2 / abs(plan_k) if plan_k else 0.0
  for i in range(33):
    d = reach * i / 32
    if not plan_k:
      x, y = d, 0.0
    elif d <= arc:
      x, y = math.sin(plan_k * d) / plan_k, (1 - math.cos(plan_k * d)) / plan_k
    else:
      x, y = 1 / abs(plan_k), math.copysign(1 / abs(plan_k) + d - arc, plan_k)
    xs.append(x)
    ys.append(y)
  m.position.x, m.position.y = xs, ys
  return m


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
          route=True, cp=None, events=None, during=None, plan=None, model=None, keep_desire=False, corner_m=None,
          record=None):
  """`corner_m`: the route's corner this far ahead at the start, the route file rewritten 4 times a second as the van
  drives (a different maneuver once 5 m past it), as navigation does. `record`: a list getting (t, model's ask, plan,
  asked, the corner's distance) toward the turn every frame."""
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
  travelled = 0.0
  while phase["t"] < seconds:
    if during is not None:
      during(phase["t"], van)
    ahead = None
    if corner_m is not None:
      ahead = corner_m - travelled
      if round(phase["t"] / tf.DT) % 5 == 0:
        value = ({"t": clock[0], "dist": max(ahead, 0.), "angle": angle, "type": "turn", "mod": "left" if angle < 0 else "right"}
                 if ahead > -5. else {"t": clock[0], "dist": 120., "angle": None, "type": "arrive", "mod": ""})
        Path(route_path).write_text(json.dumps(value))
    ask = model_ask(van, phase, lets_go_at=lets_go_at, finish_at=finish_at) if model is None else model(phase["t"], van)
    k_plan = plan(phase["t"], van) if plan is not None else 0.0
    m = msg(side * ask, side * k_plan)
    want = desire if (ask > 0 or phase["t"] < 2.0 or keep_desire) else NONE
    finish.update(m, van.v, want, van.sm())
    if record is not None:
      record.append((phase["t"], ask, k_plan, m.action.desiredCurvature * side, ahead))
    van.step(m.action.desiredCurvature)
    travelled += van.v * tf.DT
    clock[0] += int(tf.DT * 1e9)
    phase["t"] += tf.DT
  return finish, van


def _corner_plan(until=85.):
  """the model's own path: a corner (0.10 / m, a 10 m radius) from 2 s on, straight again at `until` degrees"""
  return lambda t, van: 0.10 if t >= 2.0 and van.turned < until else 0.0


def test_a_turn_the_model_lets_go_of_is_finished(tmp_path):
  """The 18:46 shape: the model lets go 52 degrees into a 90-degree left turn while its own path still turns the
  corner. Alone the van ends ~25 degrees short; following the plan it ends within a few degrees of the corner."""
  _, alone = drive(tmp_path, on=False, plan=_corner_plan())
  finish, van = drive(tmp_path, plan=_corner_plan())
  assert alone.turned < 72
  assert 84 <= van.turned <= 95 and finish.lifts > 0 and not finish.side          # done and let go
  _, van = drive(tmp_path, side=1.0, desire=RIGHT, angle=90., plan=_corner_plan())   # the same to the right
  assert 84 <= van.turned <= 95


def test_nothing_is_held_once_the_plan_lets_go(tmp_path):
  """Patch 116, 20:51 in miniature: the model and its own path both straighten 52 degrees in (that was no street).
  Before, the floor of the curve followed held the turn toward the curb until the driver steered; now nothing."""
  _, alone = drive(tmp_path, on=False, plan=_corner_plan(until=52.))
  finish, van = drive(tmp_path, plan=_corner_plan(until=52.), record=(rec := []))
  assert van.turned == pytest.approx(alone.turned, abs=4.)
  assert all(asked <= max(ask, 0.85 * 0.10) + 1e-6 for _, ask, _, asked, _ in rec)


def test_a_turn_the_model_finishes_is_left_alone(tmp_path):
  _, alone = drive(tmp_path, on=False, lets_go_at=999.)
  finish, van = drive(tmp_path, lets_go_at=999.)
  assert finish.lifts <= 2 and van.turned == pytest.approx(alone.turned, abs=1.)


def test_a_70_degree_corner_ends_with_its_plan(tmp_path):
  """A 70-degree corner: the model lets go at 40 degrees, its path straightens at 66 - the van ends near 70, not at 90."""
  _, van = drive(tmp_path, angle=-70., lets_go_at=40., finish_at=60., plan=_corner_plan(until=66.))
  assert 64 <= van.turned <= 76


def test_nothing_with_the_switch_off_or_on_another_car(tmp_path):
  for kw in ({"on": False}, {"cp": _cp(CAR.TOYOTA_RAV4_PRIME)}):
    finish, van = drive(tmp_path, **kw)
    assert finish.lifts == 0 and van.turned < 72


def test_a_turn_without_a_route_is_finished_to_most_corners_angle(tmp_path):
  """Patch 114: no route (or the route's corner on the other side - the driver turning elsewhere): the corner is taken
  as 85 degrees for "done"; the floor follows the model's own path round it."""
  for kw in ({"route": False}, {"angle": 90.}):              # no route; the route's corner to the right, the turn left
    _, alone = drive(tmp_path, on=False, plan=_corner_plan(), **kw)
    finish, van = drive(tmp_path, plan=_corner_plan(), **kw)
    assert alone.turned < 72
    assert 80 <= van.turned <= 95 and finish.lifts > 0 and not finish.side


def test_the_right_turn_behind_a_car_the_model_unwound(tmp_path):
  """Dec 17, 12:33 in miniature: a right turn signalled without a route, crawling at 1 - 2 m/s behind a car; the model
  let go about 35 degrees in (the wheel back from 110 to 45 degrees) while its path still turned. With the floor the van
  keeps turning to ~80."""
  def crawl(t, van):
    van.v = 1.5
  _, alone = drive(tmp_path, on=False, side=1.0, desire=RIGHT, route=False, lets_go_at=35., seconds=25., during=crawl,
                   plan=_corner_plan())
  finish, van = drive(tmp_path, side=1.0, desire=RIGHT, route=False, lets_go_at=35., seconds=25., during=crawl,
                      plan=_corner_plan())
  assert alone.turned < 55
  assert 78 <= van.turned <= 92 and finish.lifts > 0


def test_the_driver_ends_it(tmp_path):
  def steer(t, van):
    van.pressed = 4.0 <= t
  finish, van = drive(tmp_path, during=steer, events=(events := []), plan=_corner_plan())
  assert not finish.side and van.turned < 72
  assert [kw["why"] for _, kw in events if kw["what"] == "end"] == ["driver steering"]


def test_the_brake_and_the_steerings_blips_dont_end_it(tmp_path):
  """Patch 115: the owner brakes into turns, and the wheel spinning fast reads "pressed" for a frame now and then (four
  20 ms blips in the 19:01 turn). Neither ends it; the driver's steering held a quarter of a second does."""
  def brake(t, van):
    van.brake = 4.0 <= t
  finish, van = drive(tmp_path, during=brake, plan=_corner_plan())
  assert 84 <= van.turned <= 95 and finish.lifts > 0

  def blips(t, van):
    van.pressed = 3.0 <= t and round(t / tf.DT) % 10 == 0          # one frame in ten
  finish, van = drive(tmp_path, during=blips, plan=_corner_plan())
  assert 84 <= van.turned <= 95 and finish.lifts > 0

  def short_hold(t, van):
    van.pressed = 4.0 <= t < 4.2
  finish, van = drive(tmp_path, during=short_hold, events=(events := []), plan=_corner_plan())
  assert 84 <= van.turned <= 95
  assert "driver steering" not in [kw.get("why") for _, kw in events]


def test_never_starts_in_the_middle_of_a_turn(tmp_path):
  """A turn desire that comes with the wheel already turned (a stop in the middle of a turn) starts nothing: counting
  from there would hold the curve a whole corner too long."""
  on = tmp_path / "on"
  on.write_text("on\n")
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                         clock=lambda: 10**9)
  van = Van(-1.0)
  van.k = -0.03                                                   # about 90 degrees of wheel to the left
  finish.update(msg(-0.05), 4.0, LEFT, van.sm())
  assert not finish.side
  van.k = 0.0
  finish.update(msg(-0.05), 4.0, LEFT, van.sm())
  assert finish.side == -1.0 and finish.target == 90.


def test_a_desire_that_never_turns_ends_it_and_a_turn_done_rests_5_s(tmp_path):
  clock = [10**9]
  on = tmp_path / "on"
  on.write_text("on\n")
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                         clock=lambda: clock[0])
  van = Van(-1.0)
  for i in range(80):                                             # 1 s with the desire, 3 s without, never turning
    finish.update(msg(0.0), 4.0, LEFT if i < 20 else NONE, van.sm())
    clock[0] += int(tf.DT * 1e9)
  assert not finish.side and finish.lifts == 0
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                         clock=lambda: clock[0])
  van = Van(-1.0)
  finish.update(msg(-0.05), 4.0, LEFT, van.sm())
  finish.heading = 30.
  finish._end("done")
  clock[0] += 10**9
  finish.update(msg(-0.05), 4.0, LEFT, van.sm())
  assert not finish.side                                          # within 5 s
  clock[0] += 5 * 10**9
  Path(finish.route_path).write_text(json.dumps({"t": clock[0], "dist": 20., "angle": -90., "mod": "left"}))
  finish.update(msg(-0.05), 4.0, LEFT, van.sm())
  assert finish.side == -1.0


def test_ends_on_other_desires_speed_and_steering_off(tmp_path):
  def run(change):
    on = tmp_path / "on"
    on.write_text("on\n")
    finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=_route_file(tmp_path, t=10**9),
                           clock=lambda: 10**9)
    van = Van(-1.0)
    finish.update(msg(-0.05), 4.0, LEFT, van.sm())
    assert finish.side
    sm, desire, v = change(van.sm())
    finish.update(msg(-0.05), v, desire, sm)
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
    ask = 0.083 if i < 150 else 0.01                              # (the wheel past 90 degrees begins it at once)
    m = msg(-ask, -0.083)                                         # its path keeps turning
    finish.update(m, van.v, LEFT, van.sm())
    floors.append(finish.last_floor)
    van.step(m.action.desiredCurvature)
    clock[0] += int(tf.DT * 1e9)
  assert not finish.side and max(floors) > 0.05 and floors[-1] == 0.


def test_logs_start_hold_end(tmp_path):
  events = []
  drive(tmp_path, events=events, plan=_corner_plan())
  whats = [kw["what"] for name, kw in events if name == "starview.turn_finish"]
  assert whats == ["start", "hold", "end"]
  start = next(kw for _, kw in events if kw["what"] == "start")
  assert start["side"] == "left" and start["target"] == 90. and start["source"] == "route"
  events = []
  drive(tmp_path, events=events, route=False, plan=_corner_plan())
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
  assert "  turn_finish = TurnFinish(turn_cp, log_event=cloudlog.event)  # fork\n" in modeld
  assert ("      turn_curve.update(action, model_output, v_ego, desire, sm)  # fork: the whole curve in slow turns\n" +
          "      prev_action = action\n") in modeld                      # the model's prev_action never gets the floor
  # after the whole creep-turn block (Dec 19 sync: upstream's else also clears its pull-away flag, `creep_departure`)
  assert ("      else:\n        creep_turn_state = 0.\n        creep_departure = False\n" +
          "      turn_lead.update(modelv2_send.modelV2, v_ego, desire, sm)  # fork: start turns sooner (after the creep correction)\n" +
          "      turn_finish.update(modelv2_send.modelV2, v_ego, desire, sm)  # fork: finish turns (after the creep correction)\n" +
          "      stop_first.saw(modelv2_send.modelV2)  # fork: does the model plan to stop before the turn\n" +
          "\n      desire_state = modelv2_send.modelV2.meta.desireState\n") in modeld
  assert modeld.count("turn_finish.update(") == 1
  runtime = (OPENPILOT / "starpilot/navigation/runtime.py").read_text()
  assert "from openpilot.starpilot.system.starview import turn_finish  # fork" in runtime
  assert ("    progress = nav_rtk.progress(self, progress, now_ns)  # fork\n" +
          "    progress = nav_away.progress(self, progress, coordinates, speed, bearing)  # fork\n" +
          "    turn_finish.route_turn(self.route, progress, now_ns)  # fork\n") in runtime
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "      rows.extend(turn_finish.rows(self, configurable))  # fork\n" in owner
  assert "      return turn_finish.apply(self, request)  # fork\n" in owner


# --- patch 115: the model's own planned path ---

def test_upstreams_plan_probe_reads_our_paths():
  """upstream's dual probe: right positive like openpilot's curve; a straight plan 0; a short one is no plan."""
  from openpilot.starpilot.lateral.model_turn_assist import _plan_dual_probe, get_plan_reach
  assert _plan_dual_probe(msg(0., 0.10), 4., 7.) == pytest.approx(0.10, rel=0.05)
  assert _plan_dual_probe(msg(0., -0.10), 4., 7.) == pytest.approx(-0.10, rel=0.05)
  assert _plan_dual_probe(msg(0., 0.), 4., 7.) == 0.
  assert get_plan_reach(msg(0., 0.10)) == pytest.approx(10., abs=0.1) and get_plan_reach(msg(0., 0.)) == 40.


def _asks_less(t, van):
  """The model's ask at 40 % of its plan's curve (the Dec 17 turns: 0.028 against 0.115, 0.042 against 0.109)."""
  return 0.04 if t >= 1.0 and van.turned < 88 else 0.0


def _plan_turn(t, van, k=0.10, until=85.):
  return k if t >= 1.0 and van.turned < until else 0.0


def test_the_models_own_plan_is_followed(tmp_path):
  """The model plans a 10 m radius corner but asks for a 25 m one: alone the van takes over 8 s to come 80 degrees
  round; with the plan as the floor (x 0.85, from 20 degrees turned) under 7 s, and it lets go as the plan straightens."""
  def run(on):
    times = {}
    def note(t, van):
      times["kmax"] = max(times.get("kmax", 0.), -van.k)
      if van.turned >= 80 and "t80" not in times:
        times["t80"] = t
    finish, van = drive(tmp_path, on=on, route=False, model=_asks_less, plan=_plan_turn, keep_desire=True, seconds=8.,
                        during=note, events=(events := []))
    return finish, van, times, events
  _, alone, t_alone, _ = run(False)
  finish, van, t_with, events = run(True)
  assert t_with["t80"] < 7.0 and t_alone.get("t80", 99.) > t_with["t80"] + 2.0   # 4 m/s: ~20 degrees a second
  assert 82 <= van.turned <= 100 and finish.lifts > 0
  hold = next(kw for _, kw in events if kw["what"] == "hold")
  assert hold["source"] == "plan" and hold["floor"] > hold["model"] == pytest.approx(0.04, abs=0.001)
  assert t_with["kmax"] == pytest.approx(0.085, abs=0.006) and t_alone["kmax"] == pytest.approx(0.04, abs=0.002)


def test_a_sharper_corner_than_assumed_is_followed_by_the_plan(tmp_path):
  """A 120-degree corner signalled without a route (the 12:34 turn's shape): the plan keeps bending past the assumed
  85 degrees and the floor goes with it to the end."""
  def plan(t, van):
    return _plan_turn(t, van, until=115.)
  def ask(t, van):
    return 0.04 if t >= 1.0 and van.turned < 118 else 0.0
  finish, van = drive(tmp_path, route=False, model=ask, plan=plan, keep_desire=True, seconds=10.)
  assert 112 <= van.turned <= 130


def test_the_plan_only_toward_the_turn_and_only_a_real_one(tmp_path):
  """A plan bending the other way, one too short to read (under 7 m ahead), or the model steering the other way before
  the turn begins: nothing from the plan."""
  away = drive(tmp_path, route=False, model=_asks_less, plan=lambda t, van: -0.10, keep_desire=True, seconds=3.)[0]
  assert away.lifts == 0
  on = tmp_path / "on"
  on.write_text("on\n")
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=str(tmp_path / "none.json"), clock=lambda: 10**9)
  van = Van(-1.0)
  for curve, plan_k, reach in ((-0.02, -0.10, 6.0), (0.01, -0.10, 40.)):   # short plan; the model steering right
    finish._end("reset")
    m = msg(curve, plan_k, reach)
    for _ in range(3):
      finish.update(m, 4.0, LEFT, van.sm())
    assert finish.last_floor == 0. and m.action.desiredCurvature == pytest.approx(curve)


def test_the_wheel_turned_in_hard_begins_the_floor(tmp_path):
  """19:01:51 in miniature: crawling at 1.15 m/s, the wheel already 110 degrees in but the van barely turned (1
  degree), the model halves its ask while its path still turns. The plan's floor holds (before patch 115 nothing until
  20 degrees turned)."""
  on = tmp_path / "on"
  on.write_text("on\n")
  clock = [10**9]
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=str(tmp_path / "none.json"),
                         clock=lambda: clock[0])
  van = Van(-1.0, v=1.15)
  asks = []
  for i in range(80):
    t = i * tf.DT
    ask = 0.0 if t < 0.5 else (0.08 if t < 2.0 else 0.02)        # into the turn, then let go of half and more
    m = msg(-ask, -0.10)                                          # its path: a 10 m radius corner
    finish.update(m, van.v, LEFT, van.sm())
    asks.append(-m.action.desiredCurvature)
    van.step(m.action.desiredCurvature)
    clock[0] += int(tf.DT * 1e9)
  assert van.turned < 20                                          # barely round at 1.15 m/s
  assert min(asks[45:]) > 0.05                                    # held near the curve it was on, not the 0.02 asked


# --- patch 116: the owner's two near misses (Dec 17, 20:51 and 20:53) ---

def test_nothing_on_the_way_in(tmp_path):
  """The model's own turn-in is left alone: before the van has turned 20 degrees (or the wheel 90), no floor, however
  much the plan bends."""
  def gentle(t, van):                                             # 0.02 / m: the wheel ~62 degrees, under 90
    return 0.02 if t >= 1.0 and van.turned < 88 else 0.0
  finish, van = drive(tmp_path, route=False, model=gentle, plan=_plan_turn, keep_desire=True, seconds=10.,
                      record=(rec := []))
  lifted = [t for t, ask, _, asked, _ in rec if asked > ask + 1e-6]
  assert lifted and lifted[0] > 4.0                               # 0.02 / m at 4 m/s: 20 degrees after ~4.5 s


def test_a_route_turn_waits_for_its_corner(tmp_path):
  """20:51 in miniature: the model turns in early, 40 m before the route's corner (a driveway), its plan bending with it.
  Nothing from the floor while the corner is more than 20 m ahead; at the corner it follows the plan as before."""
  finish, van = drive(tmp_path, side=1.0, desire=RIGHT, angle=90., model=_asks_less, plan=_plan_turn, keep_desire=True,
                      seconds=12., corner_m=40., record=(rec := []))
  early = [(t, ahead) for t, ask, _, asked, ahead in rec if asked > ask + 1e-6 and ahead > tf.CORNER_NEAR_M + 1.5]
  assert early == []                                              # (1.5 m: counted down between reads at 4 m/s)
  assert any(asked > ask + 1e-6 for _, ask, _, asked, ahead in rec if ahead <= tf.CORNER_NEAR_M)
  assert finish.lifts > 0


def test_past_the_corner_or_a_new_maneuver_the_floor_may_follow(tmp_path):
  on = tmp_path / "on"
  on.write_text("on\n")
  clock = [10**9]
  route = _route_file(tmp_path, angle=90., dist=15., mod="right", t=clock[0])
  finish = tf.TurnFinish(_cp(), live=False, on_path=str(on), route_path=route, clock=lambda: clock[0])
  van = Van(1.0)
  finish.update(msg(0.0), 4.0, RIGHT, van.sm())
  assert finish.side == 1.0 and finish.route and not finish.passed
  clock[0] += 10**9
  Path(route).write_text(json.dumps({"t": clock[0], "dist": 90., "angle": 85., "type": "turn", "mod": "right"}))
  assert finish._corner_near(clock[0], 4.0, 0.05) and finish.passed          # the next right turn: this corner is behind
  finish._end("reset")
  Path(route).write_text(json.dumps({"t": clock[0], "dist": 60., "angle": 90., "type": "turn", "mod": "right"}))
  finish._read_at = 0
  finish.update(msg(0.0), 4.0, RIGHT, van.sm())
  assert finish.side == 1.0 and not finish._corner_near(clock[0] + 10**9, 4.0, 0.05)   # 60 m ahead: not yet
  clock[0] += 10 * 10**9                                                       # the route goes stale: no route, no gate
  assert finish._corner_near(clock[0], 4.0, 0.05) and finish.passed


def test_the_floor_never_asks_more_than_the_plan(tmp_path):
  """20:53 in miniature: a right turn whose plan eases out of the corner (0.15 / m down to straight from 60 degrees on)
  while the model asks little. The asked curve follows 0.85 x the plan down - never the tightest curve reached."""
  def plan(t, van):
    if t < 1.0:
      return 0.0
    return 0.15 if van.turned < 60 else max(0.0, 0.15 - 0.004 * (van.turned - 60))
  def ask(t, van):
    return 0.03 if t >= 1.0 and van.turned < 110 else 0.0
  finish, van = drive(tmp_path, side=1.0, desire=RIGHT, angle=105., model=ask, plan=plan, keep_desire=True, seconds=12.,
                      record=(rec := []))
  for i, (t, a, _, asked, _) in enumerate(rec):
    recent = max(p for _, _, p, _, _ in rec[max(0, i - 8):i + 1])           # the plan of the last 0.4 s (its smoothing)
    assert asked <= max(a, 0.85 * recent) + 1e-4, (t, asked, recent)
  assert finish.lifts > 0
