"""Nothing is passed on to a camera side with no camera: modes/ford_starview.h (branch ford-interceptor, patch F5)."""
from pathlib import Path

import pytest

from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py

FORD = CarParams.SafetyModel.ford
WAIT_US = 50_000
SPEED, STEERING, ACCDATA, LMC, LKA = 0x415, 0x82, 0x186, 0x3D3, 0x3CA
# stock ACC; the comma's own settings for the Interceptor (BluePilot lateral + Always On Lateral); a CAN FD Ford
SETTINGS = [(0, 0), (0x4000, 32), (2, 0)]


class Panda:
  def __init__(self, param, experience, start=1_000_000):
    self.safety = libsafety_py.libsafety
    self.now = start
    self.safety.set_timer(start)
    self.safety.set_alternative_experience(experience)
    assert self.safety.set_safety_hooks(FORD, param) == 0
    self.safety.init_tests()
    self.safety.set_timer(start)

  def at(self, us):
    self.safety.set_timer((self.now + us) & 0xFFFFFFFF)
    return self

  def forward(self, bus, addr):
    return self.safety.safety_fwd_hook(bus, addr)


@pytest.fixture(autouse=True)
def leave_no_trace():
  yield
  libsafety_py.libsafety.set_alternative_experience(0)
  libsafety_py.libsafety.set_timer(0)


@pytest.mark.parametrize(('param', 'experience'), SETTINGS)
def test_no_camera_nothing_is_passed_on(param, experience):
  panda = Panda(param, experience)
  assert panda.at(WAIT_US).forward(0, SPEED) == 2  # still waiting for a camera
  for us in (WAIT_US + 1, 100_000, 1_000_000, 600_000_000):
    assert all(panda.at(us).forward(0, addr) == -1 for addr in range(0x800))


@pytest.mark.parametrize(('param', 'experience'), SETTINGS)
def test_with_a_camera_everything_is_passed_on_as_before(param, experience):
  panda = Panda(param, experience)
  for us in range(0, 40_000_000, 20_000):
    assert panda.at(us).forward(2, ACCDATA) == 0
    assert panda.at(us + 10_000).forward(0, SPEED) == 2
    assert panda.at(us + 10_000).forward(0, STEERING) == 2


def test_a_camera_that_wakes_up_late_gets_the_cars_messages():
  panda = Panda(0, 0)
  assert panda.at(5_000_000).forward(0, SPEED) == -1
  assert panda.at(5_010_000).forward(2, ACCDATA) == 0
  assert panda.at(5_020_000).forward(0, SPEED) == 2
  assert panda.at(900_000_000).forward(0, SPEED) == 2


def test_the_timer_wrapping_around_doesnt_start_it_again():
  panda = Panda(0, 0, start=0xFFFF0000)
  assert panda.at(WAIT_US).forward(0, SPEED) == 2
  assert panda.at(WAIT_US + 1).forward(0, SPEED) == -1
  assert panda.at(1 << 32).forward(0, SPEED) == -1  # 72 minutes on, the same timer value as at the start


def test_every_start_looks_for_the_camera_again():
  panda = Panda(0, 0)
  assert panda.at(10).forward(2, ACCDATA) == 0
  panda = Panda(0, 0, start=9_000_000)
  assert panda.at(WAIT_US + 1).forward(0, SPEED) == -1
  panda = Panda(0, 0, start=20_000_000)
  assert panda.at(0).forward(0, SPEED) == 2


def test_the_cameras_replaced_messages_stay_blocked():
  for us in (0, 1_000_000):
    panda = Panda(0, 0)
    assert panda.at(us).forward(2, LMC) == -1
    assert panda.at(us).forward(2, LKA) == -1


def test_other_cars_are_untouched():
  safety = libsafety_py.libsafety
  safety.set_timer(0)
  assert safety.set_safety_hooks(CarParams.SafetyModel.toyota, 73) == 0
  safety.set_timer(10_000_000)
  assert safety.safety_fwd_hook(0, SPEED) == 2


def test_the_hooks_are_in_place():
  ford = (Path(__file__).parents[1] / "modes/ford.h").read_text()
  assert ford.count("#include \"opendbc/safety/modes/ford_starview.h\"  // fork\n") == 1
  assert "static safety_config ford_init(uint16_t configured_param) {\n  ford_starview_reset();  // fork\n" in ford
  assert "const safety_hooks ford_hooks = {\n  .fwd = ford_starview_fwd,  // fork" in ford
  ours = (Path(__file__).parents[1] / "modes/ford_starview.h").read_text()
  assert "|| ford_aol_fwd(bus, addr);" in ours  # upstream's own hook still decides the rest
