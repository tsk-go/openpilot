"""Parallax's own path, steered by StarPilot (parallax branch only).

Owner, Dec 20: first "strip out everything we added and starpilot for steering so we can experience the same experience
he is experiencing" - the evening drive on comma's stock torque controller was worse (it unwound the wheel pulling away
in the middle of turns: its setpoint is the lateral accel asked while still stopped), so, owner: "Yes let's try it out
because I think star pilots steering was way better".

On a drive that starts with Parallax chosen (a head, its files ready, not off after a failed start):
- the curve is Parallax's own: StarPilot's curve layers before Lane Centering (Turn Assist's departure curve and its turn
  shaping, Highway Smoothing's correction gain) are dropped (`curvature`, right before Lane Centering). Ours already step
  aside (turn_curve, turn_hold, turn_finish, Low Speed Smoothing).
- Lane Centering works on that curve as usual (Parallax doesn't read lane lines; on the Dec 20 evening drive with it off
  the van sat ~1 ft left on a straight).
- StarPilot's steering controller turns it into torque, as on every other drive: its torque policy, Turn Assist's force
  in turns, Auto Learn and FLM.
After it, as always: StarPilot's lane-change pacing (only during a lane change, with Galaxy's lane-change time set),
comma's clip_curvature, the car's torque limits and the panda - with the flashed EPS's 2250 (protected, untouched). It is
decided once at controls start, for the whole drive: also while Big steers (Parallax's warm-up, a gap, a fallback).
"""
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.system.starview import parallax_mode


def chosen(agnos=None, settings_path=None, state_path=None, root=None) -> bool:
  """Parallax chosen for this drive, as modeld will see it (without the eGPU wait). Never raises: any doubt = no."""
  try:
    if agnos is None:
      from openpilot.common.hardware import AGNOS as agnos
    if not agnos:
      return False
    if parallax_mode.settings(settings_path)["head"] == "off":
      return False
    if isinstance(parallax_mode.state(state_path).get("failed"), dict):
      return False
    return parallax_mode.files_ready(root)
  except Exception:
    return False


def startup(controls, *, plain=None) -> None:
  """controlsd's hook at the end of its setup: is this drive Parallax's? Highway Smoothing off for it (its curve would be
  dropped anyway). The controller, Turn Assist, Auto Learn, FLM and Lane Centering stay as they are."""
  controls.parallax_plain = chosen() if plain is None else bool(plain)
  if not controls.parallax_plain:
    return
  controls.highway_smoothing_supported = False
  cloudlog.event("starview.parallax_plain", controller=str(getattr(controls.LaC, "controller_mode", "")))


def curvature(controls, current: float, model_action, cc) -> float:
  """controlsd's hook right before Lane Centering: the model's own curve again (comma's: the action, or the measured
  curve while not steering) in place of StarPilot's layers before it."""
  if not getattr(controls, "parallax_plain", False) or controls.sm.valid["lateralManeuverPlan"]:
    return current
  return float(model_action.desiredCurvature) if cc.latActive else float(controls.curvature)
