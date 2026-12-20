"""Parallax aims ahead (parallax branch; owner, Dec 20: "it feels like the model is lagging and has late reactions it's
oversteering"). Off by default.

Parallax's curve is trained on a Model Y to be the driver's wheel 0.25 s later (heads/v4.py). The Sienna steers by torque
and follows the asked curve 0.35 - 0.5 s behind (the owner's Dec 20 drives, the asked curve against the van's own, best
match), so it turns in late, then asks more to catch up and runs past. With it on, the curve sent is Parallax's own plus
how much Parallax's own planned path (heads.head.Head.path: time, x, y, heading at 0.25, 0.5, 1, 1.5 ... s) still bends
between 0.25 s and 0.25 + `extra` s: the same turn-in that much sooner, and the unwinding that much sooner too. Only the
change along its own plan is added, so the plan's own bias never is; at most MAX_ADD, smoothed over SMOOTH_S, nothing
where the plan has no length yet (standing).
"""
import math

import numpy as np

from openpilot.starpilot.system.starview.parallax_mode import AIM_CHOICES as CHOICES

TRAINED_S = 0.25          # Parallax's curve: the driver's wheel this much later
MAX_ADD = 0.03            # 1/m, the most it adds either way (a 33 m radius)
MIN_STEP_M = 0.3          # a plan step shorter than this gives no curve (standing, creeping off)
SMOOTH_S = 0.1
DT = 0.05


def plan_curves(plan):
  """The planned path's curve on each step (1/m, right +, openpilot's sign) at the step's middle time. plan: float
  [n, 6] time, x forward, y right, speed, accel, heading right (deg), from the car at 0 s."""
  plan = np.asarray(plan, dtype=float)
  t = np.r_[0., plan[:, 0]]
  x = np.r_[0., plan[:, 1]]
  y = np.r_[0., plan[:, 2]]
  heading = np.radians(np.r_[0., plan[:, 5]])
  step = np.hypot(np.diff(x), np.diff(y))
  with np.errstate(divide="ignore", invalid="ignore"):
    curve = np.where(step >= MIN_STEP_M, np.diff(heading) / step, np.nan)
  return (t[1:] + t[:-1]) / 2., curve


def curve_at(times, curves, at):
  ok = np.isfinite(curves)
  if ok.sum() < 2 or at < times[ok][0] or at > times[ok][-1]:
    return math.nan
  return float(np.interp(at, times[ok], curves[ok]))


def lead(plan, extra: float) -> float:
  """What Parallax's own plan still bends between 0.25 s and 0.25 + extra s, at most MAX_ADD. 0 without a plan."""
  if plan is None or not extra > 0:
    return 0.
  try:
    times, curves = plan_curves(plan)
    now, later = curve_at(times, curves, TRAINED_S), curve_at(times, curves, TRAINED_S + extra)
  except (ValueError, IndexError, TypeError):
    return 0.
  if not (math.isfinite(now) and math.isfinite(later)):
    return 0.
  return float(np.clip(later - now, -MAX_ADD, MAX_ADD))


class Aim:
  def __init__(self, extra: float):
    self.extra = float(extra) if extra in CHOICES.values() else 0.
    self.added = 0.
    self.alpha = DT / (SMOOTH_S + DT)

  def apply(self, curvature: float, plan) -> float:
    """The curve to send: Parallax's own plus the smoothed lead. Never raises; Off = Parallax's as it is."""
    if not self.extra:
      return curvature
    try:
      self.added += self.alpha * (lead(plan, self.extra) - self.added)
    except Exception:
      self.added = 0.
    return curvature + self.added if math.isfinite(curvature + self.added) else curvature

  def reset(self):
    self.added = 0.
