"""Start turns sooner (patch 125): while a turn is on and the van's curve is behind the ask, the ask is moved ahead by
what the model's own plan grows in the chosen time - toward the turn only, never below the ask, in full to 20 mph and
gone by 25 mph. Off by default. And Galaxy's row for the faster force ramp (patch 126, starview/fast_ramp.py)."""
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.structs import car
from opendbc.car.toyota import starview_eps, starview_ramp
from opendbc.car.toyota.values import CAR
from openpilot.cereal import log
from openpilot.starpilot.system.starview import fast_ramp, turn_curve
from openpilot.starpilot.system.starview import turn_lead as tl

OPENPILOT = Path(__file__).resolve().parents[4]
NONE, LEFT, RIGHT = log.Desire.none, log.Desire.turnLeft, log.Desire.turnRight
MPH = 0.44704
T = [10.0 * (i / 32) ** 2 for i in range(33)]          # ModelConstants.T_IDXS


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  return interfaces[fingerprint].get_non_essential_params(fingerprint).as_reader()


def msg(curve, plan, v=4.):
  """modelV2 as modeld sends it: the action's curve and a plan whose curve at time t is `plan(t)` (right +)."""
  m = log.ModelDataV2.new_message()
  m.action.desiredCurvature = curve
  m.orientationRate.t, m.velocity.t = T, T
  m.velocity.x = [v] * 33
  m.orientationRate.z = [plan(t) * v for t in T]
  return m


def state(curve=0., *, pressed=False, active=True, gear="drive", valid=True):
  cs = car.CarState.new_message(steeringPressed=pressed, gearShifter=gear, canValid=valid)
  return {"carState": cs, "carControl": car.CarControl.new_message(latActive=active),
          "controlsState": SimpleNamespace(curvature=curve)}


def lead_of(seconds, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, **kwargs):
  lead = tl.TurnLead(_cp(fingerprint), live=False, **kwargs)
  lead.lead = seconds
  return lead


def growing(side=1., rate=.04):
  """The plan as a turn starts: straight now, bending `rate` / m more every second."""
  return lambda t: side * min(rate * t, .12)


def run(lead, frames=20, ask=.02, plan=None, v=4., desire=RIGHT, **kwargs):
  out = None
  for _ in range(frames):
    m = msg(ask, plan or growing(), v)
    lead.update(m, v, desire, state(**kwargs))
    out = m.action.desiredCurvature
  return out


def test_off_by_default(tmp_path):
  assert tl.lead_setting(str(tmp_path / "none")) == 0.
  lead = tl.TurnLead(_cp(), live=False, setting_path=str(tmp_path / "none"))
  assert lead.lead == 0. and run(lead) == pytest.approx(.02) and lead.frames == 0
  for text, value in (("0.2\n", .2), ("0.35", .35), ("0.5", .5), ("0.0", 0.), ("0.4", 0.), ("3", 0.), ("nan", 0.), ("x", 0.)):
    (tmp_path / "s").write_text(text)
    assert tl.lead_setting(str(tmp_path / "s")) == value, text


@pytest.mark.parametrize("desire,side", ((RIGHT, 1.), (LEFT, -1.)))
@pytest.mark.parametrize("seconds", (.2, .35, .5))
def test_the_ask_moves_ahead_along_the_plan(desire, side, seconds):
  got = run(lead_of(seconds), ask=.02 * side, plan=growing(side), desire=desire)
  assert got == pytest.approx(side * (.02 + .04 * seconds), rel=.03)    # what the plan grows in that time, toward the turn


def test_the_sides_are_the_logged_turns_sides():
  assert tl.SIDES is turn_curve.SIDES and tl.SIDES == {LEFT: -1., RIGHT: 1.}


def test_it_comes_in_over_a_tenth_of_a_second_and_never_jumps():
  lead, last, steps = lead_of(.5), .02, []
  for _ in range(10):
    m = msg(.02, growing())
    lead.update(m, 4., RIGHT, state())
    steps.append(m.action.desiredCurvature - last)
    last = m.action.desiredCurvature
  assert steps[0] == pytest.approx(.01, rel=.05) and all(s >= -1e-7 for s in steps) and sum(steps) == pytest.approx(.02, rel=.05)


def test_at_most_max_add():
  assert run(lead_of(.5), plan=lambda t: min(.5 * t, .4)) == pytest.approx(.02 + tl.MAX_ADD, rel=.01)


def test_by_speed():
  def added(mph):
    v = mph * MPH
    return run(lead_of(.5), plan=growing(rate=.02), v=v) - .02
  full = added(10.)
  assert full == pytest.approx(.01, rel=.05)
  assert added(20.) == pytest.approx(full, rel=.02)
  assert added(22.5) == pytest.approx(full / 2, rel=.05)
  assert added(25.) == added(30.) == pytest.approx(0., abs=1e-7)
  assert added(.8) == pytest.approx(0., abs=1e-7)                 # under 0.5 m/s


def test_never_less_than_the_models_own_ask_and_never_against_the_turn():
  lead = lead_of(.5)
  assert run(lead, ask=.08, plan=lambda t: .12 - .04 * min(t, 3.)) == pytest.approx(.08)      # the plan eases out
  assert run(lead, plan=growing(-1.)) == pytest.approx(.02)                                   # ... or bends the other way
  assert run(lead, ask=-.02, plan=growing()) == pytest.approx(-.02)                           # the ask points out of the turn
  assert run(lead, ask=0., plan=growing()) == 0.


def test_only_while_a_turn_is_on():
  for desire in (NONE, log.Desire.laneChangeLeft, log.Desire.laneChangeRight, log.Desire.keepRight):
    assert run(lead_of(.5), desire=desire) == pytest.approx(.02), desire


def test_the_van_caught_up():
  assert run(lead_of(.5), curve=.019) > .03                       # still behind
  assert run(lead_of(.5), curve=.02) == pytest.approx(.02)        # there
  assert run(lead_of(.5), curve=-.03) > .03


@pytest.mark.parametrize("kwargs", ({"pressed": True}, {"active": False}, {"gear": "reverse"}, {"gear": "park"}, {"valid": False}))
def test_guards(kwargs):
  assert run(lead_of(.5), **kwargs) == pytest.approx(.02)


def test_his_hand_on_the_wheel_ends_it_but_a_blip_does_not():
  lead = lead_of(.5)
  before = run(lead)
  assert before > .03
  assert run(lead, frames=1, pressed=True) == pytest.approx(before, abs=1e-5)       # one frame: the wheel spinning fast
  assert run(lead, frames=1) == pytest.approx(before, abs=1e-5)
  assert run(lead, frames=2, pressed=True) == pytest.approx(.02)                    # 0.1 s: his hand
  assert run(lead, frames=2, active=False) == pytest.approx(.02)


def test_steering_off_ends_it_at_once():
  lead = lead_of(.5)
  assert run(lead) > .03 and run(lead, frames=1, active=False) == pytest.approx(.02)


def test_the_model_straightening_out_is_left_alone():
  lead = lead_of(.5)
  run(lead, ask=.08)
  got = []
  for i in range(1, 12):
    ask = .08 - .004 * i
    m = msg(ask, growing())                                       # its plan may still say more
    lead.update(m, 4., RIGHT, state())
    got.append(m.action.desiredCurvature - ask)
  assert got[-1] < .002 and all(a >= -1e-7 for a in got)


def test_other_cars_and_broken_input_never_raise():
  other = lead_of(.5, CAR.TOYOTA_RAV4_PRIME)
  assert not other.supported and run(other) == pytest.approx(.02)
  lead = lead_of(.5)
  assert run(lead, plan=lambda t: math.nan) == pytest.approx(.02)
  assert run(lead, v=math.nan) == pytest.approx(.02)
  m = log.ModelDataV2.new_message()                               # no plan at all
  m.action.desiredCurvature = .02
  lead.update(m, 4., RIGHT, state())
  assert m.action.desiredCurvature == pytest.approx(.02)
  lead.update(msg(.02, growing()), 4., RIGHT, {})


def test_one_log_line_per_turn():
  lines = []
  lead = lead_of(.35, log_event=lambda name, **kw: lines.append((name, kw)))
  run(lead)
  run(lead, desire=NONE)
  run(lead, desire=NONE)
  run(lead, ask=-.02, plan=growing(-1.), desire=LEFT)
  run(lead, frames=1, desire=NONE)
  assert [(name, kw["side"], kw["lead"]) for name, kw in lines] == [("starview.turn_lead", "right", .35), ("starview.turn_lead", "left", .35)]
  assert lines[0][1]["peak"] == pytest.approx(.014, rel=.05) and lines[0][1]["frames"] == 20


def test_a_turn_in_miniature_starts_sooner():
  """A van whose curve follows the ask 0.7 s late, as the logs say; a 90-degree right turn at 4 m/s, the plan showing
  it as it comes. With it the wheel gets there sooner and the van doesn't turn further than the model's curve."""
  k, dt, v = .12, tl.DT, 4.
  model_curve = lambda t: k * min(max((t - 1.) / 1.5, 0.), 1.) * min(max((5.3 - t) / 1.2, 0.), 1.)

  def drive(seconds):
    lead, van, reached, peak = lead_of(seconds), 0., None, 0.
    for i in range(int(7 / dt)):
      now = i * dt
      m = msg(model_curve(now + tl.PLAN_FROM_S), lambda t, now=now: model_curve(now + t), v)
      lead.update(m, v, RIGHT, state(curve=van))
      van += dt / .7 * (m.action.desiredCurvature - van)
      peak = max(peak, van)
      if reached is None and van >= k / 2:
        reached = now
    return reached, peak

  (base, _), (small, _), (big, top) = drive(0.), drive(.2), drive(.5)
  assert .1 <= base - small <= .3 and .25 <= base - big <= .55
  assert top <= k * 1.02


def test_modelds_plan_fields_are_the_ones_read():
  fill = (OPENPILOT / "selfdrive/modeld/fill_model_msg.py").read_text()
  for line in ("fill_xyzt(modelV2.velocity,", "fill_xyzt(modelV2.orientationRate,"):
    assert line in fill


# --- Galaxy's rows ---

class Owner:
  def __init__(self, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, *, parked=True):
    cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
    cp.secOcKeyAvailable = True
    self.cp, self.parked = cp.as_reader(), parked

  def vehicle_params(self):
    return self.cp

  def vehicle_fingerprint(self):
    return str(self.cp.carFingerprint)

  def authority(self, group):
    return group in ("preferences", "torque") or (group == "parked_preferences" and self.parked)


def request(owner, row, value, **changes):
  fields = {"key": row.key, "value": value, "expected": row.source, "vehicle_fingerprint": owner.vehicle_fingerprint(),
            "capability": row.capability, "related_source": None, "dependencies": (), "display_unit": "", "direction": 0}
  return SimpleNamespace(**(fields | changes))


def test_the_row(tmp_path, monkeypatch):
  monkeypatch.setattr(tl, "SETTING", str(tmp_path / "turn_lead"))
  owner = Owner(parked=False)                                     # may be changed while driving
  (row,) = tl.rows(owner, True)
  assert (row.label, row.value, row.default_value, row.available) == ("Start turns sooner", "Off", "Off", True)
  assert row.choices == ("Off", "A little (0.2 s)", "Medium (0.35 s)", "More (0.5 s)")
  assert tl.apply(owner, request(owner, row, "Medium (0.35 s)")) and tl.lead_setting() == .35
  (row,) = tl.rows(owner, True)
  assert row.value == "Medium (0.35 s)"
  assert not tl.apply(owner, request(owner, row, "Lots"))
  assert not tl.apply(owner, request(owner, row, "Off", expected=b"0.0"))       # changed meanwhile
  assert tl.apply(owner, request(owner, row, "Off")) and not Path(tl.SETTING).exists()
  assert tl.rows(Owner(CAR.TOYOTA_RAV4_PRIME), True) == ()


def test_the_ramps_row(tmp_path, monkeypatch):
  monkeypatch.setattr(starview_ramp, "ON_FILE", str(tmp_path / "on"))
  monkeypatch.setattr(starview_ramp, "FAULT_NOTE", str(tmp_path / "fault.json"))
  (row,) = fast_ramp.rows(Owner(parked=False), True)
  assert not row.available and not fast_ramp.apply(Owner(parked=False), request(Owner(), row, "On"))     # parked only
  owner = Owner()
  (row,) = fast_ramp.rows(owner, True)
  assert (row.label, row.value, row.default_value, row.available, row.choices) == (fast_ramp.LABEL, "Off", "Off", True, ("Off", "On"))
  assert fast_ramp.apply(owner, request(owner, row, "On")) and starview_ramp.switched_on()
  starview_ramp._fall_back({"time": 1798100000, "command": 750})
  (row,) = fast_ramp.rows(owner, True)
  assert row.value == "Off" and row.reason.startswith("Switched off by itself: the steering faulted")
  assert fast_ramp.apply(owner, request(owner, row, "On")) and starview_ramp.fault_note() is None
  assert fast_ramp.rows(owner, True)[0].reason == fast_ramp.REASON
  for fingerprint in (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_SIENNA):
    assert fast_ramp.rows(Owner(fingerprint), True) == ()


def test_always_on_lateral_still_qualifies_with_the_ramp_on(tmp_path, monkeypatch):
  from opendbc.car.toyota.interface import CarInterface
  from openpilot.starpilot.car.toyota import aol
  monkeypatch.setattr(starview_ramp, "ON_FILE", str(tmp_path / "on"))
  monkeypatch.setattr(starview_eps, "SETTING", str(tmp_path / "eps_limit"))
  assert starview_ramp.switch(True)
  cp = CarInterface.get_params(CAR.TOYOTA_SIENNA_4TH_GEN, {0: {}, 1: {}, 2: {}}, [], False, False, False)
  cp.secOcKeyAvailable = True
  assert starview_ramp.enabled(cp) and aol.secoc_qualified(cp.as_reader()) and aol.qualified(cp.as_reader())


def test_the_hooks_are_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  assert "from openpilot.starpilot.system.starview.turn_lead import TurnLead  # fork" in modeld
  assert "  turn_lead = TurnLead(turn_cp, log_event=cloudlog.event)  # fork\n" in modeld
  # after prev_action is taken and the creep correction, right before Finish turns' floor (they don't add up)
  assert ("      turn_lead.update(modelv2_send.modelV2, v_ego, desire, sm)  # fork: start turns sooner (after the creep correction)\n" +
          "      turn_finish.update(modelv2_send.modelV2, v_ego, desire, sm)  # fork") in modeld
  assert modeld.count("turn_lead.update(") == 1 and modeld.index("prev_action = action\n") < modeld.index("turn_lead.update(")
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  for name in ("turn_lead", "fast_ramp"):
    assert f"      rows.extend({name}.rows(self, configurable))  # fork\n" in owner
    assert f'    if key == "starview:{name}":  # fork' in owner and f"      return {name}.apply(self, request)  # fork\n" in owner
  assert json.dumps(tl.KEY) == '"starview:turn_lead"' and fast_ramp.KEY == "starview:fast_ramp"
