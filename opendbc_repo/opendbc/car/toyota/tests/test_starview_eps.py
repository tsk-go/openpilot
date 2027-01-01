"""The flashed Sienna EPS's steering limit (starview_eps.py): which cars, the setting, CarParams left as upstream's,
the car controller's cap with the 1500 scale kept, the fallback, and the hook lines in upstream's files."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.lateral import apply_meas_steer_torque_limits
from opendbc.car.toyota import starview_eps
from opendbc.car.toyota.carcontroller import CarController
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, DBC, CarControllerParams, ToyotaFlags

TOYOTA = Path(starview_eps.__file__).parent


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
  monkeypatch.setattr(starview_eps, "SETTING", str(tmp_path / "eps_limit"))
  monkeypatch.setattr(starview_eps, "FAULT_NOTE", str(tmp_path / "eps_limit_fault.json"))
  return tmp_path


def params(car):
  return CarInterface.get_params(car, {0: {}, 1: {}, 2: {}}, [], False, False, False)


def test_carparams_stay_upstreams(files):
  # Dec 13: the limit rode in two spare CarParams.flags bits, and Toyota AOL (which refuses flag bits it doesn't
  # know) switched off. Nothing of ours goes into CarParams: same bytes whatever the setting.
  built = {}
  for saved in ("1500", "2000", "2250"):
    Path(starview_eps.SETTING).write_text(saved)
    built[saved] = params(CAR.TOYOTA_SIENNA_4TH_GEN).to_bytes()
  assert built["1500"] == built["2000"] == built["2250"]
  cp = params(CAR.TOYOTA_SIENNA_4TH_GEN)
  known = 0
  for flag in ToyotaFlags:
    known |= int(flag)
  assert int(cp.flags) & ~known == 0


def test_only_the_4th_gen_sienna_gets_more(files):
  cp = params(CAR.TOYOTA_SIENNA_4TH_GEN)
  assert cp.flags & ToyotaFlags.SECOC and cp.steerControlType == structs.CarParams.SteerControlType.torque
  assert starview_eps.limit(cp) == starview_eps.DEFAULT == 2250      # no file: the owner's default
  for car in (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_SIENNA, CAR.TOYOTA_COROLLA_TSS2, CAR.TOYOTA_CAMRY_TSS2):
    other = params(car)
    assert starview_eps.limit(other) == 1500, car
    assert starview_eps.steer_max(other) == 1.0


@pytest.mark.parametrize("saved,expected", (("1500", 1500), ("1600\n", 1600), ("1800", 1800), ("2000", 2000),
                                            ("2250", 2250), ("2100", 1500), ("2500", 1500), ("1700", 1500),
                                            ("lots", 1500), ("", 1500)))
def test_the_setting(files, saved, expected):
  Path(starview_eps.SETTING).write_text(saved)
  cp = params(CAR.TOYOTA_SIENNA_4TH_GEN)
  assert starview_eps.limit(cp) == expected
  assert starview_eps.steer_max(cp) == pytest.approx(expected / 1500)


def test_save_takes_only_the_choices(files):
  assert starview_eps.save(1800) and starview_eps.setting() == 1800
  assert not starview_eps.save(2500) and starview_eps.setting() == 1800


def test_the_scale_stays_1500_and_the_cap_moves(files):
  cp = params(CAR.TOYOTA_SIENNA_4TH_GEN)
  controller = CarController(DBC[cp.carFingerprint], cp)
  assert controller.params.STEER_MAX == CarControllerParams.STEER_MAX == 1500    # 1.0 torque = 1500, as always
  assert controller.eps_limits.STEER_MAX == 2250
  assert (controller.eps_limits.STEER_DELTA_UP, controller.eps_limits.STEER_DELTA_DOWN,
          controller.eps_limits.STEER_ERROR_MAX) == (15, 25, 350)                     # rates and allowance unchanged


@pytest.mark.parametrize("car,top", ((CAR.TOYOTA_SIENNA_4TH_GEN, 2250), (CAR.TOYOTA_RAV4_PRIME, 1500)))
def test_a_full_request_climbs_at_the_usual_rate_to_the_cap(files, car, top):
  cp = params(car)
  controller = CarController(DBC[cp.carFingerprint], cp)
  request = starview_eps.steer_max(cp)                          # the lateral controller's most
  last, seen = 0, []
  for _ in range(300):
    new = int(round(request * controller.params.STEER_MAX))
    last = apply_meas_steer_torque_limits(new, last, last, controller.eps_limits)   # the EPS follows the command
    seen.append(last)
  assert max(seen) == top
  assert all(b - a <= 15 for a, b in zip([0] + seen, seen, strict=False))
  assert seen.index(top) == -(-top // 15) - 1                     # 1.5 s to 2250, 1 s to 1500
  assert top / controller.params.STEER_MAX == pytest.approx(request)   # what the car reports back, in the same scale


def car_state(fault=False, rate=0.):
  return SimpleNamespace(out=SimpleNamespace(steerFaultTemporary=fault, steeringRateDeg=rate, vEgo=5.))


def wait_for_note():
  for _ in range(200):
    if os.path.exists(starview_eps.FAULT_NOTE):
      return json.loads(Path(starview_eps.FAULT_NOTE).read_text())
    import time
    time.sleep(0.01)
  return None


def ramp(limits, start, stop, step=15):
  """Commands rising at the usual rate, no fault: what the car controller hands note() frame by frame."""
  for cmd in range(start, stop + 1, step):
    limits.note(car_state(), cmd)


def test_a_fault_just_above_2000_steps_back_to_2000(files):
  # an EPS that still has the 2000 flash: it faults at the first command over 2000 - 2000 keeps working
  limits = starview_eps.Limits(params(CAR.TOYOTA_SIENNA_4TH_GEN), CarControllerParams)
  ramp(limits, 1400, 2015)
  limits.note(car_state(fault=True), 0)            # LKA dropped: the command is 0 by then
  for _ in range(150):
    limits.note(car_state(fault=True), 0)          # the fault lasts ~2 s: one step back, not two
  assert limits.STEER_MAX == 2000 and limits.fell_back
  note = wait_for_note()
  assert (note["limit"], note["back_to"], note["command"]) == (2250, 2000, 0)
  assert starview_eps.setting() == 2000             # the next start too
  assert starview_eps.limit(params(CAR.TOYOTA_SIENNA_4TH_GEN)) == 2000


def test_a_fault_just_above_1500_falls_back_to_stock(files):
  # a stock EPS (a dealer update): it faults at the first command over 1500, long before 2000 (34 frames at 15)
  limits = starview_eps.Limits(params(CAR.TOYOTA_SIENNA_4TH_GEN), CarControllerParams)
  ramp(limits, 1400, 1520)
  for _ in range(5):
    limits.note(car_state(), 1480)
  limits.note(car_state(fault=True), 0)
  assert limits.STEER_MAX == 1500 and limits.fell_back
  note = wait_for_note()
  assert (note["limit"], note["back_to"]) == (2250, 1500)
  assert starview_eps.setting() == 1500
  assert starview_eps.limit(params(CAR.TOYOTA_SIENNA_4TH_GEN)) == 1500


def test_after_stepping_back_to_2000_a_fault_above_1500_goes_to_stock(files):
  starview_eps.save(2000)                           # e.g. the drive after a step back
  limits = starview_eps.Limits(params(CAR.TOYOTA_SIENNA_4TH_GEN), CarControllerParams)
  ramp(limits, 1400, 1530)
  limits.note(car_state(fault=True), 0)
  assert limits.STEER_MAX == 1500
  assert wait_for_note()["back_to"] == 1500 and starview_eps.setting() == 1500


def test_faults_that_are_not_the_limit_change_nothing(files):
  limits = starview_eps.Limits(params(CAR.TOYOTA_SIENNA_4TH_GEN), CarControllerParams)
  limits.note(car_state(fault=True), 1400)          # never above 1500
  limits.note(car_state(), 1400)
  ramp(limits, 1400, 2100)
  limits.note(car_state(fault=True, rate=150.), 2100)   # the wheel spinning: the EPS's fast-steering monitor
  limits.note(car_state(), 0)
  for _ in range(starview_eps.FAULT_FRAMES + 1):
    limits.note(car_state(), 0)
  limits.note(car_state(fault=True), 0)            # long after the last command above 1500
  assert limits.STEER_MAX == 2250 and not limits.fell_back and wait_for_note() is None
  stock = starview_eps.Limits(params(CAR.TOYOTA_RAV4_PRIME), CarControllerParams)
  stock.note(car_state(fault=True), 1500)
  assert stock.STEER_MAX == 1500 and not stock.fell_back


def test_the_hooks_are_in_place():
  interface = (TOYOTA / "interface.py").read_text()
  assert "starview_eps" not in interface     # CarParams are upstream's (test_carparams_stay_upstreams)
  controller = (TOYOTA / "carcontroller.py").read_text()
  assert ("    self.params = CarControllerParams(self.CP)\n    from opendbc.car.toyota import starview_eps  # fork\n" +
          "    self.eps_limits = starview_eps.Limits(self.CP, self.params)") in controller
  assert ("apply_torque = apply_meas_steer_torque_limits(new_torque, self.last_torque, CS.out.steeringTorqueEps, " +
          "self.eps_limits)  # fork") in controller
  assert "    self.last_torque = apply_torque\n    self.eps_limits.note(CS, apply_torque)  # fork" in controller
  assert controller.count("apply_meas_steer_torque_limits(") == 1
  # the scale lines stay upstream's: 1.0 torque = params.STEER_MAX = 1500
  assert "new_torque = int(round(actuators.torque * self.params.STEER_MAX))" in controller
  assert "new_actuators.torque = apply_torque / self.params.STEER_MAX" in controller


PROTECTED = ("The Sienna's steering limit was confirmed on the road (Dec 13: 2250, no faults, Always On Lateral " +
             "working). Owner, Dec 14: never change it unless he asks for it in that session - see CLAUDE.md, " +
             "'Protected: the Sienna's steering limit'. If upstream changed this, keep ours and stop and ask the " +
             "owner; don't edit this test to make it pass.")


def test_the_confirmed_setup_is_kept(files):
  # Every value the working setup rests on, ours and the upstream ones under it, in one place.
  assert starview_eps.STOCK == 1500, PROTECTED
  assert starview_eps.LIMITS == (1500, 1600, 1800, 2000, 2250), PROTECTED
  assert starview_eps.DEFAULT == 2250, PROTECTED
  assert starview_eps.FALLBACKS == (2000, 1500), PROTECTED
  assert (starview_eps.FAULT_FRAMES, starview_eps.FAULT_RATE_DEG) == (20, 90.), PROTECTED
  assert 'SETTING = "/data/starview/eps_limit"' in (TOYOTA / "starview_eps.py").read_text(), PROTECTED
  # upstream's scale and limiter under it: 1.0 torque = 1500, 15 up / 25 down, 350 over the measured torque
  cp = params(CAR.TOYOTA_SIENNA_4TH_GEN)
  car = CarControllerParams(cp)
  assert (CarControllerParams.STEER_MAX, car.STEER_DELTA_UP, car.STEER_DELTA_DOWN, car.STEER_ERROR_MAX) == \
    (1500, 15, 25, 350), PROTECTED
  assert starview_eps.limit(cp) == 2250 and starview_eps.steer_max(cp) == 1.5, PROTECTED
  # the panda: 2250 for SecOC Toyotas with EPS factor 73, upstream's torque limits beside it
  safety = TOYOTA.parents[1] / "safety/modes"
  # (Dec 31 sync: upstream's safety state moved into a struct, safety_setup; the names only, agreed with the owner)
  assert ("#define TOYOTA_STARVIEW_MAX_TORQUE(stock) ((safety_setup.toyota_secoc && " +
          "(safety_setup.toyota_dbc_eps_torque_factor == 73)) ? 2250 : (stock))") in (safety / "toyota_starview.h").read_text(), PROTECTED
  toyota_h = (safety / "toyota.h").read_text()
  limits = toyota_h[toyota_h.index("TOYOTA_TORQUE_STEERING_LIMITS = {"):]
  limits = limits[:limits.index("};")]
  # the rate up: 15 / 450 as upstream's; since Dec 24, at the owner's word (patch 126),
  # 25 / 750 for the same cars at or under 12.5 m/s by the panda's own speed, and nothing else
  for line in (".max_torque = TOYOTA_STARVIEW_MAX_TORQUE(1500),", ".max_rate_up = TOYOTA_STARVIEW_RATE_UP(15),",
               ".max_rate_down = 25,", ".max_torque_error = 350,", ".max_rt_delta = TOYOTA_STARVIEW_RT_DELTA(450),",
               ".type = TorqueMotorLimited,"):
    assert line in limits, (line, PROTECTED)
  header = (safety / "toyota_starview.h").read_text()
  for line in ("#define TOYOTA_STARVIEW_SLOW() \\\n  (safety_setup.toyota_secoc && (safety_setup.toyota_dbc_eps_torque_factor == 73) && " +
               "(vehicle_speed.max <= (int)(12.5 * VEHICLE_SPEED_FACTOR)))\n",
               "#define TOYOTA_STARVIEW_RATE_UP(stock) (TOYOTA_STARVIEW_SLOW() ? 25 : (stock))\n",
               "#define TOYOTA_STARVIEW_RT_DELTA(stock) (TOYOTA_STARVIEW_SLOW() ? 750 : (stock))\n"):
    assert line in header, (line, PROTECTED)
  from opendbc.car.toyota import starview_ramp
  assert (starview_ramp.FAST, round(starview_ramp.FULL_SPEED, 2), round(starview_ramp.NORMAL_SPEED, 2)) == \
    (25, 8.94, 11.18), PROTECTED
  assert 'ON_FILE = "/data/starview/fast_ramp_on"' in (TOYOTA / "starview_ramp.py").read_text(), PROTECTED   # off by default
  # nothing of ours in CarParams: Toyota AOL refuses flag bits it doesn't know (Dec 13, patch 94)
  assert "starview_eps" not in (TOYOTA / "interface.py").read_text(), PROTECTED
