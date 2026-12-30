"""The 2020 - 24 Police Interceptor Utility driven as the Explorer it is built on (branch ford-interceptor).

It has the Explorer's power steering and ABS software, but was sold without the windshield camera (IPMA) and the
cruise radar (CCM) openpilot's Explorer port reads. The comma is wired straight to HS-CAN2, nothing on the camera side:
  - no radar: the driving model's own leads, as on the Fords openpilot reads no radar from
  - no camera: its messages (what openpilot passes on to the cluster) read as never sent, all zeros - "off", "camera OK",
    "no warning", "normal cruise" in Ford's own values - instead of making CAN invalid
  - openpilot's gas and brake stay off: this ABS isn't set up for adaptive cruise (as-built 760-02-01), so ACCDATA is
    never sent. Steering only, with the car's own cruise (Always On Lateral)
  - an automatic: it has a column shifter, so no shift-by-wire module (0x732) and no Gear_Shift_by_Wire_FD1 (0x5A), and
    was taken for a manual (20 mph minimum, always "drive"). Its gear is in PowertrainData_10, where the Explorer port
    reads it (patch F4, from the owner's Dec 30 drive)
  - the panda passes nothing on to the empty camera side (patch F5, safety/modes/ford_starview.h), and the startup
    queries stay on the car's bus: the all-brand scan switches the panda to the OBD wires, which aren't connected here,
    and their noise latched the panda fault interruptRateCan2 that blocks engaging until the next start
Known by what is missing, never by a flag of ours in CarParams (Ford AOL refuses flags it doesn't know): the Explorer
picked, its power steering heard on CAN, and neither a message nor a firmware answer from a camera or a radar.
"""
import math

from opendbc.car import structs
from opendbc.car.ford.discovery import normal_bus0_queries
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.values import CAR, FordSafetyFlags

TransmissionType = structs.CarParams.TransmissionType

EPAS_INFO = 0x82  # from the power steering: the car's bus is being heard
POWERTRAIN_DATA_10 = 0x176  # the gear (TrnRng_D_Rq)
CAMERA_ADDRS = frozenset({0x186, 0x187, 0x18A, 0x3CA, 0x3D3, 0x3D8})  # ACCDATA, _2, _3, Lane_Assist_Data1, LMC, IPMA_Data
CAMERA_RADAR_ECUS = frozenset({0x706, 0x764})
CAMERA_MESSAGES = ("ACCDATA", "ACCDATA_2", "ACCDATA_3", "IPMA_Data")  # what the Ford CarState reads on the camera bus


def detected(fingerprint_name, fingerprint, car_fw) -> bool:
  if fingerprint_name != CAR.FORD_EXPLORER_MK6 or EPAS_INFO not in fingerprint[CanBus(fingerprint=fingerprint).main]:
    return False
  if any(CAMERA_ADDRS & set(addrs) for addrs in fingerprint.values()):
    return False
  return not any(fw.address in CAMERA_RADAR_ECUS for fw in car_fw)


def normal_bus0(candidate) -> bool:
  """The Explorer picked by hand: ask its computers on the car's bus only, as upstream does for a picked CAN FD Ford."""
  return candidate == CAR.FORD_EXPLORER_MK6 and normal_bus0_queries()


def apply(ret, fingerprint, car_fw) -> None:
  """Last thing in the Ford _get_params."""
  if not detected(ret.carFingerprint, fingerprint, car_fw):
    return
  ret.radarUnavailable = True
  ret.radarDelay = 0.
  ret.alphaLongitudinalAvailable = False
  ret.openpilotLongitudinalControl = False
  ret.safetyConfigs[-1].safetyParam &= ~int(FordSafetyFlags.LONG_CONTROL)
  if POWERTRAIN_DATA_10 in fingerprint[CanBus(fingerprint=fingerprint).main]:
    # what the Explorer port sets for its automatics
    ret.transmissionType = TransmissionType.automatic
    ret.minEnableSpeed = -1.
    ret.autoResumeSng = True


def selected(CP) -> bool:
  """After startup: every other Explorer has its radar."""
  return CP.carFingerprint == CAR.FORD_EXPLORER_MK6 and CP.radarUnavailable


def cam_messages(CP) -> list[tuple[str, float]]:
  # nan: never waited for, so a message that never comes keeps its zeros and CAN stays valid
  return [(name, math.nan) for name in CAMERA_MESSAGES] if selected(CP) else []
