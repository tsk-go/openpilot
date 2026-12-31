"""modes/ford_starview.h (branch ford-interceptor): nothing is passed on to a camera side with no camera (patch F5), and without one up
to 0.5 rad of path angle beside a curvature in town (patch F19)."""
from pathlib import Path

import pytest

from opendbc.can import CANPacker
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


class Town(Panda):
  """BluePilot lateral on, driving, asked to steer; a message every 50 ms."""

  def __init__(self, speed, camera=False, bluepilot=True):
    super().__init__(0x4000 if bluepilot else 0, 0)
    self.packer, self.us, self.count = CANPacker("ford_lincoln_base_pt"), 0, 0
    self.camera, self.sent = camera, (0., 0.)
    self.safety.set_controls_allowed(True)
    self.drive(speed)

  def drive(self, speed, messages=8):
    for _ in range(messages):
      self.us += 20_000
      self.count += 1
      self.at(self.us)
      for name, values in (("BrakeSysFeatures", {"Veh_V_ActlBrk": speed * 3.6, "VehVActlBrk_D_Qf": 3, "VehVActlBrk_No_Cnt": self.count % 16}),
                           ("EngVehicleSpThrottle2", {"Veh_V_ActlEng": speed * 3.6, "VehVActlEng_D_Qf": 3})):
        address, data, bus = self.packer.make_can_msg(name, 0, values)
        assert self.safety.safety_rx_hook(libsafety_py.make_CANPacket(address, bus, data))
        self.forward(0, address)
      if self.camera:
        self.forward(2, 0x187)  # one of the camera's that openpilot never sends itself

  def lane(self, curvature, angle, mode=1):
    """1/m and rad, as on the wire"""
    self.us += 50_000
    self.at(self.us)
    c, a = round((curvature + .02) / 2e-5), round((angle + .5) / .0005)
    data = bytes((c >> 3, (c & 7) << 5 | 0x10, 0, a >> 3, (a & 7) << 5 | mode << 2 | 1, 128, 0x20, 0))
    return bool(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(LMC, 0, data)))

  def ramp(self, curvature, angle, step=.05):
    """On toward both, until there or refused: the last curvature and path angle taken"""
    while abs(self.sent[0] - curvature) > 1e-9 or abs(self.sent[1] - angle) > 1e-9:
      c, a = self.sent
      new = c + min(max(curvature - c, -.001), .001), a + min(max(angle - a, -step), step)
      if not self.lane(*new):
        break
      self.sent = new
    return self.sent

  def angle_mode(self, on):
    data = bytes((0, 0, 0, 0, int(on), 0, 0, 0))
    assert self.safety.safety_tx_hook(libsafety_py.make_CANPacket(LKA, 0, data))


@pytest.mark.parametrize("sign", (-1, 1))
@pytest.mark.parametrize("speed", (0., 3., 6.7, 8.9))
def test_half_a_radian_beside_the_curvature_in_town(speed, sign):
  for curvature in (.02, -.02, 0.):
    assert Town(speed).ramp(curvature, sign * .5) == pytest.approx((curvature, sign * .5))


@pytest.mark.parametrize("sign", (-1, 1))
@pytest.mark.parametrize("car", ({"speed": 10.2}, {"speed": 20.}, {"speed": 5., "camera": True}))
def test_faster_or_with_a_camera_a_quarter_as_before(car, sign):
  assert Town(**car).ramp(0., sign * .5, step=.01) == pytest.approx((0., sign * .25), abs=.011)


def test_going_faster_ends_it():
  town = Town(9.)
  assert town.ramp(0., .4) == pytest.approx((0., .4))
  town.drive(10.1)
  assert not town.lane(0., .4) and not town.lane(0., .38)
  # a quarter is taken again from the second message on, as after any refusal of BluePilot's
  town.lane(0., .33), town.lane(0., .28)
  assert town.lane(0., .24)


def test_the_fastest_of_the_last_speeds_counts():
  town = Town(9.)
  town.ramp(0., .4)
  town.drive(10.3, messages=1)
  assert not town.lane(0., .4)
  town = Town(10.3)
  town.drive(9., messages=5)
  assert town.ramp(0., .3)[1] == pytest.approx(.25)
  town.drive(9., messages=1)
  assert Town(9.).ramp(0., .3)[1] == pytest.approx(.3)


@pytest.mark.parametrize("sign", (-1, 1))
def test_asking_again_for_a_jump_gets_there_no_sooner(sign):
  town = Town(5.)
  tries = [town.lane(0., sign * .5) for _ in range(20)]
  # 0.5 rad at 0.0565 a message is nine of them
  assert not any(tries[:9]) and all(tries[11:])
  town = Town(5.)
  town.ramp(0., sign * .5)
  tries = [town.lane(0., -sign * .5) for _ in range(30)]
  assert not any(tries[:17]) and all(tries[20:])


def test_no_more_than_the_turn():
  # 3.6 m/s2 with a K2 of 0.05: at 9.8 m/s a curvature of 0.0375 in all
  for sign in (-1, 1):
    town = Town(9.8)
    assert town.ramp(sign * .02, 0.) == pytest.approx((sign * .02, 0.))
    assert town.ramp(sign * .02, sign * .5, step=.01) == pytest.approx((sign * .02, sign * .345), abs=.006)
    assert Town(9.8).ramp(sign * .02, sign * .5) == pytest.approx((sign * .012, sign * .5), abs=.0006)
    assert Town(9.8).ramp(-sign * .02, sign * .5) == pytest.approx((-sign * .02, sign * .5))


@pytest.mark.parametrize("sign", (-1, 1))
def test_not_past_half_and_not_at_once(sign):
  town = Town(5.)
  assert town.ramp(0., sign * .5)[1] == pytest.approx(sign * .5)
  if sign > 0:
    assert not town.lane(0., .5005)
  for first, then in ((.3, .5), (.5, .2), (.5, 0.), (.27, .2), (.24, .3)):
    town = Town(5.)
    assert town.ramp(0., sign * first)[1] == pytest.approx(sign * first)
    assert not town.lane(0., sign * then)
  town = Town(5.)
  town.ramp(0., sign * .3)
  assert town.lane(0., sign * .356) and not town.lane(0., sign * .4135)


def test_letting_go_is_always_taken_and_starts_from_nothing():
  town = Town(5.)
  town.ramp(.02, .5)
  assert town.lane(0., 0., mode=0)
  assert not town.lane(0., .3)
  town = Town(5.)
  town.ramp(.02, .5)
  assert not town.lane(0., .5, mode=0)
  assert town.lane(0., 0., mode=0) and town.lane(0., .05)


def test_nothing_of_it_without_permission_or_bluepilots_lateral():
  town = Town(5.)
  town.ramp(0., .4)
  town.safety.set_controls_allowed(False)
  assert not town.lane(0., .4)
  assert Town(5., bluepilot=False).ramp(0., .5) == (0., 0.)


def test_bluepilots_angle_mode_is_its_own():
  town = Town(5.)
  town.angle_mode(True)
  assert town.ramp(0., .5)[1] == pytest.approx(.5)
  town.angle_mode(False)
  # what was built up there isn't taken over
  assert not any(town.lane(0., .5) for _ in range(8))


def test_the_hooks_are_in_place():
  ford = (Path(__file__).parents[1] / "modes/ford.h").read_text()
  assert ford.count("#include \"opendbc/safety/modes/ford_starview.h\"  // fork\n") == 1
  assert "static safety_config ford_init(uint16_t configured_param) {\n  ford_starview_reset();  // fork\n" in ford
  assert "const safety_hooks ford_hooks = {\n  .fwd = ford_starview_fwd,  // fork" in ford
  assert ford.count("raw_path_angle = ford_starview_path_angle(raw_curvature, raw_path_angle, "
                    "steer_control_enabled && ford_bp_lateral && !ford_bp_angle_mode_engaged);  // fork\n") == 1
  ours = (Path(__file__).parents[1] / "modes/ford_starview.h").read_text()
  assert "|| ford_aol_fwd(bus, addr);" in ours  # upstream's own hook still decides the rest
