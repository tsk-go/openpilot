"""The 2020 - 24 Police Interceptor Utility driven as the Explorer it is built on (branch ford-interceptor).

It has the Explorer's power steering and ABS software, but was sold without the windshield camera (IPMA) and the
cruise radar (CCM) openpilot's Explorer port reads. The comma is wired straight to HS-CAN2, nothing on the camera side:
  - no radar: the driving model's own leads, as on the Fords openpilot reads no radar from
  - no camera: its messages (what openpilot passes on to the cluster) read as never sent, all zeros - "off", "camera OK",
    "no warning", "normal cruise" in Ford's own values - instead of making CAN invalid
  - openpilot's gas and brake only with Alpha Longitudinal on (as on the Fords openpilot reads no radar from), and then
    only once the car's own computers say they are set up for adaptive cruise: it was sold with regular cruise, where the
    brakes say "adaptive cruise disabled" and the engine computer holds the set speed by itself (AdaptiveCruise, patch F6)
  - an automatic: it has a column shifter, so no shift-by-wire module (0x732) and no Gear_Shift_by_Wire_FD1 (0x5A), and
    was taken for a manual (20 mph minimum, always "drive"). Its gear is in PowertrainData_10, where the Explorer port
    reads it (patch F4, from the owner's Dec 30 drive)
  - the panda passes nothing on to the empty camera side (patch F5, safety/modes/ford_starview.h), and the startup
    queries stay on the car's bus: the all-brand scan switches the panda to the OBD wires, which aren't connected here,
    and their noise latched the panda fault interruptRateCan2 that blocks engaging until the next start
  - the comma may be on steady power: with "Use CAN Ignition Only" on it goes by the car's own key status (patch F7)
  - in town its power steering turns the wheel slowly, so it is asked to follow immediately (QuickSteering, F12 and F13)
Known by what is missing, never by a flag of ours in CarParams (Ford AOL refuses flags it doesn't know): the Explorer
picked, its power steering heard on CAN, and neither a message nor a firmware answer from a camera or a radar.
"""
import math
from types import SimpleNamespace

import numpy as np

from opendbc.car import structs
from opendbc.car.ford.discovery import normal_bus0_queries
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.values import CAR, FordSafetyFlags

TransmissionType = structs.CarParams.TransmissionType

# AdaptiveCruise: what the engine computer says standing still or slow. Set up for regular cruise it is on "standby, too
# slow" under 15 mph, always (the owner's Dec 30 drive: 9257 messages, none of the 1087 "normal" ones under 15.1 mph);
# set up for adaptive cruise with stop and go it is "normal" from 0 mph (comma's Explorer), but for a second now and then
ENGINE_PROOF_SPEED = 12. * 0.44704  # m/s
ENGINE_NORMAL, ENGINE_STANDBY = 0, 1  # AccEngStat_D_Actl
ENGINE_PROOF_MESSAGES = 10  # 1 s at 10 Hz
ENGINE_LOST_MESSAGES = 50  # 5 s
BRAKES_REFUSING_FRAMES = 25  # 0.25 s

# QuickSteering, "BluePilot Curvature" in town, from the owner's Dec 30 drives (hands off). Up to 17 mph the power steering turns
# the wheel at 8 - 9 deg/s, hardly ever over 15, however far it is behind: with the ramp BluePilot asks for, "fast". Small corrections
# it follows in 0.2 - 0.9 s from 12 mph on. And 0.4 of BluePilot's command is the model's curvature 0.2 s from now, which at these
# speeds is what the car already does: every correction to 0.6
QUICK_SPEEDS = (30. * 0.44704, 40. * 0.44704)  # m/s: nothing of the model's mixed in up to 30 mph, all of it from 40
QUICK_RAMP_SPEED = 25. * 0.44704  # m/s: under it the ramp "immediately", BluePilot's own "fast" from there
RAMP_FAST, RAMP_IMMEDIATELY = 2, 3  # LatCtlRampType_D_Rq
QUICK_WHEEL_RATE = 60. / 2912.  # 1/m per s: the command itself then moves no faster than 60 deg/s of wheel (2912 deg per 1/m)
# m/s: no lead standing still, all of it up to 15 mph, none from 20
QUICK_LEAD_SPEEDS = (.5, 1.5, 15. * 0.44704, 20. * 0.44704), (0., 1., 1., 0.)
QUICK_GAIN = 2.  # the command asks for this much more of what the wheel is short of (or past) beyond the slack:
QUICK_SLACK = (8. * 0.44704, 12. * 0.44704), (.002, .003)  # m/s, 1/m: 6 - 9 deg of wheel. Without it a quick answer overshoots
QUICK_LEAD_MAX = .01  # 1/m, half of what the message can say
QUICK_STEP = .05  # s, 20 Hz
QUICK_RETURN = 1.  # s from the driver letting go of the wheel to all of the lead

EPAS_INFO = 0x82  # from the power steering: the car's bus is being heard
POWERTRAIN_DATA_10 = 0x176  # the gear (TrnRng_D_Rq)
CAMERA_ADDRS = frozenset({0x186, 0x187, 0x18A, 0x3CA, 0x3D3, 0x3D8})  # ACCDATA, _2, _3, Lane_Assist_Data1, LMC, IPMA_Data
PANDA_IDLE_ADDRS = frozenset({0x186, 0x187, 0x18A})  # our own panda's, from the key on (panda/board/ford_starview_idle.h)
CAMERA_RADAR_ECUS = frozenset({0x706, 0x764})
CAMERA_MESSAGES = ("ACCDATA", "ACCDATA_2", "ACCDATA_3", "IPMA_Data")  # what the Ford CarState reads on the camera bus


def detected(fingerprint_name, fingerprint, car_fw) -> bool:
  main = CanBus(fingerprint=fingerprint).main
  if fingerprint_name != CAR.FORD_EXPLORER_MK6 or EPAS_INFO not in fingerprint[main]:
    return False
  for bus, addrs in fingerprint.items():
    # at the start the relay is still closed and the camera's side is one wire with the car's: it hears the car's messages and
    # our panda's own (patch F8). A camera sends the other three too, and is heard on the car's bus, where ours never are
    if (CAMERA_ADDRS if bus == main else CAMERA_ADDRS - PANDA_IDLE_ADDRS) & set(addrs):
      return False
  return not any(fw.address in CAMERA_RADAR_ECUS for fw in car_fw)


def normal_bus0(candidate) -> bool:
  """The Explorer picked by hand: ask its computers on the car's bus only, as upstream does for a picked CAN FD Ford."""
  return candidate == CAR.FORD_EXPLORER_MK6 and normal_bus0_queries()


def apply(ret, fingerprint, car_fw, alpha_long) -> None:
  """Last thing in the Ford _get_params."""
  if not detected(ret.carFingerprint, fingerprint, car_fw):
    return
  ret.radarUnavailable = True
  ret.radarDelay = 0.
  # upstream's rule for a Ford without a radar openpilot reads: gas and brake only when asked for
  ret.alphaLongitudinalAvailable = True
  ret.openpilotLongitudinalControl = bool(alpha_long)
  ret.safetyConfigs[-1].safetyParam &= ~int(FordSafetyFlags.LONG_CONTROL)
  if ret.openpilotLongitudinalControl:
    ret.safetyConfigs[-1].safetyParam |= int(FordSafetyFlags.LONG_CONTROL)
  if POWERTRAIN_DATA_10 in fingerprint[CanBus(fingerprint=fingerprint).main]:
    # what the Explorer port sets for its automatics
    ret.transmissionType = TransmissionType.automatic
    ret.minEnableSpeed = -1.
    ret.autoResumeSng = True


def selected(CP) -> bool:
  """After startup: every other Explorer has its radar."""
  return CP.carFingerprint == CAR.FORD_EXPLORER_MK6 and CP.radarUnavailable


def key_on_can(CP) -> bool:
  """Galaxy's "Use CAN Ignition Only" for the Explorer (starpilot/panda_wake.py, patch F7): its panda image goes by the car's
  own key status (safety/modes/ford_starview_key.h) instead of the harness's ignition wire, for a comma on steady power."""
  return CP.carFingerprint == CAR.FORD_EXPLORER_MK6


def cam_messages(CP) -> list[tuple[str, float]]:
  # nan: never waited for, so a message that never comes keeps its zeros and CAN stays valid
  return [(name, math.nan) for name in CAMERA_MESSAGES] if selected(CP) else []


class AdaptiveCruise:
  """Are the brakes and the engine computer set up to take openpilot's gas and brake? Read from what they say themselves.

  The brakes (DesiredTorqBrk) say "adaptive cruise braking disabled" and the same for the parking brake's part, live. The
  engine computer has no such word; it is proven by its status under 12 mph (above), once per start. Not ready: the cruise
  counts as regular cruise ("Adaptive Cruise Disabled", no engaging). The dashboard's own word is upstream's check.
  Ready when engaged, but the brakes drop out or refuse since: a cruise fault, so the driver is told to take over."""

  def __init__(self):
    self.engine_ready = False
    self.engine_seen = 0
    self.normal = 0
    self.standby = 0
    self.refusing = 0
    self.engaged_ready = False
    self.engaged_last = False

  def _engine(self, cp, v_ego: float) -> None:
    seen = cp.ts_nanos["EngBrakeData"]["AccEngStat_D_Actl"]
    if seen == self.engine_seen:
      return
    self.engine_seen = seen
    status = cp.vl["EngBrakeData"]["AccEngStat_D_Actl"]
    if v_ego >= ENGINE_PROOF_SPEED or cp.ts_nanos["BrakeSysFeatures"]["Veh_V_ActlBrk"] == 0:
      self.normal = self.standby = 0
      return
    self.normal = self.normal + 1 if status == ENGINE_NORMAL else 0
    self.standby = self.standby + 1 if status != ENGINE_NORMAL else 0
    if self.normal >= ENGINE_PROOF_MESSAGES:
      self.engine_ready = True
    elif self.standby >= ENGINE_LOST_MESSAGES:
      self.engine_ready = False

  def update(self, cp, ret) -> None:
    self._engine(cp, ret.vEgoRaw)
    brakes = cp.vl["DesiredTorqBrk"]
    brakes_ready = (cp.ts_nanos["DesiredTorqBrk"]["AccBrkDis_B_Actl"] > 0 and
                    not brakes["AccBrkDis_B_Actl"] and not brakes["AccDis_B_ActlEpb"])
    ready = brakes_ready and self.engine_ready
    self.refusing = self.refusing + 1 if brakes["AccBrkDeny_B_Actl"] else 0

    engaged = ret.cruiseState.enabled
    if not engaged:
      self.engaged_ready = False
    elif not self.engaged_last:
      self.engaged_ready = ready and not ret.cruiseState.nonAdaptive
    self.engaged_last = engaged
    if self.engaged_ready and (not brakes_ready or self.refusing >= BRAKES_REFUSING_FRAMES):
      ret.accFaulted = True
    if not ready:
      ret.cruiseState.nonAdaptive = True


def adaptive_cruise(car_state, cp, ret) -> None:
  """In the Ford CarState, after its cruise state."""
  if not (car_state.CP.openpilotLongitudinalControl and selected(car_state.CP)):
    return
  if not hasattr(car_state, "starview_adaptive"):
    car_state.starview_adaptive = AdaptiveCruise()
  car_state.starview_adaptive.update(cp, ret)


def dashboard(car_state) -> None:
  """In the Ford CarState, after the camera's values openpilot passes on to the dashboard (ACCDATA_3). The camera remembers the
  driver's choice of normal or adaptive cruise and says it there; no camera here reads as "normal", and the dashboard follows it
  at once (patch F10). Adaptive with openpilot's gas and brake, as our panda says while openpilot sends nothing."""
  if selected(car_state.CP) and car_state.CP.openpilotLongitudinalControl:
    car_state.acc_tja_status_stock_values = {**car_state.acc_tja_status_stock_values, "AccMemEnbl_B_RqDrv": 1}


class QuickSteering:
  """Stands in for the BluePilot curvature strategy's update: the same strategy, quicker in town (patches F12, F13).

  - none of the model's "what the car does in 0.2 s" mixed into the command
  - the power steering is asked to follow "immediately" instead of "fast", by a command that moves at most 60 deg/s of wheel
  - far behind (beyond QUICK_SLACK), the command leads by QUICK_GAIN times the rest, so it turns back in time too
  Everything after it is BluePilot's own: 0.02 1/m, its rate limits, the band around the measured curvature from 20 mph, the
  hand-back to a turning driver; and the panda's checks are what they were. While the driver holds the wheel there is no lead: it
  would pull against him."""

  def __init__(self, curv):
    self.curv = curv
    self.inner = curv.update
    self.blends = curv.pc_blend_ratio_low_C, curv.pc_blend_ratio_high_C
    self.hands_off = 0.

  def wheel_curvature(self, CS) -> float | None:
    """BluePilot's pinion measurement, whatever "Use Pinion Yaw Sensor" says: the yaw sensor's bias is a turn at these speeds."""
    lp, VM = self.curv.inputs.lp, self.curv.inputs.VM
    if lp is None:
      return None
    curvature = -VM.calc_curvature(math.radians(CS.out.steeringAngleDeg - lp.angleOffsetDeg), CS.out.vEgoRaw, lp.roll)
    return curvature if math.isfinite(curvature) else None

  def update(self, CC, CS, actuators, apply_curvature_last, CP):
    v_ego, wanted = CS.out.vEgoRaw, actuators.curvature
    blend = float(np.interp(v_ego, QUICK_SPEEDS, (0., 1.)))
    self.curv.pc_blend_ratio_low_C, self.curv.pc_blend_ratio_high_C = (blend * was for was in self.blends)
    self.hands_off = min(self.hands_off + QUICK_STEP, QUICK_RETURN) if CC.latActive and not CS.out.steeringPressed else 0.
    immediately = CC.latActive and v_ego < QUICK_RAMP_SPEED
    if immediately:
      wheel = self.wheel_curvature(CS)
      if wheel is not None:
        slack = float(np.interp(v_ego, *QUICK_SLACK))
        behind = wanted - wheel - float(np.clip(wanted - wheel, -slack, slack))
        share = float(np.interp(v_ego, *QUICK_LEAD_SPEEDS)) * self.hands_off / QUICK_RETURN
        wanted += share * float(np.clip(QUICK_GAIN * behind, -QUICK_LEAD_MAX, QUICK_LEAD_MAX))
      step = QUICK_WHEEL_RATE * QUICK_STEP
      wanted = float(np.clip(wanted, apply_curvature_last - step, apply_curvature_last + step))
    result = self.inner(CC, CS, SimpleNamespace(curvature=wanted), apply_curvature_last, CP)
    return result._replace(ramp_type=RAMP_IMMEDIATELY) if immediately and result.ramp_type == RAMP_FAST else result


def quick_steering(bp, CP) -> None:
  """In the Ford CarController, every frame before the steering: StarPilot puts its own BluePilot object in after the start."""
  if selected(CP) and not isinstance(getattr(bp.curv.update, "__self__", None), QuickSteering):
    bp.curv.update = QuickSteering(bp.curv).update
