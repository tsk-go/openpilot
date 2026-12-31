"""The Police Interceptor Utility (no windshield camera, no radar) on the Explorer port: starview_interceptor.py."""
import inspect
import math
from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import car_helpers, gen_empty_fingerprint, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.ford import carstate, interface, starview_interceptor as interceptor
from opendbc.car.ford.aol import AOL_EXPERIENCE, qualified
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR, FORD_CLASSIC_CARS, FordFlags, FordSafetyFlags
from opendbc.safety.tests.libsafety import libsafety_py

Ecu = structs.CarParams.Ecu
CarControl = structs.CarControl
GearShifter = structs.CarState.GearShifter
DBC_PT = "ford_lincoln_base_pt"
LMC, LKA, ACCDATA, ACCDATA_3, IPMA_DATA = 0x3D3, 0x3CA, 0x186, 0x18A, 0x3D8

# what the Ford CarState reads from the car, with rates (Hz) and driving values: 20 m/s, regular cruise on and set, in drive
PT = {
  "BrakeSysFeatures": (50, {"Veh_V_ActlBrk": 72., "VehVActlBrk_D_Qf": 3}),
  "EngVehicleSpThrottle2": (50, {"Veh_V_ActlEng": 72., "VehVActlEng_D_Qf": 3}),
  "Yaw_Data_FD1": (100, {"VehYaw_W_Actl": 0., "VehYawWActl_D_Qf": 3, "VehRolWActl_D_Qf": 3}),
  "DesiredTorqBrk": (50, {"VehStop_D_Stat": 0, "AccBrkDis_B_Actl": 1, "AccDis_B_ActlEpb": 1}),
  "EngVehicleSpThrottle": (100, {"ApedPos_Pc_ActlArb": 0.}),
  "EngBrakeData": (10, {"BpedDrvAppl_D_Actl": 0, "Veh_V_DsplyCcSet": 45, "CcStat_D_Actl": 5}),
  "EPAS_INFO": (50, {"EPAS_Failure": 0}),
  "SteeringPinion_Data": (100, {"StePinComp_An_Est": 0., "StePinCompAnEst_D_Qf": 3}),
  "Cluster_Info1_FD1": (10, {"AccEnbl_B_RqDrv": 0}),  # regular cruise
  "INSTRUMENT_PANEL": (1, {"METRIC_UNITS": 0}),
  "PowertrainData_10": (10, {"TrnRng_D_Rq": 3}),
  "Steering_Data_FD1": (10, {}),
  "BodyInfo_3_FD1": (2, {}),
  "RCMStatusMessage2_FD1": (10, {"FirstRowBuckleDriver": 1}),
}


def fw(ecu, address, version=b'', request=b''):
  return structs.CarParams.CarFw(ecu=ecu, address=address, fwVersion=version, request=[request], brand='ford')


# the owner's van-side answers: power steering and ABS only, lane centering on in 730-02-02
PSCM_BLOCK_2 = bytes.fromhex("ffffff00ff0000ffff00" + "00" * 14)
INTERCEPTOR_FW = [
  fw(Ecu.eps, 0x730, b'L1MC-14D003-AL' + b'\x00' * 10), fw(Ecu.abs, 0x760, b'L1MC-2D053-BJ' + b'\x00' * 11),
  fw(Ecu.eps, 0x730, PSCM_BLOCK_2, b'\x22\xDE\x01'),
]
EXPLORER_FW = INTERCEPTOR_FW + [fw(Ecu.fwdCamera, 0x706), fw(Ecu.fwdRadar, 0x764)]


def finger(*extra, gear=True):
  ret = gen_empty_fingerprint()
  packer = CANPacker(DBC_PT)
  car = {packer.make_can_msg(name, 0, {})[0]: 8 for name in PT}
  if gear:
    car[0x5A] = 8  # Gear_Shift_by_Wire_FD1: every other Explorer, not this one (column shifter)
  ret[0].update(car)
  # with the relay closed the camera side hears the same bus
  ret[2].update(car)
  for addr in extra:
    ret[0][addr] = ret[2][addr] = 8
  return ret


def params(candidate=CAR.FORD_EXPLORER_MK6, fingerprint=None, car_fw=INTERCEPTOR_FW, alpha_long=False):
  return CarInterface.get_params(candidate, finger(gear=False) if fingerprint is None else fingerprint, car_fw, alpha_long, False, False)


class Car:
  """100 Hz of the car's own bus, nothing on the camera side."""

  def __init__(self, cp, drop=()):
    self.CI, self.packer, self.frame, self.drop = CarInterface(cp), CANPacker(DBC_PT), 0, drop
    self.values = {name: dict(values) for name, (_, values) in PT.items()}

  def tick(self):
    now = self.frame * 10_000_000 + 1
    msgs = [self.packer.make_can_msg(name, 0, self.values[name]) for name, (hz, _) in PT.items()
            if name not in self.drop and self.frame % (100 // hz) == 0]
    self.frame += 1
    self.msgs = [CanData(*msg) for msg in msgs]
    return now, self.CI.update([(now, self.msgs)])

  def run(self, seconds):
    for _ in range(int(seconds * 100)):
      now, cs = self.tick()
    return now, cs


def test_the_interceptor_is_steering_only_without_radar():
  cp = params()
  assert cp.radarUnavailable and not cp.dashcamOnly
  assert not cp.openpilotLongitudinalControl and cp.alphaLongitudinalAvailable
  assert cp.pcmCruise and cp.safetyConfigs[-1].safetyParam == 0
  assert interceptor.selected(cp)


def test_its_column_shifter_is_an_automatic():
  cp = params()
  shift_by_wire = params(fingerprint=finger(gear=True))
  assert cp.transmissionType == structs.CarParams.TransmissionType.automatic
  assert cp.to_dict() == shift_by_wire.to_dict()  # the same as with the module: no 20 mph minimum
  assert cp.minEnableSpeed == -1. and cp.autoResumeSng


def test_without_the_gear_message_it_is_upstreams():
  bare = finger(gear=False)
  for bus in (0, 2):
    del bare[bus][interceptor.POWERTRAIN_DATA_10]
  cp = params(fingerprint=bare)
  assert interceptor.selected(cp) and cp.transmissionType == structs.CarParams.TransmissionType.manual
  assert cp.minEnableSpeed == pytest.approx(20. * 0.44704)


@pytest.mark.parametrize('value, gear', [(0, GearShifter.park), (1, GearShifter.reverse), (2, GearShifter.neutral), (3, GearShifter.drive)])
def test_the_gear_is_read(value, gear):
  car = Car(params())
  car.values["PowertrainData_10"]["TrnRng_D_Rq"] = value
  _, cs = car.run(3)
  assert cs.canValid and cs.gearShifter == gear


def test_gas_and_brake_only_when_asked_for():
  # as upstream does for a Ford without a radar openpilot reads
  off, on = params(), params(alpha_long=True)
  assert on.openpilotLongitudinalControl and on.radarUnavailable and on.pcmCruise and not on.dashcamOnly
  assert on.safetyConfigs[-1].safetyParam == FordSafetyFlags.LONG_CONTROL and off.safetyConfigs[-1].safetyParam == 0
  assert interceptor.selected(on) and qualified(on)  # Always On Lateral keeps working
  on.alternativeExperience = AOL_EXPERIENCE
  assert qualified(on, marked_only=True)
  on.alternativeExperience = off.alternativeExperience
  on.openpilotLongitudinalControl = False
  on.safetyConfigs[-1].safetyParam = 0
  assert on.to_dict() == off.to_dict()  # nothing else changes


# what the car says once its brakes, engine computer, body computer and dashboard are set to adaptive cruise, standing in drive
ADAPTIVE = {
  "DesiredTorqBrk": {"VehStop_D_Stat": 1, "AccBrkDis_B_Actl": 0, "AccDis_B_ActlEpb": 0},
  "EngBrakeData": {"AccEngStat_D_Actl": 0, "CcStat_D_Actl": 3},
  "Cluster_Info1_FD1": {"AccEnbl_B_RqDrv": 1},
  "BrakeSysFeatures": {"Veh_V_ActlBrk": 0.}, "EngVehicleSpThrottle2": {"Veh_V_ActlEng": 0.},
}


def adaptive(**changes):
  car = Car(params(alpha_long=True))
  for name, values in ADAPTIVE.items():
    car.values[name].update(values)
  for name, values in changes.items():
    car.values[name].update(values)
  return car


def speed(car, mph):
  kph = mph * 1.609344
  car.values["BrakeSysFeatures"]["Veh_V_ActlBrk"] = car.values["EngVehicleSpThrottle2"]["Veh_V_ActlEng"] = kph
  car.values["DesiredTorqBrk"]["VehStop_D_Stat"] = int(mph == 0)


def test_set_up_for_adaptive_cruise_it_can_engage():
  car = adaptive()
  _, cs = car.run(.5)
  assert cs.cruiseState.nonAdaptive  # a second of proof from the engine computer first
  _, cs = car.run(1.5)
  assert cs.canValid and not cs.cruiseState.nonAdaptive and not cs.accFaulted
  car.values["EngBrakeData"]["CcStat_D_Actl"] = 5
  for mph in (0, 5, 11, 14, 30, 70):
    speed(car, mph)
    _, cs = car.run(2)
    assert cs.cruiseState.enabled and not cs.cruiseState.nonAdaptive and not cs.accFaulted, mph


@pytest.mark.parametrize('changes', [
  {"DesiredTorqBrk": {"AccBrkDis_B_Actl": 1}},  # the brakes still on "Not Present"
  {"DesiredTorqBrk": {"AccDis_B_ActlEpb": 1}},
  {"EngBrakeData": {"AccEngStat_D_Actl": 1}},  # the engine computer still on regular cruise
  {"EngBrakeData": {"AccEngStat_D_Actl": 2}},
  {"Cluster_Info1_FD1": {"AccEnbl_B_RqDrv": 0}},  # the dashboard: upstream's own check
])
def test_with_one_computer_still_on_regular_cruise_it_never_engages(changes):
  car = adaptive(**changes)
  for mph in (0, 11, 14, 30):
    speed(car, mph)
    _, cs = car.run(3)
    assert cs.cruiseState.nonAdaptive and not cs.accFaulted, mph
  car.values["EngBrakeData"]["CcStat_D_Actl"] = 5  # regular cruise set by the driver
  _, cs = car.run(3)
  assert cs.cruiseState.nonAdaptive and not cs.accFaulted


def test_above_12_mph_the_engine_computer_proves_nothing():
  # on regular cruise it says "normal" too, from 15 mph
  car = adaptive()
  speed(car, 13)
  assert car.run(5)[1].cruiseState.nonAdaptive
  speed(car, 11)
  assert not car.run(2)[1].cruiseState.nonAdaptive


def test_the_engine_computers_short_standby_is_let_go_a_long_one_is_not():
  car = adaptive()
  car.run(2)
  car.values["EngBrakeData"]["AccEngStat_D_Actl"] = 1
  assert not car.run(2)[1].cruiseState.nonAdaptive  # comma's Explorer: 2 s at most
  assert car.run(4)[1].cruiseState.nonAdaptive


def test_nothing_heard_yet_is_not_ready():
  car = adaptive()
  car.drop = ("EngBrakeData",)
  assert car.run(3)[1].cruiseState.nonAdaptive
  car = adaptive()
  car.drop = ("DesiredTorqBrk",)
  assert car.run(3)[1].cruiseState.nonAdaptive


@pytest.mark.parametrize('signal, faulted_after', [("AccBrkDis_B_Actl", .05), ("AccDis_B_ActlEpb", .05), ("AccBrkDeny_B_Actl", .4)])
def test_brakes_dropping_out_while_engaged_are_a_cruise_fault(signal, faulted_after):
  car = adaptive()
  car.run(2)
  car.values["EngBrakeData"]["CcStat_D_Actl"] = 5
  speed(car, 30)
  assert not car.run(1)[1].accFaulted
  car.values["DesiredTorqBrk"][signal] = 1
  assert car.run(faulted_after)[1].accFaulted
  car.values["EngBrakeData"]["CcStat_D_Actl"] = 3  # openpilot let go
  assert not car.run(.5)[1].accFaulted


def test_a_short_refusal_is_not_a_fault():
  car = adaptive()
  car.run(2)
  car.values["EngBrakeData"]["CcStat_D_Actl"] = 5
  car.run(1)
  car.values["DesiredTorqBrk"]["AccBrkDeny_B_Actl"] = 1
  assert not car.run(.15)[1].accFaulted
  car.values["DesiredTorqBrk"]["AccBrkDeny_B_Actl"] = 0
  assert not car.run(1)[1].accFaulted


def test_without_alpha_longitudinal_or_on_a_real_explorer_the_lock_does_nothing():
  car = Car(params())
  _, cs = car.run(3)
  assert not hasattr(car.CI.CS, "starview_adaptive") and not cs.accFaulted
  explorer = params(car_fw=EXPLORER_FW, fingerprint=finger(*interceptor.CAMERA_ADDRS), alpha_long=True)
  explorer.transmissionType = structs.CarParams.TransmissionType.automatic
  car = Car(explorer)
  _, cs = car.run(3)
  assert not hasattr(car.CI.CS, "starview_adaptive") and not cs.accFaulted


def test_lane_centering_off_in_the_power_steering_still_locks_it_out():
  off = INTERCEPTOR_FW[:2] + [fw(Ecu.eps, 0x730, bytes.fromhex("ffffff00ff") + bytes(19), b'\x22\xDE\x01')]
  assert params(car_fw=off).dashcamOnly


@pytest.mark.parametrize('name, kwargs', [
  ('camera messages', {'fingerprint': finger(*interceptor.CAMERA_ADDRS)}),
  *((f'only {addr:#x}', {'fingerprint': finger(addr)}) for addr in sorted(interceptor.CAMERA_ADDRS)),
  ('camera and radar answer', {'car_fw': EXPLORER_FW}),
  ('camera answers', {'car_fw': INTERCEPTOR_FW + [fw(Ecu.fwdCamera, 0x706)]}),
  ('radar answers', {'car_fw': INTERCEPTOR_FW + [fw(Ecu.fwdRadar, 0x764)]}),
  ('no CAN heard yet', {'fingerprint': gen_empty_fingerprint()}),
])
@pytest.mark.parametrize('alpha_long', (False, True))
def test_a_real_explorer_is_left_as_it_was(name, kwargs, alpha_long, monkeypatch):
  cp = params(alpha_long=alpha_long, **kwargs)
  monkeypatch.setattr(interceptor, 'apply', lambda *_: None)
  assert cp.to_dict() == params(alpha_long=alpha_long, **kwargs).to_dict(), name
  assert not cp.radarUnavailable and interceptor.cam_messages(cp) == []


def test_other_fords_are_left_alone(monkeypatch):
  before = {car: params(car) for car in CAR}
  monkeypatch.setattr(interceptor, 'apply', lambda *_: None)
  for car in CAR:
    if car != CAR.FORD_EXPLORER_MK6:
      assert before[car].to_dict() == params(car).to_dict(), car
      assert interceptor.cam_messages(before[car]) == []


@pytest.mark.parametrize('alpha_long', (False, True))
def test_our_pandas_own_messages_are_no_camera(alpha_long):
  # the panda speaks for the camera from the key on (patches F8, F10), and before the relay opens the camera's side hears it: the
  # owner's comma said "Unknown Vehicle Variant" on it (Dec 30)
  heard = finger(gear=False)
  heard[2].update({0x186: 8, 0x187: 8, 0x18A: 8, 0x451: 8})
  cp = params(fingerprint=heard, alpha_long=alpha_long)
  assert cp.radarUnavailable and cp.openpilotLongitudinalControl == alpha_long
  assert cp.to_dict() == params(fingerprint=finger(gear=False), alpha_long=alpha_long).to_dict()
  _, cs = Car(cp).run(3)
  assert cs.canValid


@pytest.mark.parametrize('bus, addr', [*((2, addr) for addr in (0x3CA, 0x3D3, 0x3D8)), *((0, addr) for addr in sorted(interceptor.CAMERA_ADDRS))])
def test_any_of_a_cameras_own_is_one(bus, addr):
  heard = finger()
  heard[2].update({0x186: 8, 0x187: 8, 0x18A: 8, 0x451: 8})
  heard[bus][addr] = 8
  assert not params(fingerprint=heard).radarUnavailable


def test_can_is_valid_with_nothing_on_the_camera_side():
  cp = params()
  _, cs = Car(cp).run(3)
  assert cs.canValid and not cs.canTimeout
  assert not (cs.accFaulted or cs.stockFcw or cs.stockAeb or cs.steerFaultTemporary or cs.steerFaultPermanent)
  assert cs.cruiseState.available and cs.cruiseState.enabled and cs.cruiseState.nonAdaptive
  assert cs.vEgo == pytest.approx(20., abs=.1) and cs.gearShifter == GearShifter.drive


def test_without_ours_it_would_never_be_valid():
  # what it is for: the same car as a plain Explorer
  cp = params(fingerprint=gen_empty_fingerprint())
  cp.transmissionType = structs.CarParams.TransmissionType.automatic
  assert not cp.radarUnavailable
  assert not Car(cp).run(3)[1].canValid


@pytest.mark.parametrize('lost', ('BrakeSysFeatures', 'EPAS_INFO', 'SteeringPinion_Data', 'Yaw_Data_FD1'))
def test_the_cars_own_messages_are_still_required(lost):
  assert not Car(params(), drop=(lost,)).run(3)[1].canValid


def test_the_radar_reader_is_quiet_and_without_errors():
  RI = CarInterface.RadarInterface(params())
  updates = [ret for _ in range(20) if (ret := RI.update([(0, [])])) is not None]
  assert updates and all(not ret.points and not ret.errors.canError for ret in updates)


def test_always_on_lateral_and_regular_cruise():
  cp = params()
  assert cp.carFingerprint in FORD_CLASSIC_CARS and not int(cp.flags) & ~int(FordFlags.HAS_BSM)
  assert qualified(cp)
  cp.alternativeExperience = AOL_EXPERIENCE
  assert qualified(cp, marked_only=True)


def drive(cp, lat_active, seconds=2., curvature=0., accel=None):
  """What openpilot sends, each frame through the panda's own Ford safety with only the car's bus heard."""
  car, sent, refused = Car(cp), [], []
  safety = libsafety_py.libsafety
  safety.set_safety_hooks(structs.CarParams.SafetyModel.ford, cp.safetyConfigs[-1].safetyParam)
  safety.init_tests()
  for i in range(int(seconds * 100)):
    safety.set_timer(i * 10_000)
    now, _ = car.tick()
    for msg in car.msgs:
      safety.safety_rx_hook(libsafety_py.make_CANPacket(msg.address, msg.src, msg.dat))
    CC = CarControl()
    CC.enabled = CC.latActive = lat_active and i > 100
    CC.actuators.curvature = curvature if CC.latActive else 0.
    if accel is not None:
      CC.longActive = CC.latActive
      CC.actuators.accel = accel if CC.longActive else 0.
      CC.actuators.longControlState = "pid" if CC.longActive else "off"
    safety.set_controls_allowed(CC.latActive)
    for addr, dat, bus in car.CI.apply(CC.as_reader(), now)[1]:
      sent.append((i, addr, dat, bus))
      if not safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, bus, dat)):
        refused.append((i, hex(addr), dat.hex()))
  assert safety.safety_config_valid()
  return sent, refused


def decode(name, frames):
  parser = CANParser(DBC_PT, [(name, math.nan)], 0)
  out = []
  for i, addr, dat, _ in frames:
    parser.update([(i * 10_000_000 + 1, [CanData(addr, dat, 0)])])
    out.append(dict(parser.vl[name]))
  return out


def test_idle_lane_messages_go_out_all_the_time():
  # the power steering logs "lost communication with image processing module" without them
  sent, refused = drive(params(), lat_active=False)
  assert not refused
  by_addr = {addr: [f for f in sent if f[1] == addr] for addr in {f[1] for f in sent}}
  assert len(by_addr[LMC]) == pytest.approx(40, abs=1) and len(by_addr[LKA]) == pytest.approx(67, abs=1)
  assert {bus for _, _, _, bus in sent} == {0}
  assert all(values["LatCtl_D_Rq"] == 0 for values in decode("LateralMotionControl", by_addr[LMC]))
  assert ACCDATA not in by_addr


def test_steering_goes_out_and_the_panda_takes_it():
  sent, refused = drive(params(), lat_active=True, curvature=.0005)
  assert not refused
  lateral = decode("LateralMotionControl", [f for f in sent if f[1] == LMC and f[0] > 110])
  assert lateral and all(values["LatCtl_D_Rq"] == 1 for values in lateral)
  assert ACCDATA not in {f[1] for f in sent}


@pytest.mark.parametrize('accel', (-3.4, -1., .8))
def test_gas_and_brake_go_out_and_the_panda_takes_them(accel):
  sent, refused = drive(params(alpha_long=True), lat_active=True, seconds=3., accel=accel)
  assert not refused
  frames = [f for f in sent if f[1] == ACCDATA]
  assert len(frames) == pytest.approx(150, abs=1)  # 50 Hz, idle too
  idle, active = decode("ACCDATA", [f for f in frames if f[0] < 100]), decode("ACCDATA", [f for f in frames if f[0] > 250])
  assert all(v["AccBrkDecel_B_Rq"] == v["AccBrkPrchg_B_Rq"] == v["Cmbb_B_Enbl"] == 0 and v["AccPrpl_A_Rq"] == -5. for v in idle)
  assert all(v["AccBrkTot_A_Rq"] == pytest.approx(accel, abs=.01) and v["Cmbb_B_Enbl"] == 1 for v in active)
  assert all(v["AccBrkDecel_B_Rq"] == int(accel < 0) for v in active)
  assert all((v["AccPrpl_A_Rq"] == pytest.approx(accel, abs=.01)) if accel > 0 else True for v in active)


def test_the_panda_refuses_its_brakes_when_not_engaged():
  safety = libsafety_py.libsafety
  packer = CANPacker(DBC_PT)
  brake = packer.make_can_msg("ACCDATA", 0, {"AccBrkTot_A_Rq": -1., "AccPrpl_A_Rq": -5., "AccPrpl_A_Pred": -5., "AccBrkDecel_B_Rq": 1})
  for alpha_long, allowed in ((False, True), (True, False), (True, True)):
    safety.set_safety_hooks(structs.CarParams.SafetyModel.ford, params(alpha_long=alpha_long).safetyConfigs[-1].safetyParam)
    safety.init_tests()
    safety.set_controls_allowed(allowed)
    assert bool(safety.safety_tx_hook(libsafety_py.make_CANPacket(brake[0], brake[2], brake[1]))) == (alpha_long and allowed)


def test_the_cluster_is_told_nothing_is_wrong():
  sent, _ = drive(params(), lat_active=False)
  acc = decode("ACCDATA_3", [f for f in sent if f[1] == ACCDATA_3])[-1]
  ipma = decode("IPMA_Data", [f for f in sent if f[1] == IPMA_DATA])[-1]
  assert acc["AccMemEnbl_B_RqDrv"] == 0  # Normal_Cruise
  assert not any(acc[s] for s in ("FcwVisblWarn_B_Rq", "FcwAudioWarn_B_Rq", "AccWarn_D_Dsply", "TjaWarn_D_Rq", "CadsRadrBlck_B_Actl"))
  assert not any(ipma[s] for s in ("LaDenyStats_B_Dsply", "CamraStats_D_Dsply", "DasWarn_D_Dsply", "AhbHiBeam_D_Rq"))


@pytest.mark.parametrize('lat_active', (False, True))
def test_the_dashboard_is_told_adaptive_with_openpilots_gas_and_brake(lat_active):
  # it follows this at once (the owner's car, Dec 30), and on "normal" openpilot doesn't engage
  sent, refused = drive(params(alpha_long=True), lat_active=lat_active, seconds=3.)
  assert not refused
  said = decode("ACCDATA_3", [f for f in sent if f[1] == ACCDATA_3])
  assert len(said) >= 14 and all(v["AccMemEnbl_B_RqDrv"] == 1 for v in said)
  alone = decode("ACCDATA_3", [f for f in drive(params(), lat_active=lat_active, seconds=3.)[0] if f[1] == ACCDATA_3])
  rest = [{k: v for k, v in x[-1].items() if not k.startswith("Acc")} for x in (said, alone)]
  assert rest[0] == rest[1], "nothing else in it is ours"


def test_a_real_explorers_dashboard_message_is_its_cameras():
  cp = params(fingerprint=finger(LMC), alpha_long=True)
  state = SimpleNamespace(CP=cp, acc_tja_status_stock_values={"AccMemEnbl_B_RqDrv": 0})
  before = state.acc_tja_status_stock_values
  interceptor.dashboard(state)
  assert not interceptor.selected(cp) and state.acc_tja_status_stock_values is before and before["AccMemEnbl_B_RqDrv"] == 0


def test_the_hooks_are_in_place():
  # after a sync: upstream's lines as they are, ours back beside them
  source = inspect.getsource(interface.CarInterface._get_params).rstrip().splitlines()
  assert source[-2:] == ["    starview_interceptor.apply(ret, fingerprint, car_fw, alpha_long)  # fork", "    return ret"]
  update = inspect.getsource(carstate.CarState.update)
  assert update.count("    starview_interceptor.adaptive_cruise(self, cp, ret)  # fork\n") == 1
  # after all of upstream's cruise state
  assert max(update.rindex(f"ret.{name} = ") for name in ("cruiseState.nonAdaptive", "cruiseState.enabled", "accFaulted", "vEgoRaw")) < \
    update.index("starview_interceptor.adaptive_cruise")
  lines = [line.strip() for line in update.splitlines()]
  assert lines[lines.index('self.acc_tja_status_stock_values = cp_cam.vl["ACCDATA_3"]') + 1] == "starview_interceptor.dashboard(self)  # fork"
  parsers = inspect.getsource(carstate.CarState.get_can_parsers)
  assert parsers.count("cam_messages += starview_interceptor.cam_messages(CP)  # fork") == 1
  assert parsers.index("starview_interceptor") < parsers.index("CANParser(dbc_name, cam_messages")
  reads = {line.split('cp_cam.vl["')[1].split('"')[0] for line in inspect.getsource(carstate.CarState.update).splitlines() if 'cp_cam.vl["' in line}
  assert reads - {"LateralMotionControl", "Traffic_RecognitnData"} == set(interceptor.CAMERA_MESSAGES)


def test_picked_by_hand_the_startup_queries_never_touch_the_obd_wires(monkeypatch):
  # the all-brand scan switches the panda to the OBD wires; not connected on this car, their noise latched
  # interruptRateCan2 (owner's log, Dec 30), which blocks engaging and Always On Lateral until the next start
  calls = []

  def fingerprint(can_recv, can_send, set_obd_multiplexing, cached_params, **kwargs):
    calls.append(kwargs)
    return CAR.FORD_EXPLORER_MK6, finger(gear=False), "1FM5K8AW0LGA00001", INTERCEPTOR_FW, structs.CarParams.FingerprintSource.can, True
  monkeypatch.setattr(car_helpers, "fingerprint", fingerprint)
  monkeypatch.delenv("FINGERPRINT", raising=False)
  for candidate in (CAR.FORD_EXPLORER_MK6, CAR.FORD_ESCAPE_MK4, None):
    cp = car_helpers.get_car(None, None, None, False, False, forced_candidate=candidate).CP
    assert cp.radarUnavailable == (candidate != CAR.FORD_ESCAPE_MK4)
  assert calls == [{"known_ford_bus0": True}, {}, {}]


def test_upstreams_bus_0_path_asks_for_the_same_firmware_without_the_obd_wires():
  # what known_ford_bus0 does upstream: the OBD switch stays off, and only the car's bus is asked
  source = inspect.getsource(car_helpers.fingerprint)
  path = source.split("elif known_ford_bus0:")[1].split("elif known_tesla_bus0:")[0]
  assert "set_obd_multiplexing(False)" in path and "set_obd_multiplexing(True)" not in path
  assert "normal_bus_only=True" in path and "get_vin(can_recv, can_send, (0,))" in path
  assert interceptor.normal_bus0(CAR.FORD_EXPLORER_MK6)
  assert not any(interceptor.normal_bus0(car) for car in [*CAR, None, ''] if car != CAR.FORD_EXPLORER_MK6)


STEERING_DATA = 0x83


def buttons(cp, seconds=3., car_every=10, **asked):
  """The buttons openpilot sends while it asks for them all the time: [(10 ms frame, bus)], and when the car sent its own."""
  car, sent, own = Car(cp), [], []
  for i in range(int(seconds * 100)):
    now, _ = car.tick()
    own += [i] * sum(msg.address == STEERING_DATA for msg in car.msgs)
    CC = CarControl()
    for name, value in asked.items():
      setattr(CC.cruiseControl, name, value)
    # sent a little after what it answers to was heard
    sent += [(i, bus) for addr, _, bus in car.CI.apply(CC.as_reader(), now + 4_000_000)[1] if addr == STEERING_DATA or bus != 0]
  return sent, own


@pytest.mark.parametrize("asked", ({"cancel": True}, {"resume": True}))
def test_its_buttons_keep_clear_of_the_cars_and_of_the_empty_camera_side(asked):
  sent, own = buttons(params(), **asked)
  assert {bus for _, bus in sent} == {0}
  after = [i - max(o for o in own if o <= i) for i, _ in sent]
  assert own == list(range(0, 300, 10)) and max(after) <= 2
  # and still with each of the car's
  assert {i // 10 for i, _ in sent} == set(range(30))


def test_without_the_cars_own_button_message_none():
  car, now = Car(params(), drop=("Steering_Data_FD1",)), 0
  CC = CarControl()
  CC.cruiseControl.cancel = True
  sent = []
  for i in range(100):
    now, _ = car.tick()
    # from 0.1 s: the test's clock begins at 0, as a message never heard is said to be from
    sent += [addr for addr, _, _ in car.CI.apply(CC.as_reader(), now)[1] if i > 10]
  assert sent and STEERING_DATA not in sent


def test_a_ford_with_a_camera_sends_its_buttons_as_upstream():
  sent, _ = buttons(params(car_fw=EXPLORER_FW), cancel=True)
  assert sent == [(i, bus) for i in range(300) for bus in (2, 0)]


def test_hook_for_what_is_sent():
  from opendbc.car.ford import carcontroller
  lines = inspect.getsource(carcontroller.CarController.update).splitlines()
  assert lines[-2] == "    can_sends = starview_interceptor.sends(self.CP, self.CAN, CS, can_sends, now_nanos)  # fork"
  assert lines[-1] == "    return new_actuators, can_sends"
