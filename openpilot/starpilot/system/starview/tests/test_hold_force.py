"""The right steering force at low speed (patch 132): the force that holds the wheel, as measured on the van; StarPilot's
low-speed correction softened; Turn Assist giving back what is added; the switch, controlsd's hook, and a turn driven by
the real controller in a small simulated van (its numbers fitted to the owner's logs) with and without it."""
import math
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.structs import car
from opendbc.car.toyota.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.starpilot.system.starview import hold_force as hf

OPENPILOT = Path(__file__).resolve().parents[4]
MPH = 0.44704


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  return interfaces[fingerprint].get_non_essential_params(fingerprint)


def owner(on=True, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, amount=1.0):
  h = hf.HoldForce(_cp(fingerprint).as_reader(), live=False, path="/nonexistent")
  h.on, h.amount = on and h.supported, amount if on else 0.0
  return h


def log_of(total=0.0, desired=0.0, actual=0.0, version=2, active=True):
  return SimpleNamespace(p=total, i=0.0, d=0.0, f=0.0, version=version, active=active, desiredLateralAccel=desired, actualLateralAccel=actual)


def curve(degrees, v):
  return math.radians(degrees) / (hf.WHEELBASE * hf.STEER_RATIO * (1 + hf.SLIP * v * v))


def test_the_angle_is_the_wheels():
  assert hf.wheel_angle(curve(200., 3.), 3.) == pytest.approx(200.)
  assert hf.wheel_angle(-.05, 4.) < 0


# what held the wheel in the owner's logs (Dec 16 - 20): the middle between turning it in and letting it out (friction
# taken out), m/s, degrees, force
HELD = ((2.2, 14., .16), (2.1, 27., .22), (2.2, 52., .32), (3.6, 12., .14), (3.5, 25., .20), (3.3, 55., .40), (3.2, 195., .94), (2.9, 264., .95),
        (5.1, 13., .24), (4.8, 27., .26), (4.7, 50., .45), (6.9, 13., .24), (7.9, 60., .70))


@pytest.mark.parametrize("v,degrees,held", HELD)
def test_it_is_the_force_that_was_measured(v, degrees, held):
  k = curve(degrees, v)
  assert hf.holding_force(k, v) == pytest.approx(held, abs=.11)
  assert hf.holding_force(-k, v) == -hf.holding_force(k, v)
  if v < 6.:
    assert k * v * v / 1.7 < .55 * held                                      # the formula: half of it at most
  assert k * v * v / 1.7 + hf.extra(k, v, 1.7) < held + .09                  # and what is sent doesn't go past what was needed


def test_what_is_added():
  k = curve(160., 3.5)
  missing = hf.holding_force(k, 3.5) - k * 3.5 ** 2 / 1.7
  assert hf.extra(k, 3.5, 1.7) == pytest.approx(min(hf.SHARE * missing, hf.MOST)) and hf.extra(-k, 3.5, 1.7) == -hf.extra(k, 3.5, 1.7)
  assert hf.extra(curve(500., 5.), 5., 1.7) <= hf.MOST and hf.extra(0., 5., 1.7) == 0.
  assert hf.extra(curve(4., 10.), 10., .3) == 0.                            # never less than the formula has
  assert abs(hf.extra(curve(.1, 4.), 4., 1.7)) < .001                       # no step around straight ahead
  steps = [hf.extra(curve(a / 10, 4.), 4., 1.7) for a in range(-600, 601)]
  assert max(b - a for a, b in zip(steps, steps[1:])) < .006 and min(b - a for a, b in zip(steps, steps[1:])) >= -1e-9


def test_by_speed():
  assert [round(hf.share_of_speed(v), 3) for v in (.3, .5, 1., 1.5, 7., 9., 11., 30.)] == [0., 0., .5, 1., 1., .5, 0., 0.]


def step(h, steer=0., log=None, *, k=curve(120., 4.), v=4., active=True, pressed=False, factor=1.7, limit=1.5, frames=1):
  for _ in range(frames):
    out = h.update(steer, log or log_of(), curvature=k, v=v, active=active, pressed=pressed, factor=factor, limit=limit)
  return out


def test_off_other_cars_and_not_steering_change_nothing():
  assert step(owner(on=False), .3) == .3
  assert step(owner(fingerprint=CAR.TOYOTA_RAV4_PRIME), .3) == .3
  assert step(owner(), .3, active=False) == .3
  assert step(owner(), .3, log_of(active=False)) == .3
  assert step(owner(), .3, v=12.) == .3


def test_toward_the_curve_in_the_commands_own_sign():
  """carControl's torque is positive to the left, the curve to the right."""
  k = curve(120., 4.)
  assert step(owner(), k=k) == pytest.approx(-hf.extra(k, 4., 1.7)) and step(owner(), k=k) < -.15
  assert step(owner(), k=-k) > .15


def test_comes_in_over_half_a_second_and_goes_with_the_hand():
  h = owner(amount=0.)
  first, half, full = step(h), step(h, frames=24), step(h, frames=40)
  assert abs(first) < .01 and half == pytest.approx(full / 2, rel=.05)
  gone = [step(h, pressed=True) for _ in range(21)]
  assert gone[-1] == 0. and all(abs(b) <= abs(a) for a, b in zip(gone, gone[1:]))


def test_the_correction_is_softer_only_in_starpilots_controller():
  h, v, k = owner(), 4., 0.
  e = .05                                                                    # m/s2 short to the right
  term = hf.low_speed_term(v)
  total = (.6 + term) * e
  soft = step(h, -total / 1.7, log_of(total, desired=e, actual=0.), k=k)
  assert soft == pytest.approx(-(.6 + hf.SOFTER * term) * e / 1.7)
  assert step(h, -total / 1.7, log_of(total, desired=e, actual=0., version=1), k=k) == pytest.approx(-total / 1.7)


def test_the_low_speed_term_is_still_starpilots():
  text = (OPENPILOT / "starpilot/lateral/hkg_torque_policy.py").read_text()
  assert "lsf = (np.interp(cs.vEgo, LOW_SPEED_X, LOW_SPEED_Y) / max(cs.vEgo, MIN_SPEED)) ** 2" in text
  assert "error = (setpoint - measurement) * (1 + lsf / max(kp, 1e-3))" in text and "pid_log.version = 2" in text
  from openpilot.starpilot.lateral.torque_shaping import MIN_SPEED
  assert hf.LSF_MIN_SPEED == MIN_SPEED


def test_past_the_limit_it_stays_there():
  k = curve(300., 4.)
  assert step(owner(), -1.5, log_of(4. * 1.7, desired=.3, actual=0.), k=k) == -1.5
  assert step(owner(), -1.5, log_of(1.6 * 1.7), k=k) == -1.5
  assert step(owner(), -1., log_of(1.6 * 1.7), k=k, limit=1.) == -1.


def test_turn_assist_gives_back_what_is_added():
  k = curve(120., 4.)
  add = hf.extra(k, 4., 1.7)
  base = .3
  assert step(owner(), -(base + .1), log_of(base * 1.7), k=k) == pytest.approx(-(base + add))            # less than ours: ours alone
  assert step(owner(), -(base + add + .1), log_of(base * 1.7), k=k) == pytest.approx(-(base + add + .1))   # more: the rest of it on top
  assert step(owner(), -(base - .2), log_of(base * 1.7), k=k) == pytest.approx(-(base + add - .2))        # it unwinds: both


def test_nothing_not_finite():
  assert step(owner(), .1, log_of(float("nan"))) == .1
  assert step(owner(), .1, k=float("nan")) == .1


# --- a turn in a small van: rate = G x (force - what holds the wheel - friction), fitted to the owner's logs ---

VAN = {2.5: (143., .098, .487, .165, .063), 3.6: (176., .171, .565, .168, .094), 5.5: (123., .105, .628, .147, .088)}


def drive(on, v, degrees, *, up=15 / 1500, quick=1., force=1., ratio=15.6, turn=1.5, hold=1., seconds=8.):
  from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
  from openpilot.starpilot.lateral.controller_selection import ControllerMode
  cp = _cp()
  cp.lateralTuning.torque.latAccelFactor = 1.7
  cp = cp.as_reader()
  lac = LatControlTorque(cp, interfaces[CAR.TOYOTA_SIENNA_4TH_GEN](cp), .01, controller_mode=ControllerMode.STARPILOT)
  vm = VehicleModel(cp)
  vm.update_params(1., ratio)
  h = owner(on)
  G, A, S, F, tau = VAN[v]
  params = SimpleNamespace(angleOffsetDeg=0., roll=0.)
  angle = rate = sent = 0.
  limited, angles, asks = False, [], []
  for i in range(int(seconds * 100)):
    t = i * .01
    ask = degrees * max(min((t - 1.) / turn, 1., (1. + 2 * turn + hold - t) / turn), 0.)   # in, held a second, out again
    k = -curve(ask, v)                                                        # a left turn
    cs = car.CarState.new_message(vEgo=v, steeringAngleDeg=round(angle / .0573) * .0573, canValid=True, gearShifter="drive")
    steer, _, log = lac.update(True, cs, vm, params, limited, k, False, .44)
    steer = h.update(steer, log, curvature=k, v=v, active=True, pressed=False, factor=lac.torque_params.latAccelFactor, limit=lac.steer_max)
    new = min(max(steer, sent - (25 / 1500 if sent > 0 else up)), sent + (up if sent >= 0 else 25 / 1500))
    limited, sent = abs(new - steer) > .02, new
    la = v * v * math.radians(angle) / hf.STEER_RATIO / hf.WHEELBASE
    x = sent - force * (A * la + S * math.copysign(math.sqrt(abs(angle) / 100), angle))
    x = x - math.copysign(F, rate) if abs(rate) > .5 else math.copysign(max(abs(x) - F, 0.), x)
    rate += (quick * G * x - rate) * .01 / (tau + .01)
    angle += rate * .01
    angles.append(angle)
    asks.append(ask)
  return angles, asks


LATE = 44                                                                       # frames: the delay the model is told


def result(angles, asks):
  """How far of the asked peak it got; the error against the ask of LATE frames ago, in share of the peak."""
  top = max(asks)
  errors = [a - k for a, k in zip(angles[LATE:], asks)][60:500]
  return max(angles) / top, math.sqrt(sum(e * e for e in errors) / len(errors)) / top


@pytest.mark.parametrize("v,degrees,turn", ((5.5, 12., 1.), (3.6, 20., 1.), (5.5, 40., 1.), (5.5, 90., 1.5), (3.6, 180., 2.), (2.5, 250., 2.5)))
def test_a_turn_with_and_without(v, degrees, turn):
  _, before = result(*drive(False, v, degrees, turn=turn))
  peak, after = result(*drive(True, v, degrees, turn=turn))
  assert after < .95 * before                                                   # closer to what was asked
  assert .94 < peak < 1.12                                                      # all of it, not much more


def test_small_curves_are_no_longer_cut_short():
  for v, degrees in ((5.5, 12.), (3.6, 20.)):
    assert result(*drive(False, v, degrees, turn=1.))[0] < .95 < result(*drive(True, v, degrees, turn=1.))[0] + .005


@pytest.mark.parametrize("kwargs", ({"quick": 1.3}, {"quick": .7}, {"force": .75}, {"force": 1.25}, {"ratio": 17.8}, {"up": 25 / 1500}))
@pytest.mark.parametrize("v,degrees", ((3.6, 90.), (5.5, 40.)))
def test_a_van_that_is_a_bit_different(kwargs, v, degrees):
  before, error = result(*drive(False, v, degrees, **kwargs))
  angles, asks = drive(True, v, degrees, **kwargs)
  peak, after = result(angles, asks)
  assert after < 1.2 * error and peak < before + .09                            # with the ratio wrong (17.8) it is the ratio that oversteers
  assert max(map(abs, angles[-100:])) < 5.                                      # straight again, and it stays there


# --- the switch and the hooks ---

def test_the_switch(tmp_path, monkeypatch):
  monkeypatch.setattr(hf, "ON_FILE", str(tmp_path / "sv" / "hold_force_on"))
  cp = _cp().as_reader()
  who = SimpleNamespace(vehicle_params=lambda: cp, vehicle_fingerprint=lambda: str(cp.carFingerprint), authority=lambda name: True)
  monkeypatch.setattr("openpilot.starpilot.feature_capabilities.lateral_supported", lambda cp: True)
  row, = hf.rows(who, True)
  assert (row.key, row.value, row.default_value, row.choices, row.available) == (hf.KEY, "Off", "Off", ("Off", "On"), True)
  assert not hf.HoldForce(cp, live=False, path=hf.ON_FILE).on

  def ask(value, **kw):
    now, = hf.rows(who, True)
    return SimpleNamespace(**{**dict(key=hf.KEY, value=value, expected=now.source, vehicle_fingerprint=who.vehicle_fingerprint(), capability=now.capability,
                                     related_source=None, dependencies=(), display_unit="", direction=0), **kw})
  assert hf.apply(who, ask("On")) and hf.switched_on() and hf.HoldForce(cp, live=False, path=hf.ON_FILE).on
  assert not hf.apply(who, ask("Off", expected=b"0")) and hf.switched_on()
  assert not hf.apply(who, ask("Maybe"))
  assert hf.apply(who, ask("Off")) and not hf.switched_on()
  other = _cp(CAR.TOYOTA_RAV4_PRIME).as_reader()
  assert hf.rows(SimpleNamespace(vehicle_params=lambda: other), True) == ()


def test_through_the_real_controlsd(tmp_path, monkeypatch):
  """One slow left curve, the wheel straight: what goes to the car and what StarPilot's own controller says beside it."""
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  monkeypatch.setattr(hf, "ON_FILE", str(tmp_path / "hold_force_on"))
  Path(hf.ON_FILE).write_text("1\n")
  with OpenpilotPrefix():
    cp = _cp()
    cp.secOcKeyAvailable = True
    Params().put("CarParams", cp.to_bytes(), block=True)
    from openpilot.selfdrive.controls.controlsd import Controls
    c = Controls()
    c.aol_replay = c.ordinary_axis_ack_required = False
    c.hold_force.close()

    def run(angle, pressed=False, frames=100):
      for _ in range(frames):
        msgs = [messaging.new_message(n) for n in ("carState", "selfdriveState", "modelV2", "vehicleParameters", "lateralDelay", "longitudinalPlan")]
        cs = msgs[0].carState
        cs.vEgo = cs.vEgoRaw = 4.
        cs.canValid = cs.cruiseState.enabled = True
        cs.gearShifter, cs.steeringAngleDeg, cs.steeringPressed = "drive", angle, pressed
        msgs[1].selfdriveState.enabled = msgs[1].selfdriveState.active = True
        msgs[2].modelV2.action.desiredCurvature = -.02
        p = msgs[3].vehicleParameters
        p.steerRatio, p.stiffnessFactor, p.valid = 15.6, 1., True
        msgs[4].lateralDelay.lateralDelay = .4
        c.sm.update_msgs(time.monotonic_ns(), msgs)
        CC, log = c.state_control()[:2]
        assert CC.latActive
      return CC.actuators.torque, log

    steer, log = run(40.)
    assert int(log.version) == hf.STARPILOT_LOG_VERSION                          # the controller this is made for
    assert steer != log.output and steer - log.output == pytest.approx(c.hold_force.added, abs=1e-6)
    limit = c.LaC.steer_max
    assert abs(steer) <= limit
    steer, log = run(40., pressed=True)
    assert steer == pytest.approx(log.output, abs=1e-6)                          # a hand on the wheel: StarPilot's own


def test_the_hooks_are_in_place():
  text = (OPENPILOT / "selfdrive/controls/controlsd.py").read_text()
  after = text[text.index("steer, lateral_output, lac_log = self.LaC.update("):]
  hook = "    steer = hold_force.controls_steer(self, steer, CS, CC, lac_log)  # fork\n"
  assert hook in after[:400] and after.index(hook) < after.index("    actuators.torque = float(steer)\n")
  assert 'self.hold_force = hold_force.HoldForce(self.CP, live=os.getenv("REPLAY") != "1")  # fork' in text
  rows = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "rows.extend(hold_force.rows(self, configurable))  # fork" in rows and "return hold_force.apply(self, request)  # fork" in rows


def test_the_protected_set_is_not_read_or_touched():
  text = Path(hf.__file__).read_text()
  assert "import" in text and not any(name in text for name in ("starview_eps", "starview_ramp", "CarParams.flags", "eps_limit"))
