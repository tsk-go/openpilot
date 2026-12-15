"""Turn Assist up to the flashed EPS's limit (patch 102, Dec 15; owner: "Turn Assist caps the force at 1500 where 2250
is allowed").

Upstream's Turn Assist (starpilot/lateral/torque_turn_assist.py, on for every torque car by default, Galaxy's "Turn
Assist") runs in a turn the driver signalled and openpilot took (controlsd's turn_admitted) and borrows the Ioniq 6's
low-speed angle assist (ioniq6_policy.get_ioniq_6_low_speed_angle_assist_torque): below about 15 mph it adds up to 0.46
toward the wheel angle the turn needs, then clips the result to +-1.0 - the stock 1500. On the 4th-gen Sienna the
lateral controller may send up to limit / 1500 (1.5 at 2250, starview_eps, protected), so inside every such turn the
assist pulled the controller's command back to 1500: a 2000 request came out 1500, less than with Turn Assist off.

`angle_assist_torque` is upstream's function line for line (its constants and sigmoid read from ioniq6_policy, so they
follow upstream), with that clip at the controller's limit instead of 1.0; the test re-derives it from upstream's source
at every sync. Upstream's tune stays as it is (how much it adds, and how it tapers near full force): the assist only
no longer takes force away. `reach` is the hook in torque_turn_assist.py: a limit of 1.0 or less (every other car)
keeps upstream's result untouched. Reads nothing of starview_eps: the limit comes in from the controller.
"""
import math

import numpy as np

from openpilot.common.scalar_clip import clip_scalar
from openpilot.starpilot.lateral import ioniq6_policy as p


def reach(adjusted: float, desired_angle_deg: float, actual_angle_deg: float, current_output_torque: float,
          v_ego: float, limit: float) -> float:
  """Upstream's Turn Assist result, or the same assist clipped at the controller's limit when that is above 1.0."""
  if not limit > 1.0 or not math.isfinite(limit):
    return adjusted
  return angle_assist_torque(desired_angle_deg, actual_angle_deg, current_output_torque, v_ego, limit)


def angle_assist_torque(desired_angle_deg: float, actual_angle_deg: float,
                        current_output_torque: float, v_ego: float, limit: float) -> float:
  angle_error = desired_angle_deg - actual_angle_deg
  turn_in_output = None
  if desired_angle_deg * angle_error > 0.0:
    speed_weight = p._ioniq_6_sigmoid((p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_SPEED - max(v_ego, 0.0)) /
                                    p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_SPEED_WIDTH)
    error_weight = p._ioniq_6_sigmoid((abs(angle_error) - p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_ERROR) /
                                    p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_ERROR_WIDTH)
    # Sigmoid tails remain nonzero at zero error. Taper only inside the
    # existing transition width so sign reversals cannot introduce a torque step.
    error_weight *= min(abs(angle_error) / p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_ERROR_WIDTH, 1.0)
    desired_angle_weight = p._ioniq_6_sigmoid((abs(desired_angle_deg) - p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_DESIRED_ANGLE) /
                                            p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_DESIRED_ANGLE_WIDTH)
    tracking_ratio = abs(actual_angle_deg) / max(abs(desired_angle_deg), 1e-3)
    tracking_taper = p._ioniq_6_sigmoid((tracking_ratio - p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_TRACK_RATIO_START) /
                                      p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_TRACK_RATIO_WIDTH)
    tracking_scale = max(1.0 - tracking_taper, p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_TRACK_RATIO_FLOOR)
    assist_torque = math.copysign(
      p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_MAX_TORQUE *
      speed_weight * error_weight * desired_angle_weight * tracking_scale,
      -angle_error,
    )
    if abs(assist_torque) < 1e-4:
      turn_in_output = current_output_torque
    elif current_output_torque * assist_torque >= 0.0:
      add_scale = float(np.interp(abs(current_output_torque),
                                  p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_ADD_BP,
                                  p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_ADD_V))
      turn_in_output = clip_scalar(current_output_torque + (assist_torque * add_scale), -limit, limit)
    else:
      turn_in_output = clip_scalar(current_output_torque + assist_torque, -limit, limit)
    if abs(desired_angle_deg) >= p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_DESIRED_ANGLE_WIDTH:
      return turn_in_output

  speed_weight = p._ioniq_6_sigmoid((p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_SPEED - max(v_ego, 0.0)) /
                                  p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_SPEED_WIDTH)
  error_weight = p._ioniq_6_sigmoid((abs(angle_error) - p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_ERROR) /
                                  p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_ERROR_WIDTH)
  error_weight *= min(abs(angle_error) / p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_ERROR_WIDTH, 1.0)
  actual_angle_weight = p._ioniq_6_sigmoid((abs(actual_angle_deg) - p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_ACTUAL_ANGLE) /
                                         p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_ACTUAL_ANGLE_WIDTH)
  assist_torque = math.copysign(p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_MAX_TORQUE * speed_weight * error_weight * actual_angle_weight, -angle_error)
  opposition = max(-current_output_torque * math.copysign(1.0, assist_torque), 0.0)
  assist_torque *= float(np.interp(opposition, [0.0, p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_ADD_BP[1]],
                                  [p.IONIQ_6_LOW_SPEED_UNWIND_ASSIST_BLEND, 1.0]))
  unwind_output = (current_output_torque if abs(assist_torque) < 1e-4 else
                   clip_scalar(current_output_torque + assist_torque, -limit, limit))
  if turn_in_output is None:
    return unwind_output
  turn_in_weight = abs(desired_angle_deg) / p.IONIQ_6_LOW_SPEED_ANGLE_ASSIST_DESIRED_ANGLE_WIDTH
  return unwind_output + (turn_in_output - unwind_output) * turn_in_weight
