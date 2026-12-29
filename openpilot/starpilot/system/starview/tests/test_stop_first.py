"""Stop first, then turn (patch 138): the turn is held back while the driving model or Enhanced Stops brings the van to a
stop before the corner. Through upstream's real TurnIntent."""
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from openpilot.starpilot.system.starview import stop_first as sf
from openpilot.starpilot.system.starview.tests.test_turn_pullaway import LEFT, NONE, Drive, SignalDrive

OPENPILOT = Path(__file__).resolve().parents[4]


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, long=True):
  cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
  cp.openpilotLongitudinalControl = long
  return cp


def plan(v0, stop_m=None, end=6.):
  """The model's plan: to `end` m/s, or to a stop this far ahead."""
  t = [10. * (i / 32) ** 2 for i in range(33)]
  if stop_m is None:
    v = [v0 + (end - v0) * min(s / 5., 1.) for s in t]
  else:
    v = [max(v0 - v0 * v0 / (2 * stop_m) * s, 0.) for s in t]
  x = [0.]
  for i in range(32):
    x.append(x[-1] + (v[i] + v[i + 1]) / 2 * (t[i + 1] - t[i]))
  return NS(position=NS(x=x), velocity=NS(x=v))


class Enhanced:
  on = False

  def active(self, now_ns):
    return self.on


def approach(tmp_path, base=Drive, cp=None, corner=30.):
  d = base(tmp_path)
  d.events, d.enhanced = [], Enhanced()
  d.intent.starview_stop = sf.StopFirst(cp or _cp(), enhanced=d.enhanced, log_event=lambda name, **kw: d.events.append((name, kw)))
  d.nav.instruction.distanceMeters = corner
  d.sm['carState'].steeringAngleDeg = 0.
  return d


def drive(d, n, model, **kw):
  out = []
  for _ in range(n):
    out.append(d.frame(**kw))
    d.intent.starview_stop.saw(model)
  return out


def test_the_red_light_before_the_left_turn(tmp_path):
  """Dec 29, 0:16 am: 8 mph, the corner 30 m ahead, the model stopping 11 m ahead when the blinker comes on. The turn waits
  for the stop, and comes as the van pulls away on green."""
  d = approach(tmp_path)
  d.sm['carState'].leftBlinker = False
  assert drive(d, 10, plan(3.6, 11.), v=3.6) == [NONE] * 10
  d.sm['carState'].leftBlinker = True
  assert drive(d, 60, plan(3.6, 11.), v=3.6) == [NONE] * 60
  assert drive(d, 20, plan(1.2, 1.5), v=1.2) == [NONE] * 20
  assert drive(d, 200, plan(0., .1), v=0., standstill=True, model_stop=True) == [NONE] * 200
  drive(d, 4, plan(0.), v=0., standstill=True)                                      # green: the plan goes before the van moves
  assert drive(d, 20, plan(.5), v=.5) == [LEFT] * 20
  assert [(name, kw["what"], kw["path"]) for name, kw in d.events] == [("starview.stop_first", "hold", "route")]
  assert d.events[0][1]["why"] == "model" and d.events[0][1]["plan_m"] == pytest.approx(11., abs=1.)


def test_upstream_alone_gives_the_turn_at_the_red_light(tmp_path):
  """What happened: when this fails, upstream looks at the model's plan itself - drop ours."""
  d = Drive(tmp_path)
  d.sm['carState'].steeringAngleDeg = 0.
  assert d.frames(10, v=3.6) == [LEFT] * 10


def test_a_light_that_turns_green_while_still_rolling(tmp_path):
  d = approach(tmp_path)
  drive(d, 30, plan(3., 10.), v=3.)
  out = drive(d, 40, plan(3.), v=3.)
  assert out[:20] == [NONE] * 20 and out[-10:] == [LEFT] * 10                      # a second and the 0.3 s to be sure
  assert [kw["what"] for _, kw in d.events] == ["hold", "go"]


def test_a_stop_sign_enhanced_stops_brakes_for(tmp_path):
  """Dec 29, 0:14 am: the model itself didn't plan to stop at the sign, Enhanced Stops did."""
  d = approach(tmp_path)
  d.enhanced.on = True
  assert drive(d, 40, plan(5.), v=5.) == [NONE] * 40 and d.events[0][1]["why"] == "enhanced stop"
  drive(d, 40, plan(0.), v=0., standstill=True)
  d.enhanced.on = False                                                            # the driver's tap on the gas
  d.sm['carState'].gasPressed = True
  assert drive(d, 20, plan(1.), v=1.) == [LEFT] * 20


def test_a_turn_without_a_stop_is_not_held_for_one_frame(tmp_path):
  for v, stop, corner in ((5., None, 30.), (6., 45., 30.), (4., 28., 30.), (2., None, 12.)):
    d = approach(tmp_path, corner=corner)
    d.intent.starview_stop.saw(plan(v, stop))
    assert drive(d, 20, plan(v, stop), v=v) == [LEFT] * 20, (v, stop)              # a stop past the corner, a road's end: not before the turn


@pytest.mark.parametrize("case", ["driver on the pedals", "gas", "in the turn", "another car", "stock cruise"])
def test_only_with_openpilot_on_the_pedals_and_before_the_turn(tmp_path, case):
  cp = _cp(CAR.TOYOTA_RAV4_PRIME) if case == "another car" else _cp(long=case != "stock cruise")
  d = approach(tmp_path, cp=cp)
  if case == "driver on the pedals":
    d.sm['carControl'].longActive = False
  elif case == "gas":
    d.sm['carState'].gasPressed = True
  elif case == "in the turn":
    d.sm['carState'].steeringAngleDeg = 60.
  d.enhanced.on = True
  assert drive(d, 20, plan(3.6, 10.), v=3.6) == [LEFT] * 20


def test_a_turn_signalled_without_a_route(tmp_path):
  d = approach(tmp_path, SignalDrive)
  d.intent.starview_stop.saw(plan(3.6, 11.))
  assert drive(d, 20, plan(3.6, 11.), v=3.6) == [NONE] * 20 and d.events[0][1]["path"] == "signal"
  d = approach(tmp_path, SignalDrive)
  assert LEFT in drive(d, 20, plan(3.6), v=3.6)


def test_the_plans_stop():
  assert sf.planned_stop(plan(4., 12.)) == pytest.approx(12., abs=1.) and sf.planned_stop(plan(1.2, 1.5)) == pytest.approx(1.5, abs=.5)
  assert sf.planned_stop(plan(4.)) is None and sf.planned_stop(plan(.3)) is None and sf.planned_stop(plan(0.)) is None    # going, pulling away
  for bad in (NS(), NS(position=NS(x=[]), velocity=NS(x=[])), NS(position=NS(x=[0.] * 33), velocity=NS(x=[1.] * 3)),
              NS(position=NS(x=[float("nan")] * 33), velocity=NS(x=[0.5] * 5 + [0.] * 28))):
    assert sf.planned_stop(bad) is None


def test_enhanced_stops_state_from_the_planner(monkeypatch):
  from openpilot.cereal import messaging
  sent = []
  monkeypatch.setattr(messaging, "sub_sock", lambda name, conflate: name)
  monkeypatch.setattr(messaging, "recv_one_or_none", lambda sock: sent.pop() if sent else None)
  message = lambda episode, t: NS(starpilotLongitudinalPlan=NS(forceStopEpisodeMonoTime=episode), logMonoTime=t)
  own = sf.EnhancedStops()
  assert not own.active(10**9)
  sent.append(message(5, 10**9))
  assert own.active(10**9 + 1) and own.active(10**9 + 200_000_000) and not own.active(2 * 10**9)      # the newest, while fresh
  sent.append(message(0, 2 * 10**9))
  assert not own.active(2 * 10**9)
  monkeypatch.undo()
  from openpilot.cereal import log
  assert "forceStopEpisodeMonoTime" in log.Event.schema.fields["starpilotLongitudinalPlan"].schema.fields


def test_the_hooks_are_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  assert "from openpilot.starpilot.system.starview.stop_first import StopFirst  # fork" in modeld
  assert "  stop_first = navigation_turn.starview_stop = StopFirst(CP, log_event=cloudlog.event)  # fork\n" in modeld
  assert modeld.index("  navigation_turn = TurnIntent(params, CP)\n") < modeld.index("  stop_first = navigation_turn.starview_stop")
  # the plan as it goes out, after everything that changes it and before it is sent
  assert modeld.index("fill_model_msg(") < modeld.index("      stop_first.saw(modelv2_send.modelV2)  # fork") < modeld.index("pm.send('modelV2', modelv2_send)")
  intent = (OPENPILOT / "starpilot/navigation/intent.py").read_text()
  assert "from openpilot.starpilot.system.starview import stop_first  # fork" in intent
  assert "    if self.stop_hold or not plan_valid:\n      return current_desire\n" in intent
  assert "      if self.signal_stop_hold or cs.standstill or" in intent
