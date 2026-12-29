"""Keep turning through a stop (patch 105): a turn openpilot started stays on through a stop in its middle, and the
model is reminded of it before the pulse leaves its desire history - only while stopped or creeping in the middle of the
turn, never while driving through it (patch 107)."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.starpilot.system.starview import turn_hold as th

OPENPILOT = Path(__file__).resolve().parents[4]
MPH = 0.44704
NONE, LEFT, RIGHT = log.Desire.none, log.Desire.turnLeft, log.Desire.turnRight
LANE_LEFT = log.Desire.laneChangeLeft


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  return interfaces[fingerprint].get_non_essential_params(fingerprint).as_reader()


def _sm(*, v=2.0, wheel=-200.0, left=False, right=True, lat=True, gear="drive", can=True):
  cs = car.CarState.new_message(vEgo=v, steeringAngleDeg=wheel, leftBlinker=left, rightBlinker=right,
                                canValid=can, gearShifter=gear)
  return {"carState": cs, "carControl": car.CarControl.new_message(latActive=lat)}


class Catalog:
  """What memory_frames reads of a catalog model: its desire queue, 25 samples x frame skip 4."""
  def __init__(self, frames=100):
    self.input_queues = {"desire_q": np.zeros((frames, 1, 8), dtype=np.float32), "feat_q": np.zeros((100, 1, 512))}


class Chronos:
  turn_repulse = 98
  state = {"state_desire_q": np.zeros((100, 1, 8))}


def _hold(tmp_path, cp=None):
  return th.TurnHold(cp or _cp(), live=False, path=str(tmp_path / "off"))


class Model:
  """The model's side of the desire as modeld / the catalog runner feed it: a pulse on the rising edge, kept in a
  history of `frames` model frames."""
  def __init__(self, frames=100):
    self.prev = np.zeros(8, dtype=np.float32)
    self.history = np.zeros((frames, 8), dtype=np.float32)

  def feed(self, hold, desire):
    vec = np.zeros(8, dtype=np.float32)
    vec[desire] = 1
    hold.remind(vec)
    vec[0] = 0
    pulse = np.where(vec - self.prev > .99, vec, 0)
    self.prev[:] = vec
    self.history = np.roll(self.history, -1, axis=0)
    self.history[-1] = pulse

  def remembers(self, desire) -> bool:
    return bool(self.history[:, desire].max() > 0)


def _drive(hold, model, upstream, sm, frames, models=None):
  forgot = 0
  out = NONE
  for _ in range(frames):
    out = hold.update(upstream, sm, models if models is not None else (Catalog(),))
    model.feed(hold, out)
    forgot += not model.remembers(RIGHT)
  return out, forgot


def test_memory_of_each_model():
  assert th.memory_frames(Catalog()) == 100
  assert th.memory_frames(Catalog(60)) == 60
  assert th.memory_frames(Chronos()) is None                       # reminds itself
  assert th.memory_frames(SimpleNamespace(input_queues={"feat_q": np.zeros((100, 1, 512))})) == th.DEFAULT_MEMORY
  assert th.memory_frames(SimpleNamespace(input_queues={"desire_q": np.zeros((4, 1, 8))})) == th.DEFAULT_MEMORY
  assert th.memory_frames(object()) == th.DEFAULT_MEMORY


def test_a_stop_in_the_middle_of_a_turn_keeps_the_turn_in_the_models_memory(tmp_path):
  """A right turn: upstream's desire for 2 s, the wheel at 200 degrees; someone crossing - upstream drops the desire
  (its stop latch, then the standstill) for 8 s and 2 s of creeping; then upstream gives it again. Upstream alone, the
  model's history loses the turn after 5 s; held and reminded, it never does."""
  def run(on: bool):
    hold = _hold(tmp_path)
    hold.on = on
    model = Model()
    forgot = 0
    for upstream, sm, frames in ((RIGHT, _sm(v=3.0), 40),
                                 (NONE, _sm(v=1.0), 20),               # slowing: the stop latch
                                 (NONE, _sm(v=0.0, lat=False), 160),   # standing, 8 s
                                 (NONE, _sm(v=0.6), 40),               # creeping behind them, latch still on
                                 (RIGHT, _sm(v=2.0), 40)):             # moving: upstream's turn again
      out, missed = _drive(hold, model, upstream, sm, frames)
      forgot += missed
    return hold, forgot
  hold, forgot = run(False)
  assert forgot > 100                                     # upstream alone: the turn gone from its memory for seconds
  hold, forgot = run(True)
  assert forgot == 0 and hold.holds == 1


def test_a_stop_before_the_turn_holds_nothing(tmp_path):
  """Upstream's pulse came early (within 35 m), then a red light: the wheel straight, so the latch keeps the turn
  from starting there, as before."""
  hold = _hold(tmp_path)
  model = Model()
  _drive(hold, model, RIGHT, _sm(v=6.0, wheel=-3.0), 10)
  out, _ = _drive(hold, model, NONE, _sm(v=0.0, wheel=-3.0), 200)
  assert out == NONE and hold.holds == 0 and not model.remembers(RIGHT)
  out, _ = _drive(hold, model, NONE, _sm(v=0.0, wheel=-30.0), 20)     # a little wheel isn't a turn yet
  assert out == NONE


def test_the_wheel_starts_and_ends_it(tmp_path):
  hold = _hold(tmp_path)
  hold.update(RIGHT, _sm(wheel=-10.0), ())
  assert hold.update(NONE, _sm(wheel=-40.0), ()) == NONE             # under 45: no hold yet
  assert hold.update(NONE, _sm(wheel=-50.0), ()) == RIGHT
  assert hold.update(NONE, _sm(wheel=-25.0), ()) == RIGHT            # kept down to 20
  assert hold.update(NONE, _sm(wheel=-15.0, v=2.0), ()) == NONE      # the turn is ending
  assert hold.update(NONE, _sm(wheel=60.0), ()) == NONE              # turned the other way: nothing
  assert hold.update(NONE, _sm(wheel=-120.0), ()) == RIGHT           # still the same blinker: a second stop holds
  assert hold.holds == 2


def test_left_turns_too(tmp_path):
  hold = _hold(tmp_path)
  hold.update(LEFT, _sm(wheel=150.0, left=True, right=False), ())
  assert hold.update(NONE, _sm(v=0.0, wheel=150.0, left=True, right=False), ()) == LEFT
  assert hold.update(NONE, _sm(v=0.0, wheel=-150.0, left=True, right=False), ()) == NONE


def test_what_ends_it(tmp_path):
  def held(tmp_path, *steps, why=None):
    hold = _hold(tmp_path)
    hold.update(RIGHT, _sm(), ())
    assert hold.update(NONE, _sm(v=0.0), ()) == RIGHT
    for sm in steps:
      out = hold.update(NONE, sm, (), why)
    return hold, out
  assert held(tmp_path, _sm(right=False))[1] == NONE                          # the blinker off
  hold, out = held(tmp_path, _sm(right=False), _sm())
  assert out == NONE                                                           # ... and it stays off
  assert held(tmp_path, _sm(left=True))[1] == NONE                            # both / the other blinker
  assert held(tmp_path, _sm(), why="lane")[1] == NONE                         # the tablet's lane or exit hold
  assert held(tmp_path, _sm(), why="exit")[1] == NONE
  assert held(tmp_path, _sm(v=20.5 * MPH))[1] == NONE                         # 20 mph
  assert held(tmp_path, _sm(gear="park"))[1] == NONE
  assert held(tmp_path, _sm(can=False))[1] == NONE
  hold, out = held(tmp_path, _sm(v=1.0, lat=False))
  assert out == NONE and hold.armed == RIGHT                                  # steering off while moving: paused
  assert hold.update(NONE, _sm(v=1.0), ()) == RIGHT
  assert held(tmp_path, _sm(v=0.0, lat=False))[1] == RIGHT                    # standing: steering doesn't matter
  hold = _hold(tmp_path)
  hold.update(RIGHT, _sm(), ())
  assert hold.update(LANE_LEFT, _sm(), ()) == LANE_LEFT                      # any other desire wins and ends it
  assert hold.update(NONE, _sm(), ()) == NONE


def test_a_minute_at_most(tmp_path):
  hold = _hold(tmp_path)
  hold.update(RIGHT, _sm(), ())
  outs = [hold.update(NONE, _sm(v=0.0), ()) for _ in range(int(th.MAX_HOLD_S / th.DT) + 5)]
  assert outs[0] == RIGHT and outs[int(th.MAX_HOLD_S / th.DT) - 1] == RIGHT and outs[-1] == NONE
  hold.update(RIGHT, _sm(), ())                                               # the next turn desire arms it again
  assert hold.update(NONE, _sm(v=0.0), ()) == RIGHT


def _pulses(hold, model, steps, models=None):
  """Feed (upstream desire, sm, frames) steps; the frames where the model got a fresh right-turn pulse, and how many
  frames it had none in its history."""
  pulses, forgot, frame = [], 0, 0
  for upstream, sm, frames in steps:
    for _ in range(frames):
      model.feed(hold, hold.update(upstream, sm, models if models is not None else (Catalog(),)))
      if model.history[-1, RIGHT] > 0:
        pulses.append(frame)
      forgot += not model.remembers(RIGHT)
      frame += 1
  return pulses, forgot


def test_no_reminder_while_driving_through_a_turn(tmp_path):
  """The owner's 19:16 bookmark in miniature: a right turn driven at 6 - 11 mph, held 8 s, the blinker off as it
  ends. Before patch 107 a reminder 5 s in gave the model a fresh "turn right" that outlasted the turn by ~2 s; now the
  model gets the one pulse upstream would, and after the turn nothing of ours."""
  hold = _hold(tmp_path)
  model = Model()
  pulses, forgot = _pulses(hold, model, ((RIGHT, _sm(v=4.0, wheel=-60.0), 20),     # upstream's turn desire
                                         (NONE, _sm(v=3.0, wheel=-200.0), 160),     # held through the turn, 8 s
                                         (NONE, _sm(v=4.5, wheel=-10.0, right=False), 60)))   # turn done, blinker off
  assert pulses == [0] and hold.reminders == 0 and hold.holds == 1
  assert forgot == 140                       # gone from its memory 5 s after the pulse, as upstream alone
  hold = _hold(tmp_path)
  model = Model()
  pulses, _ = _pulses(hold, model, ((RIGHT, _sm(v=4.0), 240),))          # upstream's own desire held 12 s, moving
  assert pulses == [0] and hold.reminders == 0


def test_reminded_while_stopped_in_the_middle_of_a_turn(tmp_path):
  """Standing (or creeping) with the wheel turned: one frame without the turn every 98 frames, so the model sees a
  pulse every 4.9 s, as upstream's Chronos runner does; Chronos reminds itself, so it gets none from us; a laboratory
  pair goes by the shorter memory."""
  hold = _hold(tmp_path)
  model = Model()
  pulses, forgot = _pulses(hold, model, ((RIGHT, _sm(v=0.0), 240),))
  assert forgot == 0 and pulses == [0, 98, 196]
  hold = _hold(tmp_path)
  model = Model()
  pulses, forgot = _pulses(hold, model, ((RIGHT, _sm(v=1.2), 240),))      # creeping, 2.7 mph
  assert forgot == 0 and pulses == [0, 98, 196]
  hold = _hold(tmp_path)
  model = Model()
  hold.on = False
  _, forgot = _pulses(hold, model, ((RIGHT, _sm(v=0.0), 240),))
  assert forgot == 140                                              # upstream alone: gone after 5 s
  hold = _hold(tmp_path)
  assert not any(hold.update(RIGHT, _sm(v=0.0), (Chronos(),)) and hold.gap for _ in range(300))
  hold = _hold(tmp_path)
  gaps = [i for i in range(200) if hold.update(RIGHT, _sm(v=0.0), (Catalog(100), Catalog(60))) and hold.gap]
  assert gaps == [57, 115, 173]


def test_a_turn_without_a_route_is_reminded_for_400_ft(tmp_path):
  """No destination, no tablet (patch 110): the turn desire the driver's blinker gives is reminded on the way, waiting
  included, until 120 m have been driven since it began - then it fades as upstream's does. The wheel turned in ends
  it as with a route."""
  hold = _hold(tmp_path)
  gaps = [i for i in range(300) if hold.update(RIGHT, _sm(v=0.0, wheel=-5.0), (Catalog(),)) and hold.gap]
  assert gaps == [97, 195, 293]                                         # waiting at the corner with the turn given
  hold = _hold(tmp_path)
  gaps = [i for i in range(300) if hold.update(RIGHT, _sm(v=12.0, wheel=-2.0), (Catalog(),)) and hold.gap]
  assert gaps == [97, 195]                                              # 58 m, 117 m; at 293 it is 176 m
  hold = _route_hold(tmp_path, _route(distance=100.))                    # a route turn ahead goes past the 120 m
  gaps = [i for i in range(300) if hold.update(RIGHT, _sm(v=12.0, wheel=-2.0), (Catalog(),)) and hold.gap]
  assert gaps == [97, 195, 293]


def test_a_fresh_pulse_when_pulling_away_in_the_middle_of_a_turn(tmp_path):
  """Stopped 3 s in the middle of the turn, then pulling away: a pulse as it starts moving, so the model has the turn
  for its whole history ahead. Pulling away within a second of a pulse adds none."""
  hold = _hold(tmp_path)
  model = Model()
  pulses, forgot = _pulses(hold, model, ((RIGHT, _sm(v=3.0), 20),          # turning
                                         (NONE, _sm(v=0.0), 60),            # stopped 3 s (held)
                                         (NONE, _sm(v=0.8), 10),            # pulling away
                                         (NONE, _sm(v=2.5), 80)))           # moving again: no more reminders
  assert pulses == [0, 81] and forgot == 0 and hold.reminders == 1         # gap at frame 80, the first moving one
  hold = _hold(tmp_path)
  model = Model()
  pulses, _ = _pulses(hold, model, ((RIGHT, _sm(v=3.0), 5), (NONE, _sm(v=0.0), 10), (NONE, _sm(v=0.8), 10)))
  assert pulses == [0] and hold.reminders == 0                              # the pulse was 0.75 s old


def test_a_long_stop_then_driving_on(tmp_path):
  """Reminded through a 12 s stop, the last pulse as it pulls away, then driving on: no reminder while moving, even
  with the turn still on past the history's length."""
  hold = _hold(tmp_path)
  model = Model()
  pulses, _ = _pulses(hold, model, ((RIGHT, _sm(v=3.0), 20), (NONE, _sm(v=0.0), 240),
                                    (NONE, _sm(v=3.0), 160)))
  assert pulses == [0, 98, 196, 261] and hold.reminders == 3


def _route(modifier="right", distance=60., kind="turn"):
  nav = SimpleNamespace(instruction=SimpleNamespace(maneuverType=kind, maneuverModifier=modifier, distanceMeters=distance))
  return lambda sm, now: nav


def _route_hold(tmp_path, route):
  return th.TurnHold(_cp(), live=False, path=str(tmp_path / "off"), route=route, clock=lambda: 0)


def test_the_way_to_a_route_turn_keeps_the_model_reminded(tmp_path):
  """The owner's Dec 17 drive in miniature (the third missed turn): the blinker on ~250 ft before the corner at
  19 mph, the pulse with it, then slowing to the corner - 9 s. Upstream alone forgets the turn after 5 s, before the
  corner; now the model is reminded every 4.9 s until the wheel turns in, and once more as it turns in (the last
  reminder 4.1 s old), so it has the turn through the turn."""
  approach = ((RIGHT, _sm(v=8.5, wheel=-2.), 60), (RIGHT, _sm(v=5., wheel=1.), 60), (RIGHT, _sm(v=2., wheel=-5.), 60))
  turning = ((RIGHT, _sm(v=2.5, wheel=-150.), 40),)                      # the wheel turns in at the corner
  model = Model()
  (tmp_path / "off").write_text("off\n")
  alone = _route_hold(tmp_path, _route())
  _, forgot = _pulses(alone, model, approach + turning)
  assert forgot == 120 and alone.reminders == 0                         # upstream alone: one pulse, forgotten
  (tmp_path / "off").unlink()
  hold = _route_hold(tmp_path, _route())
  model = Model()
  pulses, forgot = _pulses(hold, model, approach + turning)
  assert forgot == 0 and pulses == [0, 98, 181] and hold.reminders == 2  # 98: on the way; 181: as the wheel turns in


def test_no_reminder_once_the_wheel_has_turned_in(tmp_path):
  """After the wheel turned in, the way back to straight is the end of the turn: nothing of ours while moving, even with
  the turn desire and a route turn on the same side still ahead (patch 107's rule). Turning in 1 s after a pulse adds
  none."""
  hold = _route_hold(tmp_path, _route())
  model = Model()
  pulses, _ = _pulses(hold, model, ((RIGHT, _sm(v=4., wheel=-2.), 20), (RIGHT, _sm(v=4., wheel=-200.), 60),
                                    (RIGHT, _sm(v=5., wheel=-3.), 200)))
  assert pulses == [0] and hold.reminders == 0


def test_only_a_route_turn_on_that_side_close_ahead_goes_past_the_400_ft(tmp_path):
  for route in (_route("left"), _route("right", 200.), _route("right", kind="end of road"), _route("slightRight"),
                lambda sm, now: None):
    hold = _route_hold(tmp_path, route)                                 # as without a route: 120 m at 12 m/s
    assert [i for i in range(300) if hold.update(RIGHT, _sm(v=12., wheel=0.), (Catalog(),)) and hold.gap] == [97, 195]
  hold = _route_hold(tmp_path, _route("sharpRight", 140.))
  gaps = [i for i in range(300) if hold.update(RIGHT, _sm(v=12., wheel=0.), (Catalog(),)) and hold.gap]
  assert gaps == [97, 195, 293]


def test_the_way_to_the_turn_through_a_queue(tmp_path):
  """Waiting in a line of cars before the turn: moving, stopped with the turn still given (creeping), moving again - the
  reminders go on at any speed until the wheel turns in. (A full stop gives no turn at all - upstream's - and pulling
  away is a fresh pulse.)"""
  hold = _route_hold(tmp_path, _route(distance=40.))
  model = Model()
  pulses, forgot = _pulses(hold, model, ((RIGHT, _sm(v=3., wheel=0.), 60), (RIGHT, _sm(v=0.5, wheel=0.), 120),
                                         (RIGHT, _sm(v=2., wheel=-1.), 60), (RIGHT, _sm(v=2., wheel=-120.), 30)))
  assert forgot == 0 and pulses == [0, 98, 196, 241] and hold.reminders == 3   # 241: turning in, 2.2 s after the last


def test_the_route_lookup_never_breaks_the_hold(tmp_path):
  def broken(sm, now):
    raise KeyError("starpilotNavigation")
  hold = _route_hold(tmp_path, broken)
  assert [hold.update(RIGHT, _sm(v=12., wheel=0.), (Catalog(),)) for _ in range(300)] == [RIGHT] * 300
  assert hold.reminders == 2                                            # as a turn without a route
  hold = th.TurnHold(_cp(), live=False, path=str(tmp_path / "off"))      # the real lookup on a plain dict: no route
  assert [i for i in range(300) if hold.update(RIGHT, _sm(v=12., wheel=0.), (Catalog(),)) and hold.gap] == [97, 195]


def test_the_reminder_frame_and_the_next_pulse():
  hold = th.TurnHold(_cp(), live=False, path="/nonexistent/off")
  vec = np.zeros(8, dtype=np.float32)
  vec[RIGHT] = 1
  hold.gap = False
  hold.remind(vec)
  assert vec[RIGHT] == 1
  hold.gap = True
  hold.remind(vec)
  assert not vec.any()


def test_the_switch_and_other_cars(tmp_path):
  hold = _hold(tmp_path)
  (tmp_path / "off").write_text("off\n")
  hold.on = th.switched_on(hold.path)
  hold.update(RIGHT, _sm(), ())
  assert hold.update(NONE, _sm(v=0.0), ()) == NONE
  assert not any(hold.update(RIGHT, _sm(v=0.0), (Catalog(),)) and hold.gap for _ in range(300))
  other = _hold(tmp_path, _cp(CAR.TOYOTA_RAV4_PRIME))
  other.update(RIGHT, _sm(), ())
  assert not other.supported and other.update(NONE, _sm(v=0.0), ()) == NONE


def test_logs_each_hold(tmp_path):
  events = []
  hold = th.TurnHold(_cp(), live=False, path=str(tmp_path / "off"), log_event=lambda name, **kw: events.append((name, kw)))
  hold.update(RIGHT, _sm(), ())
  hold.update(NONE, _sm(v=0.0), ())
  hold.update(NONE, _sm(v=0.0), ())
  hold.update(RIGHT, _sm(), ())
  assert [(name, kw["what"]) for name, kw in events] == [("starview.turn_hold", "start"), ("starview.turn_hold", "end")]
  assert events[0][1]["side"] == "right" and events[1][1]["why"] == "upstream" and events[1][1]["held_s"] == 0.1


def test_upstreams_premises():
  """What this rests on: the model gets the desire only on its rising edge (modeld's bundled model and the catalog
  runner), the catalog's desire queue is its history (frame skip x samples), upstream's Chronos runner re-pulses a held
  turn by itself, and TurnIntent drops a route turn on its stop latch and at a standstill. If upstream changes any of
  these, look at turn_hold again."""
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  assert "np.where(inputs['desire_pulse'] - self.prev_desire > .99, inputs['desire_pulse'], 0)" in modeld
  runner = (OPENPILOT / "starpilot/models/runner.py").read_text()
  assert 'np.where(desire - self.prev_desire > 0.99, desire, 0)' in runner
  compile_src = (OPENPILOT / "starpilot/models/compile.py").read_text()
  assert compile_src.count("np.zeros((frame_skip * desire_shape[1], desire_shape[0], desire_shape[2])") == 2
  chronos = (OPENPILOT / "starpilot/models/chronos.py").read_text()
  assert 'self.turn_repulse = self.state["state_desire_q"].shape[0] - 2' in chronos
  assert "desire[1:3] = 0" in chronos
  intent = (OPENPILOT / "starpilot/navigation/intent.py").read_text()
  assert "    return self.stop_hold or not plan_valid\n" in intent
  assert "if self.held_for_stop(sm, nav, now_ns, model_stop, on_route=False) or stop_ahead:\n      return current_desire" in intent
  assert "not cc.latActive or cs.standstill or cs.vEgo >= 14" in intent
  lanes = (OPENPILOT / "starpilot/system/starview/lanes.py").read_text()
  assert 'NOT_A_TURN = ("lane", "exit")' in lanes and th.NOT_A_TURN == ("lane", "exit")


def test_galaxy_row(tmp_path, monkeypatch):
  monkeypatch.setattr(th, "OFF_FILE", str(tmp_path / "turn_hold_off"))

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
    return SimpleNamespace(key=th.KEY, value=value, expected=row.source, vehicle_fingerprint=owner.vehicle_fingerprint(),
                           capability=row.capability, related_source=None, dependencies=(), display_unit="", direction=0)

  owner = Owner()
  (row,) = th.rows(owner, True)
  assert (row.key, row.label, row.value, row.available, row.default_value) == (th.KEY, th.LABEL, "On", True, "On")
  assert th.apply(owner, request(owner, row, "Off")) and not th.switched_on()
  (row,) = th.rows(owner, True)
  assert row.value == "Off"
  assert not th.apply(owner, request(owner, row, "Maybe"))
  assert th.apply(owner, request(owner, row, "On")) and th.switched_on()
  assert th.rows(Owner(CAR.TOYOTA_RAV4_PRIME), True) == ()


def test_the_hooks_are_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  assert "from openpilot.starpilot.system.starview.turn_hold import TurnHold  # fork" in modeld
  assert "  turn_hold = TurnHold(turn_cp, log_event=cloudlog.event)  # fork\n" in modeld
  assert ("    desire = starview.after_turn(desire, DH)  # fork\n" +
          "    desire = turn_hold.update(desire, sm, turn_models, starview.why)  # fork: keep turning through a stop\n"
          ) in modeld
  assert ("      vec_desire[desire] = 1\n" +
          "    turn_hold.remind(vec_desire)  # fork: a fresh pulse before the model forgets the turn\n") in modeld
  assert modeld.index("turn_hold.update(") < modeld.index("'desire_pulse': vec_desire") < modeld.index("turn_curve.update(")
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "      rows.extend(turn_hold.rows(self, configurable))  # fork\n" in owner
  assert "      return turn_hold.apply(self, request)  # fork\n" in owner
