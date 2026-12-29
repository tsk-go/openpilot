"""Our turn helpers rest while upstream's Experimental Navigation drives the turns (patch 142), and only then."""
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.starpilot.system.starview import nav_drive, stop_first, turn_curve, turn_finish, turn_hold, turn_lead, turn_speed

OPENPILOT = Path(__file__).resolve().parents[4]
HELPERS = (turn_curve, turn_hold, turn_finish, turn_lead, turn_speed)


@pytest.fixture(scope="module")
def sienna():
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.toyota.values import CAR
  cp = interfaces[CAR.TOYOTA_SIENNA_4TH_GEN].get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN)
  cp.secOcKeyAvailable = True
  cp.openpilotLongitudinalControl = True
  return cp.as_reader()


def test_off_gives_the_helpers_the_car_and_on_none_they_know(sienna):
  assert nav_drive.turns(sienna, False) is sienna and turn_curve.supported(sienna)
  assert not turn_curve.supported(nav_drive.turns(sienna, True))


def test_the_helpers_rest(sienna):
  resting = nav_drive.turns(sienna, True)
  made = lambda cp: (turn_curve.TurnCurve(cp), turn_hold.TurnHold(cp), turn_finish.TurnFinish(cp), turn_lead.TurnLead(cp),  # noqa: E731
                     stop_first.StopFirst(cp), turn_speed.TurnSpeed(cp, 100))
  assert all(helper.supported for helper in made(sienna))
  assert not any(helper.supported for helper in made(resting))
  # what they'd change comes back as it went in
  curve, hold, finish, lead, _, speed = made(resting)
  action = NS(desiredCurvature=.05, desiredAcceleration=0.)
  curve.update(action, None, 1., 1, None)
  assert action.desiredCurvature == .05 and hold.update(2, None, None, None) == 2
  model = NS(action=action)
  finish.update(model, 3., 1, None)
  lead.update(model, 3., 1, None)
  assert action.desiredCurvature == .05 and speed.target(6.2, None, 10., True, 0) == 6.2


def test_the_hooks_are_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  hook = "  turn_cp = nav_drive.turns(CP, experimental_nav)  # fork"
  assert modeld.index("  experimental_nav = navigation_turn.auto_drive is not None and") < modeld.index(hook) < modeld.index("(turn_cp")
  assert modeld.count("(turn_cp") == 5
  planner = (OPENPILOT / "selfdrive/controls/lib/longitudinal_planner.py").read_text()
  assert "TurnSpeed(nav_drive.turns(CP, navigation_auto_drive)," in planner


@pytest.mark.parametrize("module", HELPERS)
def test_their_switches_say_so(module):
  assert "reason=REASON + nav_drive.NOTE if configurable" in Path(module.__file__).read_text()
