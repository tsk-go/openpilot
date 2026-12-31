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
  - nothing is sent to the empty camera side, and openpilot's buttons keep clear of the car's (sends, patch F16)
  - in town its power steering turns the wheel slowly and by a target of its own (TownSteering, F12 - F14, F17 - F21)
Known by what is missing, never by a flag of ours in CarParams (Ford AOL refuses flags it doesn't know): the Explorer
picked, its power steering heard on CAN, and neither a message nor a firmware answer from a camera or a radar.
"""
import math
from collections import deque
from types import SimpleNamespace

import numpy as np

from opendbc.bluepilot_lateral.core.lateral_curv_ext import PrimaryLateralControl
from opendbc.bluepilot_lateral.host_types import MODEL_T_IDXS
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

# TownSteering, "BluePilot Curvature" in town. What this car's power steering does inside (its program is L1MC-14D003-AL), from
# BluePilot's table of Ford's steering modules (BluePilotDev/bluepilot-lateral v0.6.0, core/module_tables.py, "Explorer 2020-24", MIT):
# it keeps its own copy of the curvature and of the path angle it is sent, each creeping to the new value at a rate of its own, drops both
# as soon as it isn't asked to steer, and steers for curvature + K2 * path angle, K2 going by how far ahead it looks. True for this car:
# the wheel did 0.85 - 1.1 of that in 28 minutes of the owner's drives, and 0.32 - 0.40 of the curvature sent by itself under 22 mph
CALL = .05  # s
MODULE_CURVATURE_STEP = .003 * CALL  # 1/m a call: 8.7 deg of wheel a second (2912 deg per 1/m)
MODULE_DISTANCES = (70., 80., 100., 150.)  # m
MODULE_K2 = (.0571, .05, .04, .0266)  # 1/m per rad
MODULE_LOOKS = (85., 140.)  # m: never nearer, never further
MODULE_TIMES, MODULE_TIME_PER_CURVATURE, MODULE_TIME_STEP = (3., 5.), 40., .2 * CALL  # s ahead: shorter in a curve, back at 0.2 s a second
# rad: the panda's limits for it beside a curvature, 35 deg of wheel and in town 69 (safety/modes/ford_starview.h, patch F19: up to 22 mph)
ANGLE_MOST, ANGLE_MOST_TOWN = .25, .5
ANGLE_TOWN_SPEEDS = (15. * 0.44704, 20. * 0.44704)  # m/s
# rad a call. The table has the copy of the path angle creep at 0.1 rad a second (another 13.8 deg of wheel); on the empty lot, where it was sent
# at once, this car fits 0.16 - 0.2 better. So it is sent quicker than either and the power steering sets the pace: the angle is always
# what the curvature's copy lacks at that moment, so arriving sooner can't take the wheel past what is wanted
ANGLE_STEP = .4 * CALL
LATERAL_ACCEL = 3.  # m/s^2: no more of a turn than this is asked for (comma's own limit)
TOWN_SPEEDS = (35. * 0.44704, 45. * 0.44704)  # m/s: ours up to 35 mph, from 45 on BluePilot's alone (and the model's part mixed in)
DRIVER_TURN_SPEED = 25. * 0.44704  # m/s: under it, while the driver turns the car himself,
DRIVER_TURN_ANGLE = 30.  # deg: the wheel this far round
DRIVER_TURN_CALLS = 6  # and 0.3 s at 20 Hz of him holding it:
# it isn't asked to steer for 0.1 s, which empties both copies, and then for no more than 5 deg of wheel until he lets go. Not asked at all
# until then (F17 - F20), it did only a third to two thirds of what it was sent for 2 - 4 s after he let go, each time on the recordings;
# asked all along (35 times) nearly all of it at once. From 20 mph on it still isn't asked until he lets go: the panda wants a curvature
# near the one the car has there, and he can let go of it faster than that may follow
DRIVER_TURN_EMPTY = 2  # calls
DRIVER_TURN_CURVATURE = 5. / 2912.  # 1/m
DRIVER_TURN_ASKED = 9.  # m/s
# The wheel gets to a turn a second or two after it is asked for, and what is asked for is half a second ahead. The model's own plan has the turn
# earlier: on Dec 31 1.2 s before it asked for any of it, twice. What the plan's curve grows by from 0.4 s to at most 1.2 s ahead is asked for
# now, less what the wheel can still do in the time until then (patch F21)
PLAN_FROM, PLAN_POINTS = .4, slice(7, 12)  # s, and the model's points at 0.48 - 1.18 s
PLAN_REACH, PLAN_START = .0095, .3  # 1/m a second (28 deg of wheel) after 0.3 s
PLAN_MOST = .03  # 1/m on top of what is asked for, and never more than the plan's own curve
PLAN_CALLS = 4  # 0.2 s: the least of the last plans counts
PLAN_SPEEDS = (20. * 0.44704, 30. * 0.44704)  # m/s: all of it up to 20 mph, nothing from 30
PLAN_CREEP = 6. * 0.44704  # m/s: under it only while not slowing down, the plan of a car that stops goes every way
# Out of a turn (patch F22). Both copies only creep back, 22 deg of wheel a second together: on Dec 31 openpilot went from asking for 89 deg to 26
# in 1.2 s, and the wheel was there 2 s later. Not asked to steer they are gone at once, and the wheel comes back by itself, 80 deg a second
# from 80 deg. So for 0.1 s it isn't asked, once the copies and the wheel are this far past what is asked for, if that is well under the turn it is
# in and the plan doesn't go on with it a second from now; or already when the plan has it ending by then and openpilot begins to ask for less
MODULE_ANGLE_STEP = .1 * CALL  # rad a call, its copy of the path angle: on the way back the wheel did just that
RELEASE_OVER, RELEASE_WHEEL = 8. / 2912., 10. / 2912.  # 1/m
RELEASE_PART, RELEASE_GOES_ON = .6, .8  # of the turn: what is asked for, the plan
RELEASE_PLAN, RELEASE_BEGUN = .5, .75  # the plan, what is asked for
RELEASE_CALLS = 3  # 0.15 s: the most asked for in them counts
RELEASE_EMPTY = 2  # calls
# From 7 mph on the wheel stops at 83 - 104 deg whatever its copies hold (up to 127), and what they hold past it has to creep back first
WHEEL_STOPS, WHEEL_AHEAD = 85. / 2912., 15. / 2912.  # 1/m: from here on never more than so far past where the wheel is

STEERING_DATA = 0x83  # the steering wheel's buttons: the car's own, ten times a second, and openpilot's cancel and resume
BUTTONS_AFTER = 30_000_000  # ns: ours only this long after the car's, which is next heard 90 - 110 ms after it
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
  # the parser knows this message only once upstream has read it, further down: 0 the first time
  car_state.starview_buttons_at = cp.ts_nanos.get("Steering_Data_FD1", {}).get("CcAslButtnCnclPress", 0)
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


def sends(CP, CAN, car_state, can_sends, now_nanos: int) -> list:
  """What the Ford CarController sends, last (patch F16). Nothing to the camera's side: nobody is there to acknowledge it, so the
  panda has to restart that CAN controller over and over. And our buttons never at the moment of the car's own: two messages with
  the same address and other contents that start together destroy each other, again and again, until both senders are thrown off
  the bus. Dec 30 the comma's own was, as openpilot disengaged, for 3.9 s."""
  if not selected(CP):
    return can_sends
  since = now_nanos - getattr(car_state, "starview_buttons_at", 0)
  return [msg for msg in can_sends if msg[2] != CAN.camera and (msg[0] != STEERING_DATA or 0 <= since <= BUTTONS_AFTER)]


def toward(value: float, target: float, step: float) -> float:
  return min(max(target, value - step), value + step)


class TownSteering:
  """Around the BluePilot curvature strategy, for a power steering this slow (patches F12 - F14, F17 - F22).

  - the curvature as before, and none of the model's "what the car does in 0.2 s" mixed into it up to 35 mph: it took every correction to 0.6
  - what the power steering's own copy of the curvature still lacks (or has too much) of what is wanted, as a path angle, in its own K2:
    what BluePilot's firmware control does since v0.4 (core/carcontroller_ext.py _path), here with a panda that takes as much of it in town
  - a turn is asked for as early as the wheel needs, along the model's own plan
  - out of a turn its copies are emptied, where they would only creep back
  - while the driver turns the car himself its copies are emptied and hardly anything is asked for, so nothing old is in it when he lets go
  Everything after it is BluePilot's own: 0.02 1/m, its rate limits, the band around the measured curvature from 20 mph, its own
  hand-back to a turning driver (1.5 s past 45 deg); and the panda's checks are what they were."""

  def __init__(self, bp):
    self.bp, self.curv = bp, bp.curv
    self.inner, self.lateral = bp.curv.update, bp.step_lateral
    self.blends = self.curv.pc_blend_ratio_low_C, self.curv.pc_blend_ratio_high_C
    self.held = self.driver_turns = 0  # calls: the driver's hand on the wheel, and his own turn
    self.curvature = self.copy = self.time = 0.  # the power steering's copies of the curvature and the path angle, and how far ahead it looks, s
    self.angle, self.k2 = 0., MODULE_K2[1]  # the path angle sent, and its K2 now
    self.releases, self.asked = -1, deque([0.] * RELEASE_CALLS, maxlen=RELEASE_CALLS)
    self.plans: deque = deque(maxlen=PLAN_CALLS)

  def step_lateral(self, CC, CS, actuators, apply_curvature_last):
    v_ego = CS.out.vEgoRaw
    self.held = self.held + 1 if CS.out.steeringPressed else 0
    turns = v_ego < DRIVER_TURN_SPEED and self.held > 0 and (
      self.driver_turns > 0 or (self.held >= DRIVER_TURN_CALLS and abs(CS.out.steeringAngleDeg) > DRIVER_TURN_ANGLE))
    self.driver_turns = self.driver_turns + 1 if turns else 0
    ours = self.curv.primary_lateral_control == PrimaryLateralControl.curvature
    empties = self.driver_turns <= DRIVER_TURN_EMPTY or v_ego > DRIVER_TURN_ASKED if turns else self.lets_go(CS)
    if not (CC.latActive and ours and empties):
      return self.lateral(CC, CS, actuators, apply_curvature_last)
    done = self.lateral(structs.CarControl.new_message(latActive=False), CS, actuators, apply_curvature_last)
    self.bp.lateral_active = True  # StarPilot's: openpilot is steering, what it shows stays
    return done

  def lets_go(self, CS) -> bool:
    """Out of a turn: its copies hold far more of it than is asked for"""
    holds = self.curvature + self.k2 * self.copy
    side = math.copysign(1., holds)
    asks = max(max(side * asked for asked in self.asked), 0.)
    wheel = -side * CS.out.steeringAngleDeg / 2912.
    most = max(side * holds, wheel)
    plan = max((side * later for _, _, later in self.plans), default=0.)  # the turn a second from now
    over = len(self.plans) == PLAN_CALLS and plan < RELEASE_PLAN * most and asks < RELEASE_BEGUN * most or \
      asks < RELEASE_PART * most and plan < RELEASE_GOES_ON * most
    if over and CS.out.vEgoRaw <= DRIVER_TURN_ASKED and side * holds - asks > RELEASE_OVER and wheel - asks > RELEASE_WHEEL:
      self.releases = RELEASE_EMPTY
    self.releases = max(self.releases - 1, -1)
    return self.releases >= 0

  def gain(self, v_ego: float) -> float:
    self.time = min(self.time + MODULE_TIME_STEP, max(MODULE_TIMES[1] - MODULE_TIME_PER_CURVATURE * abs(self.curvature), MODULE_TIMES[0]))
    return float(np.interp(np.clip(.28 * v_ego * 3.6 * self.time, *MODULE_LOOKS), MODULE_DISTANCES, MODULE_K2))

  def ahead(self, CS, wanted: float) -> float:
    """What is wanted, with as much of the turn the model plans as has to be asked for by now for the wheel to be there in time"""
    v_ego, model = CS.out.vEgoRaw, self.curv.inputs.model
    weight = float(np.interp(v_ego, PLAN_SPEEDS, (1., 0.)))
    if model is None or not weight or v_ego < .5 or CS.out.steeringPressed or self.curv.lane_change or \
       (v_ego < PLAN_CREEP and CS.out.aEgo < 0.):
      self.plans.clear()
      return wanted
    times = np.array(MODEL_T_IDXS[PLAN_POINTS])
    # the plan's speed: from here to where it is at the last of these points, evenly
    last = times[-1]
    far = math.hypot(model.position.x[PLAN_POINTS.stop - 1], model.position.y[PLAN_POINTS.stop - 1])
    curves = np.interp((PLAN_FROM, *times), MODEL_T_IDXS, model.orientationRate.z)
    curves /= np.maximum(v_ego + 2. * (far / last - v_ego) / last * np.array((PLAN_FROM, *times)), 1.5)
    can_wait = PLAN_REACH * np.maximum(times - PLAN_FROM - PLAN_START, 0.)
    # to the right and to the left: how much it grows by, and its tightest
    # and the curve a second from now
    turns = [[max(float(np.max(side * (curves[1:] - curves[0]) - can_wait)), 0.), max(float(np.max(side * curves)), 0.)] for side in (1., -1.)]
    self.plans.append([*turns, float(curves[-2])])
    if len(self.plans) < PLAN_CALLS:
      return wanted
    right, left = np.min(np.array([plan[:2] for plan in self.plans]), axis=0)
    side, (grows, tightest) = (1., right) if right[0] >= left[0] else (-1., left)
    into = side * wanted
    if into < -.002:  # still in a turn the other way
      return wanted
    return side * max(into, min(into + weight * min(grows, PLAN_MOST), tightest))

  def update(self, CC, CS, actuators, apply_curvature_last, CP):
    v_ego, wanted = CS.out.vEgoRaw, actuators.curvature
    town = float(np.interp(v_ego, TOWN_SPEEDS, (1., 0.)))
    self.curv.pc_blend_ratio_low_C, self.curv.pc_blend_ratio_high_C = ((1. - town) * was for was in self.blends)
    if CC.latActive:
      wanted = float(np.clip(wanted, -DRIVER_TURN_CURVATURE, DRIVER_TURN_CURVATURE)) if self.driver_turns else self.ahead(CS, wanted)
      self.asked.append(wanted)
    result = self.inner(CC, CS, SimpleNamespace(curvature=wanted), apply_curvature_last, CP)
    if not CC.latActive:
      self.curvature = self.copy = self.angle = 0.
      self.plans.clear()
      self.k2 = self.gain(v_ego)
      return result
    self.curvature = toward(self.curvature, result.apply_curvature, MODULE_CURVATURE_STEP)
    gain = self.k2 = self.gain(v_ego)
    angle_most = float(np.interp(v_ego, ANGLE_TOWN_SPEEDS, (ANGLE_MOST_TOWN, ANGLE_MOST)))
    most = min(LATERAL_ACCEL / max(v_ego, 1.) ** 2, max(WHEEL_STOPS, abs(CS.out.steeringAngleDeg) / 2912. + WHEEL_AHEAD))
    wanted = 0. if self.curv.reset_steering_last else float(np.clip(wanted, -most, most))
    # two parts: what takes back what its copy of the curvature still has, and what adds to it. That one not while the driver holds the wheel:
    # it gives way to him then and would do it all when he lets go
    back, adds = -self.curvature / gain, 0. if CS.out.steeringPressed else angle_most
    angle = float(np.clip((wanted - self.curvature) / gain, min(back, 0.) - adds, max(back, 0.) + adds))
    self.angle = toward(self.angle, town * float(np.clip(angle, -angle_most, angle_most)), ANGLE_STEP)
    self.copy = toward(self.copy, self.angle, MODULE_ANGLE_STEP)
    return result._replace(path_angle=(1. - town) * result.path_angle + self.angle)


def town_steering(bp, CP) -> None:
  """In the Ford CarController, every frame before the steering: StarPilot puts its own BluePilot object in after the start."""
  if selected(CP) and not isinstance(getattr(bp.curv.update, "__self__", None), TownSteering):
    ours = TownSteering(bp)
    bp.curv.update, bp.step_lateral = ours.update, ours.step_lateral
