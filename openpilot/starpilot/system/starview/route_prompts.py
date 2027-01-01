"""Follow StarPilot's prompts (patch 144, Dec 29): the blinker for what StarPilot's navigation asks for.

With a route, StarPilot shows what it wants and waits for the driver's turn signal (navigation/intent.py `turn_cue`):
"Move left for route - signal to change lanes" (laneLeft / laneRight, only with Experimental Navigation on) and "Turning
left on route - signal" (autoLeft / autoRight; with Automatic Turn Initiation alone "Signal left"). With this switch on
(the tablet's Blinker & lane changes page, default off):
  lane   the driver answers a prompt with a short nudge of the wheel to that side: the blinker goes on for "lane", the
         tablet's word for a lane change he confirmed (lanes.py: it stands in for the nudge once the lane is seen and the
         blind spot is clear), and off again when the change is over. No nudge: nothing happens.
  turn   the blinker goes on by itself about 165 ft before the corner (START_M) and off once the van is around. StarPilot
         takes the turn, this only signals it.
Patch 153 (Jan 1; a route turn taken with no blinker): it was 105 ft (32 m), and only while `turn_cue` asked for it. The wheel
went in 35 m before the map's corner (3 - 35 m in 37 logged turns) and from 30 degrees of wheel on upstream asks no more.
Now it starts at 50 m, also standing, and at once when the wheel goes in toward the route's turn without it. Before StarPilot
With another street to that side before the corner (the comma's own map) it waits for the old 32 m, so nobody takes it for a turn
into that one. Before StarPilot itself would turn there (`_word`) the relay box is told "exit", a signal only, as at an exit (lanes.py): at 50 m it must
neither begin the turn early nor start a lane change.
No blinker goes on toward a car in the blind spot (unless the van is turning already), and no prompt is taken to the side where the traffic comes from unless
the map says the road is one-way (StarPilot's own condition for its lane changes). The driver's other blinker, steering
away or braking a lane change off (StarPilot's own rule), or driving past the turn ends it for that turn.

starviewd runs it in a thread of its own (20 a second, only on a drive with a tablet connected) with its own conflated
sockets. While it holds the blinker the tablet's automatic ones wait (`tablet`); a button held on the tablet wins.
The tablet shows the prompt from the "i" block's `rp` {k: lane / turn / "", s: side, st: ask / on, m: metres}.
"""
import math
import os
import threading
import time

from openpilot.starpilot.navigation import intent
from openpilot.starpilot.navigation.lane_change import divided_road
from openpilot.starpilot.system.starview.nudge import NudgeSetting
from openpilot.starpilot.system.starview.street_turn import ANGLES as STREET_DEG

ON_FILE = "/data/starview/route_prompts_on"
SERVICES = ("carState", "carControl", "deviceState", "starpilotNavigation", "modelV2", "mapdOut", "driverMonitoringState")
PERIOD_S = 0.05
ALIVE_S = 3.0

START_M = 50.0                  # ~165 ft before the corner
NEXT_STREET_M = 12.0            # a street this much nearer than the corner is another one
TURN_M = 32.0                   # without Experimental Navigation the blinker itself asks for the turn: here, as before
WHEEL_IN, WHEEL_IN_M = 25.0, 80.0   # degrees toward the turn, this near it: it has begun
NUDGE_S = 0.12                  # the push held this long: three looks in a row
LANE_START_S = 7.0              # StarPilot didn't start the change: let go
LANE_MAX_S = 25.0
AGAIN_S = 2.0                   # after a change, before the next nudge counts
TURNED_IN = 45.0                # degrees of wheel toward the turn
AROUND = 20.0
AROUND_S = 0.3
PASSED_S = 3.0                  # the route went on to its next step and the wheel never turned
AWAY_M = 6.0                    # the corner falls behind
TURN_MAX_S = 180.0
CHANGING = ("laneChangeStarting", "laneChangeFinishing")


def switched_on(path: str = ON_FILE) -> bool:
  return os.path.exists(path)


def switch(on: bool, path: str = ON_FILE) -> bool:
  if on:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
      f.write("1")
  else:
    try:
      os.unlink(path)
    except FileNotFoundError:
      pass
  return switched_on(path)


class Newest:
  """The newest messages, read the way upstream's functions read a SubMaster."""

  def __init__(self):
    self._got = {}

  def put(self, name: str, event, now: float):
    self._got[name] = (event, now)

  def look(self, now: float):
    self.now = now
    fresh = {name: (event, now - at <= ALIVE_S) for name, (event, at) in self._got.items()}
    self.logMonoTime = {name: event.logMonoTime for name, (event, _) in fresh.items()}
    self.valid = {name: event.valid for name, (event, _) in fresh.items()}
    self.alive = {name: alive for name, (_, alive) in fresh.items()}
    return self

  def __getitem__(self, name):
    return getattr(self._got[name][0], name)

  def get(self, name):
    return self[name] if name in self._got and self.now - self._got[name][1] <= 1.0 else None


class Prompts:
  """What to show and which blinker to hold; `step` once per look."""

  def __init__(self, cp, nudge=None, log_event=None):
    self.cp = cp
    self.nudge = nudge or NudgeSetting(str(getattr(cp, "brand", "")))
    self._log = log_event
    self.done = set()              # turns the driver called off, and those behind us
    self.reset()

  def reset(self):
    self.view = {"k": "", "s": "", "st": "", "m": 0}
    self.kind = self.side = ""     # the blinker held: "lane" / "turn", "left" / "right"
    self.key = None
    self._since = 0.0
    self._ask = None               # the lane prompt showing: its side
    self._armed = False            # the hand was off the wheel since it shows
    self._pushed = 0.0
    self._last = None
    self._after = 0.0              # no new lane nudge before
    self._in = self._changing = False
    self._around = self._passed = None
    self._low = math.inf
    self.word = ""                 # what the relay box is told: the kind, or "exit" = a signal only

  # --- small readings

  def _toward(self, cs, side: str) -> float:
    return float(cs.steeringAngleDeg) * (1 if side == "left" else -1)

  def _pushing(self, cs, side: str) -> bool:
    torque = float(cs.steeringTorque) * (1 if side == "left" else -1)
    need = self.nudge.torque()
    return torque > 0 and (bool(cs.steeringPressed) if need is None else torque >= need)

  def _route_turn(self, nav, cs, cc, auto_drive: bool, turn_initiation: bool) -> str:
    """The side of the route's next turn if StarPilot takes it, else ""."""
    if nav is None or not cc.latActive or not 0 <= cs.vEgo < 14:          # upstream's own limits (turn_cue)
      return ""
    kind = intent.kind_of(nav.instruction)
    if not ((turn_initiation and kind == "turn") or (auto_drive and kind in intent.TURN_KINDS)):
      return ""
    return {-1: "left", 1: "right"}.get(intent.route_direction(nav.instruction), "")

  @staticmethod
  def _street_before(sm, side: str, distance: float) -> bool:
    """Another street to that side before the corner, on the comma's map (mapd's junctions of the road ahead)."""
    try:
      if not sm.alive["mapdOut"]:
        return False
      way = -1 if side == "left" else 1
      return any(0.0 < b.distanceMeters < distance - NEXT_STREET_M and STREET_DEG[0] <= b.angleDegrees * way <= STREET_DEG[1]
                 for b in sm["mapdOut"].navigationBranches)
    except (AttributeError, KeyError, TypeError, ValueError):
      return False

  def _word(self, cs, key, distance: float, auto_drive: bool) -> str:
    """"turn" where StarPilot turns by itself, "exit" before that. Once "turn" it stays that."""
    if self.kind != "turn" or self.word == "turn":
      return self.kind
    near = distance <= TURN_M or (auto_drive and intent.within_turn_window(cs.vEgo, distance))
    return "turn" if near or key != self.key or self._toward(cs, self.side) >= WHEEL_IN else "exit"

  @staticmethod
  def _blind(cs, side: str) -> bool:
    return bool(cs.leftBlindspot if side == "left" else cs.rightBlindspot)

  def _event(self, what: str, **kw):
    if self._log is not None:
      try:
        self._log("starview.route_prompts", what=what, kind=self.kind, side=self.side, **kw)
      except Exception:
        pass

  def _hold(self, kind: str, side: str, key, now: float):
    self.kind, self.side, self.key, self._since, self.word = kind, side, key, now, ""
    self._in = self._changing = False
    self._around = self._passed = None
    self._low = math.inf
    self._event("on")

  def let_go(self, why: str, now: float, *, over: bool = False):
    if self.kind:
      self._event("off", why=why, seconds=round(now - self._since, 1))
    if over and self.kind == "turn" and self.key is not None:
      self.done.add(self.key)
      if len(self.done) > 50:
        self.done = {self.key}
    if self.kind == "lane":
      self._after = now + AGAIN_S
    self.kind = self.side = self.word = ""
    self.key = None
    self._ask = None

  # --- the look

  def step(self, sm, now: float, *, auto_drive: bool, turn_initiation: bool, divided: bool, rhd: bool = False):
    now_ns = int(now * 1e9)
    dt = min(max(now - self._last, 0.0), 0.2) if self._last is not None else 0.0
    self._last = now
    nav = intent.current_instruction(sm, now_ns)
    cs, cc = sm.get("carState"), sm.get("carControl")
    if cs is None or cc is None:
      self.let_go("no car data", now)
      self.view = {"k": "", "s": "", "st": "", "m": 0}
      return
    key = intent.maneuver_key(nav) if nav is not None else None
    distance = intent.instruction_distance(nav, nav.instruction, cs.vEgo, now_ns, advance=True) if nav is not None else math.inf
    model = sm.get("modelV2")
    cue = intent.turn_cue(sm, self.cp, now_ns, turn_initiation=turn_initiation, auto_drive=auto_drive, model=model)
    off = intent._cue_override
    if key is not None and off.key == key and off.cancelled:
      self.done.add(key)
    if self.kind == "lane":
      self._lane(cs, cc, model, now)
    elif self.kind == "turn":
      self._turn(cs, key, distance, now)
    auto_drive = auto_drive and intent.route_capable(self.cp)
    if not self.kind:
      turn = self._route_turn(nav, cs, cc, auto_drive, turn_initiation)
      start = TURN_M if turn and self._street_before(sm, turn, distance) else START_M
      self._look(cs, cue, key, distance, now, dt, divided, rhd, turn, start)
    self.word = self._word(cs, key, distance, auto_drive)
    self._show(cue, distance)

  def _look(self, cs, cue, key, distance, now, dt, divided, rhd, turn, start):
    side = "left" if cue.endswith("Left") else "right" if cue.endswith("Right") else ""
    if cue.startswith("lane") and (divided or (1 if side == "right" else -1) != intent.oncoming_side(rhd)):
      if self._ask != side:
        self._ask, self._armed, self._pushed = side, False, 0.0
      pushing = self._pushing(cs, side)
      self._armed = self._armed or not pushing
      self._pushed = self._pushed + dt if pushing and self._armed and now >= self._after else 0.0
      if self._pushed >= NUDGE_S - 1e-6 and not self._blind(cs, side):
        self._hold("lane", side, key, now)
      return
    self._ask = None
    if not turn or key in self.done or cs.leftBlinker or cs.rightBlinker:
      return
    turning = self._toward(cs, turn) >= WHEEL_IN and cs.vEgo > 0.5 and distance <= WHEEL_IN_M
    if turning or (distance <= start and not self._blind(cs, turn)):
      self._hold("turn", turn, key, now)

  def _lane(self, cs, cc, model, now):
    state = str(model.meta.laneChangeState) if model is not None else ""
    held = now - self._since
    if cs.rightBlinker if self.side == "left" else cs.leftBlinker:
      return self.let_go("the other blinker", now)
    if state in CHANGING:
      self._changing = True
    elif self._changing:
      return self.let_go("changed", now)
    if not cc.latActive:
      return self.let_go("not steering", now)
    if not self._changing and self._blind(cs, self.side):
      return self.let_go("blind spot", now)
    if held > (LANE_MAX_S if self._changing else LANE_START_S):
      self.let_go("took too long" if self._changing else "didn't start", now)

  def _turn(self, cs, key, distance, now):
    if cs.rightBlinker if self.side == "left" else cs.leftBlinker:
      return self.let_go("the other blinker", now, over=True)
    if self.key in self.done:
      return self.let_go("called off", now, over=True)
    if now - self._since > TURN_MAX_S:
      return self.let_go("took too long", now, over=True)
    wheel = self._toward(cs, self.side)
    self._in = self._in or wheel >= TURNED_IN
    if self._in:
      around = wheel < AROUND and cs.vEgo > 1.0
      self._around = (self._around if self._around is not None else now) if around else None
      if self._around is not None and now - self._around >= AROUND_S:
        self.let_go("around", now, over=True)
      return
    if key == self.key:
      self._passed = None
      if math.isfinite(distance):
        self._low = min(self._low, distance)
        if distance > self._low + AWAY_M:
          self.let_go("driving away from it", now, over=True)
      return
    if cs.vEgo > 1.0 or self._passed is not None:     # standing at the corner isn't driving past it
      self._passed = self._passed if self._passed is not None else now
      if now - self._passed >= PASSED_S:
        self.let_go("the route went on", now, over=True)

  def _show(self, cue, distance):
    metres = round(distance) if math.isfinite(distance) else 0
    if self.kind:
      self.view = {"k": self.kind, "s": self.side, "st": "on", "m": metres}
    elif self._ask:
      self.view = {"k": "lane", "s": self._ask, "st": "ask", "m": metres}
    elif cue.startswith("auto"):
      self.view = {"k": "turn", "s": "left" if cue.endswith("Left") else "right", "st": "ask", "m": metres}
    else:
      self.view = {"k": "", "s": "", "st": "", "m": 0}

  # --- the tablet's own blinker requests

  def tablet(self, side: str, why: str, now: float) -> bool:
    """Whether the tablet's blinker request goes on to the relay box: not while a prompt has the blinker, or for a lane
    change of its own while StarPilot asks for one. A button held to the other side ends the prompt's."""
    if self.kind:
      if not why and side in ("left", "right") and side != self.side:
        self.let_go("the tablet's button", now, over=True)
        return True
      return False
    return not (why == "lane" and self.view["k"] == "lane")


class RoutePrompts:
  """starviewd's side: the thread, the sockets, the switch and the relay box."""

  def __init__(self, blinker, car_params, ready, params=None, log_event=None, path: str = ON_FILE):
    self.blinker, self.car_params, self.ready, self.params = blinker, car_params, ready, params
    self._log, self.path = log_event, path
    self.on = switched_on(path)
    self.prompts = None
    self.lock = threading.Lock()
    self.error = ""
    self._socks = None
    self._sm = Newest()
    self._held = ""
    self._checked = -1e9
    self._auto = self._initiation = False

  def status(self) -> dict:
    """The "i" block's `rp`: always there, so the tablet knows this comma has the switch."""
    p = self.prompts
    return {"on": self.on, **(p.view if p is not None and self.on else {"k": "", "s": "", "st": "", "m": 0})}

  def set(self, on: bool) -> dict:
    self.on = switch(bool(on), self.path)
    return {"ok": self.on == bool(on), "on": self.on}

  def cancel(self) -> dict:
    """The card's Cancel button: this turn's or lane change's blinker off."""
    with self.lock:
      if self.prompts is not None:
        self.prompts.let_go("cancelled on the tablet", time.monotonic(), over=True)
        self._blink()
    return {"ok": True}

  def tablet(self, side: str, why: str) -> bool:
    with self.lock:
      if self.prompts is None:
        return True
      passes = self.prompts.tablet(side, why, time.monotonic())
      if passes and not self.prompts.kind:
        self._held = ""                    # the relay box is the tablet's now: no "off" from here
      return passes

  def _settings(self, now: float):
    if now - self._checked < 1.0:
      return
    self._checked = now
    from openpilot.starpilot.lateral.turn_initiation_preferences import saved
    try:
      self._auto = bool(self.params.get_bool("NavAutoDrive"))
      raw, valid = saved(self.params)
      self._initiation = bool(valid and raw == b"1")
    except Exception:
      self._auto = self._initiation = False

  def _read(self, now: float):
    import openpilot.cereal.messaging as messaging
    if self._socks is None:
      self._socks = {name: messaging.sub_sock(name, conflate=True) for name in SERVICES}
    for name, sock in self._socks.items():
      raw = sock.receive(non_blocking=True)
      if raw is not None:
        self._sm.put(name, messaging.log_from_bytes(raw), now)

  def _blink(self):
    """The relay box follows what the prompts hold; it wants to hear it again within 0.6 s."""
    p = self.prompts
    word = (p.word or p.kind) if p is not None else ""
    want = f"{word} {p.side}" if word else ""
    try:
      if want:
        self.blinker.set(p.side, word)
      elif self._held:
        self.blinker.set("off")
      self.error = ""
    except Exception as e:                 # no relay box: nothing to follow with
      self.error = str(e)
      if p is not None:
        p.let_go("no relay box", time.monotonic(), over=True)
      want = ""
    self._held = want

  def look(self, now: float):
    """One look; True while there is a drive to watch."""
    from openpilot.starpilot.lateral.auto_lane_change import boottime_ns
    watching = self.on and self.ready()
    with self.lock:
      if not watching:
        if self.prompts is not None:
          self.prompts.let_go("off", now)
          self._blink()
          self.prompts = self._socks = None
          self._sm = Newest()
        return False
      if self.prompts is None:
        cp = self.car_params()
        if cp is None:
          return False
        self.prompts = Prompts(cp, log_event=self._log)
      self._settings(now)
      self._read(now)
      sm = self._sm.look(now)
      monitor = sm.get("driverMonitoringState")
      self.prompts.step(sm, now, auto_drive=self._auto, turn_initiation=self._initiation, divided=divided_road(sm, boottime_ns()),
                        rhd=bool(monitor.isRHD) if monitor is not None else False)
      self._blink()
    return True

  def run(self):
    from openpilot.common.swaglog import cloudlog
    while True:
      try:
        busy = self.look(time.monotonic())
      except Exception:
        cloudlog.exception("starview: route prompts")
        busy = False
        with self.lock:
          if self.prompts is not None:
            self.prompts.let_go("error", time.monotonic())
          self._blink()
        time.sleep(2.0)
      time.sleep(PERIOD_S if busy else 1.0)
