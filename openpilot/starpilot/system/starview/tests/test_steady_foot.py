"""Steady foot (patch 137): the planner's target held steady through small ups and downs, and passed on as it is the
moment something real happens. Off by default."""
import math
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from openpilot.common.constants import CV
from openpilot.starpilot.system.starview import steady_foot as sf

OPENPILOT = Path(__file__).resolve().parents[4]
DT = 0.05


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, long=True):
  cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
  cp.openpilotLongitudinalControl = long
  return cp


def lead(gap=45., v=22., a=0., present=True):
  return NS(present=present, dRel=gap, vLead=v, aLeadK=a)


def make_sm(v=22., one=None, two=None, speeds=None, yaw=0., v_cruise=30.):
  return {"carState": NS(vEgo=v, vCruise=v_cruise * 3.6, gasPressed=False, brakePressed=False, standstill=False, canValid=True, canTimeout=False,
                         leftBlinker=False, rightBlinker=False),
          "carControl": NS(longActive=True), "selfdriveState": NS(enabled=True), "controlsState": NS(forceDecel=False),
          "radarState": NS(leadOne=one or lead(present=False), leadTwo=two or lead(present=False)),
          "modelV2": NS(action=NS(shouldStop=False), velocity=NS(x=speeds or [v] * 33), orientationRate=NS(z=[yaw] * 33))}


def planner(wish=0., **stop):
  return NS(output_a_target=wish, output_should_stop=False, fcw=False,
            force_stop_plan=NS(**({"forcing": False, "should_stop": False, "approach_distance_m": 0.} | stop)))


@pytest.fixture
def on(tmp_path):
  (tmp_path / "on").write_text("on\n")
  return str(tmp_path / "on")


def opened(on, sm=None, wish=0., cp=None):
  """A foot that has been cruising for a while: the band is open."""
  foot = sf.SteadyFoot(cp or _cp(), DT, on_path=on)
  for _ in range(100):
    foot.hold(planner(wish), sm or make_sm())
  return foot


def run(foot, sm, wishes):
  return [foot.hold(planner(w), sm() if callable(sm) else sm) for w in wishes]


def test_small_ups_and_downs_are_ridden_out(on):
  """The gas, off, gas, off behind a car, and the slow drift on an empty road: a small part of it is left."""
  for sm in (make_sm(one=lead()), make_sm()):
    for period in (6., 12.):
      wishes = [.05 + .18 * math.sin(2 * math.pi * i * DT / period) for i in range(1600)]
      out = run(opened(on, sm), sm, wishes)[800:]
      assert max(out) - min(out) < .3 * .36, period
      assert abs(sum(out) / len(out) - .05) < .02                       # and on average exactly what was asked


def test_never_further_away_than_the_band_and_anything_bigger_comes_through(on):
  foot = opened(on)
  wishes = [.3 * math.sin(i / 7.) + .15 * math.sin(i / 1.3) for i in range(600)]
  out = run(foot, make_sm(), wishes)
  assert all(abs(o - w) <= sf.BAND + 1e-9 for o, w in zip(out, wishes, strict=True))
  # a real change is followed at once, all but the band
  assert opened(on).hold(planner(.45), make_sm()) == pytest.approx(.45 - sf.BAND)
  assert opened(on).hold(planner(-.34), make_sm()) == pytest.approx(-.34 + sf.BAND, abs=.01)
  # and what stays asked for is given in full with time
  assert run(opened(on), make_sm(), [.2] * 1200)[-1] == pytest.approx(.2, abs=.01)


CLOSED = {
  "close behind": dict(one=lead(gap=26.)), "closing in": dict(one=lead(v=19.7)), "the car ahead brakes": dict(one=lead(a=-1.)),
  "the second car too": dict(one=lead(), two=lead(gap=26.)), "slow": dict(v=6.),
}


@pytest.mark.parametrize("why", CLOSED)
def test_as_asked_when_it_matters(on, why):
  sm = make_sm(**CLOSED[why])
  foot = opened(on)
  out = run(foot, sm, [-.2] * 10)
  assert out[-1] == pytest.approx(-.2) and foot.band == 0.


@pytest.mark.parametrize("wish", [-.6, .85])
def test_real_braking_and_a_real_push_are_as_asked(on, wish):
  assert run(opened(on), make_sm(), [wish] * 10)[-1] == pytest.approx(wish)


def test_braking_hard_is_passed_on_at_once_and_the_rest_without_a_jolt(on):
  assert opened(on).hold(planner(-1.2), make_sm()) == -1.2
  foot, sm = opened(on, wish=0.), make_sm(one=lead(gap=26.))            # someone cuts in
  out = run(foot, sm, [-.3] * 8)
  assert all(b <= a + 1e-9 for a, b in zip(out, out[1:], strict=False))
  assert out[0] <= -.3 + sf.BAND and out[-1] == pytest.approx(-.3)
  assert max(abs(b - a) for a, b in zip(out, out[1:], strict=False)) <= sf.BAND * DT / sf.CLOSE_S + 1e-9
  # and the band opens again slowly
  foot = sf.SteadyFoot(_cp(), DT, on_path=on)
  run(foot, make_sm(), [0.] * 20)
  assert foot.band == pytest.approx(20 * DT / sf.OPEN_S)


def test_never_faster_than_asked_before_a_stop_a_curve_or_over_the_set_speed(on):
  slowing = [max(22. - .5 * (10 * (i / 32) ** 2), 0.) for i in range(33)]
  for sm in (make_sm(speeds=slowing), make_sm(yaw=1.6 / 22.), make_sm(yaw=-1.6 / 22.), make_sm(v_cruise=21.)):
    foot = opened(on, wish=.1)
    out = run(foot, sm, [-.1] * 10)
    assert out[6:] == pytest.approx([-.1] * 4)
    assert max(abs(b - a) for a, b in zip(out, out[1:], strict=False)) <= sf.BAND * DT / sf.CLOSE_S + 1e-9       # no jolt
    # softer than asked is fine there
    assert foot.hold(planner(.05), sm) < .05
  bend = make_sm(yaw=.7 / 22.)
  assert opened(on, wish=.1).hold(planner(-.1), bend) > .05


@pytest.mark.parametrize("case", ["switch off", "gas", "brake", "standstill", "no can", "can timeout", "not on the pedals", "not engaged", "collision warning",
                                  "stopping", "a stop held", "a stop forced", "a forced slowdown", "the model stops", "another car", "stock cruise"])
def test_exactly_what_was_asked_when_off(on, tmp_path, case):
  sm, plan = make_sm(one=lead()), lambda w: planner(w)
  cp = _cp(CAR.TOYOTA_RAV4_PRIME) if case == "another car" else _cp(long=case != "stock cruise")
  foot = opened(str(tmp_path / "off") if case == "switch off" else on, sm, cp=cp)
  field = {"gas": "gasPressed", "brake": "brakePressed", "standstill": "standstill", "can timeout": "canTimeout"}.get(case)
  if field:
    setattr(sm["carState"], field, True)
  elif case == "no can":
    sm["carState"].canValid = False
  elif case == "not on the pedals":
    sm["carControl"].longActive = False
  elif case == "not engaged":
    sm["selfdriveState"].enabled = False
  elif case == "a forced slowdown":
    sm["controlsState"].forceDecel = True
  elif case == "the model stops":
    sm["modelV2"].action.shouldStop = True
  elif case in ("a stop held", "a stop forced"):
    plan = lambda w: planner(w, **{"should_stop" if case == "a stop held" else "forcing": True})
  elif case in ("collision warning", "stopping"):
    def plan(w):
      p = planner(w)
      setattr(p, "fcw" if case == "collision warning" else "output_should_stop", True)
      return p
  wishes = [.1, -.2, .15, -.1]
  assert [foot.hold(plan(w), sm) for w in wishes] == wishes


def test_the_blinker_and_a_stop_ahead_close_it(on):
  for side in ("leftBlinker", "rightBlinker"):
    sm = make_sm()
    setattr(sm["carState"], side, True)
    assert run(opened(on), sm, [-.2] * 10)[-1] == pytest.approx(-.2)
  foot = opened(on)
  assert [foot.hold(planner(-.2, approach_distance_m=60.), make_sm()) for _ in range(10)][-1] == pytest.approx(-.2)


def test_bad_data_is_what_was_asked(on):
  for key in ("carState", "carControl", "radarState", "modelV2", "controlsState", "selfdriveState"):
    foot, sm = opened(on), make_sm(one=lead())
    del sm[key]
    assert foot.hold(planner(-.2), sm) == -.2
  assert run(opened(on), make_sm(one=lead(gap=float("nan"))), [-.2] * 10)[-1] == pytest.approx(-.2)
  assert run(opened(on), make_sm(speeds=[22.] * 3), [-.2] * 10)[-1] == pytest.approx(-.2)       # no plan: never faster
  foot = opened(on)
  assert math.isnan(foot.hold(planner(float("nan")), make_sm())) and foot.hold(planner(.1), make_sm()) == pytest.approx(.1, abs=.01)


def test_the_switch_takes_effect_within_a_second(tmp_path):
  path = tmp_path / "on"
  foot = sf.SteadyFoot(_cp(), DT, on_path=str(path))
  run(foot, make_sm(), [0.] * 30)
  path.write_text("on\n")
  run(foot, make_sm(), [0.] * 70)
  assert foot.hold(planner(.2), make_sm()) < .05
  path.unlink()
  assert run(foot, make_sm(), [.2] * 21)[-1] == .2


# --- the real planner (needs its compiled solver: on the comma, or an x86 build of it) ---

def _follow(monkeypatch, tmp_path, switch, lead_accel, seconds, v0=22.4, gap=45.):
  module = pytest.importorskip("openpilot.selfdrive.controls.lib.longitudinal_planner", exc_type=(ImportError, OSError))
  from openpilot.cereal import log
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import DRIVE, NOW, Frame
  monkeypatch.setattr(sf, "ON_FILE", str(tmp_path / ("on" if switch else "off")))
  p = module.LongitudinalPlanner(_cp(), init_v=v0)
  v, a, x, v_lead, x_lead, out = v0, 0., 0., v0, gap, []
  for n in range(int(seconds / DT)):
    frame, now, a_lead = Frame(), NOW + n * 50_000_000, lead_accel(n * DT)
    cs = frame["carState"]
    cs.vEgo, cs.aEgo, cs.vCruise, cs.gearShifter = v, a, 105., "drive"
    one = frame["radarState"].leadOne
    one.present, one.dRel, one.vLead, one.vLeadK, one.vRel, one.aLeadK, one.aLeadTau, one.modelProb, one.radar = (
      True, max(x_lead - x, 1.), v_lead, v_lead, v_lead - v, a_lead if v_lead > 0 else 0., 1.5, .95, True)
    frame["radarState"].leadTwo.present = False
    frame["selfdriveState"].experimentalMode, frame["selfdriveState"].personality = True, log.LongitudinalPersonality.relaxed
    model = frame["modelV2"]
    model.action.desiredAcceleration, model.action.shouldStop = .2, False
    model.velocity.x, model.orientationRate.z = [v] * 33, [0.] * 33
    frame.logMonoTime = dict.fromkeys(frame, now)
    p.update(frame, now_ns=now, drive_id=DRIVE)
    sent = {}
    p.publish(frame, NS(send=lambda name, event, sent=sent: sent.__setitem__(name, event)))
    target = sent["longitudinalPlan"].longitudinalPlan.aTarget
    assert abs(target - p.output_a_target) <= (sf.BAND + 1e-6 if switch else 1e-6)       # the planner's own state is its own
    a += (target - a) * .2
    v = max(v + a * DT, 0.)
    v_lead = max(v_lead + a_lead * DT, 0.)
    x, x_lead = x + v * DT, x_lead + v_lead * DT
    out.append((a, x_lead - x))
  return out


def test_the_real_planner_behind_a_car_that_never_holds_its_speed(monkeypatch, tmp_path, on):
  wiggle = lambda t: .3 * math.sin(2 * math.pi * t / 8.)
  without, with_it = (_follow(monkeypatch, tmp_path, switch, wiggle, 45.)[300:] for switch in (False, True))
  back_and_forth = lambda run: sum(abs(b[0] - a[0]) for a, b in zip(run, run[1:], strict=False))
  assert back_and_forth(without) > 1. and back_and_forth(with_it) < .35 * back_and_forth(without)
  assert min(g for _, g in with_it) > 38.                                   # the gap floats a little, no more


@pytest.mark.parametrize("brake", [-1., -2., -4.])
def test_the_real_planner_brakes_for_a_braking_car_as_without_it(monkeypatch, tmp_path, on, brake):
  profile = lambda t: brake if 5. < t < 5. + min(12. / -brake, 5.) else 0.
  without, with_it = (_follow(monkeypatch, tmp_path, switch, profile, 16.) for switch in (False, True))
  assert min(g for _, g in with_it) == pytest.approx(min(g for _, g in without), abs=.5)
  assert min(a for a, _ in with_it) == pytest.approx(min(a for a, _ in without), abs=.05)


# --- Galaxy's row and the hooks ---

class Owner:
  def __init__(self, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, long=True):
    self.cp = _cp(fingerprint, long)

  def vehicle_params(self):
    return self.cp.as_reader()

  def vehicle_fingerprint(self):
    return str(self.cp.carFingerprint)

  def authority(self, group):
    return group in ("preferences", "long")


def test_galaxys_row(tmp_path, monkeypatch):
  monkeypatch.setattr(sf, "ON_FILE", str(tmp_path / "on"))
  owner = Owner()
  (row,) = sf.rows(owner, True)
  assert (row.key, row.label, row.value, row.default_value, row.available, row.choices) == ("starview:steady_foot", sf.LABEL, "Off", "Off", True, ("Off", "On"))
  request = lambda row, value, **kw: NS(**({"key": row.key, "value": value, "expected": row.source, "vehicle_fingerprint": owner.vehicle_fingerprint(),
                                            "capability": row.capability, "related_source": None, "dependencies": (), "display_unit": "", "direction": 0} | kw))
  assert sf.apply(owner, request(row, "On")) and sf.switched_on()
  (row,) = sf.rows(owner, True)
  assert row.value == "On" and not sf.apply(owner, request(row, "Off", expected=b"0")) and sf.switched_on()
  assert sf.apply(owner, request(row, "Off")) and not sf.switched_on()
  assert not sf.rows(owner, False)[0].available
  assert sf.rows(Owner(CAR.TOYOTA_RAV4_PRIME), True) == () and sf.rows(Owner(long=False), True) == ()


def test_the_hooks_are_in_place():
  planner_file = (OPENPILOT / "selfdrive/controls/lib/longitudinal_planner.py").read_text()
  assert "from openpilot.starpilot.system.starview.steady_foot import SteadyFoot  # fork" in planner_file
  assert "    self.starview_steady_foot = SteadyFoot(CP, dt)  # fork\n" in planner_file
  # only what goes out: right after upstream's line, and upstream's own state (its next plan starts there) stays its own
  assert ("    longitudinalPlan.aTarget = float(self.output_a_target)\n" +
          "    longitudinalPlan.aTarget = self.starview_steady_foot.hold(self, sm)  # fork") in planner_file
  assert planner_file.count("starview_steady_foot") == 2
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  # beside Extra Boost, so Galaxy's cards put it under Driving Feel (a setting they don't know stays with the row before it)
  assert '"Add Extra Boost", self.authority("preferences")))\n      from openpilot.starpilot.system.starview import steady_foot  # fork' in owner
  assert "      rows.extend(steady_foot.rows(self, allowed))  # fork\n" in owner
  assert '    if key == "starview:steady_foot":  # fork' in owner and "      return steady_foot.apply(self, request)  # fork\n" in owner
  assert CV.MPH_TO_MS * 22 < sf.SPEED[0] < CV.MPH_TO_MS * 23
