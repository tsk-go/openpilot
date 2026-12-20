"""Plain Parallax (parallax branch only; owner, Dec 20: "strip out everything we added and starpilot for steering so we
can experience the same experience he is experiencing").

On a drive that starts with Parallax chosen (a head, its files ready, not off after a failed start), controlsd steers the
way comma's openpilot does:
- Parallax's curve goes to the steering controller as it is: StarPilot's layers in between (Turn Assist's departure curve,
  Highway Smoothing's correction gain, Lane Centering, lane-change pacing) are skipped (`curvature`, after them). Ours
  already step aside (turn_curve, turn_hold, turn_finish, Low Speed Smoothing).
- The steering controller is StarPilot's "Stock" choice: comma's torque controller, without StarPilot's torque policy
  (`selection`).
- Turn Assist inside the controller, Auto Learn and FLM's tune effects are off for the drive (`startup`).
Kept: comma's own curvature limits (clip_curvature), the car's torque limits and the panda - with the flashed EPS's 2250
(protected, untouched: Parallax's turns reach it through the controller). It is decided once at controls start, for
the whole drive: also while Big steers (Parallax's warm-up, a short gap, a fallback to the small model).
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


def selection(controls, current, *, plain=None):
  """controlsd's hook after its read_selection: the Stock (comma's) controller on a plain Parallax drive."""
  controls.parallax_plain = chosen() if plain is None else bool(plain)
  if not controls.parallax_plain:
    return current
  try:
    from openpilot.starpilot.lateral.controller_selection import ControllerMode, ControllerSelection, torque_choice_cp
    if torque_choice_cp(controls.CP) is None or current.mode == ControllerMode.STANDARD:
      return current
    return ControllerSelection(ControllerMode.STANDARD, current.policy, "parallax", current.force_torque)
  except Exception:
    cloudlog.exception("starview.parallax_plain: controller choice kept")
    return current


def startup(controls) -> None:
  """controlsd's hook at the end of its setup: Turn Assist in the controller, Auto Learn, FLM's tune effects and Lane
  Centering off for a plain Parallax drive."""
  if not getattr(controls, "parallax_plain", False):
    return
  lac = controls.LaC
  for name in ("turn_assist", "route_flm_effects", "manual_flm_effects"):
    if hasattr(lac, name):
      setattr(lac, name, None)
  automatic = getattr(controls, "global_learning", None)
  if automatic is not None:
    controls._discard_global_learning()     # upstream's own way to detach Auto Learn, core gates untouched
    automatic.reason = "parallax_plain"
  controls.lane_centering_host = None
  controls.highway_smoothing_supported = False
  cloudlog.event("starview.parallax_plain", controller=str(getattr(lac, "controller_mode", "")))


def curvature(controls, current: float, model_action, cc) -> float:
  """controlsd's hook after StarPilot's curve layers: the model's own curve again (comma's: the action, or the measured
  curve while not steering), before comma's clip_curvature."""
  if not getattr(controls, "parallax_plain", False) or controls.sm.valid["lateralManeuverPlan"]:
    return current
  return float(model_action.desiredCurvature) if cc.latActive else float(controls.curvature)
