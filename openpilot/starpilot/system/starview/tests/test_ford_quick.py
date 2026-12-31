"""The Ford's steering in town (branch ford-interceptor, patches F12 - F14, starview_interceptor.TownSteering): the whole
chain, StarPilot's own BluePilot controller and the panda's Ford safety, around a power steering that answers as the car's did."""
import inspect
import math

import numpy as np
import pytest

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.ford import carcontroller, starview_interceptor as interceptor
from opendbc.car.ford.carcontroller import CarController
from opendbc.car.ford.carstate import CarState
from opendbc.car.ford.tests.test_bluepilot_lateral import STARTUP, StraightRoadInputs, settings
from opendbc.car.ford.tests.test_starview_interceptor import EXPLORER_FW, params
from opendbc.car.ford.values import DBC
from opendbc.bluepilot_lateral.hosts.starpilot.safety_param import init_ford_safety_param_starpilot
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.starpilot.car.ford.bluepilot import FordBluePilotController
from openpilot.starpilot.car.ford.controller_selection import FordController

MPH = 0.44704
LMC = 0x3D3
RATIO, WHEELBASE = 16.8, 3.025
# d(wheel)/dt = to * command - back * wheel (1/s), for small corrections, and never faster than the ramp: the Dec 30 drives.
# With a driver turning the wheel: its own target, which creeps to the command whatever he does, and the wheel goes there when he lets go
ANSWER = {5.: (.20, .59), 10.: (.42, 1.51), 15.: (1.2, 1.5), 18.5: (1.72, 1.86), 22.5: (2.58, 2.77), 27.5: (4.34, 4.35)}
DEGREES = 2912.  # of wheel per 1/m
RAMP = 12. / DEGREES
QUICK = {"steering": (4.3, 4.3), "ramp": 150. / DEGREES}
CREEP, UNWIND = 8.5 / DEGREES, 90. / DEGREES  # 1/m per s: its target, and the wheel after he let go


def answer(mph):
  speeds = sorted(ANSWER)
  return tuple(float(np.interp(mph, speeds, [ANSWER[s][i] for s in speeds])) for i in (0, 1))


class Road(StraightRoadInputs):
  """What the model says: the car goes on turning as it does now, as in the log (sent = 0.6 asked + 0.4 wheel, R2 0.99)."""
  current_inputs_valid = True

  def __init__(self, choice, pinion):
    super().__init__(settings(STARTUP["on+pinion" if pinion else "on"], choice != FordController.BLUEPILOT_CURVATURE))
    self.controller_choice, self.rate = choice, 0.

  def update(self):
    frame = super().update()
    frame.lateralInputs.pathYawRate = [self.rate] * 33
    frame.lateralInputs.steerRatio = RATIO
    return frame


def drive(asked, mph, seconds=4., quick=True, hands=None, wheel=0., car_fw=None, choice=FordController.BLUEPILOT_CURVATURE, pinion=True,
          steering=None, ramp=RAMP, dead=.1, driver=None):
  """20 Hz: (time, curvature sent, wheel's curvature), openpilot's sign. asked and hands (Nm) may be functions of the time;
  steering, ramp: another power steering's (to, back) and limit; dead: its dead time, s. driver: where he has the wheel (deg) at a
  time, None while he doesn't."""
  cp = params() if car_fw is None else params(car_fw=car_fw)
  init_ford_safety_param_starpilot(cp, STARTUP["on+pinion" if pinion else "on"])
  controller, inputs = CarController(DBC[cp.carFingerprint], cp), Road(choice, pinion)
  controller.bluepilot_inputs = inputs
  controller.bp = FordBluePilotController(cp, controller.packer, controller.CAN, inputs)
  if not quick:
    interceptor_was, interceptor.town_steering = interceptor.town_steering, lambda *_: None
  state, packer, safety = CarState(cp), CANPacker("ford_lincoln_base_pt"), libsafety_py.libsafety
  state.update(state.get_can_parsers(cp))
  safety.init_tests()
  safety.set_alternative_experience(0)
  assert safety.set_safety_hooks(structs.CarParams.SafetyModel.ford, cp.safetyConfigs[-1].safetyParam) == 0
  safety.set_controls_allowed(True)
  speed, (to, back), queue, out = mph * MPH, steering or answer(mph), [0.] * round(dead / .05), []
  target = wheel
  try:
    for frame in range(int(seconds * 100)):
      t = frame * .01
      safety.set_timer(1_000_000 + frame * 10_000)
      VM = controller.bp.inputs.VM
      angle = math.degrees(VM.get_steer_from_curvature(-wheel, max(speed, .1), 0.))
      frames = []
      for name, every, values in (
        ("BrakeSysFeatures", 2, {"Veh_V_ActlBrk": speed * 3.6, "VehVActlBrk_D_Qf": 3, "VehVActlBrk_No_Cnt": frame // 2 % 16}),
        ("EngVehicleSpThrottle2", 2, {"Veh_V_ActlEng": speed * 3.6, "VehVActlEng_D_Qf": 3}),
        ("Yaw_Data_FD1", 1, {"VehYaw_W_Actl": -wheel * speed, "VehYawWActl_D_Qf": 3, "VehRollYaw_No_Cnt": frame % 256}),
        ("SteeringPinion_Data", 1, {"StePinComp_An_Est": angle, "StePinCompAnEst_D_Qf": 3, "StePinAn_No_Cnt": frame % 16})):
        if frame % every == 0:
          address, data, bus = packer.make_can_msg(name, 0, values)
          assert safety.safety_rx_hook(libsafety_py.make_CANPacket(address, bus, data))
          frames.append((address, data, bus))
      controller.bp.observe_can([(0, frames)])
      turned = driver(t) if driver is not None else None
      torque = hands(t) if hands is not None else 2. if turned is not None else 0.
      cs = structs.CarState(vEgo=speed, vEgoRaw=speed, steeringAngleDeg=angle, yawRate=-wheel * speed, canValid=True, steeringTorque=torque,
                            steeringPressed=abs(torque) > 1., gearShifter=structs.CarState.GearShifter.drive)
      cs.cruiseState.available = cs.cruiseState.enabled = True
      state.out = cs.as_reader()
      cc = structs.CarControl(enabled=True, latActive=True)
      want = asked(t) if callable(asked) else asked
      cc.actuators.curvature = want
      inputs.rate = wheel * speed
      for address, data, bus in controller.update(cc.as_reader(), state, (1_000_000 + frame * 10_000) * 1000)[1]:
        if address in (0x3CA, LMC):
          assert safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, data)), (t, hex(address), data.hex())
        if address == LMC:
          sent = -((((data[0] << 3) | (data[1] >> 5)) * 2e-5) - .02)
          out.append((t, sent, wheel, data))
          queue.append(sent)
          command = queue.pop(0)
          target += float(np.clip(command - target, -CREEP * .05, CREEP * .05))
          if driver is None:
            wheel += .05 * float(np.clip(to * command - back * wheel, -ramp, ramp))
          else:
            wheel = turned / DEGREES if turned is not None else wheel + float(np.clip(target - wheel, -UNWIND * .05, UNWIND * .05))
  finally:
    safety.set_safety_hooks(structs.CarParams.SafetyModel.noOutput, 0)
    if not quick:
      interceptor.town_steering = interceptor_was
  return out


def at(run, t):
  return next(row for row in run if row[0] >= t - 1e-6)


def ramp_type(data):
  return data[6] >> 4 & 3


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph, asked, better", [(5., .001, 1.2), (10., .004, 1.05), (10., .012, 1.), (15., .002, 1.1), (15., .006, 1.1), (22., .002, 1.05)])
def test_it_gets_further_than_with_the_models_part_mixed_in(mph, asked, better, sign):
  town, plain = drive(sign * asked, mph, 8.), drive(sign * asked, mph, 8., quick=False)
  assert at(town, 4.)[2] / at(plain, 4.)[2] > better - 1e-9
  assert max(row[2] / (sign * asked) for row in town) < 1.03


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph, asked", [(5., .004), (10., .001), (10., .012), (15., .004), (18., .002), (22., .002), (27., .001)])
def test_what_is_wanted_is_what_is_asked_for_nothing_on_top(mph, asked, sign):
  for steering in ({}, QUICK):
    run = drive(sign * asked, mph, 4., **steering)
    assert max(abs(row[1]) for row in run) <= asked + 2e-5 and at(run, 3.)[1] == pytest.approx(sign * asked, abs=2e-5)
    assert {ramp_type(row[3]) for row in run} == {2}


def test_without_ours_the_command_is_the_logs():
  # 0.6 of what is asked and 0.4 of what the wheel does
  for _, sent, wheel, _ in drive(.004, 10., 6., quick=False)[20:]:
    assert sent == pytest.approx(.6 * .004 + .4 * wheel, abs=4e-5)


@pytest.mark.parametrize("mph", (5., 15., 24., 28.))
def test_straight_ahead_it_does_nothing(mph):
  assert all(sent == pytest.approx(0., abs=1e-9) for _, sent, _, _ in drive(0., mph, 2.))


@pytest.mark.parametrize("kind", ({}, QUICK))
def test_it_comes_back_to_straight_without_swinging_through(kind):
  run = drive(lambda t: .008 if t < 4 else 0., 15., 9., **kind)
  assert at(run, 4.)[2] > .0055 and at(run, 6.5)[2] < .0015
  assert min(row[2] for row in run) > -.0006


@pytest.mark.parametrize("kind", ({}, QUICK))
def test_a_weaving_request_isnt_blown_up(kind):
  # 0.4 Hz, a fast lane correction
  run = drive(lambda t: .003 * math.sin(2 * math.pi * .4 * t), 15., 12., **kind)
  assert .0006 < max(row[2] for row in run[100:]) < .0033


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (9., 12.))
@pytest.mark.parametrize("held, before", [(1.4, 20.), (3., 12.)])
def test_after_his_own_turn_it_goes_straight_on(held, before, mph, sign):
  # openpilot wants all it can of the turn, he takes it over after 2 s and lets go when it is done: the wheel 1.5 s later. BluePilot's
  # own release comes 1.5 s after 45 deg, too late for a short turn
  def later(**kwargs):
    run = drive(lambda t: sign * .03 if t < 2. + held else 0., mph, held + 6., **kwargs,
                driver=lambda t: sign * min(40. + 200. * (t - 2.), 120.) if 2. <= t < 2. + held else None)
    return at(run, held + 3.5)[2] * sign * DEGREES
  assert abs(later()) < 3. and later(quick=False) > before


@pytest.mark.parametrize("sign", (-1., 1.))
def test_while_he_turns_hardly_anything_is_asked_for(sign):
  run = drive(sign * .015, 12., 6., driver=lambda t: sign * min(20. + 60. * t, 200.))
  # 0.3 s of holding it past 30 deg, then down at BluePilot's own rate
  assert abs(at(run, .3)[1]) > .004
  assert all(abs(row[1]) <= 5. / DEGREES + 2e-5 for row in run if row[0] > 1.6)
  # until he lets go, also on the way back to straight
  run = drive(sign * .015, 12., 4., driver=lambda t: sign * (100. if t < 2. else 15.))
  assert all(abs(row[1]) <= 5. / DEGREES + 2e-5 for row in run if row[0] > 1.6)


def test_a_nudge_isnt_a_turn():
  # hand on the wheel, not far round; far round, but only for a moment; and from 25 mph on never
  assert at(drive(.008, 12., 3., driver=lambda t: 23.), 2.8)[1] == pytest.approx(.008, abs=4e-5)
  assert at(drive(.012, 12., 3., driver=lambda t: 35. if t > 2.6 else None, wheel=.012), 2.8)[1] == pytest.approx(.012, abs=4e-5)
  assert at(drive(.012, 25.1, 3., driver=lambda t: 35.), 2.8)[1] == pytest.approx(.012, abs=4e-5) != at(drive(.012, 24.9, 3., driver=lambda t: 35.), 2.8)[1]


def test_it_is_back_as_soon_as_he_lets_go():
  run = drive(.008, 12., 5., driver=lambda t: 60. if t < 3. else None)
  assert at(run, 2.9)[1] <= 5. / DEGREES + 2e-5 and at(run, 3.8)[1] == pytest.approx(.008, abs=4e-5)


@pytest.mark.parametrize("mph", (40., 55.))
@pytest.mark.parametrize("asked", (.0005, -.003))
def test_from_40_mph_on_it_is_bluepilots_to_the_bit(mph, asked):
  assert [row[3] for row in drive(asked, mph, 2.)] == [row[3] for row in drive(asked, mph, 2., quick=False)]


def test_the_models_part_comes_back_from_30_to_40_mph():
  sent = [at(drive(.002, mph, 2.5, wheel=.001, steering=(0., 0.)), 2.4)[1] for mph in (22., 30., 35., 39.9)]
  assert sent == pytest.approx([.002, .002, .002 - .2 * .001, .002 - .4 * .001], abs=6e-5)


def test_the_wheel_is_measured_by_its_angle_with_the_pinion_setting_off_too():
  assert [round(row[1], 5) for row in drive(.004, 10., 2., pinion=False)] == [round(row[1], 5) for row in drive(.004, 10., 2.)]


def test_a_real_explorer_and_the_other_controllers_are_left_alone():
  for kwargs in ({"car_fw": EXPLORER_FW}, {"choice": FordController.STARPILOT}, {"choice": FordController.BLUEPILOT_ANGLE}):
    assert [row[3] for row in drive(.004, 12., 1., **kwargs)] == [row[3] for row in drive(.004, 12., 1., quick=False, **kwargs)], kwargs


def test_hook_in_place_and_put_in_once():
  lines = inspect.getsource(carcontroller.CarController.update).splitlines()
  update = lines.index("    bp_active = self.bp.update(frame_inputs, self.frame)  # BluePilot")
  assert lines[update + 1] == "    starview_interceptor.town_steering(self.bp, self.CP)  # fork"
  assert "self.bp.step_lateral(CC, CS, actuators, self.apply_curvature_last)" in "\n".join(lines[update + 2:])
  cp = params()
  init_ford_safety_param_starpilot(cp, STARTUP["on+pinion"])
  bp = CarController(DBC[cp.carFingerprint], cp).bp
  interceptor.town_steering(bp, cp)
  ours = bp.curv.update.__self__
  interceptor.town_steering(bp, cp)
  assert bp.curv.update.__self__ is ours and isinstance(ours, interceptor.TownSteering)
  # what ours stands on in the library
  assert ours.blends == (.40, .40)
  assert "self.pc_blend_ratio_v = [self.pc_blend_ratio_low_C, self.pc_blend_ratio_high_C]" in inspect.getsource(type(bp.curv).update)
