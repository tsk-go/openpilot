"""StarView's lock / unlock and lock-state reads on the actual Toyota controller (starview_doors.py, fork patches
46-49 and 53). Moved here from the end of upstream's test_door_locks.py so upstream's file stays as it is."""

import pytest

from opendbc.car import structs
from opendbc.car.toyota.starview_doors import (LOCK_DIDS, READ_EVERY, UDS_DEFAULT, UDS_EXTENDED, UDS_OFF, UDS_ON,
                                               UDS_TESTER_PRESENT, StarViewDoorLocks, read_request)
from opendbc.car.toyota.tests.test_auto_hold import setup_hold, step_hold
from opendbc.car.toyota.values import CAR

Gear = structs.CarState.GearShifter


def test_the_controller_makes_ours():
  _, controller, _, _ = setup_hold(enabled=False)
  assert type(controller.door_locks) is StarViewDoorLocks


def door_frames(controller, command, state, frames):
  """{frame index: payload} of everything sent to 0x750 over [frames] controller steps (radar tester present aside)"""
  out = {}
  for i in range(frames):
    for f in step_hold(controller, command, state):
      if f[0] == 0x750 and f[1][0] == 0x40:
        out[i] = f[1]
  return out


def test_tablet_lock_runs_the_uds_active_test_in_park():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "lock buzzer"
  assert door_frames(controller, command, state, 140) == {0: UDS_EXTENDED, 10: UDS_ON["lock"], 20: UDS_ON["buzzer"],
                                                          35: UDS_OFF["buzzer"], 110: UDS_OFF["lock"], 120: UDS_DEFAULT}
  assert controller.door_locks.manual_result == "lock: sent, no answer from the car"   # nobody replied in this test
  controller.door_locks.manual = "unlock buzzer"
  assert door_frames(controller, command, state, 140) == {0: UDS_EXTENDED, 10: UDS_ON["unlock"], 20: UDS_ON["buzzer"],
                                                          35: UDS_OFF["buzzer"], 50: UDS_ON["buzzer"], 65: UDS_OFF["buzzer"],
                                                          110: UDS_OFF["unlock"], 120: UDS_DEFAULT}


def test_tablet_lock_hands_back_at_once_when_the_car_leaves_park():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "lock"
  first = door_frames(controller, command, state, 50)
  assert first == {0: UDS_EXTENDED, 10: UDS_ON["lock"], 20: UDS_ON["horn"], 28: UDS_OFF["horn"]}
  state.out.gearShifter = Gear.drive
  rest = door_frames(controller, command, state, 30)
  assert rest == {0: UDS_OFF["lock"], 1: UDS_DEFAULT}
  assert controller.door_locks.manual_result == "lock: stopped (not in Park)"


@pytest.mark.parametrize('fault, why', [('drive', 'not in Park'), ('moving', 'not stopped'), ('gas', 'gas pressed')])
def test_tablet_request_is_refused_out_of_park_moving_or_on_gas(fault, why):
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  if fault == 'drive':
    state.out.gearShifter = Gear.drive
  elif fault == 'moving':
    state.out.standstill, state.out.vEgoRaw = False, 1.0
  else:
    state.out.gasPressed = True
  controller.door_locks.manual = "lock"
  assert door_frames(controller, command, state, 20) == {}
  assert controller.door_locks.manual_result == f"lock: not sent ({why})"


def test_answer_is_the_cars_own_confirmation():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "unlock"
  door_frames(controller, command, state, 11)        # extended session, then unlock on at frame 10
  assert controller.door_locks.manual_result == ""   # nothing until the car answers
  controller.door_locks.response(b"\x40\x05\x6f\x28\x10\x03\x01\x00")   # a reply to lock, not this unlock
  controller.door_locks.response(b"\x40\x05\x6f\x28\x02\x03\x01\x00")   # the horn's reply
  assert controller.door_locks.manual_result == ""
  controller.door_locks.response(b"\x40\x05\x6f\x28\x11\x03\x01\x00")   # the body module: unlock done
  assert controller.door_locks.manual_result == "unlock: confirmed"
  assert controller.door_locks.sequence is not None  # the hand-back still follows
  door_frames(controller, command, state, 130)
  assert controller.door_locks.manual_result == "unlock: confirmed"


def test_car_refusing_is_reported_and_handed_back():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "lock none"
  door_frames(controller, command, state, 11)
  controller.door_locks.response(b"\x40\x03\x7f\x2f\x22\x00\x00\x00")   # conditions not correct
  assert controller.door_locks.manual_result == "lock: refused by the car (code 22)"
  assert door_frames(controller, command, state, 5) == {0: UDS_OFF["lock"], 1: UDS_DEFAULT}



@pytest.mark.parametrize('request_, expect', [
  ("lock horn", {20: "horn", 28: "horn"}),
  ("unlock horn", {20: "horn", 28: "horn", 45: "horn", 53: "horn"}),
  ("lock none", {}),
  ("unlock none", {}),
])
def test_sound_choice(request_, expect):
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = request_
  frames = door_frames(controller, command, state, 140)
  sound = {n: f for n, f in frames.items() if n not in (0, 10, 110, 120)}
  assert {n: ("horn" if f in (UDS_ON["horn"], UDS_OFF["horn"]) else f) for n, f in sound.items()} == expect
  assert all(f != UDS_ON["buzzer"] for f in frames.values())


def test_leaving_park_mid_beep_silences_first_then_hands_back():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "unlock"
  assert door_frames(controller, command, state, 25)[20] == UDS_ON["horn"]        # the horn is on now
  state.out.gearShifter = Gear.reverse
  assert door_frames(controller, command, state, 5) == {0: UDS_OFF["horn"], 1: UDS_OFF["unlock"], 2: UDS_DEFAULT}
  assert controller.door_locks.manual_result == "unlock: stopped (not in Park)"


def test_bad_sound_is_refused():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "lock siren"
  assert door_frames(controller, command, state, 20) == {}
  assert controller.door_locks.manual_result == "lock: not sent (bad request)"


def test_starlock_horn_pattern():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "unlock horn 3x15x30"     # three 0.15 s beeps, 0.3 s apart
  frames = door_frames(controller, command, state, 200)
  horn = {n: f == UDS_ON["horn"] for n, f in frames.items() if f in (UDS_ON["horn"], UDS_OFF["horn"])}
  assert horn == {20: True, 35: False, 65: True, 80: False, 111: True, 125: False}   # 110 is the unlock's hand-back
  assert frames[110] == UDS_OFF["unlock"] and frames[135] == UDS_DEFAULT
  # a long pattern keeps the session alive and ends 0.1 s after the last beep
  controller.door_locks.manual = "lock horn 5x100x100"
  frames = door_frames(controller, command, state, 1000)
  assert frames[150] == UDS_TESTER_PRESENT and frames[900] == UDS_TESTER_PRESENT
  assert max(frames) == 930 and frames[930] == UDS_DEFAULT
  assert sum(f == UDS_ON["horn"] for f in frames.values()) == 5


@pytest.mark.parametrize('request_', ["lock horn 6x15x30", "lock horn 2x2x30", "lock horn 2x15x200", "lock horn 2x15",
                                      "lock horn 2x15x30 extra", "lock horn axbxc"])
def test_bad_horn_pattern_is_refused(request_):
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = request_
  assert door_frames(controller, command, state, 20) == {}
  assert controller.door_locks.manual_result == "lock: not sent (bad request)"


def test_pattern_with_silent_is_silent():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "lock none 3x15x30"
  assert set(door_frames(controller, command, state, 140)) == {0, 10, 110, 120}



def reads(frames):
  return {n: f[4] for n, f in frames.items() if f[:4] == b"\x40\x03\x22\x10"}


def sienna():
  """the reads are switched on for the 4th-gen Sienna (checked below); its SecOC controller needs live car data, so the
  steps run on a Corolla with them switched on"""
  _, controller, command, state = setup_hold(enabled=False)
  controller.door_locks.read_locks = True
  return controller, command, state


def test_reads_are_switched_on_for_the_sienna_only():
  from opendbc.car.toyota.carcontroller import CarController
  from opendbc.car.toyota.interface import CarInterface
  from opendbc.car.toyota.values import DBC
  for car, on in ((CAR.TOYOTA_SIENNA_4TH_GEN, True), (CAR.TOYOTA_SIENNA, False), (CAR.TOYOTA_COROLLA_TSS2, False)):
    cp = CarInterface.get_params(car, {0: {}, 1: {}, 2: {}}, [], False, False, False)
    assert CarController(DBC[car], cp).door_locks.read_locks is on


def test_lock_state_reads_only_when_switched_on():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  assert reads(door_frames(controller, command, state, 3 * READ_EVERY)) == {}
  assert not controller.door_locks.listening
  controller, command, state = sienna()
  state.out.gearShifter = Gear.park
  frames = door_frames(controller, command, state, READ_EVERY + 10)
  assert reads(frames) == {0: 0x1A, 1: 0x19, 2: 0x1B, 3: 0x1C, 4: 0x1E, 200: 0x1A, 201: 0x19, 202: 0x1B, 203: 0x1C, 204: 0x1E}
  assert set(frames.values()) == {read_request(d) for d in LOCK_DIDS}      # nothing else goes to the body module


def test_lock_state_from_the_replies():
  controller, command, state = sienna()
  state.out.gearShifter = Gear.drive          # read while driving too (read-only)
  dl = controller.door_locks
  door_frames(controller, command, state, 6)
  assert dl.listening and dl.locks_version == 0
  for did, v in ((0x1A, 1), (0x19, 0), (0x1B, 0), (0x1C, 0), (0x1E, 0)):
    dl.response(bytes([0x40, 0x04, 0x62, 0x10, did, v, 0, 0]))
  assert dl.locks == {"driver": "unlocked", "passenger": "locked", "slide_1": "locked", "slide_2": "locked", "back": "locked"}
  v = dl.locks_version
  dl.response(bytes([0x40, 0x04, 0x62, 0x10, 0x1A, 1, 0, 0]))   # same again: no change
  assert dl.locks_version == v
  door_frames(controller, command, state, 40)
  assert not dl.listening                                          # 0.3 s after the burst: card stops scanning


def test_a_door_that_stops_answering_shows_unknown():
  controller, command, state = sienna()
  state.out.gearShifter = Gear.park
  dl = controller.door_locks
  door_frames(controller, command, state, 6)
  dl.response(bytes([0x40, 0x04, 0x62, 0x10, 0x1E, 0, 0, 0]))
  assert dl.locks["back"] == "locked"
  door_frames(controller, command, state, 3 * READ_EVERY)    # silent in the next two bursts: still the last answer
  assert dl.locks["back"] == "locked"
  door_frames(controller, command, state, READ_EVERY)        # and the third
  assert dl.locks["back"] is None


def test_no_reads_during_a_lock_and_one_right_after():
  controller, command, state = sienna()
  state.out.gearShifter = Gear.park
  door_frames(controller, command, state, 2)            # mid-burst: the last read went out on this step
  controller.door_locks.manual = "lock none"
  frames = door_frames(controller, command, state, 190)
  # the extended session waits 50 ms after that read (its reply), then the usual sequence
  assert min(frames) == 4 and frames[4] == UDS_EXTENDED and frames[124] == UDS_DEFAULT
  assert reads({n: f for n, f in frames.items() if n <= 124}) == {}
  assert reads(frames) == {174: 0x1A, 175: 0x19, 176: 0x1B, 177: 0x1C, 178: 0x1E}   # 0.5 s after the session ends


# ---- the wipers (fork patch 97): one wipe per request, in Park or driving ----

@pytest.mark.parametrize('which, did', [("front", 0x62), ("fast", 0x63), ("rear", 0x67)])
def test_one_wipe_in_park_and_driving(which, did):
  _, controller, command, state = setup_hold(enabled=False)
  cmd = f"wipe {which}"
  assert UDS_ON[cmd] == bytes([0x40, 0x06, 0x2F, 0x28, did, 0x03, 0x01, 0x80])
  assert UDS_OFF[cmd] == bytes([0x40, 0x05, 0x2F, 0x28, did, 0x00, 0x80, 0x00])
  for gear, moving in ((Gear.park, False), (Gear.drive, True)):
    state.out.gearShifter = gear
    state.out.standstill, state.out.vEgoRaw, state.out.gasPressed = (False, 25., True) if moving else (True, 0., False)
    step_hold(controller, command, state)
    controller.door_locks.manual = cmd
    assert door_frames(controller, command, state, 60) == {0: UDS_EXTENDED, 10: UDS_ON[cmd], 40: UDS_OFF[cmd],
                                                           50: UDS_DEFAULT}
    assert controller.door_locks.manual_result == f"{cmd}: sent, no answer from the car"


def test_a_wipe_is_confirmed_or_refused_by_the_car():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter, state.out.standstill, state.out.vEgoRaw = Gear.drive, False, 20.
  step_hold(controller, command, state)
  controller.door_locks.manual = "wipe rear"
  door_frames(controller, command, state, 11)
  controller.door_locks.response(b"\x40\x05\x6f\x28\x62\x03\x01\x00")   # the front wiper's reply: not this one
  assert controller.door_locks.manual_result == ""
  controller.door_locks.response(b"\x40\x05\x6f\x28\x67\x03\x01\x00")
  assert controller.door_locks.manual_result == "wipe rear: confirmed"
  assert door_frames(controller, command, state, 60) == {29: UDS_OFF["wipe rear"], 39: UDS_DEFAULT}
  controller.door_locks.manual = "wipe front"
  door_frames(controller, command, state, 11)
  controller.door_locks.response(b"\x40\x03\x7f\x2f\x22\x00\x00\x00")
  assert controller.door_locks.manual_result == "wipe front: refused by the car (code 22)"
  assert door_frames(controller, command, state, 5) == {0: UDS_OFF["wipe front"], 1: UDS_DEFAULT}


def test_a_wipe_needs_car_data_and_waits_for_nothing_else():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  controller.door_locks.manual = "lock none"
  door_frames(controller, command, state, 5)
  controller.door_locks.manual = "wipe front"
  door_frames(controller, command, state, 1)
  assert controller.door_locks.manual_result == "wipe front: not sent (busy)"
  door_frames(controller, command, state, 130)
  for bad in ("wipe", "wipe side", "wipe front hi", "wiper front", "wipe fast 0.1", "wipe fast 11", "wipe rear 2 2"):
    controller.door_locks.manual = bad
    assert door_frames(controller, command, state, 20) == {}
    assert controller.door_locks.manual_result.endswith("not sent (bad request)")
  state.out.canValid = False
  controller.door_locks.manual = "wipe front"
  assert door_frames(controller, command, state, 20) == {}
  assert controller.door_locks.manual_result == "wipe front: not sent (no car data)"


def test_the_reads_pause_for_a_wipe():
  controller, command, state = sienna()
  state.out.gearShifter, state.out.standstill, state.out.vEgoRaw = Gear.drive, False, 15.
  door_frames(controller, command, state, 2)
  controller.door_locks.manual = "wipe fast"
  frames = door_frames(controller, command, state, 120)
  assert frames[4] == UDS_EXTENDED and frames[54] == UDS_DEFAULT
  assert reads({n: f for n, f in frames.items() if n <= 54}) == {}
  assert reads(frames) == {104: 0x1A, 105: 0x19, 106: 0x1B, 107: 0x1C, 108: 0x1E}


def test_held_wipers_keep_going_with_tester_present():
  """"wipe fast 3": Hi held 3 s (one Hi wipe alone looks like a Lo one), the session kept with tester present."""
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter, state.out.standstill, state.out.vEgoRaw = Gear.drive, False, 25.
  step_hold(controller, command, state)
  controller.door_locks.manual = "wipe fast 3"
  assert door_frames(controller, command, state, 330) == {0: UDS_EXTENDED, 10: UDS_ON["wipe fast"], 150: UDS_TESTER_PRESENT,
                                                          300: UDS_TESTER_PRESENT, 310: UDS_OFF["wipe fast"],
                                                          320: UDS_DEFAULT}
  controller.door_locks.manual = "wipe rear 0.5"
  assert door_frames(controller, command, state, 80) == {0: UDS_EXTENDED, 10: UDS_ON["wipe rear"], 60: UDS_OFF["wipe rear"],
                                                         70: UDS_DEFAULT}
  controller.door_locks.manual = "wipe front 10"
  frames = door_frames(controller, command, state, 1030)
  assert frames[1010] == UDS_OFF["wipe front"] and frames[1020] == UDS_DEFAULT
  assert [n for n, f in frames.items() if f == UDS_TESTER_PRESENT] == list(range(150, 1010, 150))


def test_a_door_request_takes_over_from_a_running_wipe():
  """patch 99: auto wipers hold Lo / Hi for up to 10 s at a time - a lock / unlock asked meanwhile doesn't get "busy":
  the wipe hands back at once (the motor finishes its wipe) and the door runs right after. Answers go to who asked."""
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  locks = controller.door_locks
  locks.manual, locks.manual_source = "wipe front 10", "auto"
  assert door_frames(controller, command, state, 100) == {0: UDS_EXTENDED, 10: UDS_ON["wipe front"]}
  locks.manual = "lock none"
  assert door_frames(controller, command, state, 2) == {0: UDS_OFF["wipe front"], 1: UDS_DEFAULT}
  assert (locks.manual_result, locks.result_source) == ("wipe front: stopped (a door request)", "auto")
  locks.manual_result = ""
  door = door_frames(controller, command, state, 140)
  assert door == {0: UDS_EXTENDED, 10: UDS_ON["lock"], 110: UDS_OFF["lock"], 120: UDS_DEFAULT}
  assert (locks.manual_result, locks.result_source) == ("lock: sent, no answer from the car", "door")


def test_a_wipe_waits_for_a_door_and_the_wipers_answers_are_theirs():
  _, controller, command, state = setup_hold(enabled=False)
  state.out.gearShifter = Gear.park
  step_hold(controller, command, state)
  locks = controller.door_locks
  locks.manual = "unlock none"
  door_frames(controller, command, state, 5)
  locks.manual, locks.manual_source = "wipe front", "auto"
  door_frames(controller, command, state, 1)
  assert (locks.manual_result, locks.result_source) == ("wipe front: not sent (busy)", "auto")
  door_frames(controller, command, state, 130)
  assert locks.result_source == "door"                   # the unlock's own answer
  locks.manual = "wipe rear"                             # the tablet's own wipe: its answer goes to the tablet
  door_frames(controller, command, state, 60)
  assert (locks.manual_result, locks.result_source) == ("wipe rear: sent, no answer from the car", "door")
