"""The empty lot test of the Interceptor's power steering (branch ford-interceptor, patch F15): does anything in Ford's steering
message turn the wheel faster than the curvature alone?

Nothing happens unless tools/ford_interceptor/steer_test.py is running: it writes an order into ORDER ten times a second or more
(the time, a number, which case, which side), and an order older than 0.3 s is none. Only at 4.5 - 13.9 mph with openpilot steering,
the driver's hands off and the wheel within 75 deg, 4 s at most for each; else the step is over. The panda's checks are what they
were: every case is one they allow, the path angle past 0.25 rad only as BluePilot's angle mode does it, with no curvature beside it.
"""
import time
from types import SimpleNamespace
from typing import NamedTuple

from opendbc.bluepilot_lateral.can.fordcan_ext import create_lat_ctl_msg
from opendbc.bluepilot_lateral.core.lateral_curv_ext import PrimaryLateralControl

ORDER = "/dev/shm/ford_steer_test"
ORDER_AGE = 300_000_000  # ns
SPEEDS = 2., 6.2  # m/s
WHEEL_MAX = 75.  # deg
STEP_CALLS = 80  # 4 s at 20 Hz
LMC = 0x3D3
ANGLE_STEP, OFFSET_STEP = .055, .05  # rad and m a message: BluePilot's own, inside the panda's
ANGLE_BESIDE_CURVATURE = .25  # rad: the panda's limit outside BluePilot's angle mode


class Case(NamedTuple):
  text: str
  curvature: float = .02  # 1/m
  angle: float = 0.  # rad
  offset: float = 0.  # m
  precision: int = 1  # 0 comfortable, 1 precise
  intervention: bool = False  # LatCtl_D_Rq 2 (left) / 3 (right) instead of 1, continuous path following


CASES = {
  "now": Case("curvature alone, as now"),
  "angle": Case("curvature and path angle", angle=.25),
  "offset": Case("curvature and path offset", offset=1.),
  "all": Case("curvature, path angle and path offset", angle=.25, offset=1.),
  "angle_only": Case("path angle alone, half", curvature=0., angle=.25),
  "angle_mode": Case("path angle alone, all of it", curvature=0., angle=.5),
  "comfortable": Case("curvature, \"comfortable\"", precision=0),
  "intervention": Case("curvature, as a lane keeping push", intervention=True),
}
REST = Case("straight ahead", curvature=0.)


def read_order(now: int | None = None):
  """(number, case, side) of a fresh order; side + is openpilot's: to the right. "rest": straight ahead between two steps."""
  try:
    with open(ORDER) as f:
      at, number, name, side = f.read(80).split()
    age = (time.monotonic_ns() if now is None else now) - int(at)
    if not 0 <= age <= ORDER_AGE or side not in ("-1", "0", "1"):
      return None
    return int(number), (REST if name == "rest" else CASES[name]), int(side)
  except (OSError, ValueError, KeyError):
    return None


def toward(value: float, target: float, step: float) -> float:
  return min(max(target, value - step), value + step)


class SteerTest:
  """Around BluePilot's step_lateral and step_lka. Without an order, and what a step left behind taken back: their own bytes."""

  def __init__(self, bp):
    self.bp = bp
    self.lateral, self.lka = bp.step_lateral, bp.step_lka
    self.angle = self.offset = 0.
    self.wide = 0  # the side, while the path angle is BluePilot's angle mode's
    self.told = False  # and the panda has been told so (step_lka)
    self.number = self.calls = 0
    self.over = False

  def order(self, CC, CS):
    order = read_order()
    if order is None or not CC.latActive or getattr(self.bp, "starpilot_selected", False) or \
       self.bp.curv.primary_lateral_control != PrimaryLateralControl.curvature:
      self.over = True
      return None
    number, case, side = order
    if number != self.number:
      self.number, self.calls, self.over = number, 0, False
    self.calls += 1
    speed_ok = SPEEDS[0] <= CS.out.vEgoRaw <= SPEEDS[1]
    self.over |= not speed_ok or CS.out.steeringPressed or not abs(CS.out.steeringAngleDeg) <= WHEEL_MAX or self.calls > STEP_CALLS
    if not speed_ok:
      return None
    return (REST, 0) if self.over and case is not REST else (case, side)

  def step_lateral(self, CC, CS, actuators, apply_curvature_last):
    order = self.order(CC, CS)
    if order is None and not self.angle and not self.offset:
      self.wide, self.told = 0, False
      return self.lateral(CC, CS, actuators, apply_curvature_last)
    case, side = order or (REST, 0)
    wanted = actuators if order is None and not self.wide else SimpleNamespace(curvature=side * case.curvature)
    packets, applied = self.lateral(CC, CS, wanted, apply_curvature_last)
    if not CC.latActive:
      self.angle = self.offset = 0.
      self.wide, self.told = 0, False
      return packets, applied
    most = abs(case.angle)
    if most > ANGLE_BESIDE_CURVATURE:
      if applied == 0.:
        self.wide = side
      if not self.told:
        most = ANGLE_BESIDE_CURVATURE
    self.angle = toward(self.angle, side * most, ANGLE_STEP)
    self.offset = toward(self.offset, side * case.offset, OFFSET_STEP)
    if case.angle <= ANGLE_BESIDE_CURVATURE and abs(self.angle) <= ANGLE_BESIDE_CURVATURE:
      self.wide, self.told = 0, False
    for index, (address, data, _) in enumerate(packets):
      if address == LMC:
        ramp = data[6] >> 4 & 3
        address, data, bus = create_lat_ctl_msg(self.bp.packer, self.bp.CAN, True, ramp, case.precision, -self.offset, -self.angle, -applied, 0.)
        if case.intervention and side:
          data = bytearray(data)
          data[4] = data[4] & ~0x1C | (3 if side > 0 else 2) << 2
        packets[index] = (address, bytes(data), bus)
    return packets, applied

  def step_lka(self, CC, hud_control):
    address, data, bus = self.lka(CC, hud_control)
    if self.wide and CC.latActive:
      # as create_lka_msg does in angle mode: the flag the panda wants for the whole range, and the curvature meant
      data, meant = bytearray(data), round(-self.wide * .02 / 1e-6) & 0xFFFF
      data[4] |= 1
      data[5], data[6] = meant >> 8, meant & 0xFF
      data, self.told = bytes(data), True
    return address, data, bus


def install(bp) -> None:
  if not isinstance(getattr(bp.step_lateral, "__self__", None), SteerTest):
    test = SteerTest(bp)
    bp.step_lateral, bp.step_lka = test.step_lateral, test.step_lka
