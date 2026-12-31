"""The Ford's steering leads in town (branch ford-interceptor, patch F12, starview_interceptor.QuickSteering): the whole chain,
StarPilot's own BluePilot controller and the panda's Ford safety, around a power steering that answers as the car's did."""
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
# d(wheel)/dt = to * command - back * wheel, fitted on the Dec 30 drive around these speeds (1/s)
ANSWER = {5.: (.25, .54), 10.: (.16, .13), 15.: (.41, .40)}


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
          steering=None, dead=.1):
  """20 Hz: (time, curvature sent, wheel's curvature), openpilot's sign. asked and hands (Nm) may be functions of the time;
  steering: another power steering's (to, back); dead: its dead time, s."""
  cp = params() if car_fw is None else params(car_fw=car_fw)
  init_ford_safety_param_starpilot(cp, STARTUP["on+pinion" if pinion else "on"])
  controller, inputs = CarController(DBC[cp.carFingerprint], cp), Road(choice, pinion)
  controller.bluepilot_inputs = inputs
  controller.bp = FordBluePilotController(cp, controller.packer, controller.CAN, inputs)
  if not quick:
    interceptor_was, interceptor.quick_steering = interceptor.quick_steering, lambda *_: None
  state, packer, safety = CarState(cp), CANPacker("ford_lincoln_base_pt"), libsafety_py.libsafety
  state.update(state.get_can_parsers(cp))
  safety.init_tests()
  safety.set_alternative_experience(0)
  assert safety.set_safety_hooks(structs.CarParams.SafetyModel.ford, cp.safetyConfigs[-1].safetyParam) == 0
  safety.set_controls_allowed(True)
  speed, (to, back), queue, out = mph * MPH, steering or answer(mph), [0.] * round(dead / .05), []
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
      torque = hands(t) if hands is not None else 0.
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
          wheel += .05 * (to * queue.pop(0) - back * wheel)
  finally:
    safety.set_safety_hooks(structs.CarParams.SafetyModel.noOutput, 0)
    if not quick:
      interceptor.quick_steering = interceptor_was
  return out


def at(run, t):
  return next(row for row in run if row[0] >= t - 1e-6)


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph, asked, now, before", [
  (5., .006, .40, .25), (10., .006, .50, .22), (15., .002, .85, .45), (15., .006, .80, .45), (15., .012, .75, .45)])
def test_it_gets_there_much_sooner_and_not_past_it(mph, asked, now, before, sign):
  quick, plain = drive(sign * asked, mph, 8.), drive(sign * asked, mph, 8., quick=False)
  assert at(plain, 2.)[2] / (sign * asked) < before
  assert at(quick, 2.)[2] / (sign * asked) > now
  assert max(row[2] / (sign * asked) for row in quick) < 1.08
  assert max(abs(row[1]) for row in quick) <= .02


def test_without_ours_the_command_is_the_logs():
  # 0.6 of what is asked and 0.4 of what the wheel does
  for _, sent, wheel, _ in drive(.004, 10., 6., quick=False)[20:]:
    assert sent == pytest.approx(.6 * .004 + .4 * wheel, abs=4e-5)


@pytest.mark.parametrize("mph", (5., 15., 24.))
def test_straight_ahead_it_does_nothing(mph):
  assert all(sent == pytest.approx(0., abs=1e-9) for _, sent, _, _ in drive(0., mph, 2.))


def test_it_comes_back_to_straight_without_swinging_through():
  run = drive(lambda t: .008 if t < 4 else 0., 15., 9.)
  assert at(run, 4.)[2] > .0072 and at(run, 5.5)[2] < .0032
  assert min(row[2] for row in run) > -.0004


def test_a_weaving_request_isnt_blown_up():
  # 0.4 Hz, a fast lane correction: what the car does stays under what is asked for
  run = drive(lambda t: .003 * math.sin(2 * math.pi * .4 * t), 15., 12.)
  assert .0012 < max(row[2] for row in run[100:]) < .003


@pytest.mark.parametrize("mph, steering, dead, past", [
  (15., None, .4, 1.1),  # the fit can't tell a dead time up to this from none
  (15., (.9, .9), .3, 1.1),  # twice as quick as measured
  (18., (3.3, 3.3), .2, 1.15), (20., (3.3, 3.3), .2, 1.05)])  # as quick as other Fords' above 20 mph
def test_a_quicker_or_later_power_steering_doesnt_swing(mph, steering, dead, past):
  run = drive(.0015, mph, 8., steering=steering, dead=dead)
  assert max(row[2] for row in run) < past * .0015
  assert np.ptp([row[2] for row in run[-40:]]) < .0001


def test_the_lead_has_an_end_and_there_is_none_standing_still():
  still = (0., 0.)
  assert at(drive(0., 12., 2., wheel=.02, steering=still), 1.9)[1] == pytest.approx(-.01, abs=4e-5)
  assert at(drive(.004, 1., 2., steering=still), 1.9)[1] == pytest.approx(.004, abs=4e-5)


@pytest.mark.parametrize("push", (-2., 2.))
def test_no_lead_against_a_driver_holding_the_wheel(push):
  # the driver has it at 0.01 to the left, openpilot wants straight on
  run = drive(0., 12., 1., hands=lambda t: push, wheel=.01)
  assert all(sent == pytest.approx(0., abs=4e-5) for _, sent, _, _ in run)


def test_after_the_driver_lets_go_the_lead_comes_back_over_a_second():
  run = drive(.004, 15., 3., hands=lambda t: 2. if t < 1. else 0.)
  assert all(sent <= .004 + 4e-5 for t, sent, _, _ in run if t < 1.)
  lead = [sent - .004 for t, sent, _, _ in run if 1. <= t < 1.5]
  assert max(np.diff(lead)) < .0006 and lead[-1] > .002


@pytest.mark.parametrize("mph", (25., 28., 45.))
@pytest.mark.parametrize("asked", (.0005, -.003))
def test_from_25_mph_on_it_is_bluepilots_to_the_bit(mph, asked):
  assert [row[3] for row in drive(asked, mph, 2.)] == [row[3] for row in drive(asked, mph, 2., quick=False)]


def test_in_between_it_fades():
  sent = [at(drive(.002, mph, 1.3, wheel=.001, steering=(0., 0.)), 1.2)[1] for mph in (15., 17.5, 20., 22.5, 25.)]
  assert sent == pytest.approx([.004, .9 * .003 + .1 * .001, .002 - .2 * .001, .002 - .3 * .001, .002 - .4 * .001], abs=6e-5)


def test_the_wheel_is_measured_by_its_angle_with_the_pinion_setting_off_too():
  assert [round(row[1], 5) for row in drive(.004, 10., 2., pinion=False)] == [round(row[1], 5) for row in drive(.004, 10., 2.)]


def test_a_real_explorer_and_the_other_controllers_are_left_alone():
  for kwargs in ({"car_fw": EXPLORER_FW}, {"choice": FordController.STARPILOT}, {"choice": FordController.BLUEPILOT_ANGLE}):
    assert [row[3] for row in drive(.004, 12., 1., **kwargs)] == [row[3] for row in drive(.004, 12., 1., quick=False, **kwargs)], kwargs


def test_hook_in_place_and_put_in_once():
  lines = inspect.getsource(carcontroller.CarController.update).splitlines()
  update = lines.index("    bp_active = self.bp.update(frame_inputs, self.frame)  # BluePilot")
  assert lines[update + 1] == "    starview_interceptor.quick_steering(self.bp, self.CP)  # fork"
  assert "self.bp.step_lateral(CC, CS, actuators, self.apply_curvature_last)" in "\n".join(lines[update + 2:])
  cp = params()
  init_ford_safety_param_starpilot(cp, STARTUP["on+pinion"])
  bp = CarController(DBC[cp.carFingerprint], cp).bp
  interceptor.quick_steering(bp, cp)
  ours = bp.curv.update.__self__
  interceptor.quick_steering(bp, cp)
  assert bp.curv.update.__self__ is ours and isinstance(ours, interceptor.QuickSteering)
  # what ours stands on in the library
  assert ours.blends == (.40, .40)
  assert "self.pc_blend_ratio_v = [self.pc_blend_ratio_low_C, self.pc_blend_ratio_high_C]" in inspect.getsource(type(bp.curv).update)
