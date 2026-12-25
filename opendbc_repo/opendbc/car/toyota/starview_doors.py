"""StarView's lock / unlock and the doors' lock state on Toyotas, on top of upstream's DoorLocks (door_locks.py).

Fork patches 46-49 and 53 (CLAUDE.md "Fork history" 29 and 33), in a file of their own so upstream's
door_locks.py stays as it is: carcontroller.py makes a StarViewDoorLocks instead of a DoorLocks, and card.py hands
it the tablet's requests and the module's replies through openpilot/starpilot/system/starview/car_doors.py.

The 4th-gen Sienna's Main Body module refuses upstream's KWP command (LOCK_CMD: 7F 30 11, service not supported) and takes
Toyota's UDS active test instead (GTS+ "Door Lock" / "Door Unlock": 2F 2810 / 2F 2811). A request from the tablet runs
it as a short sequence over the normal link - nothing is paused, so cruise never sees a gap:
  extended session (10 03) -> 0.1 s -> lock / unlock on -> answer-back (horn chirp by default: one for lock, two for
  unlock; StarLock can set how many, how long and how far apart) -> 1 s after "on": back to the module -> 0.1 s after
  the last beep (at least): default session (10 01)
The wireless buzzer (2F 284A) is allowed too, but on the Sienna it doesn't stop on "return control" - it sounds until
the session ends, so its beeps merge into one long one; the horn is what StarLock offers.
Only started in Park and standing still with no gas (Panda safety checks stationary + no gas again). If that stops
being true while it runs, control goes straight back to the module.

StarLock also shows the doors' real lock state: on the 4th-gen Sienna (read_locks) the controller asks the Main Body
module every 2 s - five read-only requests (UDS 22 10xx, default session), one per frame - and card hands the replies
on 0x758 back for 0.3 s after each burst. 00 = locked, 01 = unlocked (found on the car Oct 28: driver 101A, passenger
1019, sliding doors 101B / 101C, back door 101E). No reads while a lock / unlock runs; one 0.5 s after it ends, so the
new state shows at once. A door that stops answering for 3 bursts shows as unknown.

The wipers (fork patch 97) are the same module's outputs - GTS+ "Front Wiper Lo / Hi Operation" (2F 2862 / 2863) and
"Rear Wiper Operation" (2F 2867), taken by the owner's van in TechStream Dec 14. A short "on" is one full wipe: the
motor finishes it and parks the blade by itself, however soon control goes back. A request ("wipe front" / "wipe fast"
/ "wipe rear", + optional seconds held, "wipe fast 3") runs extended session -> 0.1 s -> on -> 0.3 s (or the seconds
asked, 0.3 - 10, with tester present every 1.5 s) -> back to the module -> 0.1 s -> default session, in Park or driving
(Panda safety lets exactly these frames through while moving); only car data is needed. Held, the wipers keep going
at that speed (one Hi wipe alone looks like a Lo one); let go, the motor finishes its wipe and parks.

Automatic wipers (fork patch 99) ask through a file of their own (card's car_doors.py sets `manual_source` "auto"), so
their requests never land on top of a door request, and their answers go back to them (`result_source`). A lock /
unlock asked while a wipe runs doesn't wait for it or get "busy": the wipe hands back at once (the motor finishes its
wipe by itself) and the door runs right after (`pending`). The driver moving the wiper stalk (starview_stalk.py, fork
patch 128) ends an automatic wipe the same way, so the wipers never run on after he turned them off.
"""

import math

from opendbc.car.toyota.door_locks import DoorLocks, Gear
from opendbc.car.toyota.starview_stalk import WiperStalk
from opendbc.car.toyota.values import CAR

# UDS active test, Main Body (0x750 sub-address 0x40); padded with 0x00 like opendbc's ISO-TP
UDS_EXTENDED = b"\x40\x02\x10\x03\x00\x00\x00\x00"
UDS_DEFAULT = b"\x40\x02\x10\x01\x00\x00\x00\x00"
UDS_ON = {"lock": b"\x40\x06\x2f\x28\x10\x03\x01\x80", "unlock": b"\x40\x06\x2f\x28\x11\x03\x01\x80",
          "buzzer": b"\x40\x06\x2f\x28\x4a\x03\x01\x80", "horn": b"\x40\x06\x2f\x28\x02\x03\x01\x80"}
UDS_OFF = {"lock": b"\x40\x05\x2f\x28\x10\x00\x80\x00", "unlock": b"\x40\x05\x2f\x28\x11\x00\x80\x00",
           "buzzer": b"\x40\x05\x2f\x28\x4a\x00\x80\x00", "horn": b"\x40\x05\x2f\x28\x02\x00\x80\x00"}
SOUNDS = ("buzzer", "horn", "none")
# the wipers' outputs (DID low byte): one wipe each
WIPERS = {"front": 0x62, "fast": 0x63, "rear": 0x67}
for _name, _did in WIPERS.items():
  UDS_ON["wipe " + _name] = bytes([0x40, 0x06, 0x2F, 0x28, _did, 0x03, 0x01, 0x80])
  UDS_OFF["wipe " + _name] = bytes([0x40, 0x05, 0x2F, 0x28, _did, 0x00, 0x80, 0x00])
WIPE_ON, WIPE_OFF, WIPE_DEFAULT = 10, 40, 50   # frames: 0.3 s on (the module acts about every 0.1 s)
WIPE_HOLD = (30, 1000)                          # frames the output may be held: 0.3 - 10 s
# controller frames (100 Hz) after the request: the door output, then the answer-back - one beep for lock, two for
# unlock (buzzer 0.15 s each, horn a 0.08 s chirp) - then the door goes back to the module and the session ends
STEP_ON, STEP_OFF, STEP_DEFAULT = 10, 110, 120
NO_ANSWER_FRAMES = 30   # 0.3 s without the module's reply to "on": answered as sent but unconfirmed
BEEPS = {"buzzer": ((20, 35), (50, 65)), "horn": ((20, 28), (45, 53)), "none": ()}
# StarLock can set its own pattern per lock / unlock (see parse_pattern); it starts at the same frame as the default
BEEP_START = 20
PATTERN_LIMITS = {"n": (1, 5), "on": (3, 100), "gap": (5, 100)}
UDS_TESTER_PRESENT = b"\x40\x02\x3e\x00\x00\x00\x00\x00"
KEEPALIVE = 150

# real lock state (4th-gen Sienna Main Body, UDS 22 10xx): DID low byte -> door
LOCK_DIDS = {0x1A: "driver", 0x19: "passenger", 0x1B: "slide_1", 0x1C: "slide_2", 0x1E: "back"}
READ_EVERY = 200        # frames between bursts (2 s)
READ_LISTEN = 30        # frames after a burst's last request that card keeps handing over 0x758 replies
READ_AFTER_DOOR = 50    # a lock / unlock just ended: read 0.5 s later
READ_MISSES = 3         # bursts without an answer before that door shows unknown
READ_SETTLE = 5         # a lock / unlock asked right after a read waits this many frames for the reply to clear


def read_request(did):
  return bytes([0x40, 0x03, 0x22, 0x10, did, 0x00, 0x00, 0x00])


def parse_pattern(text):
  """StarLock's own horn pattern, "2x8x17": beeps x frames on x frames between (100 Hz); None if malformed or out of
  range. 1-5 beeps of 0.03-1 s, 0.05-1 s apart."""
  try:
    n, on, gap = (int(v) for v in text.split("x"))
  except ValueError:
    return None
  if not (PATTERN_LIMITS["n"][0] <= n <= PATTERN_LIMITS["n"][1] and PATTERN_LIMITS["on"][0] <= on <= PATTERN_LIMITS["on"][1]
          and PATTERN_LIMITS["gap"][0] <= gap <= PATTERN_LIMITS["gap"][1]):
    return None
  return n, on, gap


def schedule(cmd, sound, pattern=None):
  """{frame: (action, output)} for one request; action "on" / "off" / "ext" / "tp" / "default". One output per frame:
  anything landing on a taken frame moves to the next free one. A long horn pattern gets a tester present every 1.5 s
  so the module keeps the session."""
  if sound == "none":
    beeps = ()
  elif pattern is None:
    beeps = BEEPS[sound][:1 if cmd == "lock" else 2]
  else:
    n, on, gap = pattern
    beeps = tuple((BEEP_START + i * (on + gap), BEEP_START + i * (on + gap) + on) for i in range(n))
  events = [(0, "ext", None), (STEP_ON, "on", cmd), (STEP_OFF, "off", cmd)]
  for on, off in beeps:
    events += [(on, "on", sound), (off, "off", sound)]
  plan = {}

  def put(frame, action, out):
    while frame in plan:
      frame += 1
    plan[frame] = (action, out)

  for frame, action, out in sorted(events, key=lambda e: e[0]):
    put(frame, action, out)
  for frame in range(KEEPALIVE, max(plan), KEEPALIVE):
    put(frame, "tp", None)
  put(max(STEP_DEFAULT, max(plan) + 10), "default", None)
  return plan


def wipe_schedule(cmd, hold=WIPE_OFF - WIPE_ON):
  """{frame: (action, output)} for one wipe, or the wipers held on for `hold` frames (tester present every 1.5 s)."""
  off = WIPE_ON + hold
  plan = {0: ("ext", None), WIPE_ON: ("on", cmd), off: ("off", cmd), off + WIPE_DEFAULT - WIPE_OFF: ("default", None)}
  for frame in range(KEEPALIVE, off, KEEPALIVE):
    plan.setdefault(frame, ("tp", None))
  return plan


def parse_wipe(text):
  """("wipe fast", hold frames) from "wipe fast" / "wipe fast 3" (seconds held), or None if malformed."""
  parts = text.split(" ")
  if len(parts) not in (2, 3) or parts[0] != "wipe" or parts[1] not in WIPERS:
    return None
  hold = WIPE_OFF - WIPE_ON
  if len(parts) == 3:
    try:
      hold = round(float(parts[2]) * 100)
    except ValueError:
      return None
    if not WIPE_HOLD[0] <= hold <= WIPE_HOLD[1]:
      return None
  return f"wipe {parts[1]}", hold


class StarViewDoorLocks(DoorLocks):
  def __init__(self, CP=None):
    super().__init__()
    # StarView: "lock" / "unlock" (+ " horn" (default) / " buzzer" / " none", + optional pattern " 2x8x17") asked for
    # from the tablet or phone;
    # manual_result says what happened to it
    self.manual = None
    self.manual_result = ""
    self.manual_source = "door"   # who asked: "door" (the tablet / phone / fob, DOOR_REQUEST) or "auto" (auto wipers)
    self.result_source = "door"   # whose answer manual_result is
    self.pending = None           # a lock / unlock waiting for a wipe to hand back
    self.sequence = None   # while the UDS active test runs: {"cmd", "plan", "n", "held", "aborted", "source"}
    # real lock state (StarLock): only on the 4th-gen Sienna, whose Main Body module answers these
    self.read_locks = CP is not None and CP.carFingerprint == CAR.TOYOTA_SIENNA_4TH_GEN   # found on this car only
    self.locks = {name: None for name in LOCK_DIDS.values()}   # "locked" / "unlocked" / None (unknown)
    self.locks_version = 0     # +1 on every change (card writes the file then)
    self._tick = 0
    self._read_next = 0
    self._read_queue = []
    self._read_until = -1
    self._last_read = -READ_SETTLE
    self._asked = set()
    self._misses = dict.fromkeys(LOCK_DIDS, 0)
    self.stalk = WiperStalk(CP)      # the wiper stalk's position (its frames go to another module, so on their own)
    self._stalk_was = None

  @property
  def listening(self):
    """card hands over the body module's replies (0x758) only while this is true: a lock / unlock running, or 0.3 s
    after a read burst - about a fifth of the time with the reads on, never otherwise."""
    return self.sequence is not None or self._tick <= self._read_until

  def _set_lock(self, name, value):
    if self.locks[name] != value:
      self.locks[name] = value
      self.locks_version += 1

  def _read(self, state):
    """The next read request of the lock state, or None."""
    if not self.read_locks or not state.canValid or state.canTimeout:
      return None
    if not self._read_queue:
      if self._tick < self._read_next:
        return None
      for did in self._asked:          # no answer to the last burst
        self._misses[did] += 1
        if self._misses[did] >= READ_MISSES:
          self._set_lock(LOCK_DIDS[did], None)
      self._asked = set()
      self._read_queue = list(LOCK_DIDS)
      self._read_next = self._tick + READ_EVERY
    did = self._read_queue.pop(0)
    self._asked.add(did)
    self._last_read = self._tick
    self._read_until = self._tick + READ_LISTEN
    return read_request(did)

  @staticmethod
  def _blocker(state):
    if not state.canValid or state.canTimeout:
      return "no car data"
    if state.gearShifter != Gear.park:
      return "not in Park"
    if not (state.standstill and math.isfinite(state.vEgoRaw) and abs(state.vEgoRaw) <= .01):
      return "not stopped"
    if state.gasPressed:
      return "gas pressed"
    if state.vehicleSensorsInvalid:
      return "car sensors not ready"
    return ""

  @staticmethod
  def _wipe_blocker(state):
    return "no car data" if not state.canValid or state.canTimeout else ""

  def response(self, dat: bytes):
    """The Main Body module's reply on 0x758 (card hands these over only while listening): its "done" to the door
    output (6F 28 1x 03) is the answer - the car itself confirming it took the lock / unlock; 62 10xx is a lock state."""
    if len(dat) >= 6 and dat[0] == 0x40 and dat[2] == 0x62 and dat[3] == 0x10 and dat[4] in LOCK_DIDS:
      did = dat[4]
      self._asked.discard(did)
      self._misses[did] = 0
      self._set_lock(LOCK_DIDS[did], {0: "locked", 1: "unlocked"}.get(dat[5]))
      return
    s = self.sequence
    if s is None or s.get("on_at") is None or s.get("answered") or len(dat) < 5 or dat[0] != 0x40:
      return
    did = UDS_ON[s["cmd"]][4]
    if dat[2] == 0x6F and dat[3] == 0x28 and dat[4] == did and (len(dat) < 6 or dat[5] == 0x03):
      s["answered"] = s["final"] = True
      self._answer(f"{s['cmd']}: confirmed", s.get("source", "door"))
    elif dat[2] == 0x7F and dat[3] == 0x2F:
      s["answered"] = s["final"] = True
      self._answer(f"{s['cmd']}: refused by the car (code {dat[4]:02X})", s.get("source", "door"))
      s["aborted"] = s["aborted"] or "refused by the car"

  def _finish(self):
    s, self.sequence = self.sequence, None
    self._read_queue, self._read_next = [], self._tick + READ_AFTER_DOOR   # show the new state as soon as it's there
    if s["aborted"] and not s.get("final"):       # the car's own answer stands; otherwise say why it stopped
      self._answer(f"{s['cmd']}: stopped ({s['aborted']})", s.get("source", "door"))
    return UDS_DEFAULT

  def _answer(self, text, source):
    self.manual_result = text
    self.result_source = source

  def _step(self, why):
    s = self.sequence
    if why and not s["aborted"]:
      s["aborted"] = why
    if s["aborted"]:
      # hand everything back right away, one output per frame (the buzzer / horn first), then leave the session
      if s["held"]:
        out = s["held"].pop()
        return UDS_OFF[out]
      return self._finish()
    n = s["n"]
    s["n"] += 1
    if n < 0:
      return None
    if s.get("on_at") is not None and not s.get("answered") and n - s["on_at"] >= NO_ANSWER_FRAMES:
      s["answered"] = True
      self._answer(f"{s['cmd']}: sent, no answer from the car", s.get("source", "door"))
    action, out = s["plan"].get(n, (None, None))
    if action == "ext":
      return UDS_EXTENDED
    if action == "tp":
      return UDS_TESTER_PRESENT
    if action == "on":
      s["held"].append(out)
      if out == s["cmd"]:
        s["on_at"] = n                          # the answer is the module's reply to this (see response())
      return UDS_ON[out]
    if action == "off":
      s["held"].remove(out)
      return UDS_OFF[out]
    if action == "default":
      return self._finish()
    return None

  def _stalk_moved(self):
    """The driver moved the wiper stalk: an automatic wipe under way hands back at once."""
    now, was = self.stalk.position, self._stalk_was
    if now is None or now == was:
      return
    self._stalk_was = now
    if was is not None and self.sequence is not None and self.sequence.get("wipe") and self.sequence["source"] == "auto":
      self.sequence["aborted"] = self.sequence["aborted"] or "the stalk was moved"

  def update(self, state):
    self._tick += 1
    self._stalk_moved()
    manual, self.manual = self.manual, None
    source, self.manual_source = self.manual_source, "door"
    if manual is None and self.pending is not None and self.sequence is None:
      manual, source, self.pending = self.pending, "door", None      # the lock / unlock a wipe made way for
    if manual is not None and manual.startswith("wipe"):
      wipe = parse_wipe(manual)
      why = ("bad request" if wipe is None else "busy" if self.sequence is not None or self.pending is not None else
             self._wipe_blocker(state))
      if why:
        self._answer(f"{manual}: not sent ({why})", source)
      else:
        wait = max(0, READ_SETTLE - (self._tick - self._last_read))
        self.sequence = {"cmd": wipe[0], "plan": wipe_schedule(*wipe), "n": -wait, "held": [], "aborted": "", "wipe": True,
                         "source": source}
        self._read_queue = []
    elif manual is not None:
      parts = manual.split(" ")
      cmd, sound = parts[0], (parts[1] if len(parts) > 1 else "horn")
      pattern = parse_pattern(parts[2]) if len(parts) == 3 else None
      bad = (cmd not in ("lock", "unlock") or sound not in SOUNDS or len(parts) > 3 or (len(parts) == 3 and pattern is None))
      if not bad and self.sequence is not None and self.sequence.get("wipe") and self.pending is None:
        # a wipe is running: it hands back at once (the motor finishes its wipe), then this lock / unlock runs
        self.sequence["aborted"] = self.sequence["aborted"] or "a door request"
        self.pending = manual
        return self._step("")
      why = ("bad request" if bad else "busy" if self.sequence is not None else self._blocker(state))
      if why:
        self._answer(f"{cmd}: not sent ({why})", source)
      else:
        # right after a read: give the module 50 ms to answer it before the extended session (n counts up to 0)
        wait = max(0, READ_SETTLE - (self._tick - self._last_read))
        self.sequence = {"cmd": cmd, "plan": schedule(cmd, sound, pattern), "n": -wait, "held": [], "aborted": "",
                         "source": source}
        self._read_queue = []
    if self.sequence is not None:
      self.previous_gear = state.gearShifter
      return self._step(self._wipe_blocker(state) if self.sequence.get("wipe") else self._blocker(state))

    command = super().update(state)   # upstream's lock / unlock on gear changes
    return command if command is not None else self._read(state)
