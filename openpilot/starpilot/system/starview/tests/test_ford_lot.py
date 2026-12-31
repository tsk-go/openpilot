"""The empty lot test of the Ford's power steering (branch ford-interceptor, patch F15): tools/ford_interceptor/steer_test.py and
opendbc/car/ford/starview_steer_test.py together, through openpilot's Ford controller and the panda's Ford safety."""
import importlib.util
import inspect
import math
from pathlib import Path

import numpy as np
import pytest

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.ford import starview_interceptor as interceptor, starview_steer_test as lot
from opendbc.car.ford.carcontroller import CarController
from opendbc.car.ford.carstate import CarState
from opendbc.car.ford.tests.test_bluepilot_lateral import STARTUP
from opendbc.car.ford.tests.test_starview_interceptor import EXPLORER_FW, params
from opendbc.car.ford.values import DBC
from opendbc.bluepilot_lateral.hosts.starpilot.safety_param import init_ford_safety_param_starpilot
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.starpilot.car.ford.bluepilot import FordBluePilotController
from openpilot.starpilot.car.ford.controller_selection import FordController
from openpilot.starpilot.system.starview.tests.test_ford_quick import DEGREES, LMC, MPH, Road

SCRIPT = Path(__file__).resolve().parents[5] / "tools" / "ford_interceptor" / "steer_test.py"
LKA = 0x3CA
DT = .01


def script():
  spec = importlib.util.spec_from_file_location("ford_steer_test_script", SCRIPT)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def fields(data):
  """curvature, path angle, path offset (all openpilot's sign), mode, precision, curvature rate"""
  return (-((data[0] << 3 | data[1] >> 5) * 2e-5 - .02), -((data[3] << 3 | data[4] >> 5) * .0005 - .5), -((data[5] << 2 | data[6] >> 6) * .01 - 5.12),
          data[4] >> 2 & 7, data[4] & 3, (data[1] & 31) << 8 | data[2])


class Lot:
  """openpilot in the car on an empty lot, 100 Hz. The wheel follows the curvature at 8.5 deg/s; by_angle: at that many deg/s to
  the path angle's side while there is one. wants: what openpilot itself would like to steer."""

  def __init__(self, monkeypatch, tmp_path, mph=10., by_angle=0., choice=FordController.BLUEPILOT_CURVATURE, car_fw=None, wants=0.):
    self.now, self.speed, self.by_angle, self.wants = 100., mph * MPH, by_angle, wants
    self.wheel = self.torque = 0.  # deg, + = left; Nm
    self.lat, self.frame, self.sent, self.driver = True, 0, [], None
    monkeypatch.setattr(lot, "ORDER", str(tmp_path / "order"))
    monkeypatch.setattr(lot.time, "monotonic_ns", lambda: int(self.now * 1e9))
    cp = params() if car_fw is None else params(car_fw=car_fw)
    init_ford_safety_param_starpilot(cp, STARTUP["on+pinion"])
    self.controller, inputs = CarController(DBC[cp.carFingerprint], cp), Road(choice, True)
    self.controller.bluepilot_inputs = inputs
    self.controller.bp = FordBluePilotController(cp, self.controller.packer, self.controller.CAN, inputs)
    self.state, self.packer, self.safety = CarState(cp), CANPacker("ford_lincoln_base_pt"), libsafety_py.libsafety
    self.state.update(self.state.get_can_parsers(cp))
    self.safety.init_tests()
    self.safety.set_alternative_experience(0)
    assert self.safety.set_safety_hooks(structs.CarParams.SafetyModel.ford, cp.safetyConfigs[-1].safetyParam) == 0
    self.safety.set_controls_allowed(True)

  def order(self, number, name, side):
    Path(lot.ORDER).write_text(f"{int(self.now * 1e9)} {number} {name} {side}")

  def step(self):
    f, self.frame, self.now = self.frame, self.frame + 1, self.now + DT
    if self.driver is not None:
      self.driver(self)
    self.safety.set_timer(1_000_000 + f * 10_000)
    curvature = self.wheel / DEGREES  # the wire's sign
    for name, every, values in (
      ("BrakeSysFeatures", 2, {"Veh_V_ActlBrk": self.speed * 3.6, "VehVActlBrk_D_Qf": 3, "VehVActlBrk_No_Cnt": f // 2 % 16}),
      ("EngVehicleSpThrottle2", 2, {"Veh_V_ActlEng": self.speed * 3.6, "VehVActlEng_D_Qf": 3}),
      ("Yaw_Data_FD1", 1, {"VehYaw_W_Actl": curvature * self.speed, "VehYawWActl_D_Qf": 3, "VehRollYaw_No_Cnt": f % 256}),
      ("SteeringPinion_Data", 1, {"StePinComp_An_Est": self.wheel, "StePinCompAnEst_D_Qf": 3, "StePinAn_No_Cnt": f % 16})):
      if f % every == 0:
        address, data, bus = self.packer.make_can_msg(name, 0, values)
        assert self.safety.safety_rx_hook(libsafety_py.make_CANPacket(address, bus, data))
    cs = structs.CarState(vEgo=self.speed, vEgoRaw=self.speed, steeringAngleDeg=self.wheel, yawRate=curvature * self.speed, canValid=True,
                          steeringTorque=self.torque, steeringPressed=abs(self.torque) > 1., gearShifter=structs.CarState.GearShifter.drive)
    cs.cruiseState.available = cs.cruiseState.enabled = True
    self.state.out = cs.as_reader()
    cc = structs.CarControl(enabled=True, latActive=self.lat)
    cc.actuators.curvature = self.wants
    for address, data, bus in self.controller.update(cc.as_reader(), self.state, (1_000_000 + f * 10_000) * 1000)[1]:
      if address in (LKA, LMC):
        assert self.safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, data)), (round(self.now, 2), hex(address), data.hex())
      if address == LMC:
        self.sent.append((self.now, *fields(data), data))
        k, angle = fields(data)[:2]
        if self.torque == 0.:
          goal, rate = -k * DEGREES, 8.5
          if self.by_angle and abs(angle) > .1:
            goal, rate = -math.copysign(70., angle), self.by_angle
          self.wheel += float(np.clip(goal - self.wheel, -rate * .05, rate * .05))
    return self.now

  def steps(self, seconds, order=None):
    begun = len(self.sent)
    for _ in range(round(seconds / DT)):
      if order is not None:
        self.order(*order)
      self.step()
    return self.sent[begun:]


@pytest.fixture
def make(monkeypatch, tmp_path):
  return lambda **kwargs: Lot(monkeypatch, tmp_path, **kwargs)


@pytest.mark.parametrize("side", (-1, 1))
@pytest.mark.parametrize("name", lot.CASES)
@pytest.mark.parametrize("mph", (5., 10., 13.8))
def test_every_case_goes_out_as_meant_and_comes_back(make, name, side, mph):
  case, car = lot.CASES[name], make(mph=mph)
  car.steps(1., (1, "rest", 0))
  end = car.steps(2.5, (2, name, side))[-1]
  assert end[1:4] == pytest.approx((side * case.curvature, side * case.angle, side * case.offset), abs=6e-4)
  assert end[4] == ((3 if side > 0 else 2) if case.intervention else 1) and end[5] == case.precision
  # never the path angle beyond the panda's own limit with a curvature beside it, never a curvature rate
  assert all(row[6] == 4096 and (abs(row[2]) <= .2505 or row[1] == pytest.approx(0., abs=1e-9)) for row in car.sent)
  back = car.steps(1.5, (3, "rest", 0))[-1]
  assert back[1:4] == pytest.approx((0., 0., 0.), abs=1e-6) and back[4:6] == (1, 1)


@pytest.mark.parametrize("name", lot.CASES)
@pytest.mark.parametrize("what", ("hand", "off", "script gone", "too fast", "wheel far round"))
def test_it_is_over_at_once(make, name, what):
  # the assertion in step() too: the panda takes all of what is sent on the way back
  car = make(wants=.001)
  car.steps(1., (1, "rest", 0))
  car.steps(1.2, (2, name, 1))
  if what == "hand":
    car.torque = 2.
  elif what == "off":
    car.lat = False
  elif what == "too fast":
    car.speed = 14.5 * MPH
  elif what == "wheel far round":
    car.wheel = -80.
  after = car.steps(1.6, None if what == "script gone" else (2, name, 1))
  wants = 0. if what in ("hand", "off", "wheel far round") else .001
  assert after[-1][1:4] == pytest.approx((wants, 0., 0.), abs=3e-5)
  # half a second; an order from a script that is gone lasts 0.3 s more
  assert abs(after[10 if what != "script gone" else 16][2]) < .05
  if what in ("hand", "wheel far round"):
    # and that number stays over
    car.torque = car.wheel = 0.
    assert car.steps(1., (2, name, 1))[-1][1:4] == pytest.approx((0., 0., 0.), abs=1e-6)
    assert car.steps(2., (3, name, 1))[-1][1:4] != pytest.approx((0., 0., 0.), abs=1e-3)


def test_the_whole_path_angle_never_goes_with_a_curvature(make):
  # straight from a step with one, and back to an openpilot that wants one
  car = make(wants=.01)
  car.steps(1.5, (1, "now", 1))
  car.steps(1.5, (2, "angle_mode", 1))
  car.steps(1.5)
  assert max(row[2] for row in car.sent) == pytest.approx(.5, abs=6e-4) and car.sent[-1][1:3] == pytest.approx((.01, 0.), abs=3e-5)
  assert all(abs(row[2]) <= .2505 or row[1] == pytest.approx(0., abs=1e-9) for row in car.sent)


def test_one_order_lasts_four_seconds(make):
  car = make()
  assert car.steps(3.9, (2, "all", 1))[-1][1:4] == pytest.approx((.02, .25, 1.), abs=6e-4)
  assert car.steps(2., (2, "all", 1))[-1][1:4] == pytest.approx((0., 0., 0.), abs=1e-6)


@pytest.mark.parametrize("text", ("", "x", "1 2 3", "{now} 2 now 7", "{now} 2 nothing 1", "{old} 2 now 1", "{later} 2 now 1", "{now} b now 1",
                                  "{now} 2 now 1 1"))
def test_anything_but_a_fresh_order_is_none(make, text):
  car = make(wants=.004)
  Path(lot.ORDER).write_text(text.format(now=int(car.now * 1e9), old=int((car.now - .31) * 1e9), later=int((car.now + 1.) * 1e9)))
  assert lot.read_order() is None
  Path(lot.ORDER).unlink()
  assert lot.read_order() is None


@pytest.mark.parametrize("kwargs", ({"choice": FordController.STARPILOT}, {"choice": FordController.BLUEPILOT_ANGLE}, {"car_fw": EXPLORER_FW}, {"mph": 20.}))
def test_no_test_for_other_controllers_cars_and_speeds_and_the_same_bytes_without_one(make, kwargs):
  with_order = [row[-1] for row in make(wants=.002, **kwargs).steps(1.5, (2, "all", 1))]
  assert with_order == [row[-1] for row in make(wants=.002, **kwargs).steps(1.5)]


@pytest.mark.parametrize("mph", (0., 10., 40.))
def test_without_an_order_it_isnt_there(make, monkeypatch, mph):
  ours = [row[-1] for row in make(wants=.002, mph=mph).steps(1.5)]
  assert "    starview_steer_test.install(bp)\n" in inspect.getsource(interceptor.town_steering)
  monkeypatch.setattr(lot, "install", lambda bp: None)
  assert ours == [row[-1] for row in make(wants=.002, mph=mph).steps(1.5)]


def session(make, driver=None, **kwargs):
  module, car, said, results = script(), make(**kwargs), [], []
  heard, texts = module.Car(), {name: case.text for name, case in lot.CASES.items()}
  heard.lat, car.driver = True, driver

  def tick():
    now = car.step()
    heard.add(now, car.speed, round(car.wheel, 1), abs(car.torque) > 1.)
    assert car.now < 1500., said[-5:]
    return now
  module.run(heard, tick, car.order, said.append, texts, results)
  return module, results, said, module.verdict(results, texts), car


def test_the_whole_test_when_nothing_is_faster(make):
  module, results, _, verdict, car = session(make)
  assert len(results) == 2 * len(lot.CASES) + 2 and {r["side"] for r in results} == {-1, 1}
  assert module.average(results, "now") == pytest.approx(8.5, abs=.6) and module.average(results, "angle_only") == pytest.approx(0., abs=.3)
  assert "nothing is clearly faster" in verdict[-1] and car.now - 100. < 200.


def test_the_whole_test_when_the_path_angle_is_faster(make):
  _, results, _, verdict, _ = session(make, by_angle=30.)
  assert len(results) == 2 * len(lot.CASES) + 6
  assert "is faster: 30 instead of" in verdict[-1] or "is faster: 29 instead of" in verdict[-1] or "is faster: 28 instead of" in verdict[-1], verdict
  assert "path angle" in verdict[-1]


def test_a_step_he_breaks_off_comes_again_and_it_waits_for_him(make):
  def driver(car):
    t = car.now - 100.
    car.torque = 2. if 5. < t < 5.4 or 30. < t < 38. else 0.   # grabs it once; turns around
    if 30. < t < 38.:
      car.wheel = 200. if t < 36. else 0.
    car.speed = (3. if 50. < t < 55. else 10.) * MPH
  _, results, said, _, _ = session(make, driver)
  assert len(results) == 2 * len(lot.CASES) + 2
  assert any("comes again" in line for line in said) and any("drive about 10 mph" in line for line in said)


def test_measured_like_this():
  module = script()
  rows = [(t / 100, 4.5, 3. + min(max(t / 100 - .3, 0.) * 20., 30.), False, True) for t in range(256)]
  assert module.measure(rows, -1) == pytest.approx((20., 20., 30.), abs=.5)
  assert module.measure(rows, 1)[0] <= 0. and module.measure(rows, 1)[2] == pytest.approx(-30.)


def test_the_script_stops_the_orders_and_puts_the_setting_back():
  text = SCRIPT.read_text()
  finish = text[text.index("  finally:"):]
  assert "os.remove(name)" in finish and 'params.put("PauseLateralSpeed", pause, block=True)' in finish and "signal.SIGHUP" in text
  assert text.count("PauseLateralSpeed") == 3 and "can_send" not in text and "sendcan" not in text
