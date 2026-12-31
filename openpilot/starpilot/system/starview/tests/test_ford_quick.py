"""The Ford's steering in town (branch ford-interceptor, patches F12 - F14 and F17 - F22, starview_interceptor.TownSteering): the whole
chain, StarPilot's own BluePilot controller and the panda's Ford safety, around a power steering that does what the car's does."""
import inspect
import math
from functools import partial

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
from opendbc.bluepilot_lateral.host_types import MODEL_T_IDXS
from opendbc.bluepilot_lateral.hosts.starpilot.safety_param import init_ford_safety_param_starpilot
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.starpilot.car.ford.bluepilot import FordBluePilotController
from openpilot.starpilot.car.ford.controller_selection import FordController

MPH = 0.44704
LMC = 0x3D3
RATIO, WHEELBASE = 16.8, 3.025
DEGREES = 2912.  # of wheel per 1/m
LOT = {"angle_rate": .18, "lag": .6}  # what the empty lot fits best: 7 deg off, the table's own 8 - 12
QUICK = {"rate": 1.3, "lag": .15, "k2": 1.2}  # quicker and stronger than the car's: more than it was off by in any of the recordings


class PowerSteering:
  """As BluePilot's table has it (starview_interceptor), and the wheel after it: 0.1 s dead and then 0.3 s, the owner's Dec 30 recording with
  the path angle in it (30 stretches hands off, 4 deg off on average, nothing fitted but these two)."""

  def __init__(self, wheel=0., dead=.1, lag=.3, rate=1., k2=1., angle_rate=.1, weak=0., back=0., stops=9.):
    self.curvature, self.angle, self.time, self.wheel = wheel, 0., 5., wheel
    self.lag, self.rate, self.k2, self.angle_rate = lag, rate, k2, angle_rate
    self.stops = stops  # 1/m: no further than this, whatever its copies hold
    self.back = back  # s: how the wheel comes back by itself, the steering can't pull it faster than that
    self.weak, self.since = weak, 1e3  # s: asked again after a pause it starts at a third of its strength, all of it after so long
    self.queue = [wheel] * round(dead / .05)
    self.target = wheel

  def message(self, steering, curvature, angle, speed):
    self.since = self.since + .05 if steering else 0.
    if steering:
      step = .05 * self.rate
      self.curvature += min(max(curvature - self.curvature, -.003 * step), .003 * step)
      self.angle += min(max(angle - self.angle, -self.angle_rate * step), self.angle_rate * step)
    else:
      self.curvature = self.angle = 0.
    self.time = min(self.time + .01, max(5. - 40. * abs(self.curvature), 3.))
    ahead = min(max(.28 * speed * 3.6 * self.time, 85.), 140.)
    self.target = self.curvature + self.k2 * float(np.interp(ahead, (80., 100., 150.), (.05, .04, .0266))) * self.angle
    self.queue.append(min(max(self.target, -self.stops), self.stops) * (min(.33 + .67 * self.since / self.weak, 1.) if self.weak else 1.))
    step = (self.queue.pop(0) - self.wheel) * .05 / self.lag
    if self.back and step * self.wheel < 0.:
      step = math.copysign(min(abs(step), abs(self.wheel) * .05 / self.back + 10. / DEGREES * .05), step)
    self.wheel += step


class Road(StraightRoadInputs):
  """What the model says: the car goes on turning as it does now, as in the log (sent = 0.6 asked + 0.4 wheel, R2 0.99)."""
  current_inputs_valid = True

  def __init__(self, choice, pinion):
    super().__init__(settings(STARTUP["on+pinion" if pinion else "on"], choice != FordController.BLUEPILOT_CURVATURE))
    self.controller_choice, self.speed, self.wheel, self.plan = choice, 1., 0., None

  def update(self):
    frame, speed = super().update(), max(self.speed, .1)
    li = frame.lateralInputs
    # plan: the curve that many seconds from now; without one the car goes on turning as it does
    li.pathYawRate = [(self.plan(t) if self.plan is not None else self.wheel) * speed for t in MODEL_T_IDXS]
    li.pathX, li.pathY = [speed * t for t in MODEL_T_IDXS], [0.] * 33
    li.steerRatio = RATIO
    return frame


def drive(asked, mph, seconds=4., quick=True, hands=None, wheel=0., car_fw=None, choice=FordController.BLUEPILOT_CURVATURE, pinion=True,
          driver=None, plan=None, braking=0., **steering):
  """20 Hz: (time, curvature sent, wheel's curvature, the message, path angle sent), openpilot's sign. asked, mph and hands (Nm) may be
  functions of the time; steering: another power steering's. driver: where he has the wheel (deg) at a time, None while he doesn't.
  plan: the model's, the curve at a time and that long from then."""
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
  module, out = PowerSteering(wheel, **steering), []
  try:
    for frame in range(int(seconds * 100)):
      t = frame * .01
      speed = (mph(t) if callable(mph) else mph) * MPH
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
          safety.safety_fwd_hook(bus, address)  # so it knows after 50 ms that there is no camera
          frames.append((address, data, bus))
      controller.bp.observe_can([(0, frames)])
      turned = driver(t) if driver is not None else None
      torque = hands(t) if hands is not None else 2. if turned is not None else 0.
      cs = structs.CarState(vEgo=speed, vEgoRaw=speed, aEgo=-braking, steeringAngleDeg=angle, yawRate=-wheel * speed, canValid=True, steeringTorque=torque,
                            steeringPressed=abs(torque) > 1., gearShifter=structs.CarState.GearShifter.drive)
      cs.cruiseState.available = cs.cruiseState.enabled = True
      state.out = cs.as_reader()
      cc = structs.CarControl(enabled=True, latActive=True)
      want = asked(t) if callable(asked) else asked
      cc.actuators.curvature = want
      inputs.speed, inputs.wheel, inputs.plan = speed, wheel, None if plan is None else partial(plan, t)
      for address, data, bus in controller.update(cc.as_reader(), state, (1_000_000 + frame * 10_000) * 1000)[1]:
        if address in (0x3CA, LMC):
          assert safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, data)), (t, hex(address), data.hex())
        if address == LMC:
          sent = -((((data[0] << 3) | (data[1] >> 5)) * 2e-5) - .02)
          angle_sent = -((((data[3] << 3) | (data[4] >> 5)) * .0005) - .5)
          out.append((t, sent, wheel, data, angle_sent))
          module.message(bool(data[4] >> 2 & 7), sent, angle_sent, speed)
          if turned is not None:
            module.wheel = turned / DEGREES
          wheel = module.wheel
  finally:
    safety.set_safety_hooks(structs.CarParams.SafetyModel.noOutput, 0)
    if not quick:
      interceptor.town_steering = interceptor_was
  return out


def at(run, t):
  return next(row for row in run if row[0] >= t - 1e-6)


def ramp_type(data):
  return data[6] >> 4 & 3


def mode(data):
  return data[4] >> 2 & 7


def town_limit(mph):
  return 3. / (mph * MPH) ** 2


# 2.5 s of each on the empty lot, both sides, hands off: how far the wheel got on average, deg
@pytest.mark.parametrize("curvature, angle, wheel", [(.02, 0., 17.), (.02, .25, 40.), (0., .25, 28.)])
@pytest.mark.parametrize("kind", ({}, LOT))
def test_the_power_steering_here_is_the_cars(curvature, angle, wheel, kind):
  module = PowerSteering(**kind)
  for _ in range(50):
    module.message(True, curvature, angle, 9. * MPH)
  assert module.wheel * DEGREES == pytest.approx(wheel, rel=.25)


def test_its_numbers_are_bluepilots():
  assert interceptor.MODULE_CURVATURE_STEP == pytest.approx(.003 / 20)
  assert [np.interp(d, interceptor.MODULE_DISTANCES, interceptor.MODULE_K2) for d in (80., 85., 100., 140.)] == pytest.approx([.05, .0475, .04, .02928])
  # the panda's, beside a curvature: BluePilot's, and ours up to 10 m/s (safety/modes/ford_starview.h)
  assert interceptor.ANGLE_MOST <= .25 and interceptor.ANGLE_MOST_TOWN <= .5 and interceptor.ANGLE_TOWN_SPEEDS[1] < 9.


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (5., 10., 15., 20., 24., 28.))
def test_a_turn_is_there_in_2_seconds_instead_of_5(mph, sign):
  asked = .0137  # 40 deg
  town, plain = drive(sign * asked, mph, 6.), drive(sign * asked, mph, 6., quick=False)
  assert at(town, 2.5)[2] / (sign * asked) > .95 and at(plain, 2.5)[2] / (sign * asked) < .6
  assert max(row[2] / (sign * asked) for row in town) < 1.02


@pytest.mark.parametrize("mph", (6., 12., 24.))
def test_a_power_steering_that_takes_the_angle_quicker_gets_it_quicker(mph):
  # sent at the table's own 0.1 rad a second the first would be at 30 deg after 2 s, the other too
  for kind, there in ((LOT, 34.), ({"angle_rate": .3, "lag": .6}, 36.)):
    run = drive(.0137, mph, 6., **kind)
    assert at(run, 2.)[2] * DEGREES > there and max(row[2] for row in run) * DEGREES < 40.5


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("kind", ({}, LOT))
def test_tighter_than_the_curvature_can_say(kind, sign):
  # 90 deg of wheel, a circle of 32 m; the curvature ends at 58
  town, plain = drive(sign * .031, 10., 7., **kind), drive(sign * .031, 10., 7., quick=False, **kind)
  assert at(town, 4.5)[2] * sign * DEGREES > 86. and at(plain, 6.8)[2] * sign * DEGREES < 59.
  assert max(row[2] * sign for row in town) * DEGREES < 91.
  # and the most there is, 23 m
  most = drive(sign * .06, 10., 8., **kind)
  assert at(most, 4.)[2] * sign * DEGREES > 80. and at(most, 7.8)[2] * sign * DEGREES == pytest.approx(127., abs=4.)
  assert max(abs(row[4]) for row in most) == pytest.approx(.5)


@pytest.mark.parametrize("sign", (-1., 1.))
def test_from_20_mph_a_quarter_of_a_radian(sign):
  assert max(abs(row[4]) for row in drive(sign * .02, 20.1, 4.)) == pytest.approx(.25, abs=.0011)
  assert .3 < max(abs(row[4]) for row in drive(sign * .06, 17.5, 4.)) < .38


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("a_second", (3., 8., 11.))
def test_speeding_up_out_of_a_turn_the_panda_takes_every_message(a_second, sign):
  # drive() itself fails on a refused one. The car's best is some 10 mph a second
  run = drive(sign * .06, lambda t: 10. + a_second * max(t - 3., 0.), 6.)
  assert abs(at(run, 3.)[4]) > .4 and all(abs(row[4]) <= .2505 for row in run if 10. + a_second * (row[0] - 3.) > 22.)


@pytest.mark.parametrize("kind", ({}, LOT))
def test_out_of_the_tightest_turn_it_is_straight_again(kind):
  run = drive(lambda t: .06 if t < 4. else 0., 10., 11., **kind)
  assert at(run, 4.)[2] * DEGREES > 80. and at(run, 8.6)[2] * DEGREES < 10. and min(row[2] for row in run) * DEGREES > -3.


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph, asked", [(5., .004), (10., .001), (10., .012), (15., .004), (18., .002), (22., .002), (27., .001)])
def test_the_curvature_is_what_is_wanted_and_the_angle_goes_again(mph, asked, sign):
  run = drive(sign * asked, mph, 7.)
  assert max(abs(row[1]) for row in run) <= asked + 2e-5 and at(run, 3.)[1] == pytest.approx(sign * asked, abs=2e-5)
  assert at(run, 6.8)[4] == 0. and at(run, 6.8)[2] == pytest.approx(sign * asked, rel=.02)
  assert {ramp_type(row[3]) for row in run} == {2} and {mode(row[3]) for row in run} == {1}


@pytest.mark.parametrize("kind", ({}, QUICK, LOT, {"k2": .8}, {"dead": .3}))
@pytest.mark.parametrize("mph", (6., 15., 24., 28., 33., 38., 44.))
def test_the_power_steering_is_never_asked_for_more_than_a_turn_of_3_ms2_or_faster_than_it_goes(mph, kind):
  run = drive(lambda t: .04 if t < 3 else -.04 if t < 7 else 0., mph, 10., **kind)
  copy = 0.
  for before, row in zip(run, run[1:], strict=False):
    copy = min(max(row[1], copy - .00015), copy + .00015)
    assert not mode(row[3]) or not mode(before[3]) or abs(row[4] - before[4]) <= .02 + 5e-4 + 1e-9
    assert abs(row[4]) <= (.5 if mph < 20. else .25)
    assert abs(row[4]) * .029 * np.sign(row[4]) * np.sign(copy) + abs(copy) <= max(town_limit(mph), abs(copy)) + 1e-4


@pytest.mark.parametrize("mph", (5., 15., 24., 28.))
def test_straight_ahead_it_does_nothing(mph):
  assert all(row[1] == pytest.approx(0., abs=1e-9) and row[4] == 0. for row in drive(0., mph, 2.))


@pytest.mark.parametrize("kind", ({}, QUICK, LOT, {"k2": .8}, {"dead": .3}))
@pytest.mark.parametrize("mph", (8., 15., 24., 28.))
def test_it_comes_back_to_straight_without_swinging_through(mph, kind):
  run = drive(lambda t: .0137 if t < 3 else 0., mph, 9., **kind)
  assert at(run, 3.)[2] * DEGREES > 33. and at(run, 6.)[2] * DEGREES < 8.
  assert min(row[2] for row in run) * DEGREES > (-3. if not kind else -10.)


@pytest.mark.parametrize("kind, most", [({}, .0033), (QUICK, .0042)])
def test_a_weaving_request_isnt_blown_up(kind, most):
  # 0.4 Hz, a fast lane correction
  run = drive(lambda t: .003 * math.sin(2 * math.pi * .4 * t), 15., 12., **kind)
  assert .0012 < max(row[2] for row in run[100:]) < most


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (9., 12., 24.))
@pytest.mark.parametrize("held, before", [(1.4, 20.), (3., 0.)])
def test_after_his_own_turn_it_goes_straight_on(held, before, mph, sign):
  # openpilot wants all it can of the turn, he takes it over after 2 s and lets go when it is done: the wheel 1.5 s later. BluePilot's
  # own release comes 1.5 s after 45 deg, too late for a short turn
  def later(**kwargs):
    run = drive(lambda t: sign * .03 if t < 2. + held else 0., mph, held + 6., **kwargs,
                driver=lambda t: sign * min(40. + 200. * (t - 2.), 120.) if 2. <= t < 2. + held else None)
    return at(run, held + 3.5)[2] * sign * DEGREES
  assert abs(later()) < 3. and later(quick=False) > before


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (6., 12., 19.))
def test_while_he_turns_it_is_emptied_and_then_asked_for_hardly_anything(mph, sign):
  for turn in (lambda t: sign * min(20. + 60. * t, 200.), lambda t: sign * (100. if t < 2. else 15.)):  # and until he lets go, also nearly straight
    run = drive(sign * .015, mph, 6., driver=turn)
    # 0.3 s of holding it past 30 deg, two messages not asking, then asking all along
    off = [i for i, row in enumerate(run) if mode(row[3]) == 0]
    assert len(off) == 2 and off[1] == off[0] + 1 and .2 < run[off[0]][0] < .6
    assert all(abs(row[1]) <= 5. / DEGREES + 2e-5 and row[4] * sign <= 0. for row in run[off[0]:])


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (20.5, 22., 24.9))
def test_from_20_mph_it_isnt_asked_until_he_lets_go(mph, sign):
  # drive() itself fails on a refused message: asked all along there are some as he lets go
  run = drive(sign * .008, mph, 6., driver=lambda t: sign * min(20. + 20. * t, 45.) if t < 4. else None)
  assert all((mode(row[3]) == 0) == (.75 < row[0] < 3.97) for row in run if not .4 < row[0] < .78)


@pytest.mark.parametrize("mph", (6., 12., 18.))
def test_it_is_strong_again_when_he_lets_go(mph, monkeypatch):
  # a power steering that is weak for 4 s after it wasn't asked. He turns for 3 s and lets go, openpilot wants 30 deg from then on
  def wheel():
    run = drive(lambda t: .0103 if t > 3.5 else 0., mph, 6.5, weak=4., driver=lambda t: 90. if .3 <= t < 3.5 else None)
    return at(run, 5.8)[2] * DEGREES
  strong = wheel()
  monkeypatch.setattr(interceptor, "DRIVER_TURN_ASKED", 0.)  # not asked until he lets go
  assert strong > 27. and wheel() < 24.


def test_a_nudge_isnt_a_turn():
  # hand on the wheel, not far round; far round, but only for a moment; and from 25 mph on never
  assert at(drive(.008, 12., 3., driver=lambda t: 23.), 2.8)[1] == pytest.approx(.008, abs=4e-5)
  assert at(drive(.012, 12., 3., driver=lambda t: 35. if t > 2.6 else None, wheel=.012), 2.8)[1] == pytest.approx(.012, abs=4e-5)
  assert {mode(row[3]) for row in drive(.01, 25.1, 2., driver=lambda t: 31., wheel=.0106)} == {1}


@pytest.mark.parametrize("mph", (12., 24.))
def test_it_is_back_as_soon_as_he_lets_go(mph):
  run = drive(.0137, mph, 7., driver=lambda t: 60. if t < 3. else None)
  assert abs(at(run, 2.9)[4]) <= .0305 and at(run, 3.5)[4] > .1 and mode(at(run, 3.1)[3]) == 1
  assert at(run, 5.5)[2] == pytest.approx(.0137, rel=.05)


def test_nothing_is_added_while_he_holds_the_wheel():
  # it gives way to him then, and would do it all when he lets go; what is too much is still taken back
  held = drive(.0137, 12., 4., driver=lambda t: 20.)
  assert all(row[4] == 0. for row in held)
  back = drive(lambda t: .0085 if t < 4 else 0., 12., 7., hands=lambda t: 0. if t < 4 else 2.)
  assert min(row[4] for row in back) < -.02 and max(row[4] for row in back if row[0] > 4.5) <= 0.


def test_the_display_stays_openpilots_while_he_turns():
  cp = params()
  init_ford_safety_param_starpilot(cp, STARTUP["on+pinion"])
  controller = CarController(DBC[cp.carFingerprint], cp)
  inputs = Road(FordController.BLUEPILOT_CURVATURE, True)
  bp = FordBluePilotController(cp, controller.packer, controller.CAN, inputs)
  interceptor.town_steering(bp, cp)
  bp.update(inputs.update(), 0)
  state = CarState(cp)
  for calls in range(10):
    state.out = structs.CarState(vEgo=5., vEgoRaw=5., steeringAngleDeg=90., steeringPressed=True, canValid=True).as_reader()
    packets, _ = bp.step_lateral(structs.CarControl(enabled=True, latActive=True).as_reader(), state, structs.CarControl.Actuators(curvature=.01), 0.)
    assert bp.lateral_active and mode(packets[0][1]) == (0 if calls in (5, 6) else 1)


def corner(at_s, curve, sign=1.):
  """The model's plan of a turn that begins then, there within 0.5 s"""
  return lambda now, ahead: sign * curve * min(max((now + ahead - at_s) / .5, 0.), 1.)


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (7., 12., 18.))
def test_a_turn_is_asked_for_before_openpilot_does(mph, sign):
  # as on the road: openpilot asks for it when it begins, the plan has had it for a while
  plan = corner(3., .02, sign)
  run, late = (drive(lambda t: plan(t, 0.), mph, 7., plan=p) for p in (plan, None))
  begun, begun_late = (next(row[0] for row in r if abs(row[4]) > .02) for r in (run, late))
  assert .6 < begun_late - begun < 1.2
  # so the wheel is there earlier, and never past what the plan has
  assert at(run, 4.)[2] * sign > at(late, 4.)[2] * sign + 15. / DEGREES
  assert max(row[2] * sign for row in run) < .0204 and max(row[1] * sign for row in run) <= .02
  assert abs(at(run, 1.8)[2]) < 1e-4


def test_never_more_than_the_plans_own_curve():
  # openpilot asks for more already than the plan has just now: what the plan grows by isn't put on top of that
  run = drive(.018, 10., 7., plan=lambda now, ahead: .005 + .015 * min(ahead, 1.))
  assert .0195 < max(row[2] for row in run) < .0204


def test_a_small_bend_needs_no_head_start_worth_the_name():
  plan = corner(3., .003)
  run = drive(lambda t: plan(t, 0.), 15., 6., plan=plan)
  assert all(abs(row[2]) < .0001 for row in run if row[0] < 2.3) and max(row[2] for row in run) < .0031


@pytest.mark.parametrize("why, kwargs", [
  ("faster", {"mph": 30.}), ("the driver holds the wheel", {"hands": lambda t: 2.}), ("stopping", {"mph": 5., "braking": .5}),
  ("a turn the other way", {"asked": -.006})])
def test_no_head_start(why, kwargs):
  kwargs = {"asked": 0., "mph": 10.} | kwargs
  plan = corner(1.5, .02)
  run, without = drive(seconds=1.4, plan=plan, **kwargs), drive(seconds=1.4, **kwargs)
  assert [row[3] for row in run] == [row[3] for row in without], why
  if why == "stopping":
    assert max(row[4] for row in drive(0., 5., 1.4, plan=plan)) > .1


def test_a_plan_that_flickers_is_no_turn():
  # there in every other plan only, and once for 0.15 s
  for there in (lambda t: int(t * 20. + 1e-6) % 2, lambda t: .5 <= t < .64):
    run = drive(0., 8., 2., plan=lambda now, ahead, there=there: .03 * bool(there(now)) * min(ahead, 1.))
    assert all(row[4] == 0. and row[1] == pytest.approx(0., abs=1e-9) for row in run)


def before_f22(monkeypatch):
  for name, value in (("RELEASE_OVER", 9.), ("WHEEL_AHEAD", 9.)):
    monkeypatch.setattr(interceptor, name, value)


def back_at(run, since, degrees, sign=1.):
  return next(row[0] for row in run if row[0] > since and row[2] * sign * DEGREES < degrees) - since


def its_plan(asked):
  return lambda t, later: asked(t + max(later - .5, 0.))  # what openpilot asks for is half a second ahead


CAR = {"back": .8, "lag": .2, "stops": 95. / DEGREES}  # Dec 31: the wheel by itself, and where it stops


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (6., 12., 18.))
@pytest.mark.parametrize("turn, there, much", [(40., .6, .2), (90., 1.2, 1.8)])
def test_out_of_a_turn_the_wheel_is_back_much_sooner(turn, there, much, mph, sign, monkeypatch):
  if turn == 90. and mph == 18.:
    pytest.skip("more than 3 m/s2")
  # as openpilot asks for it: less and less over a second
  asked = lambda t: sign * turn / DEGREES * min(max(6. - t, 0.), 1.)  # noqa: E731
  run = drive(asked, mph, 11., plan=its_plan(asked), **CAR)
  off = [i for i, row in enumerate(run) if mode(row[3]) == 0]
  assert len(off) == 2 and off[1] == off[0] + 1 and 5. < run[off[0]][0] < 6. and all(run[i][1] == run[i][4] == 0. for i in off)
  assert back_at(run, 6., 8., sign) < there and min(row[2] * sign for row in run) * DEGREES > -4.
  before_f22(monkeypatch)
  late = drive(asked, mph, 11., plan=its_plan(asked), **CAR)
  assert back_at(late, 6., 8., sign) > back_at(run, 6., 8., sign) + much


@pytest.mark.parametrize("sign", (-1., 1.))
def test_it_holds_on_to_a_turn_that_only_eases_or_goes_on(sign):
  eases = drive(lambda t: sign * (60. if t < 5. else 42.) / DEGREES, 9., 9., **CAR)
  # openpilot asks for much less for a moment, its plan still has the turn a second from now
  goes_on = drive(lambda t: sign * (60. if not 5. < t < 5.4 else 20.) / DEGREES, 9., 9., plan=lambda t, later: sign * 60. / DEGREES, **CAR)
  assert all(mode(row[3]) for run in (eases, goes_on) for row in run)
  # without a plan that says so it lets go
  assert not all(mode(row[3]) for row in drive(lambda t: sign * (60. if not 5. < t < 5.4 else 20.) / DEGREES, 9., 9., plan=lambda *_: 0., **CAR))


@pytest.mark.parametrize("sign", (-1., 1.))
def test_it_lets_go_earlier_when_the_plan_has_the_end_of_the_turn(sign):
  asked = lambda t: sign * 80. / DEGREES * min(max(9. - t, 0.) / 4., 1.)  # noqa: E731
  gone = [next(row[0] for row in drive(asked, 9., 9., plan=plan, **CAR) if mode(row[3]) == 0) for plan in (
    lambda t, later: asked(t + later), lambda t, later: .7 * asked(t))]
  assert gone[0] < gone[1] - .3 and gone[0] > 5.3


def test_one_picture_of_the_plan_isnt_the_end_of_a_turn():
  asked = lambda t: (80. if t < 5. else 52.) / DEGREES  # noqa: E731
  assert all(mode(row[3]) for row in drive(asked, 9., 8., plan=lambda t, later: 0. if 5.5 < t < 5.6 else 60. / DEGREES, **CAR))


@pytest.mark.parametrize("sign", (-1., 1.))
def test_past_where_the_wheel_stops_hardly_anything_more_is_asked_for(sign, monkeypatch):
  def most():  # what its copies hold
    copy = angle = top = 0.
    for row in drive(sign * .05, 9., 10., **CAR):
      copy, angle = min(max(row[1], copy - .00015), copy + .00015), min(max(row[4], angle - .005), angle + .005)
      top = max(top, sign * (copy + .0475 * angle))
    return top * DEGREES
  assert 105. < most() < 112.
  before_f22(monkeypatch)
  assert most() > 125.


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("mph", (20.5, 25., 33.))
def test_from_20_mph_it_is_never_let_go_of(mph, sign):
  # the panda wants a curvature near the one the car has there; drive() fails on a refused message
  asked = lambda t: sign * min(.02, town_limit(mph)) * min(max(4. - t, 0.), 1.)  # noqa: E731
  assert all(mode(row[3]) for row in drive(asked, mph, 7., plan=its_plan(asked), **CAR))


def test_without_a_plan_only_by_what_is_asked_for():
  # his hand on the wheel for a moment: none is kept then, and that isn't one of a turn that ends
  asked = lambda t: (60. if t < 5. else 42.) / DEGREES  # noqa: E731
  run = drive(asked, 9., 8., hands=lambda t: 1.5 if 4.98 < t < 5.24 else 0., plan=lambda t, later: asked(t), **CAR)
  assert all(mode(row[3]) for row in run)


def test_a_moment_of_less_isnt_the_end_of_a_turn():
  # 0.1 s of it, and his hand has the wheel further round than its copies hold: neither is a turn to let go of
  assert all(mode(row[3]) for row in drive(lambda t: (60. if not 5. < t < 5.09 else 10.) / DEGREES, 9., 8., plan=lambda *_: 0., **CAR))
  assert all(mode(row[3]) for row in drive(20. / DEGREES, 9., 4., plan=lambda *_: 0., driver=lambda t: 60. if 2. < t < 2.2 else None, **CAR))
  # nor when the wheel isn't past what is asked for, whatever its copies should hold by now
  slow = drive(lambda t: (60. if t < 3. else 30.) / DEGREES, 9., 5., plan=lambda *_: 0., rate=.3, **CAR)
  assert all(mode(row[3]) for row in slow)


def test_he_turns_it_back_himself_and_it_gives_way():
  run = drive(lambda t: .02 if t < 5. else 0., 8., 7., plan=lambda *_: 0., hands=lambda t: -2. if t > 4.9 else 0., **CAR)
  assert 2 <= sum(mode(row[3]) == 0 for row in run) <= 4 and all(row[1] <= 1e-9 for row in run if row[0] > 5.4)


@pytest.mark.parametrize("mph", (45., 60.))
@pytest.mark.parametrize("asked", (.0005, -.003))
def test_from_45_mph_on_it_is_bluepilots_to_the_bit(mph, asked):
  assert [row[3] for row in drive(asked, mph, 2.)] == [row[3] for row in drive(asked, mph, 2., quick=False)]


@pytest.mark.parametrize("sign", (-1., 1.))
@pytest.mark.parametrize("kind", ({}, LOT))
def test_up_to_35_mph_the_hardest_turn_is_there_in_2_seconds(kind, sign):
  # 3 m/s2: 36 deg of wheel. More than 0.25 rad would change nothing here
  run, plain = drive(sign * town_limit(35.), 35., 4., **kind), drive(sign * town_limit(35.), 35., 4., quick=False, **kind)
  assert at(run, 2.)[2] / town_limit(35.) * sign > .87 and at(plain, 2.)[2] / town_limit(35.) * sign < .6
  assert max(row[2] * sign for row in run) < town_limit(35.) * 1.02 and max(abs(row[4]) for row in run) < .25


def test_the_angle_is_gone_by_45_mph():
  assert [max(abs(row[4]) for row in drive(.003, mph, 2.)) > .01 for mph in (33., 39., 45.)] == [True, True, False]
  # and going faster in a turn nothing of it stays
  run = drive(.005, lambda t: 33. + 4. * t, 4.)
  assert max(abs(row[4]) for row in run) > .03 and all(row[4] == 0. for row in run if row[0] > 3.4)


def test_the_wheel_is_measured_by_its_angle_with_the_pinion_setting_off_too():
  assert [round(row[1], 5) for row in drive(.004, 10., 2., pinion=False)] == [round(row[1], 5) for row in drive(.004, 10., 2.)]


def test_a_real_explorer_and_the_other_controllers_are_left_alone():
  for kwargs in ({"car_fw": EXPLORER_FW}, {"choice": FordController.STARPILOT}, {"choice": FordController.BLUEPILOT_ANGLE}):
    for driver in (None, lambda t: 60.):
      assert [row[3] for row in drive(.004, 12., 1., driver=driver, **kwargs)] == \
             [row[3] for row in drive(.004, 12., 1., quick=False, driver=driver, **kwargs)], kwargs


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
  assert bp.curv.update.__self__ is ours is bp.step_lateral.__self__ and isinstance(ours, interceptor.TownSteering)
  # what ours stands on in the library
  assert ours.blends == (.40, .40) and bp.curv.reset_steering_last is False and bp.curv.lane_change is False
  assert MODEL_T_IDXS[7] > interceptor.PLAN_FROM and MODEL_T_IDXS[11] < 1.2
  source = inspect.getsource(type(bp.curv).update)
  assert "self.pc_blend_ratio_v = [self.pc_blend_ratio_low_C, self.pc_blend_ratio_high_C]" in source
  assert "self.reset_steering_last = (reset_steering == 1)" in source
