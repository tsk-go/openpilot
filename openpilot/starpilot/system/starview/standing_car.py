"""A car standing in the turn (patch 151, Jan 1; a right turn after a green light that ended 2 m behind a standing car).

What the logs of that turn showed: the car stood in the new street, just past the corner, and no car had turned ahead of
the van (turned_car.py only remembers one the radar saw driving ahead of us). Half a second before the camera was sure of
it, both had it already: the camera at about the right place but only 15 - 27 % sure, the radar with a standing point 3 m
beside that place, now and then. Then the camera took it for a car driving 10 mph (a standing car's speed from the camera
can't be trusted in a slow turn), so the van went on speeding up until the radar held it.

So in a slow turn with the blinker on (turned_car.py's own rule for a turn): the camera at least `UNSURE` sure of a car on the van's planned path, and a
standing radar point within `BESIDE_M` of its place, `FRAMES` frames in a row -> a standing car, as far along the path as
the radar's point. It stays there while the camera (a third sure) still has a car about there, and `KEEP_S` when neither
sees it. Nothing is made of a car the radar sees driving there, and nothing of the camera alone: in the logs the radar had
every car that really stood within half a second of it, and the others drove.
Replayed with the real radard and planner: that van stops 4 - 5 m behind the car instead of 2, braking no harder. In the 27
minutes of other slow driving it acts in 5 turns; the van is at most 0.6 m/s slower for it and never brakes harder.
It goes into radarState.leadTwo the way turned_car.py's does, with the speed that makes the planner brake about `BRAKE` for
it: less while the camera is unsure or nobody has just seen it. leadOne stays upstream's, and the planner brakes for the
more pressing of the two, so this can only ever slow the van.
Logs `starview.turned_car` start / end with kind "standing". No switch and no hook of its own: /data/starview/no_turned_car
and turned_car.py's two lines in radard.
"""
import math

import numpy as np

RADAR_TO_CAMERA = 1.52
MIN_SPEED, MAX_SPEED = 0.5, 6.5         # m/s, the van
NEAR_M, FAR_M = 1.0, 18.0               # along its path from the bumper
PATH_M = 1.8                            # the camera's place this near the path
UNSURE, MAYBE, LIKELY = 0.12, 0.33, 0.5
BESIDE_M = 3.5
SAME_M = 3.0                            # along the path: still the same car
STANDING, DRIVING = 0.8, 1.0            # m/s, a radar point
FRAMES = 4                              # at 20 a second
KEEP_S, FRESH_S = 0.5, 0.25
BLINKER_S = 1.0                         # the blinker was on this short ago
BRAKE = {"likely": 2.5, "maybe": 1.5, "unseen": 1.0}   # m/s2
SHORT_M = 4.0                           # the planner stops about this far behind a car
GONE_M = 2.5                            # nearer than this it would be seen


class StandingCar:
  def __init__(self):
    self.forget()

  def forget(self):
    self.gap, self.seen, self.likely = None, 0.0, -1e9
    self._frames, self._blinker = 0, -1e9

  @staticmethod
  def _along(path, ahead: float, left: float) -> tuple[float, float]:
    """(from the bumper along the van's path, how far beside it)."""
    s, px, py = path
    beside = np.hypot(px - ahead, py - left)
    i = int(np.argmin(beside))
    return float(s[i]) - RADAR_TO_CAMERA, float(beside[i])

  def look(self, tracks, camera, path) -> tuple[float | None, float | None]:
    """This frame alone: (how far along the path the camera's car is, the standing radar point beside it), None = none."""
    prob, ahead, left = float(camera.prob), float(camera.x[0]), -float(camera.y[0])
    if prob < UNSURE or not math.isfinite(ahead + left):
      return None, None
    distance, beside = self._along(path, ahead, left)
    if not NEAR_M < distance < FAR_M or beside > PATH_M:
      return None, None
    near = [t for t in tracks.values() if t.dRel > 0.75 and math.hypot(t.dRel + RADAR_TO_CAMERA - ahead, t.yRel - left) < BESIDE_M]
    if any(t.vLead > DRIVING for t in near):
      return None, None
    standing = [self._along(path, t.dRel + RADAR_TO_CAMERA, t.yRel)[0] for t in near if abs(t.vLead) < STANDING]
    return distance, max(min(standing), NEAR_M) if standing else None

  def update(self, now: float, dt: float, v: float, turning: bool, blinker: bool, tracks, camera, path) -> tuple[float, float] | None:
    """(distance along the path, speed) of the car for the planner, or None."""
    if not turning or path is None or not MIN_SPEED < v < MAX_SPEED:
      self.forget()
      return None
    if blinker:
      self._blinker = now
    if self.gap is not None:
      self.gap -= v * dt
    distance, standing = self.look(tracks, camera, path)
    self._frames = self._frames + 1 if standing is not None else 0
    if standing is not None and self._frames >= FRAMES and (self.gap is not None or now - self._blinker <= BLINKER_S):
      self.gap = standing if self.gap is None else self.gap + 0.5 * (standing - self.gap)
      self.seen = now
    elif self.gap is not None and distance is not None and camera.prob >= MAYBE and abs(distance - self.gap) < SAME_M:
      self.seen = now
    if self.gap is None:
      return None
    if now - self.seen > KEEP_S or self.gap < GONE_M:
      self.forget()
      return None
    if self.seen == now and camera.prob >= LIKELY:
      self.likely = now
    brake = BRAKE["likely" if now - self.likely < FRESH_S else "maybe" if now - self.seen < FRESH_S else "unseen"]
    return self.gap, max(v - math.sqrt(2 * brake * max(self.gap - SHORT_M, 0.5)), 0.0)
