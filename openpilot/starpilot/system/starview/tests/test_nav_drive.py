"""Our turn helpers rest while upstream's Experimental Navigation drives a route (patch 142), and work without a destination (147)."""
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.cereal import log
from openpilot.starpilot.navigation import intent
from openpilot.starpilot.system.starview import nav_drive, stop_first, turn_curve, turn_finish, turn_hold, turn_lead, turn_speed

OPENPILOT = Path(__file__).resolve().parents[4]
HELPERS = (turn_curve, turn_hold, turn_finish, turn_lead, turn_speed)
S = 1_000_000_000
START = 5 * S


def _cp(name):
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.toyota.values import CAR
  cp = interfaces[CAR[name]].get_non_essential_params(CAR[name])
  cp.secOcKeyAvailable = True
  cp.openpilotLongitudinalControl = True
  return cp.as_reader()


@pytest.fixture(scope="module")
def sienna():
  return _cp("TOYOTA_SIENNA_4TH_GEN")


def make(cp):
  return (stop_first.StopFirst(cp), turn_curve.TurnCurve(cp, live=False), turn_hold.TurnHold(cp, live=False),
          turn_finish.TurnFinish(cp, live=False), turn_lead.TurnLead(cp, live=False), turn_speed.TurnSpeed(cp, 100))


def make_sm(now, status="noDestination", left=False, right=False, wheel=2., age=0, valid=True):
  sm = type("SM", (dict,), {})()
  sm["carState"] = NS(leftBlinker=left, rightBlinker=right, steeringAngleDeg=wheel, vEgo=5., aEgo=0.)
  sm["deviceState"] = NS(startedMonoTime=1, started=True)
  sm[intent.SERVICE] = NS(navigation=NS(version=2, status=status, controlValid=status == "guiding", startedMonoTime=1, frameMonoTime=now - age))
  sm.valid = dict.fromkeys(sm, valid)
  sm.alive = dict.fromkeys(sm, True)
  sm.logMonoTime = dict.fromkeys(sm, now - age)
  return sm


class Drive:
  def __init__(self, cp, on=True):
    self.events, self.now = [], START
    self.made = make(cp)
    self.gate = nav_drive.TurnHelpers(on, *self.made, log_event=lambda name, **k: self.events.append((name, k)))

  def run(self, seconds, **kw):
    for _ in range(round(seconds * 20)):
      self.now += S // 20
      self.gate.update(make_sm(self.now, **kw), self.now)
    *rest, speed = self.made
    assert {helper.supported for helper in rest} | {speed.way_in} == {self.gate.working} and speed.supported
    return self.gate.working


def test_they_follow_the_destination(sienna):
  d = Drive(sienna)
  assert not d.gate.working                                   # until it is known that there is none
  assert d.run(1.2) is True
  assert d.run(1.2, status="routing") is False                # a destination: the route is being made
  assert d.run(5, status="guiding") is False
  assert d.run(1.2) is True                                   # and ended
  assert d.run(1.2, status="disabled") is True
  assert [k["working"] for _, k in d.events] == [True, False, True] and d.events[0][0] == "starview.turn_helpers"


@pytest.mark.parametrize("turning", (dict(left=True), dict(right=True), dict(wheel=-90.)))
def test_never_in_the_middle_of_a_turn(sienna, turning):
  d = Drive(sienna)
  d.run(2)
  assert d.run(10, status="guiding", **turning) is True       # set while turning: the turn is finished as it began
  assert d.run(2.5, status="guiding") is True
  assert d.run(1, status="guiding") is False
  assert d.run(10, **turning) is False
  assert d.run(3.5) is True


@pytest.mark.parametrize("lost", (dict(status="routing"), dict(status="guiding", valid=False), dict(age=60 * S), dict(status="error")))
def test_a_route_that_is_loading_or_lost_is_not_no_destination(sienna, lost):
  assert Drive(sienna).run(5, **lost) is False


def test_one_late_message_changes_nothing(sienna):
  d = Drive(sienna)
  d.run(2)
  assert d.run(.6, age=60 * S) is True and d.run(.6) is True and d.run(.6, age=60 * S) is True
  assert len(d.events) == 1


def test_no_car_data_decides_nothing(sienna):
  d = Drive(sienna)
  d.run(2)
  assert d.gate.update({}, d.now + 60 * S) is True


def test_with_experimental_navigation_off_they_always_work(sienna):
  d = Drive(sienna, on=False)
  assert d.gate.working and d.run(5, status="guiding") is True and d.run(5, left=True) is True and not d.events


def test_a_car_they_dont_know_stays_that(sienna):
  for on in (True, False):
    made = make(_cp("TOYOTA_CAMRY"))
    gate = nav_drive.TurnHelpers(on, *made)
    for n in range(60):
      gate.update(make_sm(START + n * S // 20), START + n * S // 20)
    assert not any(helper.supported for helper in made)


def test_resting_they_change_nothing(sienna):
  _, curve, hold, finish, lead, speed = made = make(sienna)
  nav_drive.TurnHelpers(True, *made)
  action = NS(desiredCurvature=.05, desiredAcceleration=0.)
  curve.update(action, None, 1., 1, None)
  assert action.desiredCurvature == .05 and hold.update(2, None, None, None) == 2
  model = NS(action=action)
  finish.update(model, 3., 1, None)
  lead.update(model, 3., 1, None)
  assert action.desiredCurvature == .05 and not speed.way_in and speed.supported


def test_upstream_gives_the_blinker_its_turn_back_without_a_destination(monkeypatch):
  """What the helpers follow: when this fails after a sync, look at navigation/intent.py's TurnIntent.select again."""
  turn = intent.TurnIntent()
  turn.steering_capable = True
  turn.guidance = NS(sample=lambda *a, **k: True)
  turn.auto_drive = NS(sample=lambda *a, **k: True)
  monkeypatch.setattr(turn, "signal_desire", lambda *a, **k: log.Desire.turnLeft)
  ask = lambda **k: turn.select(make_sm(START, left=True, **k), START, log.Desire.none, supported=True, model_stop=False)  # noqa: E731
  assert ask() == log.Desire.turnLeft
  assert ask(status="routing") == log.Desire.none


def test_the_hooks_are_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  made = ("  turn_helpers = nav_drive.TurnHelpers(experimental_nav, stop_first, turn_curve, turn_hold, turn_finish, turn_lead, " +
          "log_event=cloudlog.event)  # fork\n")
  each = "    turn_helpers.update(sm, time.monotonic_ns())  # fork"
  assert modeld.index("  experimental_nav = navigation_turn.auto_drive is not None and") < modeld.index("StopFirst(CP") < modeld.index(made)
  assert modeld.index(made) < modeld.index("    sm.update(0)\n") < modeld.index(each) < modeld.index("    desire = select_desire(")
  planner = (OPENPILOT / "selfdrive/controls/lib/longitudinal_planner.py").read_text()
  made = "    self.starview_turn_helpers = nav_drive.TurnHelpers(navigation_auto_drive, self.starview_turn_speed)  # fork\n"
  assert planner.index("self.starview_turn_speed = TurnSpeed(CP,") < planner.index(made)
  assert planner.index("    self.starview_turn_helpers.update(sm, sample_now_ns)  # fork") < planner.index("self.starview_turn_speed.target(")


@pytest.mark.parametrize("module", HELPERS)
def test_their_switches_say_so(module):
  if module is turn_speed:                                     # only its way in rests (patch 152)
    assert "With Experimental Navigation on and a destination set only the not speeding up stays" in module.REASON
  else:
    assert "reason=REASON + nav_drive.NOTE if configurable" in Path(module.__file__).read_text()
