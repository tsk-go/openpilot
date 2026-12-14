"""Galaxy's row for the flashed Sienna EPS's steering limit (opendbc/car/toyota/starview_eps.py): Driving controls ›
Steering & Torque, under Low Speed Smoothing (feature_settings_owner: an import and two lines for the row, three for
its apply). Only for the 4th-gen Sienna with torque steering; parked only, and the car uses it from its next start
(card and controlsd read it as they start). StarView draws Galaxy's rows, so the tablet has it too."""
import datetime

from opendbc.car.toyota import starview_eps

KEY = "starview:eps_limit"
LABEL = "Steering force limit"
CHOICES = ("Stock (1500)", "1600", "1800", "2000", "2250")      # starview_eps.LIMITS, in order
REASON = ("For the flashed EPS: how much steering force openpilot may ask for. Stock is 1500; the flashed EPS takes up " +
          "to 2250. Change it parked; it applies from the next start. If the EPS faults just above 2000 or 1500, " +
          "openpilot steps back to that by itself.")


def label(value: int) -> str:
  return CHOICES[starview_eps.LIMITS.index(value)]


def _capability(owner):
  from openpilot.starpilot.feature_capabilities import lateral_supported   # steering at all (the SecOC key, safety)
  cp = owner.vehicle_params()
  if cp is None or not starview_eps.supported(cp) or not lateral_supported(cp):
    return None
  return (str(cp.carFingerprint), str(cp.steerControlType), KEY)


def _reason(current: int) -> str:
  note = starview_eps.fault_note()
  if note is None:
    return REASON
  back_to = note.get("back_to", starview_eps.STOCK)       # notes before Dec 13's 2250 always went back to Stock
  if back_to not in starview_eps.LIMITS:
    back_to = starview_eps.STOCK
  if current != back_to:
    return REASON
  try:
    when = datetime.datetime.fromtimestamp(float(note["time"])).strftime("%b %-d, %-I:%M %p")
  except (KeyError, TypeError, ValueError, OverflowError, OSError):
    when = "on a drive"
  return (f"Back to {label(back_to)} by itself: the EPS faulted {when}, just after a command above {back_to} (limit " +
          f"{note.get('limit', '?')}). It may not take more than that any more. Choose a limit again to retry.")


def rows(owner, configurable: bool) -> tuple:
  from openpilot.starpilot.ui.feature_settings_state import FeatureRow
  capability = _capability(owner)
  if capability is None:
    return ()
  current = starview_eps.setting()
  return (FeatureRow(KEY, LABEL, label(current), str(current).encode(), CHOICES,
                     available=bool(configurable and owner.authority("parked_preferences")),
                     default_value=label(starview_eps.DEFAULT), vehicle_fingerprint=owner.vehicle_fingerprint(),
                     capability=capability, reason=_reason(current)),)


def apply(owner, request) -> bool:
  current = rows(owner, owner.authority("preferences"))
  if (not current or request.key != KEY or request.value not in CHOICES or not current[0].available or
      request.expected != current[0].source or request.vehicle_fingerprint != owner.vehicle_fingerprint() or
      request.capability != current[0].capability or request.related_source is not None or request.dependencies or
      request.display_unit or request.direction):
    return False
  value = starview_eps.LIMITS[CHOICES.index(request.value)]
  if not starview_eps.save(value):
    return False
  starview_eps.clear_fault_note()     # a choice made after a fallback is a new try
  return True
