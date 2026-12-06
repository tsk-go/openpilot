"""The comma's new status border on the tablet: which pulse to show (Dec 6, asked with the sync).

Upstream's Dec 3 - 6 border (starpilot/ui/status_edge.py) pulses red / orange / yellow five times when a curve
slowdown starts and green while Extra Boost pushes. The tablet draws the border itself; what it can't see is when the
comma's own UI would pulse, so starviewd works that out here, 10x a second, from the messages it already relays to
the tablet, and sends it as "edge" in the params snapshot's "i" block - pushed at once when it changes.

Upstream's rules (onroad_curve.active_curve_curvature, onroad_conditional.boost_displayed / curve_slowing,
runtime_snapshot's extra_boost_active), from slcState, starpilotLongitudinalPlan, longitudinalPlan, carState,
carControl and selfdriveState:
  curve  the curve controller's glow (configured + glow) while openpilot drives the pedals, or Conditional Mode
         holding the van under the set speed for a curve (CEM "curve" hold, more than 1 m/s under the set speed);
  boost  End to End with Extra Boost adding at least 0.08 m/s2 while the plan accelerates (not stopping), openpilot
         on the pedals with no gas override, not in Traffic Mode, no CEM stop.
A curve wins over Boost (upstream's glow() checks the curve first). An alert clears both (the tablet hides the cue
during alerts too). Anything stale or unreadable -> no cue. Upstream's timestamp pairing between the plans is left
out: the tablet's pulse is a picture, not a control input.
"""
from __future__ import annotations

from openpilot.cereal import messaging

NONE, CURVE, BOOST = "", "curve", "boost"
FRESH_S = 1.0                   # every input is 10 - 100 Hz; older = not driving / not known
CURVE_SLOWING_DELTA_MPS = 1.0   # upstream's onroad_conditional.CURVE_SLOWING_DELTA_MPS
BOOST_MIN_MPS2 = 0.08           # upstream's extra_boost_active threshold
CEM_HOLD_CURVE, CEM_HOLD_STOP = 3, 8   # onroad_conditional._CEM_HOLD_REASONS
SOURCES = ("slcState", "starpilotLongitudinalPlan", "longitudinalPlan", "carState", "carControl", "selfdriveState")


def _decode(last_raw: dict, name: str, now: float):
  t, raw = last_raw.get(name, (None, None))
  if t is None or raw is None or not 0 <= now - t < FRESH_S:
    return None
  return getattr(messaging.log_from_bytes(raw), name)


def _cem_reason(slc) -> str:
  try:
    mode = slc.conditionalMode
    if str(mode.choice) != "conditionalExperimental":
      return ""
    reason = str(mode.reason)
    if reason == "cem_hold":
      return {CEM_HOLD_CURVE: "cem_curve", CEM_HOLD_STOP: "cem_stop"}.get(int(mode.statusCode), "")
    return reason
  except Exception:
    return ""


def _curve_glowing(slc) -> bool:
  try:
    from openpilot.starpilot.curve_speed.status import observation
    curve = observation(slc, int(slc.curve.observedMonoTime))   # judged when it was made; freshness is checked above
    return bool(curve is not None and curve.configured and curve.glow)
  except Exception:
    return False


def cue(last_raw: dict, now: float) -> str:
  """last_raw: starviewd's {service: (arrival monotonic s, raw Event bytes)}."""
  try:
    selfdrive = _decode(last_raw, "selfdriveState", now)
    control = _decode(last_raw, "carControl", now)
    car = _decode(last_raw, "carState", now)
    if selfdrive is None or control is None or car is None:
      return NONE
    if str(selfdrive.alertSize) != "none" or not control.longActive:
      return NONE
    overridden = bool(car.gasPressed)
    slc = _decode(last_raw, "slcState", now)
    reason = _cem_reason(slc) if slc is not None else ""
    if slc is not None and _curve_glowing(slc):
      return CURVE
    v_cruise = float(car.vCruise)   # km/h
    if (reason == "cem_curve" and not overridden and 0 < v_cruise < 250 and
        float(car.vEgo) < v_cruise / 3.6 - CURVE_SLOWING_DELTA_MPS):
      return CURVE
    if overridden or not selfdrive.experimentalMode or reason == "cem_stop":
      return NONE
    if slc is not None and slc.trafficMode.effective:
      return NONE
    lp = _decode(last_raw, "starpilotLongitudinalPlan", now)
    plan = _decode(last_raw, "longitudinalPlan", now)
    if lp is None or plan is None or lp.version != 1:
      return NONE
    boost = float(lp.extraBoostMps2)
    if boost >= BOOST_MIN_MPS2 and boost == boost and not plan.shouldStop and float(plan.aTarget) > 0.0:
      return BOOST
    return NONE
  except Exception:
    return NONE
