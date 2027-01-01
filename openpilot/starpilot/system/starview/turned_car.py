"""The car ahead that turned first (patch 146, Dec 30; a right turn that came within 2 m of a standing car).

What the logs of that turn showed: the van followed a car that turned right ahead of it. The radar sees about 18 degrees
to each side, so it lost that car 15 m ahead; it was very dark and the camera lost it too, for a second. The van went on
at 9 mph with nothing ahead. Then the camera found the car again, 9 m ahead and standing - but said it was driving as fast
as the van itself (a standing car's speed from the camera can't be trusted there). So the
planner kept its speed until the radar saw the car again, 3 m away.

So radard remembers such a car on the ground (its place and speed, moved with the van's own speed and turn rate):
- Only a car the radar saw driving ahead of us for `FOLLOWED_S` 1 s, the one radard itself picked as the lead. Parked cars
  beside the turn never become one.
- While the radar sees it, its place and speed are the radar's. After that the camera's place counts (when it is at least
  half sure), never the camera's speed: a place that stays the same is a standing car.
- With neither, or when the camera puts it beside the van's way (sideways it is off by metres in a turn), it is a guess:
  still ahead on the van's own way, at the speed it was last seen with or a little less every second, for `KEEP_S` after
  it was last seen. The van only eases off for a guess (`GUESS_BRAKE`). It is dropped at once when it should be in plain view and
  isn't.
- In a slow turn (under 18 mph), while the radar isn't on it, it goes into radarState.leadTwo: the distance along the van's
  path and its speed along it, on the careful side of what is known. The planner brakes for both leads, so this can only
  ever slow the van. leadOne stays upstream's.
Never when the radar has the car itself (leadOne by radar at its place or nearer), nor when upstream's leadTwo asks for
more. 4th-gen Sienna only. No switch; /data/starview/no_turned_car (read when radard starts) turns it off.
Logs `starview.turned_car` start / end. Hook: two lines in selfdrive/controls/radard.py's main, and the import.
A car that was standing there all along, with nobody turning ahead of us: standing_car.py (patch 151), asked from here.
"""
import math
import os

import numpy as np

from openpilot.starpilot.system.starview import turn_curve
from openpilot.starpilot.system.starview.standing_car import StandingCar

OFF_FILE = "/data/starview/no_turned_car"

RADAR_TO_CAMERA = 1.52          # m, as radard's
MODEL_RATE = 1 / 1.05           # the model's own turn rate against the gyroscope (slow turns in the logs)
MAX_GAP_S = 0.3                 # longer without a frame: forget everything

FOLLOWED_S = 1.0                # the radar saw it drive ahead of us at least this long
DRIVING = 0.8                   # m/s
MAX_FOLLOW_M = 35.0
OTHER_CAR_S = 0.4               # radard's lead is another driving car for this long: that one from now on

NEAR_M = 2.0                    # a radar point this near its place is it
SAME_TRACK_M = 3.0
RADAR_SD, RADAR_SPEED_SD = 0.7, 0.5
RADAR_FRESH_S = 0.3             # the camera's place doesn't count while the radar's is this fresh
CAMERA_PROB = 0.5
CAMERA_SD = 0.6                 # of what the camera says about its own error
GATE = 3.0                      # standard deviations
ACCEL = 1.5                     # m/s2, how much it may change its speed

KEEP_S = 2.5                    # a guess lives this long after the car was last seen, and
KEEP_BESIDE_S = 5.0             # this long after it was last seen on the van's way
GUESS_PLACE_SD, GUESS_SPEED_SD = 2.0, 1.2
GUESS_BRAKE = 1.0               # m/s2, and
GUESS_NEAR_M = 5.0              # nearer than this it would have been seen
GUESS_SLOWS = 0.3               # m/s2
SURE_S = 0.2                    # the camera's place on the van's way this long before the van really brakes for it
VIEW_RAD, VIEW_NEAR_M, VIEW_FAR_M = math.radians(10), 4.0, 25.0     # where the radar can't miss it
CLEAR_S = 0.5

MIN_SPEED, MAX_SPEED = 0.5, 8.0         # m/s, the van
TURN_CURVE = 0.02                       # 1/m
TURN_ANGLE = math.radians(15)           # turned in the last 4 s, or the plan's end against now
TURN_BACK_S = 4.0
MAX_AHEAD_M = 25.0
BESIDE_M, BESIDE_PER_M = 1.4, 0.1       # its middle this near the van's path (more, farther away)
PLAN_MIN_M = 3.0


def switched_off(path: str | None = None) -> bool:
  return os.path.exists(path or OFF_FILE)


def obstacle(distance: float, speed: float) -> float:
  """Where that car would stand after a comfortable stop: the planner's own measure of which lead matters more."""
  return distance + max(speed, 0.0) ** 2 / (2 * 2.5)


class TurnedCar:
  def __init__(self, cp, log_event=None, *, off_path: str | None = None):
    self.on = turn_curve.supported(cp) and not switched_off(off_path)
    self._log = log_event
    self._last_ns = None
    self.x = self.y = self.heading = 0.0        # the van on the ground (m, m, rad to the left)
    self._headings = []                         # (s, heading) of the last TURN_BACK_S
    self.now = 0.0
    self.acting = False
    self._kind = ""
    self.lead = None                            # what went into leadTwo this frame
    self.standing = StandingCar()
    self.forget()

  # --- the car on the ground

  def forget(self):
    self.state = None                           # x, y, speed x, speed y
    self.spread = None                          # its covariance
    self.track_id = -1
    self.followed = 0.0                         # s
    self.seen = self.radar_seen = -1e9
    self.gap = self.gap_speed = None            # along the van's path when last on it, then the guess
    self.on_way = -1e9                          # last seen on the van's way
    self.sure = 0.0
    self._other = None
    self._clear = 0.0

  def _axes(self):
    return math.cos(self.heading), math.sin(self.heading)

  def ground(self, ahead: float, left: float) -> tuple[float, float]:
    c, s = self._axes()
    return self.x + ahead * c - left * s, self.y + ahead * s + left * c

  def seen_from_van(self) -> tuple[float, float]:
    """How far ahead (of the camera) and to the left it is."""
    c, s = self._axes()
    dx, dy = self.state[0] - self.x, self.state[1] - self.y
    return dx * c + dy * s, dy * c - dx * s

  def _begin(self, track):
    c, s = self._axes()
    self.forget()
    self.state = np.array([*self.ground(track.dRel + RADAR_TO_CAMERA, track.yRel), track.vLead * c, track.vLead * s], dtype=float)
    self.spread = np.diag([1.0, 1.0, 2.0, 2.0])
    self.track_id = track.identifier
    self.seen = self.radar_seen = self.now

  def _predict(self, dt: float):
    f = np.eye(4)
    f[0, 2] = f[1, 3] = dt
    self.state = f @ self.state
    noise = ACCEL * ACCEL * 0.2 * dt                # ACCEL held for a fifth of a second at a time
    self.spread = f @ self.spread @ f.T + np.diag([noise * dt * dt / 4] * 2 + [noise] * 2)

  def _place(self, ahead: float, left: float, sd_ahead: float, sd_left: float) -> bool:
    c, s = self._axes()
    turn = np.array([[c, -s], [s, c]])
    error = np.array(self.ground(ahead, left)) - self.state[:2]
    total = self.spread[:2, :2] + turn @ np.diag([sd_ahead ** 2, sd_left ** 2]) @ turn.T
    if float(error @ np.linalg.solve(total, error)) > GATE ** 2:
      return False
    gain = self.spread[:, :2] @ np.linalg.inv(total)
    self.state = self.state + gain @ error
    self.spread = self.spread - gain @ self.spread[:2]
    return True

  def _speed(self, speed: float, sd: float):
    """Its speed the way the van points (what the radar measures)."""
    h = np.array([0.0, 0.0, *self._axes()])
    gain = self.spread @ h / (float(h @ self.spread @ h) + sd ** 2)
    self.state = self.state + gain * (speed - float(h @ self.state))
    self.spread = self.spread - np.outer(gain, h @ self.spread)

  # --- one frame

  def _follow(self, lead, tracks, dt: float):
    """The car radard follows by radar, driving."""
    track = tracks.get(int(lead.radarTrackId)) if lead.present and lead.radar and lead.radarTrackId >= 0 else None
    if track is not None and not (track.vLead > DRIVING and 0.75 < track.dRel < MAX_FOLLOW_M):
      track = None
    if track is None:
      self._other = None
      return
    if self.state is None:
      self._begin(track)
      return
    ahead, left = self.seen_from_van()          # the radar often has two points on one car
    if math.hypot(track.dRel + RADAR_TO_CAMERA - ahead, track.yRel - left) < SAME_TRACK_M and self.radar_seen == self.now:
      self.followed += dt
      self._other = None
    elif self._other is None:
      self._other = self.now
    elif self.now - self._other >= OTHER_CAR_S:
      self._begin(track)

  def _look(self, tracks, camera):
    ahead, left = self.seen_from_van()
    near = None
    for t in tracks.values():
      far = math.hypot(t.dRel + RADAR_TO_CAMERA - ahead, t.yRel - left)
      same = t.identifier == self.track_id
      if t.dRel > 0.75 and far < (SAME_TRACK_M if same else NEAR_M) and (near is None or far - 5 * same < near[0]):
        near = (far - 5 * same, t)
    if near is not None and self._place(near[1].dRel + RADAR_TO_CAMERA, near[1].yRel, RADAR_SD, RADAR_SD):
      self._speed(near[1].vLead, RADAR_SPEED_SD)
      self.track_id = near[1].identifier
      self.seen = self.radar_seen = self.now
    elif (self.now - self.radar_seen > RADAR_FRESH_S and camera.prob >= CAMERA_PROB and
          self._place(camera.x[0], -camera.y[0], max(CAMERA_SD * camera.xStd[0], 0.8), max(CAMERA_SD * camera.yStd[0], 0.5))):
      self.seen = self.now

  def _turning(self, model, v: float, rate: float) -> bool:
    if abs(rate) > TURN_CURVE * max(v, 1.0) or abs(self.heading - self._headings[0][1]) > TURN_ANGLE:
      return True
    x, y = model.position.x, model.position.y
    return len(x) > 8 and x[-1] > 5 and abs(math.atan2(y[-1] - y[-8], max(x[-1] - x[-8], 0.01))) > TURN_ANGLE * 2

  def _path(self, model):
    """The van's planned path as (length, ahead, left) every half metre; None for a short or bad one."""
    x, y = np.asarray(model.position.x, dtype=float), -np.asarray(model.position.y, dtype=float)
    if len(x) < 2 or len(x) != len(y) or not np.isfinite(x).all() or not np.isfinite(y).all():
      return None
    along = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(x), np.diff(y)))])
    if along[-1] < PLAN_MIN_M:
      return None
    s = np.arange(0.0, min(along[-1], MAX_AHEAD_M + 10), 0.5)
    return s, np.interp(s, along, x), np.interp(s, along, y)

  def on_path(self, path) -> tuple[float, float, float]:
    """(distance from the bumper along the van's path, its speed along it - the careful side, how far beside it)."""
    s, px, py = path
    ahead, left = self.seen_from_van()
    beside = np.hypot(px - ahead, py - left)
    i = int(np.argmin(beside))
    j = min(max(i, 1), len(s) - 2)
    way = math.atan2(py[j + 1] - py[j - 1], px[j + 1] - px[j - 1]) + self.heading
    n = np.array([math.cos(way), math.sin(way)])
    speed = float(self.state[2:] @ n) - math.sqrt(max(float(n @ self.spread[2:, 2:] @ n), 0.0))
    return float(s[i]) - RADAR_TO_CAMERA, max(speed, 0.0), float(beside[i])

  def _where(self, path, v: float, dt: float):
    """Its gap and speed along the van's path: seen, or guessed. Forgets it when neither holds any more."""
    distance, speed, beside = self.on_path(path)
    seen = self.seen == self.now
    if seen and beside <= BESIDE_M + BESIDE_PER_M * max(distance, 0.0):
      self.sure += dt
      if self.radar_seen == self.now or self.sure >= SURE_S or self.gap is None:
        self.gap, self.gap_speed, self.on_way, self._clear = distance, speed, self.now, 0.0
        return
    else:
      self.sure = 0.0
    if self.gap is None:
      if self.now - self.seen > RADAR_FRESH_S:
        self.forget()
      return
    since = self.now - self.on_way
    if self.radar_seen == self.now:
      if since > OTHER_CAR_S:
        self.forget()                           # the radar sees it drive somewhere else
      return
    self.gap += (self.gap_speed - v) * dt
    self.gap_speed = max(self.gap_speed - GUESS_SLOWS * dt, 0.0)
    s, px, py = path
    at = self.gap + RADAR_TO_CAMERA
    ahead, left = float(np.interp(at, s, px)), float(np.interp(at, s, py))
    if not seen and VIEW_NEAR_M < self.gap < VIEW_FAR_M and abs(math.atan2(left, ahead - RADAR_TO_CAMERA)) < VIEW_RAD:
      self._clear += dt
    if (self.now - max(self.seen, self.on_way) > KEEP_S or since > KEEP_BESIDE_S or self._clear > CLEAR_S or self.gap < GUESS_NEAR_M or
        self.followed < FOLLOWED_S and since > RADAR_FRESH_S):
      self.forget()
    elif self.now - self.seen > RADAR_FRESH_S:
      # seen by neither: the camera is to find it again around the guess, not where it was heading when last seen
      way = math.atan2(float(np.interp(at + 1, s, py)) - left, max(float(np.interp(at + 1, s, px)) - ahead, 1e-3)) + self.heading
      self.state = np.array([*self.ground(ahead, left), self.gap_speed * math.cos(way), self.gap_speed * math.sin(way)])
      self.spread = np.diag([GUESS_PLACE_SD, GUESS_PLACE_SD, GUESS_SPEED_SD, GUESS_SPEED_SD]) ** 2

  def _lead(self, radar_state, model, v: float, rate: float) -> dict | None:
    if self.gap is None or self.followed < FOLLOWED_S or not MIN_SPEED < v < MAX_SPEED or not self._turning(model, v, rate):
      return None
    distance, speed = self.gap, self.gap_speed
    if not 0.0 < distance < MAX_AHEAD_M:
      return None
    one, two = radar_state.leadOne, radar_state.leadTwo
    if one.present and one.radar and one.dRel < distance + 2.0:
      return None                               # the radar has it, or something nearer
    if self.on_way != self.now:                 # a guess: only ease off
      speed = max(speed, v - math.sqrt(2 * GUESS_BRAKE * max(distance - 4.0, 0.5)))
    if two.present and obstacle(two.dRel, two.vLead) <= obstacle(distance, speed):
      return None
    return self._as_lead(distance, float(self.seen_from_van()[1]), speed, v)

  @staticmethod
  def _as_lead(distance: float, left: float, speed: float, v: float) -> dict:
    return {
      "dRel": distance, "yRel": left, "vRel": speed - v, "vLead": speed, "vLeadK": speed,
      "aLeadK": 0.0, "aLeadTau": 0.3, "present": True, "modelProb": 0.0, "radar": False, "radarTrackId": -1,
    }

  def _standing(self, radard, model, path, blinker: bool, v: float, rate: float, dt: float) -> dict | None:
    """A car that was standing there all along (standing_car.py)."""
    camera, state = model.leadsV3[0], radard.radar_state
    got = self.standing.update(self.now, dt, v, self._turning(model, v, rate), blinker, radard.tracks, camera, path)
    if got is None:
      return None
    distance, speed = got
    one, two = state.leadOne, state.leadTwo
    if one.present and one.radar and one.dRel < distance + 2.0:
      return None                               # the radar has it, or something nearer
    if two.present and obstacle(two.dRel, two.vLead) <= obstacle(distance, speed):
      return None
    return self._as_lead(distance, -float(camera.y[0]), speed, v)

  def _say(self, lead, v: float, kind: str = "turned"):
    if (lead is not None) != self.acting:
      self.acting = lead is not None
      if self.acting:
        self._kind = kind
      if self._log is not None:
        try:
          self._log("starview.turned_car", what="start" if self.acting else "end", v=round(v, 2), kind=self._kind,
                    unseen=round(self.now - self.seen, 2) if self.state is not None else None,
                    **({"d": round(lead["dRel"], 1), "lead_v": round(lead["vLead"], 1)} if lead else {}))
        except Exception:
          pass

  def update(self, radard, sm):
    """radard's main, between its update and its publish."""
    if not self.on:
      return
    self.lead = None
    try:
      model = sm["modelV2"]
      stamp, v, rate = int(sm.logMonoTime["modelV2"]), float(radard.v_ego), -float(model.orientationRate.z[0]) * MODEL_RATE
      dt = (stamp - self._last_ns) / 1e9 if self._last_ns is not None else 0.0
      self._last_ns = stamp
      if not 0 <= dt <= MAX_GAP_S or not math.isfinite(v) or not math.isfinite(rate) or not radard.radar_state_valid:
        self.forget()
        self.standing.forget()
        self._headings = []
        dt = 0.0
        if not math.isfinite(v) or not math.isfinite(rate) or not radard.radar_state_valid:
          self._say(None, 0.0)
          return
      self.now = stamp / 1e9
      self.heading += rate * dt
      self.x += v * dt * math.cos(self.heading)
      self.y += v * dt * math.sin(self.heading)
      self._headings.append((self.now, self.heading))
      while self._headings[0][0] < self.now - TURN_BACK_S:
        self._headings.pop(0)
      state = radard.radar_state
      if self.state is not None:
        self._predict(dt)
        self._look(radard.tracks, model.leadsV3[0])
      self._follow(state.leadOne, radard.tracks, dt)
      path = self._path(model)
      if self.state is not None and path is not None:
        self._where(path, v, dt)
      self.lead, kind = self._lead(state, model, v, rate), "turned"
      cs = sm["carState"]
      standing = self._standing(radard, model, path, cs.leftBlinker or cs.rightBlinker, v, rate, dt)
      if self.lead is None:
        self.lead, kind = standing, "standing"
      if self.lead is not None:
        state.leadTwo = self.lead
      self._say(self.lead, v, kind)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError, np.linalg.LinAlgError):
      self.forget()
      self.standing.forget()
      self._say(None, 0.0)
