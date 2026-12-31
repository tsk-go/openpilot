"""The blinker makes a turn where the map has a street (patch 148, Dec 31).

Since Dec 23 upstream gives the driving model a turn signalled without a route only once the model itself forecasts that
turn on three horizons (so that a blinker for something else doesn't steer the car across a straight road). On this van it
almost never does in time: in 49 logged turns the model agreed on its own in 13, only 4 of them 1.5 s or more before the
wheel had to turn in; in 32 it agreed only after it had been given the turn. So a blinker alone did nothing.

The forecast is there to know that the blinker means a turn. A map knows that better, and there are two:
- the comma's own (`CommaMap`, nothing else needed): mapd lists the streets that leave our road ahead (mapdOut's
  navigationBranches: how far, at what angle; one-ways coming at us are left out). A street 35 - 150 degrees to the
  blinker's side within 250 ft is a yes. In the 31 logged turns since mapd sends it, it had the street in 28.
- StarView's tablet, when it is there (blinker_turn.py, patch 38): the same question on its own street map and RTK fix.
  It can also say that there is none (pulling over): then never (lanes.py).
Yes from either gives the turn at once, as upstream did for every blinker until Dec 23. With no say from both, upstream's
forecast decides.

What still holds it back: upstream's stop latch (with stop_first and turn_pullaway), a standstill, a car in the blind spot
on that side, 20 mph. With openpilot on the pedals also upstream's two looks ahead for a stop (StopAhead, a plan that ends
in a crawl): the model takes a turn as "go". With the driver on the pedals those two only see him brake into the corner,
and he does the stopping, so they don't count.

No switch of its own: it goes with Galaxy's Automatic Turn Initiation. Hook: intent.py's signal_desire, after the "no
street" check. lanes.py asks the maps. Logs `starview.street_turn` whenever what the maps say or what holds the turn back
changes while a blinker is on (say: the tablet's street / none / nothing / lane; comma: the comma's map has the street;
held: "" = given).
"""
import math

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL

MAX_SPEED = 20 * CV.MPH_TO_MS
CRAWL = 2.5                     # m/s: upstream's own line for a plan that ends in a stop (STOP_HOLD_MAX_SPEED)
SAYS = {"turn": "street", "no": "none", None: "nothing"}

NEAR_M = 76.                    # 250 ft, as the tablet looks
ANGLES = (35., 150.)            # a street to turn into, not our own road bending or a U-turn
DROP_SPEED = 25 * CV.MPH_TO_MS  # faster than this it was no turn
PAST_M = 12.                    # past the corner: a wide turn still needs it a little
SAME_M = 25.                    # the map's newer distance to the same corner is taken when it is this close to ours
TURNED_DEG = 30.                # turned this far at the corner: that was the turn, no other for this blinker
DONE_DEG = 75.
FRESH_NS = 1_000_000_000


class CommaMap:
  """Is there a street to turn into on the blinker's side, by the comma's own map? Asked once a model frame. A street
  found stays until the van is past it (by the distance driven: turning in, mapd already follows the new road)."""

  def __init__(self, read=None, now=None):
    self._read = read or self._receive
    self._now = now
    self._sock = None
    self._stamp, self._rows = 0, ()
    self._reset(0)

  def _reset(self, side: int):
    self.side = side
    self.left_m = None          # to the corner found
    self.corner = None          # its place, so that one passed isn't taken again
    self.heard = None           # the map's last distance to it (it says the same one until the next GPS fix)
    self.passed = None
    self.turned = 0.
    self.done = False

  def _receive(self):
    from openpilot.cereal import messaging
    if self._sock is None:
      self._sock = messaging.sub_sock("mapdOut", conflate=True)
    m = messaging.recv_one_or_none(self._sock)
    if m is None:
      return None
    # also when mapd has no road under us and marks its message so (out of a lot): then these are the road's ahead of us
    return m.logMonoTime, [(b.distanceMeters, b.angleDegrees, (b.junctionLatitude, b.junctionLongitude))
                           for b in m.mapdOut.navigationBranches]

  def _nearest(self):
    got = self._read()
    if got is not None:
      self._stamp, self._rows = got
    if self._now is None:
      from openpilot.starpilot.lateral.auto_lane_change import boottime_ns     # mapd's stamps are boot time
      self._now = boottime_ns
    if not 0 <= self._now() - self._stamp + 50_000_000 <= FRESH_NS:
      return None
    rows = [(d, at) for d, angle, at in self._rows
            if 0. <= d <= NEAR_M and ANGLES[0] <= angle * self.side <= ANGLES[1] and at != self.passed]
    return min(rows) if rows else None

  def street(self, car_state, curvature: float) -> bool:
    """`curvature`: the van's own (controlsState, right = +)."""
    side = int(bool(car_state.rightBlinker)) - int(bool(car_state.leftBlinker))
    v = float(car_state.vEgo)
    if side != self.side or side == 0 or not v < DROP_SPEED:
      self._reset(side)
    if side == 0 or not v < DROP_SPEED:
      return False
    v = max(v, 0.)
    if math.isfinite(curvature):
      self.turned += math.degrees(curvature * v * DT_MDL) * side
    if self.done:
      return False
    near = self._nearest()
    if self.left_m is None:
      if near is not None and v < MAX_SPEED:
        self.left_m, self.corner = near
        self.heard, self.turned = self.left_m, 0.
    else:
      self.left_m -= v * DT_MDL
      if near is not None and near[1] == self.corner and near[0] != self.heard:
        self.heard = near[0]
        if abs(near[0] - self.left_m) <= SAME_M:
          self.left_m = near[0]
      if self.turned >= DONE_DEG or self.left_m < -PAST_M:
        self.done = self.turned >= TURNED_DEG
        self.left_m, self.passed = None, self.corner
    return self.left_m is not None


def _log(**kw):
  try:
    from openpilot.common.swaglog import cloudlog
    cloudlog.event("starview.street_turn", **kw)
  except Exception:
    pass


def say(intent, car_state, word: str | None, lane: bool, comma: bool = False) -> None:
  """lanes.py, every model frame before the turn is decided: the tablet's word for this blinker (blinker_turn.py), whether
  the tablet holds it for a lane change or our lane's exit (never a turn), and whether the comma's map has a street."""
  intent.starview_street = (word == "turn" or (comma and word != "no")) and not lane
  if car_state.leftBlinker == car_state.rightBlinker:
    intent.starview_street_note = None
    return
  says = "lane" if lane else SAYS.get(word, "nothing")
  _note(intent, car_state, say=says, comma=bool(comma), **({} if intent.starview_street else {"held": None}))


def _note(intent, cs, **now) -> None:
  old = getattr(intent, "starview_street_note", None) or {}
  new = {**old, "side": "left" if cs.leftBlinker else "right", **now}
  if new != old:
    intent.starview_street_note = new
    _log(v=round(float(cs.vEgo), 1), **new)


def _held(intent, sm, stop_ahead: bool) -> str:
  cs = sm["carState"]
  if intent.signal_stop_hold:
    return "stop"
  if cs.standstill or not cs.vEgo > 0.1:
    return "standing"
  if not cs.vEgo < MAX_SPEED:
    return "speed"
  if cs.leftBlindspot if cs.leftBlinker else cs.rightBlindspot:
    return "blind spot"
  if sm["carControl"].longActive:
    speeds = sm["longitudinalPlan"].speeds
    end = speeds[len(speeds) - 1] if len(speeds) else math.nan
    if stop_ahead or not end >= min(cs.vEgo, CRAWL):
      return "stop ahead"
  return ""


def desire(intent, sm, stop_ahead: bool) -> int | None:
  """The turn for this blinker when the map has the street, else None: upstream goes on as it is. signal_desire has
  checked the car, the switch and that every message is fresh, and has set its stop latch."""
  cs = sm["carState"]
  if not getattr(intent, "starview_street", False) or cs.leftBlinker == cs.rightBlinker:
    return None
  held = _held(intent, sm, stop_ahead)
  _note(intent, cs, held=held)
  if held:
    return None
  intent.signal_hint = (sm["deviceState"].startedMonoTime, cs.leftBlinker)     # upstream's own record of a turn given
  intent.hint_active = True
  return log.Desire.turnLeft if cs.leftBlinker else log.Desire.turnRight
