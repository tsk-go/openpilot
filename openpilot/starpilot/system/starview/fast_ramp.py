"""Galaxy's row for the Sienna's faster steering force at low speed (opendbc/car/toyota/starview_ramp.py, patch 126):
Driving controls › Steering & Torque, under the steering force limit (feature_settings_owner: an import and a line for
the row, three for its apply). Only for the 4th-gen Sienna with torque steering; parked only, and the car uses it from
its next start (card reads it as it starts). Default Off. StarView draws Galaxy's rows, so the tablet has it too."""
import datetime

from opendbc.car.toyota import starview_eps, starview_ramp

KEY = "starview:fast_ramp"
LABEL = "Build steering force faster at low speed"
REASON = ("openpilot normally takes 1.5 seconds to reach full steering force. This makes it 0.9 seconds below 20 mph, " +
          "back to normal by 25 mph, so the wheel keeps up in slow turns. A wrong turn builds faster too: keep your hands " +
          "on the wheel and try it in an empty lot first. Change it parked; it applies from the next start.")


def _capability(owner):
  from openpilot.starpilot.feature_capabilities import lateral_supported   # steering at all (the SecOC key, safety)
  cp = owner.vehicle_params()
  if cp is None or not starview_eps.supported(cp) or not lateral_supported(cp):
    return None
  return (str(cp.carFingerprint), str(cp.steerControlType), KEY)


def _reason(on: bool) -> str:
  note = starview_ramp.fault_note()
  if on or note is None:
    return REASON
  try:
    when = datetime.datetime.fromtimestamp(float(note["time"])).strftime("%b %-d, %-I:%M %p")
  except (KeyError, TypeError, ValueError, OverflowError, OSError):
    when = "on a drive"
  return f"Switched off by itself: the steering faulted {when} while the force was building faster. Turn it on again to retry."


def rows(owner, configurable: bool) -> tuple:
  from openpilot.starpilot.ui.feature_settings_state import FeatureRow
  capability = _capability(owner)
  if capability is None:
    return ()
  on = starview_ramp.switched_on()
  return (FeatureRow(KEY, LABEL, "On" if on else "Off", b"1" if on else b"0", ("Off", "On"),
                     available=bool(configurable and owner.authority("parked_preferences")), default_value="Off",
                     vehicle_fingerprint=owner.vehicle_fingerprint(), capability=capability, reason=_reason(on)),)


def apply(owner, request) -> bool:
  current = rows(owner, owner.authority("preferences"))
  if (not current or request.key != KEY or request.value not in ("Off", "On") or not current[0].available or
      request.expected != current[0].source or request.vehicle_fingerprint != owner.vehicle_fingerprint() or
      request.capability != current[0].capability or request.related_source is not None or request.dependencies or
      request.display_unit or request.direction):
    return False
  if not starview_ramp.switch(request.value == "On"):
    return False
  starview_ramp.clear_fault_note()     # a choice made after a fallback is a new try
  return True
