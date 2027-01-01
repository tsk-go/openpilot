"""Follow StarPilot's prompts (patch 144): upstream's own turn_cue decides what is asked, a small van answers."""
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.starpilot.navigation import intent
from openpilot.starpilot.navigation.wire import VERSION
from openpilot.starpilot.system.starview import route_prompts as rp

OPENPILOT = Path(__file__).resolve().parents[4]
ALL = {"auto_drive": True, "turn_initiation": True, "divided": True}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
  monkeypatch.setattr(intent, "_declined", [None])
  monkeypatch.setattr(intent, "_lane_seen", [None, 0])
  monkeypatch.setattr(intent, "_cue_override", intent.RouteOverride())
  monkeypatch.setattr(intent, "route_capable", lambda cp: True)
  monkeypatch.setattr("openpilot.starpilot.navigation.lane_change.marked_lane", lambda model, direction, width: model.marked)


class Van:
  """A route with one step ahead, and a van on it."""
  def __init__(self, kind="turn", modifier="left", distance=200., v=10., **settings):
    self.p = rp.Prompts(NS(brand="toyota"), nudge=NS(torque=lambda: 60.))
    self.now, self.settings = 100., ALL | settings
    self.step_ = NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=distance, text="step one", remainingDistanceMeters=0.)
    self.cs = NS(canValid=True, canTimeout=False, gearShifter="drive", vEgo=v, standstill=False, leftBlinker=False, rightBlinker=False,
                 leftBlindspot=False, rightBlindspot=False, gasPressed=False, brakePressed=False, steeringPressed=False,
                 steeringDisengage=False, steeringTorque=0., steeringAngleDeg=0.)
    self.cc = NS(latActive=True, longActive=True)
    self.model = NS(marked=True, meta=NS(laneChangeState="off"))
    self.nav = NS(version=VERSION, enabled=True, controlValid=True, status="guiding", sessionId="route", revision="one",
                  instruction=self.step_, nextManeuver=self.step_, startedMonoTime=int(50e9))
    self.lamp = True              # the relay box works the lamps
    self.road = NS(navigationBranches=[])

  def look(self, **changes):
    for name, value in changes.items():
      setattr(self.cs, name, value)
    self.now += rp.PERIOD_S
    if self.cs.vEgo:
      self.step_.distanceMeters -= self.cs.vEgo * rp.PERIOD_S * getattr(self, "way", 1)
    ns = int(self.now * 1e9)
    self.nav.frameMonoTime = self.nav.locationMonoTime = ns
    sm = rp.Newest()
    for name, message in {"carState": self.cs, "carControl": self.cc, "modelV2": self.model,
                          "deviceState": NS(started=True, startedMonoTime=int(50e9)), "mapdOut": self.road, "starpilotNavigation": NS(navigation=self.nav)}.items():
      sm.put(name, NS(logMonoTime=ns, valid=True, **{name: message}), self.now)
    self.p.step(sm.look(self.now), self.now, **self.settings)
    if self.lamp:
      self.cs.leftBlinker, self.cs.rightBlinker = self.p.side == "left", self.p.side == "right"
    return self.p.kind, self.p.side

  def go(self, seconds, **changes):
    for _ in range(round(seconds / rp.PERIOD_S)):
      self.look(**changes)
    return self.p.kind, self.p.side

  def nudge(self, side, seconds=.3):
    self.go(seconds, steeringTorque=150. * (1 if side == "left" else -1), steeringPressed=True)
    return self.go(.1, steeringTorque=0., steeringPressed=False)


def exit_ahead(**kw):
  return Van("off ramp", "right", 1200., 27., **kw)


# ---- lanes

def test_a_lane_prompt_waits_for_the_nudge():
  van = exit_ahead()
  assert van.go(5.) == ("", "") and van.p.view["k"] == "lane" and van.p.view["s"] == "right" and van.p.view["st"] == "ask"
  assert van.nudge("left") == ("", "")                            # the wrong way
  van.go(.5)
  assert van.nudge("right") == ("lane", "right") and van.p.view["st"] == "on"


def test_the_blinker_goes_off_when_the_change_is_over():
  van = exit_ahead()
  van.go(1.)
  van.nudge("right")
  van.model.meta.laneChangeState = "preLaneChange"
  assert van.go(1.) == ("lane", "right")
  van.model.meta.laneChangeState = "laneChangeStarting"
  assert van.go(3.) == ("lane", "right")
  van.model.meta.laneChangeState = "laneChangeFinishing"
  assert van.go(1.) == ("lane", "right")
  van.model.meta.laneChangeState = "preLaneChange"
  assert van.look() == ("", "")
  van.model.meta.laneChangeState = "off"
  van.go(1.)
  assert van.nudge("right") == ("", "")                           # the same push a moment later isn't a second lane
  van.go(2.)
  assert van.p.view["st"] == "ask" and van.nudge("right") == ("lane", "right")


def test_a_hand_already_on_the_wheel_is_no_answer():
  van = exit_ahead()
  van.cs.steeringTorque, van.cs.steeringPressed = -150., True
  assert van.go(3.) == ("", "")
  van.go(.2, steeringTorque=0., steeringPressed=False)
  assert van.nudge("right") == ("lane", "right")


def test_a_bump_is_no_nudge():
  van = exit_ahead()
  van.go(1.)
  assert van.nudge("right", .1) == ("", "")


def test_a_change_that_doesnt_start_is_let_go():
  van = exit_ahead()
  van.go(1.)
  van.nudge("right")
  assert van.go(6.) == ("lane", "right") and van.go(1.5) == ("", "")


@pytest.mark.parametrize("why", ["blind", "other", "steering"])
def test_what_ends_a_lane_change_before_it_starts(why):
  van = exit_ahead()
  van.go(1.)
  van.nudge("right")
  van.lamp = False
  if why == "blind":
    van.cs.rightBlindspot = True
  elif why == "other":
    van.cs.leftBlinker = True
  else:
    van.cc.latActive = False
  assert van.look() == ("", "")


def test_no_blinker_toward_a_car():
  van = exit_ahead()
  van.go(1.)
  van.cs.rightBlindspot = True
  assert van.nudge("right") == ("", "") and van.p.view["k"] == ""


def test_the_oncoming_side_only_on_a_one_way_road():
  left = {"kind": "off ramp", "modifier": "left", "distance": 1200., "v": 27.}
  van = Van(**left, divided=False)
  van.go(1.)
  assert van.p.view["k"] == "" and van.nudge("left") == ("", "")
  van = Van(**left)
  van.go(1.)
  assert van.nudge("left") == ("lane", "left")
  van = exit_ahead(divided=False)                                 # away from it: any road
  van.go(1.)
  assert van.nudge("right") == ("lane", "right")
  van = exit_ahead(divided=False, rhd=True)
  van.go(1.)
  assert van.nudge("right") == ("", "")


def test_lane_prompts_come_with_experimental_navigation_only():
  van = exit_ahead(auto_drive=False)
  van.go(1.)
  assert van.nudge("right") == ("", "") and van.p.view["k"] == ""


# ---- turns

def corner(van, side):
  """Around the corner: the wheel in, the route's next step, the wheel back."""
  van.go(1., vEgo=4., steeringAngleDeg=200. * (1 if side == "left" else -1))
  van.step_.text, van.step_.distanceMeters, van.step_.maneuverModifier = "step two", 900., "right"
  held = van.go(1.5)
  van.go(.5, steeringAngleDeg=0.)
  return held


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("auto_drive", [True, False])
def test_a_turn_signals_by_itself_about_165_feet_before(side, auto_drive):
  van = Van(modifier=side, auto_drive=auto_drive, v=5.)
  while van.step_.distanceMeters > 51.:
    assert van.look() == ("", "")
  assert van.go(.4) == ("turn", side) and van.step_.distanceMeters > 47. and van.p.view["st"] == "on"
  words = []
  while van.step_.distanceMeters > 15.:                           # a signal only, until StarPilot turns there by itself
    van.look()
    if not words or words[-1][0] != van.p.word:
      words.append((van.p.word, round(van.step_.distanceMeters)))
  assert words[0][0] == "exit" and words[1] == ("turn", 35 if auto_drive else 32) and len(words) == 2
  assert corner(van, side) == ("turn", side) and (van.p.kind, van.p.side, van.p.word) == ("", "", "")
  assert van.go(3.) == ("", "")


def test_a_turn_ahead_signals_standing_too():
  van = Van(distance=45., v=0.)
  van.cs.standstill = True
  assert van.go(.2) == ("turn", "left") and van.p.word == "exit"
  assert van.go(30.) == ("turn", "left")
  van = Van(distance=80., v=0.)
  van.cs.standstill = True
  assert van.go(5.) == ("", "")


@pytest.mark.parametrize("side", ["left", "right"])
def test_a_turn_that_began_without_it_signals_at_once(side):
  """The wheel already in, where turn_cue asks no more; also with a car in the blind spot: the van is turning."""
  way = 1 if side == "left" else -1
  van = Van(modifier=side, distance=70., v=6.)
  blind = "leftBlindspot" if side == "left" else "rightBlindspot"
  assert van.go(1., **{blind: True}) == ("", "")
  assert van.go(.1, steeringAngleDeg=-60. * way) == ("", "")       # the other way: no turn of this route
  assert van.go(.1, steeringAngleDeg=60. * way) == ("turn", side) and van.p.word == "turn"
  van = Van(modifier=side, distance=120., v=6.)
  assert van.go(1., steeringAngleDeg=60. * way) == ("", "")         # a bend in the road, far before the corner


@pytest.mark.parametrize("street, waits", (((20., -90.), True), ((20., 90.), False), ((44., -90.), False), ((20., -10.), False), ((0., -90.), False)))
def test_not_before_another_street_on_that_side(street, waits):
  """Its blinker there would say we turn into that one: 32 m before ours then, as it was."""
  def van(distance):
    v = Van(distance=distance, v=0.)
    v.road = NS(navigationBranches=[NS(distanceMeters=street[0], angleDegrees=street[1]), NS(distanceMeters=distance, angleDegrees=-90.)])
    return v
  assert (van(45.).go(.5) == ("", "")) is waits
  assert van(31.).go(.5) == ("turn", "left")


def test_no_turn_signal_where_starpilot_doesnt_turn():
  for change in (dict(auto_drive=False, turn_initiation=False), dict(kind="end of road", auto_drive=False), dict(modifier="straight"), dict(v=15.)):
    van = Van(**({"distance": 48., "v": 5.} | change))
    assert van.go(.5) == ("", ""), change
  van = Van(distance=48., v=5.)
  van.cc.latActive = False
  assert van.go(1.) == ("", "")
  van = Van(distance=48., v=5.)
  van.lamp, van.cs.leftBlinker = False, True                       # he signals himself
  assert van.go(1.) == ("", "")


def test_before_the_turn_it_is_a_signal_only():
  """What "exit" means to modeld, and that it is what lanes.py knows: no automatic lane change, no early turn."""
  from openpilot.starpilot.system.starview import blinker_signal, lanes
  assert "exit" in lanes.NOT_A_TURN and "exit" in blinker_signal.WHYS and "turn" not in lanes.NOT_A_TURN
  signal = lanes.LaneInputs()
  signal.why = "exit"
  helper = NS(pre_lane_change_timer=3.)
  assert signal.pre_lane_change(helper, NS(steeringTorque=0.), False, False, True) == (False, False) and helper.pre_lane_change_timer == 0.


def test_a_stop_in_the_middle_of_the_turn_keeps_it():
  van = Van(distance=40.)
  van.go(1.5)
  van.go(20., vEgo=0., standstill=True)
  assert van.p.kind == "turn"
  van.go(1., vEgo=2., standstill=False, steeringAngleDeg=220.)
  assert van.go(10., vEgo=0., standstill=True) == ("turn", "left")
  assert corner(van, "left") == ("turn", "left") and van.p.kind == ""


def test_a_wheel_that_comes_back_a_little_is_still_turning():
  van = Van(distance=30.)
  van.go(.5, vEgo=3.)
  van.go(1., steeringAngleDeg=220.)
  assert van.go(2., steeringAngleDeg=100.) == ("turn", "left")


def test_the_other_blinker_calls_the_turn_off_for_good():
  van = Van(distance=30.)
  van.go(.5, vEgo=3.)
  van.lamp, van.cs.leftBlinker, van.cs.rightBlinker = False, False, True
  assert van.look() == ("", "")
  van.lamp, van.cs.rightBlinker = True, False
  assert van.go(3.) == ("", "")


def test_a_turn_he_steered_away_from_gets_no_blinker():
  van = Van(distance=100.)
  van.model.marked = False                                       # no lane prompt before it
  van.go(2.)                                                     # a hand off the wheel first: upstream arms its override
  van.go(.6, steeringPressed=True, steeringTorque=-200.)
  van.go(.2, steeringPressed=False, steeringTorque=0.)
  assert van.go(4.) == ("", "")


def test_driving_away_from_the_corner_ends_it():
  van = Van(distance=30.)
  van.go(1., vEgo=5.)
  assert van.p.kind == "turn"
  van.way = -1
  assert van.go(1.) == ("turn", "left") and van.go(1.) == ("", "") and van.go(3.) == ("", "")


def test_driving_past_it_ends_it():
  van = Van(distance=20.)
  van.go(1.)
  van.step_.text, van.step_.distanceMeters = "step two", 900.
  assert van.go(2.) == ("turn", "left") and van.go(1.5) == ("", "")


def test_no_turn_blinker_toward_a_car_until_it_is_gone():
  van = Van(distance=31.)
  van.cs.leftBlindspot = True
  assert van.go(1., vEgo=5.) == ("", "")
  van.cs.leftBlindspot = False
  assert van.go(.2) == ("turn", "left")
  van.cs.leftBlindspot = True
  assert van.go(.5) == ("turn", "left")                           # on already: it stays


def test_no_route_no_prompts():
  van = Van(distance=30.)
  van.nav.status = "idle"
  assert van.go(1.) == ("", "") and van.p.view["k"] == ""


# ---- with the tablet's own blinkers

def test_the_tablets_automatic_blinkers_wait_and_a_button_wins():
  van = Van(distance=30.)
  van.go(.5)
  p = van.p
  assert not p.tablet("off", "", van.now) and not p.tablet("left", "turn", van.now) and not p.tablet("right", "lane", van.now)
  assert not p.tablet("left", "", van.now) and p.kind == "turn"
  assert p.tablet("right", "", van.now) and p.kind == ""
  assert p.tablet("right", "lane", van.now) and p.tablet("off", "", van.now)      # nothing held: the tablet's as always
  van = exit_ahead()
  van.go(1.)
  assert not van.p.tablet("right", "lane", van.now) and van.p.tablet("right", "", van.now)      # StarPilot is asking


# ---- starviewd's side

class Box:
  def __init__(self):
    self.calls, self.fail = [], False

  def set(self, side, why=""):
    if self.fail:
      raise RuntimeError("Pico relay box not found")
    self.calls.append((side, why))


@pytest.fixture
def owner(tmp_path, monkeypatch):
  van, box = Van(distance=30.), Box()
  own = rp.RoutePrompts(box, lambda: NS(brand="toyota"), lambda: own.driving, path=str(tmp_path / "on"))
  own.driving, own.van = True, van
  monkeypatch.setattr(own, "_settings", lambda now: None)
  monkeypatch.setattr(own, "_read", lambda now: None)
  monkeypatch.setattr(rp, "Prompts", lambda cp, log_event=None: van.p)
  monkeypatch.setattr(van.p, "step", lambda *args, **kw: None)
  return own, van.p, box


def test_the_relay_box_follows(owner):
  own, p, box = owner
  assert own.status() == {"on": False, "k": "", "s": "", "st": "", "m": 0} and not own.look(1.) and box.calls == []
  assert own.set(True) == {"ok": True, "on": True} and own.look(1.) and box.calls == []
  p.kind, p.side, p.word = "turn", "left", "exit"
  own.look(1.05)
  p.word = "turn"
  own.look(1.1)
  assert box.calls == [("left", "exit"), ("left", "turn")]
  p.kind = p.side = p.word = ""
  own.look(1.15)
  own.look(1.2)
  assert box.calls[2:] == [("off", "")]                          # let go once, not again and again
  p.kind, p.side = "lane", "right"
  own.look(1.25)
  own.driving = False
  assert not own.look(1.3) and box.calls[-1] == ("off", "")
  assert own.set(False) == {"ok": True, "on": False}


def test_a_button_gets_the_box_without_an_off_in_between(owner):
  own, p, box = owner
  own.set(True)
  own.look(1.)
  p.kind, p.side = "turn", "left"
  own.look(1.05)
  assert own.tablet("right", "")
  own.look(1.1)
  assert ("off", "") not in box.calls


def test_cancel_on_the_card(owner):
  own, p, box = owner
  own.set(True)
  own.look(1.)
  p.kind, p.side, p.key = "turn", "left", "corner"
  own.look(1.05)
  assert own.cancel() == {"ok": True} and p.kind == "" and "corner" in p.done and box.calls[-1] == ("off", "")


def test_no_relay_box(owner):
  own, p, box = owner
  own.set(True)
  own.look(1.)
  p.kind, p.side, box.fail = "turn", "left", True
  assert own.look(1.05) and p.kind == "" and "relay box" in own.error


def test_the_switch_survives_a_restart(tmp_path):
  path = str(tmp_path / "sub" / "on")
  assert not rp.switched_on(path) and rp.switch(True, path) and rp.switched_on(path) and not rp.switch(False, path)


def test_the_words_are_upstreams():
  """The prompts this follows, as upstream names them. If this fails after a sync, look at turn_cue."""
  src = (OPENPILOT / "starpilot/navigation/intent.py").read_text()
  for cue in ("laneLeft", "laneRight", "autoLeft", "autoRight", "signalLeft", "signalRight"):
    assert f"'{cue}'" in src
  from openpilot.starpilot.ui.navigation_state import AUTO_TURNS, LANE_CUES
  assert AUTO_TURNS == {"autoLeft": "left", "autoRight": "right"} and LANE_CUES == {"laneLeft": "left", "laneRight": "right"}


def test_starviewd_has_it():
  src = (OPENPILOT / "starpilot/system/starview/starviewd.py").read_text()
  assert "RoutePrompts(self.blinker, self.ops.car_params, self._prompts_ready, self.params, cloudlog.event)" in src
  assert 'if prompts is not None and not prompts.tablet(side, why):' in src and '"rp": self._prompts_status()' in src
  assert 'target=app["hub"].route_prompts.run' in src
