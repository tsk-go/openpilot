"""StarView's star beside our switches in Galaxy (patch 127, Dec 24).

Each row Galaxy sends (galaxy/settings.py _projection, one hook) may carry `ours` {kind, note}:
- "added": a switch of ours, StarPilot doesn't have it. Every row of ours has a key starting with "starview:", so a new
  one gets its star by itself.
- "changed": StarPilot's switch, but our code changes what it does; `note` says how, in a few words. When a patch
  changes what one of StarPilot's switches does, add the row here; when it is dropped, take it out.

Galaxy draws it with web/js/starview-ours.js (one tag in galaxy-setting-row.js): a solid or a hollow star after the
name, tap = the note. StarView draws the same on the tablet (OursStar.kt, GalaxyCards.kt).
"""
PREFIX = "starview:"
ADDED_NOTE = "StarPilot doesn't have this switch."

_FOLLOW = "The tablet can add up to 0.6 seconds, never less than you set."
_LANE = "The tablet can move you up to 1 ft within the lane."
CHANGED = {
  # Steering & Torque
  "TurnAssist": "It can use the full steering force limit you set, not just 1500.",
  # Lane Changes (Automatic Turn Initiation is on Steering & Torque too)
  "lane_change:automatic_turn_initiation": "It also follows the tablet's blinker, and doesn't turn where the tablet's map shows no street.",
  "lane_change:enabled": "One you confirm on the tablet starts without a nudge, and you can set on the tablet how hard a nudge has to be.",
  "lane_change:auto": "It doesn't start on the tablet's early signal for an exit.",
  # Lane Centering
  "LaneCentering": _LANE,
  "LaneCenterOffset": _LANE,
  # each driving personality's following distance
  **{f"{name}{part}": _FOLLOW for name in ("Traffic", "Aggressive", "Standard", "Relaxed") for part in ("Follow", "FollowHigh")},
  # stops
  "ForceStops": "After a full stop at a stop sign the van goes by itself when the driving model wants to. Watch for cars.",
  "AutoResumeStopSigns": "On the Sienna the van goes by itself at stop signs with this off too, after 2 seconds.",
  # the comma itself
  "TurnOffCommaScreen": "The comma's screen also stays off by itself while the tablet shows the drive.",
  "power:enabled": "After a parked shutdown, the comma goes back off in 2 minutes if the car wakes it, not an hour.",
  "power:volts": "It allows for the voltage the USB hub takes.",
  "IgnoreIgnitionLine": "On the Ford it goes by the car's own key (comma on steady power) and gives the brakes and dashboard a camera's idle messages.",
  "AlwaysAllowUploads": "Nothing uploads while offline mode is on.",
}


def mark(key: str) -> dict:
  """What Galaxy's row carries for this setting: nothing for StarPilot's own."""
  if key.startswith(PREFIX):
    return {"ours": {"kind": "added", "note": ADDED_NOTE}}
  note = CHANGED.get(key)
  return {"ours": {"kind": "changed", "note": note}} if note else {}
