"""StarView's door frames in the Toyota safety (modes/toyota_starview.h, fork patches 46-49 and 53): the start frames
behind upstream's stationary gate, the hand-back and lock-state read frames always (relay fine), nothing else. The
wipers' frames (patch 97) - the extended session and front Lo / Hi / rear on - moving or not (relay fine). The wiper
stalk's read (patch 128) - two exact frames to 0x7B3, SecOC Toyotas only - the same. Moved
here from test_toyota.py's TestToyotaSafetyBase so upstream's file stays as it is; they run on every Toyota safety
variant test_toyota.py runs (as they did there), and only ours - upstream's own run in test_toyota.py.

Also the flashed Sienna EPS's torque ceiling (TOYOTA_STARVIEW_MAX_TORQUE): 2250 on a SecOC Toyota with EPS factor 73,
with upstream's whole torque test set (rate up / down, real-time limit, the 350 allowance over the measured torque,
the steer request cut) - and 1500 as before everywhere else (upstream's TestToyotaSafetyTorque checks that one). And
its faster ramp at low speed (patch 126): 25 a frame at or under 12.5 m/s by the panda's own wheel speeds, upstream's
15 above, checked against openpilot's own ramp frame by frame."""
import unittest

import opendbc.safety.tests.common as common
from opendbc.car.toyota.values import ToyotaSafetyFlags
from opendbc.safety.tests import test_toyota
from opendbc.safety.tests.common import MAX_SAMPLE_VALS, VEHICLE_SPEED_FACTOR


class StarViewDoorFrames:
  UDS_DOOR_START = (b"\x40\x06\x2f\x28\x10\x03\x01\x80", b"\x40\x06\x2f\x28\x11\x03\x01\x80",
                    b"\x40\x06\x2f\x28\x4a\x03\x01\x80", b"\x40\x06\x2f\x28\x02\x03\x01\x80")
  # the wipers (patch 97): the extended session (the doors use it too), front Lo / Hi and rear on
  UDS_WIPER = (b"\x40\x02\x10\x03\x00\x00\x00\x00", b"\x40\x06\x2f\x28\x62\x03\x01\x80",
               b"\x40\x06\x2f\x28\x63\x03\x01\x80", b"\x40\x06\x2f\x28\x67\x03\x01\x80")
  UDS_DOOR_RETURN = (b"\x40\x05\x2f\x28\x10\x00\x80\x00", b"\x40\x05\x2f\x28\x11\x00\x80\x00",
                     b"\x40\x05\x2f\x28\x4a\x00\x80\x00", b"\x40\x05\x2f\x28\x02\x00\x80\x00",
                     b"\x40\x02\x10\x01\x00\x00\x00\x00", b"\x40\x02\x3e\x00\x00\x00\x00\x00",
                     # StarLock's lock state reads (22 101A / 1019 / 101B / 101C / 101E)
                     b"\x40\x03\x22\x10\x1a\x00\x00\x00", b"\x40\x03\x22\x10\x19\x00\x00\x00",
                     b"\x40\x03\x22\x10\x1b\x00\x00\x00", b"\x40\x03\x22\x10\x1c\x00\x00\x00",
                     b"\x40\x03\x22\x10\x1e\x00\x00\x00",
                     # the wipers back to the module (2862 / 2863 / 2867)
                     b"\x40\x05\x2f\x28\x62\x00\x80\x00", b"\x40\x05\x2f\x28\x63\x00\x80\x00",
                     b"\x40\x05\x2f\x28\x67\x00\x80\x00")

  def test_uds_door_start_frames_follow_the_stationary_gate(self):
    for data in self.UDS_DOOR_START:
      self.safety.set_safety_hooks(self.SAFETY_MODEL, self.SAFETY_PARAM)
      self.safety.set_timer(1_000_000)
      self.assertFalse(self._tx(self._body_command(data)))
      self._body_required_rx()
      self.assertTrue(self._tx(self._body_command(data)))
      self.assertTrue(self._rx(self._user_gas_msg(1)))
      self.assertFalse(self._tx(self._body_command(data)))
      self.assertTrue(self._rx(self._user_gas_msg(0)))
      self.assertTrue(self._rx(self._speed_msg(1)))
      self.assertFalse(self._tx(self._body_command(data)))
      self.assertTrue(self._rx(self._speed_msg(0)))
      self.assertTrue(self._tx(self._body_command(data)))
      for bus in (1, 2):
        self.assertFalse(self._tx(self._body_command(data, bus)))
      for index in range(8):
        changed = bytes(data[:index]) + bytes([data[index] ^ 1]) + bytes(data[index + 1:])
        # one bit turns lock into unlock (2810 <-> 2811): only frames on the list get through
        self.assertEqual(self._tx(self._body_command(changed)),
                         changed in self.UDS_DOOR_START + self.UDS_DOOR_RETURN + self.UDS_WIPER)

  def test_uds_wiper_frames_moving_or_not_and_nothing_else(self):
    self.safety.set_timer(1_000_000)
    for data in self.UDS_WIPER:
      self.assertTrue(self._tx(self._body_command(data)))       # no witnesses needed
    self._body_required_rx()
    self.assertTrue(self._rx(self._speed_msg(25)))
    self.assertTrue(self._rx(self._user_gas_msg(1)))
    for data in self.UDS_WIPER:
      self.assertTrue(self._tx(self._body_command(data)))       # driving, foot on the gas
      for bus in (1, 2):
        self.assertFalse(self._tx(self._body_command(data, bus)))
      for index in range(8):
        changed = bytes(data[:index]) + bytes([data[index] ^ 1]) + bytes(data[index + 1:])
        self.assertEqual(self._tx(self._body_command(changed)), changed in self.UDS_DOOR_RETURN + self.UDS_WIPER)
    for data in self.UDS_DOOR_START:
      self.assertFalse(self._tx(self._body_command(data)), "the doors, horn and buzzer stay stationary-only")
    # the module's other wiper / washer outputs stay blocked: power relay, washer relays, squirts, nozzle heater
    for did in (0x60, 0x61, 0x64, 0x65, 0x66, 0x6A, 0x68, 0x69):
      self.assertFalse(self._tx(self._body_command(bytes([0x40, 0x06, 0x2F, 0x28, did, 0x03, 0x01, 0x80]))))
    self.assertFalse(self._tx(self._body_command(b"\x40\x06\x2f\x28\x62\x03\x00\x80")))   # a value, not on
    self.safety.set_relay_malfunction(True)
    for data in self.UDS_WIPER:
      self.assertFalse(self._tx(self._body_command(data)))
    self.safety.set_relay_malfunction(False)

  def test_uds_door_return_frames_are_allowed_even_moving_but_nothing_else(self):
    self.safety.set_timer(1_000_000)
    for data in self.UDS_DOOR_RETURN:
      self.assertTrue(self._tx(self._body_command(data)))       # no witnesses yet: handing back is still fine
    self._body_required_rx()
    self.assertTrue(self._rx(self._speed_msg(10)))
    for data in self.UDS_DOOR_RETURN:
      self.assertTrue(self._tx(self._body_command(data)))
      self.assertFalse(self._tx(self._body_command(data, 1)))
    # other services / DIDs / sub-addresses stay blocked
    for data in (b"\x40\x02\x10\x02\x00\x00\x00\x00", b"\x40\x02\x11\x01\x00\x00\x00\x00",
                 b"\x40\x05\x2f\x28\x12\x00\x80\x00", b"\x40\x06\x2f\x28\x12\x03\x01\x80",
                 b"\x41\x02\x10\x01\x00\x00\x00\x00", b"\x40\x04\x2e\x28\x10\x01\x00\x00",
                 b"\x40\x06\x2f\x28\x04\x03\x01\x80", b"\x40\x06\x2f\x28\x41\x03\x01\x80",   # siren, window
                 b"\x40\x06\x2f\x28\x03\x03\x01\x80",                                                  # security horn
                 b"\x40\x03\x22\x10\x18\x00\x00\x00", b"\x40\x03\x22\x10\x1d\x00\x00\x00",   # other reads
                 b"\x40\x03\x22\xf1\x90\x00\x00\x00", b"\x40\x03\x22\x10\x1a\x01\x00\x00",
                 b"\x40\x04\x22\x10\x1a\x00\x00\x00", b"\x41\x03\x22\x10\x1a\x00\x00\x00"):
      self.assertFalse(self._tx(self._body_command(data)))
    self.safety.set_relay_malfunction(True)
    self.assertFalse(self._tx(self._body_command(self.UDS_DOOR_RETURN[0])))
    self.safety.set_relay_malfunction(False)


  # the wiper stalk (patch 128): read 1001, and "go on" after the answer's first frame
  STALK_FRAMES = (b"\x03\x22\x10\x01\x00\x00\x00\x00", b"\x30\x00\x00\x00\x00\x00\x00\x00")

  def test_wiper_stalk_read_moving_or_not_and_nothing_else(self):
    secoc = bool(self.SAFETY_PARAM & ToyotaSafetyFlags.SECOC)

    def tx(data, bus=0, addr=0x7B3):
      return self._tx(common.make_msg(bus, addr, dat=data))

    self.safety.set_timer(1_000_000)
    for moving in (False, True):
      if moving:
        self._body_required_rx()
        self.assertTrue(self._rx(self._speed_msg(25)))
        self.assertTrue(self._rx(self._user_gas_msg(1)))
      for data in self.STALK_FRAMES:
        self.assertEqual(tx(data), secoc)
        for bus in (1, 2):
          self.assertFalse(tx(data, bus))
        for bit in range(64):                        # one bit off is another request: never
          changed = bytearray(data)
          changed[bit // 8] ^= 1 << (bit % 8)
          self.assertFalse(tx(bytes(changed)))
        self.assertFalse(tx(data[:7]))
    # writes, sessions, resets, clearing codes, calibration, other reads, tester present
    for data in ("0210030000000000", "0211010000000000", "0414ffffff000000", "042e100100000000", "0631010000000000",
                 "062f100103018000", "0322100200000000", "0322f19000000000", "023e000000000000", "0000000000000000"):
      self.assertFalse(tx(bytes.fromhex(data)))
    for addr in (0x7B0, 0x7B2, 0x7B4, 0x7BB, 0x7A1):  # brakes, neighbours, the reply, the EPS
      for data in self.STALK_FRAMES:
        self.assertFalse(tx(data, addr=addr))
    self.safety.set_relay_malfunction(True)
    for data in self.STALK_FRAMES:
      self.assertFalse(tx(data))
    self.safety.set_relay_malfunction(False)


OURS = tuple(name for name in vars(StarViewDoorFrames) if name.startswith("test"))


def _variants():
  for name, cls in vars(test_toyota).items():
    if (isinstance(cls, type) and issubclass(cls, test_toyota.TestToyotaSafetyBase) and name.startswith("Test") and
        not name.endswith("Base")):
      yield name, cls


for _name, _cls in _variants():
  _hidden = {test: None for test in dir(_cls) if test.startswith("test") and test not in OURS}
  globals()[_name + "StarView"] = type(_name + "StarView", (StarViewDoorFrames, _cls), _hidden)
del _name, _cls, _hidden


class TestToyotaSecOcFlashedEpsTorque(test_toyota.TestToyotaSecOcSafety, common.MotorTorqueSteeringSafetyTest,
                                      common.SteerRequestCutSafetyTest):
  """The 4th-gen Sienna's SecOC profile: up to 2250; at low speed (these tests stand still) the force may build 25 a
  frame (patch 126); every other torque limit as upstream's TestToyotaSafetyTorque."""
  MAX_RATE_UP = 25
  MAX_RATE_DOWN = 25
  MAX_TORQUE_LOOKUP = [0], [2250]
  MAX_RT_DELTA = 750
  MAX_TORQUE_ERROR = 350
  TORQUE_MEAS_TOLERANCE = 1
  MIN_VALID_STEERING_FRAMES = 17
  MAX_INVALID_STEERING_FRAMES = 1


class TestToyotaSecOcFlashedEpsTorqueAtSpeed(TestToyotaSecOcFlashedEpsTorque):
  """The same above 12.5 m/s (28 mph): upstream's own rate, 15 a frame and 450 in 250 ms."""
  MAX_RATE_UP = 15
  MAX_RT_DELTA = 450
  SPEED = 12.7

  def _tx(self, msg):
    if self.safety.get_vehicle_speed_max() < 12.6 * VEHICLE_SPEED_FACTOR:     # init_tests clears it
      for _ in range(MAX_SAMPLE_VALS):
        self._rx(self._speed_msg(self.SPEED))
    return super()._tx(msg)


class TestToyotaSecOcOtherEpsFactorTorque(TestToyotaSecOcFlashedEpsTorque):
  """A SecOC profile with another EPS factor keeps the stock 1500 and, at any speed, the stock rate."""
  EPS_SCALE = 88
  MAX_TORQUE_LOOKUP = [0], [1500]
  MAX_RATE_UP = 15
  MAX_RT_DELTA = 450

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE | ToyotaSafetyFlags.SECOC


class TestToyotaSiennaRampThroughThePanda(TestToyotaSecOcFlashedEpsTorque):
  """openpilot's own ramp (starview_ramp.py) against the panda's: no command it makes is ever refused, and the panda
  goes by its own wheel speeds."""

  def _speeds(self, speed, n=MAX_SAMPLE_VALS):
    for _ in range(n):
      self._rx(self._speed_msg(speed))

  def test_the_speed_edge(self):
    for speed, up in ((0., 25), (8.9, 25), (12.4, 25), (12.6, 15), (30., 15)):
      self._speeds(speed)
      self.safety.set_controls_allowed(True)
      for step, ok in ((15, True), (up, True), (up + 1, False)):
        self._set_prev_torque(0)
        self.assertEqual(ok, self._tx(self._torque_cmd_msg(step)), (speed, step))

  def test_one_fast_reading_is_enough_for_the_normal_rate(self):
    self._speeds(5.)
    self._speeds(13., 1)
    self.safety.set_controls_allowed(True)
    self._set_prev_torque(0)
    self.assertFalse(self._tx(self._torque_cmd_msg(16)))

  def test_openpilots_ramp_is_never_refused(self):
    from opendbc.car.lateral import apply_meas_steer_torque_limits
    from opendbc.car.toyota import starview_ramp
    from opendbc.car.toyota.values import CarControllerParams

    class Inner:                                # starview_eps.Limits' values on the flashed Sienna
      STEER_MAX, STEER_DELTA_UP, STEER_DELTA_DOWN, STEER_ERROR_MAX = 2250, 15, 25, 350

    self.assertEqual((CarControllerParams.STEER_MAX, starview_ramp.FAST), (1500, 25))
    for accel in (0., 1., 2.5, 4., -4.):
      for flip in (10_000, 170, 90, 40):       # frames between full left and full right
        self.safety.set_safety_hooks(self.SAFETY_MODEL, self.SAFETY_PARAM)
        self.safety.init_tests()
        speed, last, fastest = (0. if accel >= 0 else 18.), 0, 0
        self._speeds(speed)
        self.safety.set_controls_allowed(True)
        for frame in range(900):
          speed = min(max(speed + accel * 0.01, 0.), 20.)
          self._speeds(speed, 1)
          self.safety.set_timer(int(frame * 10_000))
          self.safety.set_controls_allowed(True)
          self.safety.set_torque_meas(last, last)
          limits = Inner()
          limits.STEER_DELTA_UP = starview_ramp.step_up(max(speed - abs(accel) * 0.15, 0.), 15)   # openpilot's speed runs late
          new = apply_meas_steer_torque_limits(2250 if (frame // flip) % 2 == 0 else -2250, last, last, limits)
          self.assertTrue(self._tx(self._torque_cmd_msg(new)), (accel, flip, frame, speed, last, new))
          fastest = max(fastest, abs(new) - abs(last))
          last = new
        if accel in (0., 1.):
          self.assertEqual(fastest, 25)


# Only the torque tests in these: upstream's SecOC set runs as it is in test_toyota.py.
_TORQUE = {test for mixin in (common.MotorTorqueSteeringSafetyTest, common.SteerRequestCutSafetyTest)
           for test in dir(mixin) if test.startswith("test")}
for _cls in (TestToyotaSecOcFlashedEpsTorque, TestToyotaSecOcFlashedEpsTorqueAtSpeed, TestToyotaSecOcOtherEpsFactorTorque,
             TestToyotaSiennaRampThroughThePanda):
  for _test in dir(test_toyota.TestToyotaSecOcSafety):
    if _test.startswith("test") and _test not in _TORQUE:
      setattr(_cls, _test, None)
for _test in _TORQUE:                                   # already run by its base class
  setattr(TestToyotaSiennaRampThroughThePanda, _test, None)
del _cls, _test


if __name__ == "__main__":
  unittest.main()
