"""The wiper stalk's position on the 4th-gen Sienna, for StarView's automatic wipers (fork patch 128, CLAUDE.md "Fork
history" 73): the owner turns the stalk to its first click and Auto comes on, without touching the tablet.

The stalk isn't on any bus the comma hears. The steering angle sensor in the column (0x7B3) reads it and answers UDS
22 1001 with it (found on the owner's van Dec 24, 2026, every position twice). The 8 data bytes, in pairs of "which bits
this car has" and the bits:
  FE 80  F8 00  FC pp  FE ll
  pp  80 OFF, 40 first click, 20 second, 10 third (one at a time; Toyota's list for this sensor on other cars names
      them OFF, INT, LO, HI, then MIST and the washer: 08 and 04, not tried)
  ll  10 / 08 / 04 / 02 the ring's four levels
The answer is 11 bytes, so it comes in two frames: the first, then - after our "go on" (30 00 00) - the second, which
holds the stalk. Panda safety lets exactly these two frames through to 0x7B3 (modes/toyota_starview.h): a read, nothing
is ever set. The first click counts once two reads in a row say so: the stalk passes it on its way to the others. Twice
a second; every 10 s once the sensor stops answering. Off: /data/starview/no_wiper_stalk (read at start).

carcontroller.py sends update()'s frame, card's car_doors.py hands the replies (0x7BB) over while `listening` and
writes the position for auto_wipers.py on every change.
"""
import os

from opendbc.car import CanData
from opendbc.car.toyota.values import CAR

ADDRESS, REPLY_ADDRESS = 0x7B3, 0x7BB
READ = b"\x03\x22\x10\x01\x00\x00\x00\x00"
GO_ON = b"\x30\x00\x00\x00\x00\x00\x00\x00"      # flow control: send the rest, no pauses
FIRST = b"\x10\x0b\x62\x10\x01"
POSITIONS = {0x80: "off", 0x40: "int", 0x20: "lo", 0x10: "hi"}
LEVELS = {0x10: 1, 0x08: 2, 0x04: 3, 0x02: 4}
EVERY = 50            # frames (100 Hz) between reads
EVERY_QUIET = 1000    # once it has stopped answering
LISTEN = 30           # frames after a read that card hands the replies over
MISSES = 4            # reads without an answer (2 s) before the position is unknown
OFF_PATH = "/data/starview/no_wiper_stalk"


class WiperStalk:
  def __init__(self, CP=None, off_path=OFF_PATH):
    self.enabled = (CP is not None and CP.carFingerprint == CAR.TOYOTA_SIENNA_4TH_GEN and   # found on this car only
                    not os.path.exists(off_path))
    self.position = None    # "off" / "int" / "lo" / "hi", None = not known
    self.level = None       # the ring: 1 - 4
    self.version = 0        # +1 on every change (card writes the file then)
    self._tick = 0
    self._next = 0
    self._asked = False
    self._first = False     # the first frame of the answer is in
    self._go_on = False
    self._until = -1
    self._misses = 0
    self._passing = False   # one read said "first click": the next one says whether it stays there

  @property
  def listening(self):
    return self._tick <= self._until

  def _set(self, position, level):
    if (position, level) != (self.position, self.level):
      self.position, self.level = position, level
      self.version += 1

  def response(self, dat: bytes):
    """A frame on 0x7BB. Anything that isn't exactly this answer is ignored."""
    if not self._asked:
      return
    if len(dat) == 8 and dat[:5] == FIRST:
      self._first = self._go_on = True
    elif self._first and len(dat) >= 6 and dat[0] == 0x21:
      self._asked = self._first = False
      self._misses = 0
      if dat[2] & 0xF0 == 0xF0:                    # this car has the four positions
        position, level = POSITIONS.get(dat[3] & 0xF0), LEVELS.get(dat[5] & 0x1E)
        if position == "int" and self.position != "int" and not self._passing:
          self._passing = True
          return
        self._passing = False
        self._set(position, level)

  def update(self, state) -> list:
    """The frames to send this controller frame: the read, the go-on after the answer's first frame, or nothing."""
    self._tick += 1
    if not self.enabled or not state.canValid or state.canTimeout:
      return []
    if self._go_on:
      self._go_on = False
      return [CanData(ADDRESS, GO_ON, 0)]
    if self._tick < self._next:
      return []
    if self._asked:                                # the last one got no (whole) answer
      self._misses += 1
      if self._misses >= MISSES:
        self._set(None, None)
    self._asked, self._first = True, False
    self._next = self._tick + (EVERY if self._misses < MISSES else EVERY_QUIET)
    self._until = self._tick + LISTEN
    return [CanData(ADDRESS, READ, 0)]
