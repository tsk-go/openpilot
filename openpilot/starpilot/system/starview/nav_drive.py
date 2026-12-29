"""Experimental Navigation and our own turn helpers (patch 142, Dec 29).

Upstream's Experimental Navigation (NavAutoDrive, off by default) drives the route's turns itself: a driving model that is
given the route's map (or, without one, its own turn requests, reminder, stop hold and turn speeds). Our helpers were made
for models that only get "turn left / right": Full curve in slow turns, Keep turning through a stop, Finish turns, Start
turns sooner, Slower, sooner turns, and Stop first, then turn. Two of them on one turn would add up, so with Experimental
Navigation on they rest, whatever their switches say; off, everything is as before. What fixes the route itself (the RTK
fix, a turn behind the car, a red light before the last turn) and the steering force stay on in both.

Both processes read upstream's switch once as they start (modeld's TurnIntent.auto_drive, plannerd's argument), as
upstream does: it applies from the next drive. Hooks: modeld.py `turn_cp = nav_drive.turns(CP, experimental_nav)`, given
to the helpers instead of CP; longitudinal_planner.py the same for TurnSpeed.
"""
NOTE = " Rests while Experimental Navigation is on: that drives the turns itself."


class _Resting:
  """Stands in for CarParams where a helper asks whether it supports the car: it doesn't."""
  carFingerprint = ""
  steerControlType = ""
  openpilotLongitudinalControl = False


def turns(cp, experimental_nav: bool):
  """The CarParams our turn helpers get: the car's, or none they know while Experimental Navigation drives the turns."""
  return _Resting() if experimental_nav else cp
