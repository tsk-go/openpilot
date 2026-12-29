"""The smooth wheel (patch 145): what it adds and when, the switch, controlsd's hook, and the wobble itself - the real
controller, a wheel that sticks and a driving model that steers against the van's own sway, with and without it."""
import math
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.structs import car
from opendbc.car.toyota.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.starpilot.lateral import low_speed_smoothing
from openpilot.starpilot.system.starview import hold_force as hf
from openpilot.starpilot.system.starview import smooth_wheel as sw

OPENPILOT = Path(__file__).resolve().parents[4]
MPH = 0.44704


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  return interfaces[fingerprint].get_non_essential_params(fingerprint)


def owner(on=True, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, amount=1.0):
  w = sw.SmoothWheel(_cp(fingerprint).as_reader(), live=False, path="/nonexistent")
  w.on, w.amount = on and w.supported, amount if on else 0.0
  return w


def to_angle(curvature):                                                        # right positive -> degrees, left positive
  return -curvature * 3000.


def step(w, steer=0., *, angle=0., curvature=0., v=6., active=True, pressed=False, blinker=False, delay=.37, limit=1.5):
  return w.update(steer, angle=angle, curvature=curvature, to_angle=to_angle, v=v, active=active, pressed=pressed,
                  blinker=blinker, delay=delay, limit=limit)


def turning(w, rate, frames=60, start=0., **kw):
  """The wheel moving at `rate` degrees/s, always where it is wanted `delay` later: only the damping is left."""
  for i in range(frames):
    angle = start + rate * i * .01
    out = step(w, angle=angle, curvature=-angle / 3000., **kw)
  return out


def test_against_the_wheels_own_movement():
  w = owner()
  assert turning(w, 6.) < -.04 and w.rate == pytest.approx(6., rel=.01)
  assert turning(owner(), -6.) == pytest.approx(-turning(owner(), 6.))


def test_off_other_cars_and_not_steering_change_nothing():
  for w, kw in ((owner(on=False), {}), (owner(fingerprint=CAR.TOYOTA_RAV4_PRIME), {}), (owner(), {"active": False}), (owner(), {"v": 15.}),
                (owner(), {"v": .9})):
    for i in range(80):
      assert step(w, .3, angle=.1 * i, curvature=.002, **kw) == .3


def test_a_hand_or_the_blinker_takes_it_off():
  for kw in ({"pressed": True}, {"blinker": True}):
    w = owner()
    assert turning(w, 8.) != 0.
    assert turning(w, 8., frames=30, start=4.8, **kw) == 0. and w.added == 0.


def test_a_push_while_it_stands_still_and_none_once_it_moves():
  w = owner()
  for _ in range(100):
    out = step(w, curvature=-.001)                                              # wanted 3 degrees to the left, the wheel at 0
  assert out == pytest.approx(sw.PUSH)
  for _ in range(100):
    out = step(w, curvature=.0001)                                              # 0.3 degrees to the right: a fifth of it
  assert out == pytest.approx(-sw.PUSH / 5, rel=.01)
  w = owner()
  for i in range(60):                                                           # on its way there at 3 degrees/s: only the damping
    out = step(w, angle=.03 * i, curvature=-.002)
  assert out == pytest.approx(-sw.DAMPING * 3., rel=.05)


def test_it_looks_where_the_wheel_should_be_soon():
  """The model's ask reaches the wheel `delay` later; the push follows the ask of delay - AHEAD ago."""
  w = owner()
  for _ in range(100):
    step(w)
  outs = [step(w, curvature=-.001) for _ in range(40)]
  assert outs[14] == 0. and outs[-1] == pytest.approx(sw.PUSH) and next(i for i, x in enumerate(outs) if x > 0) in range(16, 19)


def test_never_much_and_never_at_once():
  w = owner()
  outs = [step(w, angle=1.2 * i, curvature=.01) for i in range(25)]             # 120 degrees/s
  assert min(outs) == -sw.MOST and max(abs(b - a) for a, b in zip([0., *outs], outs)) <= sw.STEP + 1e-9
  assert step(w, -1.49, angle=30.) >= -1.5 and step(w, 1.5, angle=30.) <= 1.5


def test_not_in_real_turns():
  assert turning(owner(), 6., start=70.) == 0.
  assert abs(turning(owner(), 6., start=45.)) < abs(turning(owner(), 6., start=20.))
  w = owner()
  for i in range(100):                                                          # a turn asked for at 100 degrees/s, the wheel still near straight
    out = step(w, angle=.02 * i, curvature=-i / 3000.)
  assert out == 0.


def test_by_speed():
  share = [round(sw._interp(v, sw.SPEEDS, sw.SHARE), 2) for v in (.9, 1.5, 2., 12., 13.375, 14.75, 30.)]
  assert share == [0., .5, 1., 1., .5, 0., 0.]
  assert sw.SPEEDS[-1] < 15.                                                    # torqued and Auto Learn learn from 15 m/s on
  from openpilot.selfdrive.locationd.torqued import MIN_VEL
  assert MIN_VEL == 15


def test_the_sensors_zero_moving_is_not_the_wheel():
  w = owner()
  for _ in range(50):
    step(w, angle=0.)
  step(w, angle=8., curvature=-8. / 3000.)
  assert w.rate == 0.


def test_nothing_not_finite():
  w = owner()
  assert step(w, .2, angle=float("nan")) == .2 and w.angle is None
  assert step(w, .2, curvature=float("inf")) == .2


def test_starts_clean_after_it_was_off():
  w = owner()
  turning(w, 8.)
  assert w.added != 0.
  vm = SimpleNamespace(get_steer_from_curvature=lambda k, v, roll: math.radians(k * 3000.))
  controls = SimpleNamespace(VM=vm, desired_curvature=0., LaC=SimpleNamespace(steer_max=1.5))
  cs = SimpleNamespace(vEgo=6., steeringAngleDeg=5., steeringPressed=False, leftBlinker=False, rightBlinker=False)
  lp, cc = SimpleNamespace(roll=0., angleOffsetDeg=0.), SimpleNamespace(latActive=True)
  w.on = False
  for _ in range(40):
    out = w.apply(controls, .1, cs, cc, lp, .37)
  assert out == .1 and w.angle is None and not w.asked


# --- the wobble: Toyota's ramp, a wheel that sticks, a model that steers against the van's own sway ---

class Van:
  """The wheel as fitted to the owner's logs at 14 - 20 mph: it stands until STILL, slides with SLIDE, comes `late` frames after the
  command; the force that holds an angle is hold_force's map."""
  STILL, SLIDE, SLOW, QUICK, TAU = .082, .062, 3.5, 158., .08

  def __init__(self, v, late):
    self.v, self.angle, self.rate, self.sent = v, 0., 0., [0.] * late

  def step(self, command, jerk):
    self.sent = [command, *self.sent[:-1]]
    x = self.sent[-1] + jerk + hf.holding_force(-curve(self.angle, self.v), self.v)     # the curve is right positive, the wheel left
    if self.rate == 0.:
      if abs(x) > self.STILL:
        self.rate = self.QUICK * (x - math.copysign(self.SLIDE, x)) * .01 / (self.TAU + .01)
    else:
      way = math.copysign(1., self.rate)
      hold = self.SLIDE + (self.STILL - self.SLIDE) * math.exp(-(self.rate / self.SLOW) ** 2)
      new = self.rate + (self.QUICK * (x - way * hold) - self.rate) * .01 / (self.TAU + .01)
      self.rate = new if new * way > 0 else 0.
    self.angle += self.rate * .01


def curve(degrees, v):
  return math.radians(degrees) / (hf.WHEELBASE * hf.STEER_RATIO * (1 + hf.SLIP * v * v))


def swing(on, answer, mph, *, late=5, from_s=0., seconds=30.):
  """The size of the wheel's swings (degrees, end to end) in the last 8 s, long after one jerk at 2 s. `answer`: how much
  of the van's sway the model steers against, 0.23 s later."""
  from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
  from openpilot.starpilot.lateral.controller_selection import ControllerMode
  cp = _cp()
  cp.lateralTuning.torque.latAccelFactor = 1.42                                 # as learned on Dec 29
  cp.lateralTuning.torque.friction = .145
  cp = cp.as_reader()
  lac = LatControlTorque(cp, interfaces[CAR.TOYOTA_SIENNA_4TH_GEN](cp), .01, controller_mode=ControllerMode.STARPILOT)
  lac.steer_max = 1.5
  lac.update_limits()
  vm = VehicleModel(cp)
  vm.update_params(1., 15.1)
  force, wheel, calm = hf.HoldForce(cp, live=False, path="/x"), owner(on=False), low_speed_smoothing.LowSpeedSmoothing(cp, live=False, path="/x")
  force.on = calm.on = True
  v = mph * MPH
  van, params = Van(v, late), SimpleNamespace(angleOffsetDeg=0., roll=0., stiffnessFactor=1., steerRatio=15.1)
  sway, slow, heading, side, ask, sent, limited, angles = [0.] * 24, 0., 0., 0., 0., 0., False, []
  for i in range(int(seconds * 100)):
    wheel.on = on and i * .01 >= from_s
    k = -curve(van.angle, v)
    slow += .01 / .51 * (k - slow)
    sway = [k - slow, *sway[:-1]]
    heading += .01 * v * k
    side += .01 * v * heading
    if i % 5 == 0:                                                              # the model, 20 a second: against the sway, back to the lane
      reach = max(v * 2.2, 8.)
      ask = -answer * sway[-1] - side / reach ** 2 - 1.1 * heading / reach
    curvature = calm.update(ask, v, active=True, blinker=False, lane_change=False)
    cs = car.CarState.new_message(vEgo=v, steeringAngleDeg=round(van.angle / .0573) * .0573, canValid=True, gearShifter="drive")
    steer, _, log = lac.update(True, cs, vm, params, limited, curvature, False, .37)
    steer = force.update(steer, log, curvature=curvature, v=v, active=True, pressed=False, factor=lac.torque_params.latAccelFactor, limit=lac.steer_max)
    controls = SimpleNamespace(VM=vm, desired_curvature=curvature, LaC=lac)
    steer = wheel.apply(controls, steer, cs, SimpleNamespace(latActive=True), params, .37)
    new = min(max(steer, sent - 25 / 1500), sent + 25 / 1500)
    limited, sent = abs(new - steer) > .02, new
    van.step(sent, 1.2 if 200 <= i < 230 else 0.)
    angles.append(van.angle)
  return max(angles[-800:]) - min(angles[-800:])


HAIRPIN, SPRINGBOCK = .65, .1                                                   # measured in the logs, 0.6 - 1.1 swings a second


def test_the_wobble_is_the_models_answer():
  assert swing(False, HAIRPIN, 16.) > 12. and swing(False, SPRINGBOCK, 16.) < 4.


@pytest.mark.parametrize("mph", (13., 16., 20., 25.))
@pytest.mark.parametrize("late", (4, 5, 7))
def test_no_wobble_with_it(mph, late):
  assert swing(True, HAIRPIN, mph, late=late) < 4.


def test_one_that_is_going_stops():
  assert swing(True, HAIRPIN, 16., from_s=12.) < 4.


# --- the switch and the hooks ---

def test_the_switch(tmp_path, monkeypatch):
  monkeypatch.setattr(sw, "ON_FILE", str(tmp_path / "sv" / "smooth_wheel_on"))
  cp = _cp().as_reader()
  who = SimpleNamespace(vehicle_params=lambda: cp, vehicle_fingerprint=lambda: str(cp.carFingerprint), authority=lambda name: True)
  monkeypatch.setattr("openpilot.starpilot.feature_capabilities.lateral_supported", lambda cp: True)
  row, = sw.rows(who, True)
  assert (row.key, row.value, row.default_value, row.choices, row.available) == (sw.KEY, "Off", "Off", ("Off", "On"), True)
  assert not sw.SmoothWheel(cp, live=False, path=sw.ON_FILE).on

  def ask(value, **kw):
    now, = sw.rows(who, True)
    return SimpleNamespace(**{**dict(key=sw.KEY, value=value, expected=now.source, vehicle_fingerprint=who.vehicle_fingerprint(), capability=now.capability,
                                     related_source=None, dependencies=(), display_unit="", direction=0), **kw})
  assert sw.apply(who, ask("On")) and sw.switched_on() and sw.SmoothWheel(cp, live=False, path=sw.ON_FILE).on
  assert not sw.apply(who, ask("Off", expected=b"0")) and sw.switched_on()
  assert not sw.apply(who, ask("Maybe"))
  assert sw.apply(who, ask("Off")) and not sw.switched_on()
  other = _cp(CAR.TOYOTA_RAV4_PRIME).as_reader()
  assert sw.rows(SimpleNamespace(vehicle_params=lambda: other), True) == ()


def test_through_the_real_controlsd(tmp_path, monkeypatch):
  """The wheel turning left at 10 degrees/s, straight ahead asked: what goes to the car, and StarPilot's own beside it."""
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  monkeypatch.setattr(sw, "ON_FILE", str(tmp_path / "smooth_wheel_on"))
  monkeypatch.setattr(hf, "ON_FILE", str(tmp_path / "hold_force_on"))
  Path(sw.ON_FILE).write_text("1\n")
  with OpenpilotPrefix():
    cp = _cp()
    cp.secOcKeyAvailable = True
    Params().put("CarParams", cp.to_bytes(), block=True)
    from openpilot.selfdrive.controls.controlsd import Controls
    c = Controls()
    c.aol_replay = c.ordinary_axis_ack_required = False
    c.hold_force.close()
    c.smooth_wheel.close()

    def run(rate, frames=100, v=6., **state):
      for i in range(frames):
        msgs = [messaging.new_message(n) for n in ("carState", "selfdriveState", "modelV2", "vehicleParameters", "lateralDelay", "longitudinalPlan")]
        cs = msgs[0].carState
        cs.vEgo = cs.vEgoRaw = v
        cs.canValid = cs.cruiseState.enabled = True
        cs.gearShifter, cs.steeringAngleDeg = "drive", rate * i * .01
        for name, value in state.items():
          setattr(cs, name, value)
        msgs[1].selfdriveState.enabled = msgs[1].selfdriveState.active = True
        p = msgs[3].vehicleParameters
        p.steerRatio, p.stiffnessFactor, p.valid = 15.1, 1., True
        msgs[4].lateralDelay.lateralDelay = .37
        c.sm.update_msgs(time.monotonic_ns(), msgs)
        CC, log = c.state_control()[:2]
        assert CC.latActive
      return CC.actuators.torque, log

    steer, log = run(10.)
    assert steer - log.output == pytest.approx(c.smooth_wheel.added, abs=1e-6) and c.smooth_wheel.added == pytest.approx(-sw.MOST, abs=.02)
    steer, log = run(10., steeringPressed=True)
    assert steer == pytest.approx(log.output, abs=1e-6)                          # a hand on the wheel: StarPilot's own
    steer, log = run(10., v=20.)
    assert steer == pytest.approx(log.output, abs=1e-6)


def test_the_hooks_are_in_place():
  text = (OPENPILOT / "selfdrive/controls/controlsd.py").read_text()
  after = text[text.index("steer, lateral_output, lac_log = self.LaC.update("):]
  hook = "    steer = smooth_wheel.controls_steer(self, steer, CS, CC, lp, lat_delay)  # fork\n    actuators.torque = float(steer)\n"
  assert hook in after[:500]
  assert 'self.smooth_wheel = smooth_wheel.SmoothWheel(self.CP, live=os.getenv("REPLAY") != "1")  # fork' in text
  rows = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "rows.extend(smooth_wheel.rows(self, configurable))  # fork" in rows and "return smooth_wheel.apply(self, request)  # fork" in rows


def test_the_protected_set_is_not_read_or_touched():
  text = Path(sw.__file__).read_text()
  assert not any(name in text for name in ("starview_eps", "starview_ramp", "CarParams.flags", "eps_limit"))
