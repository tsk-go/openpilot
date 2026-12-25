"""The wiper stalk's position (starview_stalk.py, fork patch 128): the owner's van's own answers (Dec 24, 2026), read in
two frames through the Toyota controller's update, and what it does to an automatic wipe under way."""
import inspect
from types import SimpleNamespace as NS

import pytest

from opendbc.car.toyota import carcontroller
from opendbc.car.toyota.starview_doors import StarViewDoorLocks
from opendbc.car.toyota.starview_stalk import ADDRESS, EVERY, EVERY_QUIET, GO_ON, MISSES, READ, WiperStalk
from opendbc.car.toyota.values import CAR

OK = NS(canValid=True, canTimeout=False)
# every position of the owner's test, read twice each: (what he did, the 8 data bytes of 22 1001, position, level)
OWNER = [
  ("OFF", "fe80f800fc80fe10", "off", 1), ("1 click", "fe80f800fc40fe10", "int", 1),
  ("2 clicks, level 1", "fe80f800fc20fe10", "lo", 1), ("2 clicks, level 2", "fe80f800fc20fe08", "lo", 2),
  ("2 clicks, level 3", "fe80f800fc20fe04", "lo", 3), ("2 clicks, level 4", "fe80f800fc20fe02", "lo", 4),
  ("3 clicks", "fe80f800fc10fe02", "hi", 4),
]
DATA = {name: data for name, data, _, _ in OWNER}


def sienna():
  return NS(carFingerprint=CAR.TOYOTA_SIENNA_4TH_GEN)


def make(tmp_path, cp=None):
  return WiperStalk(cp or sienna(), off_path=str(tmp_path / "off"))


def frames(data):
  """The sensor's answer as it comes on 0x7BB: 11 bytes, a first frame and one more."""
  whole = bytes.fromhex("621001" + data)
  return bytes([0x10, len(whole)]) + whole[:6], (b"\x21" + whole[6:]).ljust(8, b"\0")


def run(stalk, data, n, state=OK):
  """n controller frames against a sensor that answers `data` (None: nothing) the way ISO-TP does. The frames sent."""
  sent, first, rest = [], None, None
  for i in range(n):
    if first is not None:
      stalk.response(first)
      first = None
    elif rest is not None and rest[1]:
      stalk.response(rest[0])
      rest = None
    for address, dat, bus in stalk.update(state):
      assert (address, bus) == (ADDRESS, 0)
      sent.append((i, bytes(dat)))
      if dat == READ and data is not None:
        first, second = frames(data)
        rest = [second, False]
      elif dat == GO_ON and rest is not None:
        rest[1] = True                      # the sensor holds the second frame until it's told to go on
  return sent


@pytest.mark.parametrize("name,data,position,level", OWNER)
def test_the_owners_positions(tmp_path, name, data, position, level):
  stalk = make(tmp_path)
  run(stalk, data, 2 * EVERY)
  assert (stalk.position, stalk.level) == (position, level), name


def test_the_first_click_counts_when_it_stays_there(tmp_path):
  """OFF -> second click goes past the first one: no Auto for that. Staying there: on the next read."""
  stalk = make(tmp_path)
  run(stalk, DATA["OFF"], EVERY)
  run(stalk, DATA["1 click"], EVERY)
  assert stalk.position == "off"
  run(stalk, DATA["2 clicks, level 1"], EVERY)
  assert stalk.position == "lo"
  run(stalk, DATA["1 click"], EVERY)
  assert stalk.position == "lo"
  run(stalk, DATA["1 click"], EVERY)
  assert stalk.position == "int"
  run(stalk, DATA["OFF"], EVERY)
  assert stalk.position == "off"           # off at once


def test_one_read_and_one_go_on_twice_a_second(tmp_path):
  sent = run(make(tmp_path), DATA["OFF"], 10 * EVERY)
  assert [d for _, d in sent] == [READ, GO_ON] * 10
  reads = [i for i, d in sent if d == READ]
  assert {b - a for a, b in zip(reads, reads[1:], strict=False)} == {EVERY}


def test_only_its_own_answer_moves_it(tmp_path):
  stalk = make(tmp_path)
  run(stalk, DATA["OFF"], EVERY)
  version = stalk.version
  first, second = frames(DATA["3 clicks"])
  stalk.response(second)                              # not asked for
  stalk.update(OK)
  for wrong in (b"\x03\x7f\x22\x31\x00\x00\x00\x00", b"\x10\x0b\x62\x10\x02\xfe\x80\xf8", b"\x10\x0a" + first[2:], b"", b"\x21",
                second, first[:5]):
    stalk.response(wrong)
  assert stalk.version == version and stalk.position == "off"
  stalk.response(first)
  stalk.response(b"\x21\x00\x00\x10\xfe\x10\x00\x00")   # a sensor without these positions
  assert stalk.position == "off"


def test_a_sensor_that_stops_answering_is_unknown_and_asked_less(tmp_path):
  stalk = make(tmp_path)
  run(stalk, DATA["2 clicks, level 1"], EVERY)
  assert stalk.position == "lo"
  sent = run(stalk, None, MISSES * EVERY)
  assert stalk.position == "lo" and len(sent) == MISSES
  sent = run(stalk, None, 5 * EVERY_QUIET)
  assert stalk.position is None and stalk.level is None and len(sent) <= 6
  assert run(stalk, DATA["OFF"], EVERY_QUIET + EVERY) and stalk.position == "off"      # back when it answers again
  assert len(run(stalk, DATA["OFF"], 10 * EVERY)) == 20


def test_nothing_without_car_data_on_other_cars_or_switched_off(tmp_path):
  for bad in (NS(canValid=False, canTimeout=False), NS(canValid=True, canTimeout=True)):
    assert run(make(tmp_path), DATA["OFF"], 200, bad) == []
  for car in (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_SIENNA, CAR.TOYOTA_COROLLA_TSS2):
    assert run(make(tmp_path, NS(carFingerprint=car)), DATA["OFF"], 200) == []
  assert WiperStalk().update(OK) == []
  (tmp_path / "off").write_text("")
  assert run(make(tmp_path), DATA["OFF"], 200) == []


def test_the_controller_sends_it():
  """The hook in upstream's carcontroller.py, right after the doors'."""
  source = inspect.getsource(carcontroller.CarController.update)
  assert "can_sends.extend(self.door_locks.stalk.update(CS.out))  # fork" in source
  assert source.index("self.door_locks.update(CS.out)") < source.index("self.door_locks.stalk.update(CS.out)")
  assert StarViewDoorLocks(sienna()).stalk.enabled and not StarViewDoorLocks().stalk.enabled


@pytest.mark.parametrize("source,ends", [("auto", True), ("door", False)])
def test_moving_the_stalk_ends_an_automatic_wipe(source, ends):
  """The comma holds LO for 10 s in Auto; he turns the stalk OFF: back to the module at once, the session closed. A wipe
  he tapped on the tablet runs on."""
  locks = StarViewDoorLocks(sienna())
  locks.read_locks = False
  state = NS(canValid=True, canTimeout=False, gearShifter=None)
  locks.stalk.position = "int"
  locks.update(state)
  locks.manual, locks.manual_source = "wipe front 10", source
  sent = [locks.update(state) for _ in range(300)]
  assert b"\x40\x06\x2f\x28\x62\x03\x01\x80" in sent and locks.sequence is not None
  locks.stalk.position = None                       # a missed answer isn't a move
  assert locks.update(state) in (None, b"\x40\x02\x3e\x00\x00\x00\x00\x00") and not locks.sequence["aborted"]
  locks.stalk.position = "int"
  locks.update(state)
  assert not locks.sequence["aborted"]
  locks.stalk.position = "off"
  after = [locks.update(state) for _ in range(3)]
  if ends:
    assert after == [b"\x40\x05\x2f\x28\x62\x00\x80\x00", b"\x40\x02\x10\x01\x00\x00\x00\x00", None] and locks.sequence is None
  else:
    assert locks.sequence is not None and not locks.sequence["aborted"]
