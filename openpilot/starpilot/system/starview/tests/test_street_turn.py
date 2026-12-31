"""The blinker makes a turn where the street map has one (patch 148)."""
from types import SimpleNamespace as NS

import pytest

from openpilot.cereal import log
from openpilot.starpilot.navigation import intent
from openpilot.starpilot.system.starview import blinker_turn, street_turn
from openpilot.starpilot.system.starview.lanes import StarViewLanes

NONE, LEFT, RIGHT = log.Desire.none, log.Desire.turnLeft, log.Desire.turnRight
S = 1_000_000_000
FRAME = 50_000_000


class Drive:
  """The real TurnIntent as modeld calls it, without a destination; `forecast` is the model's own word on the turn."""

  def __init__(self, monkeypatch, *, nav=False, switch=True, forecast=False):
    self.t = 100 * S
    self.events = []
    monkeypatch.setattr(street_turn, "_log", lambda **kw: self.events.append(kw))
    monkeypatch.setattr(intent, "navigation_idle", lambda sm, now: True)
    monkeypatch.setattr(intent, "current_instruction", lambda sm, now: None)
    self.intent = intent.TurnIntent()
    self.intent.guidance = NS(sample=lambda *a, **k: switch)
    self.intent.auto_drive = NS(sample=lambda now: nav)
    self.intent.steering_capable = True
    self.intent.signal_model.current = lambda *a, **k: forecast
    self.cs = NS(canValid=True, canTimeout=False, gearShifter="drive", vEgo=5., aEgo=0., standstill=False, steeringPressed=False,
                 steeringDisengage=False, steeringAngleDeg=0., gasPressed=False, brakePressed=False,
                 leftBlinker=True, rightBlinker=False, leftBlindspot=False, rightBlindspot=False)
    self.cc = NS(latActive=True, longActive=False)
    self.plan = NS(shouldStop=False, modelMonoTime=self.t, speeds=[5.] * 33)
    self.word = "turn"
    self.stop_ahead = False

  def frame(self, n=1, model_stop=False):
    for _ in range(n):
      self.t += FRAME
      self.plan.modelMonoTime = self.t

      class SM(dict):
        pass
      sm = SM(carState=self.cs, carControl=self.cc, longitudinalPlan=self.plan, deviceState=NS(started=True, startedMonoTime=1))
      sm.valid = sm.alive = dict.fromkeys(sm, True)
      sm.logMonoTime = dict.fromkeys(sm, self.t)
      self.intent.starview_no_turn = self.word == "no"
      street_turn.say(self.intent, self.cs, self.word, False)
      out = self.intent.select(sm, self.t, NONE, supported=True, model_stop=model_stop, stop_ahead=self.stop_ahead)
    return out


@pytest.mark.parametrize("nav", [False, True])
def test_a_street_on_the_map_is_a_turn_though_the_model_does_not_expect_it_yet(monkeypatch, nav):
  d = Drive(monkeypatch, nav=nav)
  assert d.frame() == LEFT and d.frame(100) == LEFT
  d.cs.leftBlinker, d.cs.rightBlinker = False, True
  assert d.frame() == RIGHT


def test_upstream_alone_waits_for_the_model(monkeypatch):
  """Why this is here: when this fails, upstream gives the turn by itself again and this can go."""
  d = Drive(monkeypatch)
  d.word = None
  assert d.frame(100) == NONE


@pytest.mark.parametrize("word,forecast,expected", [("no", True, NONE), ("no", False, NONE), (None, True, LEFT), (None, False, NONE)])
def test_no_street_never_and_no_say_is_upstreams(monkeypatch, word, forecast, expected):
  d = Drive(monkeypatch, forecast=forecast)
  d.word = word
  assert d.frame(3) == expected


def test_not_with_automatic_turn_initiation_off(monkeypatch):
  assert Drive(monkeypatch, switch=False).frame(3) == NONE


def test_with_a_destination_the_route_has_the_turns(monkeypatch):
  """Experimental Navigation with a destination that is loading or lost: not idle, no blinker turn (upstream's rule)."""
  d = Drive(monkeypatch, nav=True)
  monkeypatch.setattr(intent, "navigation_idle", lambda sm, now: False)
  assert d.frame(3) == NONE


@pytest.mark.parametrize("change,held", [({"vEgo": 9.5}, "speed"), ({"leftBlindspot": True}, "blind spot"),
                                         ({"standstill": True, "vEgo": 0.}, "standing"), ({"vEgo": 0.05}, "standing")])
def test_what_holds_it_back(monkeypatch, change, held):
  d = Drive(monkeypatch)
  before = dict(vars(d.cs))
  vars(d.cs).update(change)
  assert d.frame(3) == NONE and d.events[-1]["held"] == held
  vars(d.cs).update(before)
  assert d.frame(5) == LEFT and d.events[-1]["held"] == ""


def test_the_other_sides_blind_spot_and_both_blinkers(monkeypatch):
  d = Drive(monkeypatch)
  d.cs.rightBlindspot = True
  assert d.frame() == LEFT
  d.cs.rightBlinker = True
  assert d.frame() == NONE


def test_a_stop_holds_it_and_pulling_away_gives_it_again(monkeypatch):
  d = Drive(monkeypatch)
  assert d.frame() == LEFT
  assert d.frame(5, model_stop=True) == NONE
  d.cs.standstill, d.cs.vEgo = True, 0.
  assert d.frame(100) == NONE
  d.cs.standstill, d.cs.vEgo = False, 0.5
  assert d.frame(3) == LEFT


def test_a_plan_that_stops_holds_it_only_with_openpilot_on_the_pedals(monkeypatch):
  """The driver braking into the corner looks like a stop ahead; the stop is his to make."""
  for change in ({"stop_ahead": True}, {"speeds": [1.] * 33}):
    d = Drive(monkeypatch)
    d.stop_ahead = change.get("stop_ahead", False)
    d.plan.speeds = change.get("speeds", [5.] * 33)
    assert d.frame(3) == LEFT
    d.cc.longActive = True
    assert d.frame(3) == NONE and d.events[-1]["held"] == "stop ahead"
    d.stop_ahead, d.plan.speeds = False, [5.] * 33
    assert d.frame() == LEFT                                    # and back once the plan goes on, the same blinker


def test_the_driver_braking_into_the_corner_at_a_walk(monkeypatch):
  d = Drive(monkeypatch, nav=True)
  d.cs.vEgo, d.cs.aEgo, d.cs.brakePressed = 2., -1., True       # upstream's "stopping" on this path
  assert d.frame(3) == LEFT


def test_the_log_says_what_the_tablet_said_once_each(monkeypatch):
  d = Drive(monkeypatch)
  d.word = None
  d.frame(10)
  d.word = "turn"
  d.frame(10)
  d.cs.leftBlinker = False
  d.frame(10)
  d.cs.leftBlinker, d.word = True, "no"
  d.frame(10)
  assert [(e["say"], e.get("held")) for e in d.events] == [("nothing", None), ("street", None), ("street", ""), ("none", None)]
  assert not any(e["comma"] for e in d.events)
  assert all(e["side"] == "left" for e in d.events)


class Road:
  """The comma's map on a made-up straight road: streets at (metres ahead of the start, angle)."""

  def __init__(self, *streets):
    self.streets, self.x, self.t, self.age = list(streets), 0., 50 * S, 0
    self.map = street_turn.CommaMap(read=self.read, now=lambda: self.t)
    self.cs = NS(leftBlinker=False, rightBlinker=True, vEgo=5.)
    self.silent = False

  def read(self):
    if self.silent:
      return None
    return self.t - self.age, [(at - self.x, angle, (1., at)) for at, angle in self.streets if at >= self.x]

  def drive(self, metres, curvature=0., v=5.):
    """Metres driven at `v`; what the map said on the way (each answer once)."""
    self.cs.vEgo, said, end = v, [], self.x + metres
    while self.x < end:
      self.x += v * 0.05
      self.t += FRAME
      said.append(self.map.street(self.cs, curvature))
    return [a for k, a in enumerate(said) if k == 0 or a != said[k - 1]]


def test_the_commas_map_has_the_street():
  road = Road((60., 90.), (60., -90.), (60., 1.))
  assert road.drive(10.) == [True] and road.map.left_m == pytest.approx(50., abs=0.5)
  assert road.drive(200.)[-1] is False


@pytest.mark.parametrize("street", [(60., -90.), (60., 10.), (60., 170.), (150., 90.)])
def test_not_the_other_side_a_bend_a_u_turn_or_too_far(street):
  assert Road(street).drive(20.) == [False]


def test_the_corner_stays_until_the_van_is_past_it():
  """Turning in, mapd follows the new road and the street is no longer ahead: it is kept by the distance driven."""
  road = Road((40., 90.))
  assert road.drive(38.) == [True]
  road.streets = []
  assert road.drive(10.) == [True]
  assert road.drive(10.) == [True, False]


def test_the_turn_made_is_the_only_one_for_this_blinker():
  road = Road((30., 90.), (70., 90.))
  assert road.drive(24.) == [True]
  assert road.drive(12., curvature=0.12) == [True, False]             # 82 degrees round the corner
  assert road.drive(60.) == [False]                                   # the next street on that side: not this blinker's
  road.cs.rightBlinker = False
  road.drive(1.)
  road.cs.rightBlinker, road.streets = True, [(road.x + 40., 90.)]
  assert road.drive(5.) == [True]


def test_a_corner_driven_past_is_not_taken_again_but_the_next_one_is():
  road = Road((30., 90.), (130., 90.))
  assert road.drive(30.) == [True]
  frozen = [(5., 90., (1., 30.)), (105., 90., (1., 130.))]            # no new GPS fix: the map keeps saying the same
  road.map._read = lambda: (road.t, frozen)
  assert road.drive(10.) == [True]
  assert road.drive(10.) == [True, False]
  assert road.drive(20.) == [False]                                   # the same corner again: passed
  road.map._read = road.read
  assert road.drive(10.) == [True] and road.map.corner == (1., 130.)


def test_no_blinker_too_fast_and_an_old_map():
  road = Road((60., 90.))
  road.cs.rightBlinker = False
  assert road.drive(5.) == [False]
  road.cs.rightBlinker = True
  assert road.drive(5., v=10.) == [False]                             # 22 mph: not begun
  road.age = 2 * S
  assert road.drive(5.) == [False]
  road.age = 0
  assert road.drive(5.) == [True]
  assert road.drive(1., v=11.5) == [False]                            # 26 mph: no turn after all


def test_waiting_at_the_corner_keeps_it():
  road = Road((20., 90.))
  assert road.drive(10.) == [True]
  road.cs.vEgo = 0.
  for _ in range(1200):
    road.t += FRAME
    assert road.map.street(road.cs, 0.) is True


@pytest.mark.parametrize("word,comma,lane,street", [(None, True, False, True), (None, False, False, False), ("turn", False, False, True),
                                                    ("no", True, False, False), (None, True, True, False), ("turn", True, True, False)])
def test_which_map_counts(monkeypatch, word, comma, lane, street):
  monkeypatch.setattr(street_turn, "_log", lambda **kw: None)
  owner = NS()
  street_turn.say(owner, NS(leftBlinker=True, rightBlinker=False, vEgo=5.), word, lane, comma)
  assert owner.starview_street is street


def test_without_the_tablet_the_commas_map_is_enough(tmp_path):
  owner = NS(automatic_turn_enabled=True)
  lanes = StarViewLanes("toyota", owner)
  lanes.signal.path, lanes.street = str(tmp_path / "none"), blinker_turn.BlinkerTurn(str(tmp_path / "none"))
  road = Road((40., -90.))
  lanes.comma_map = road.map
  sm = {"carState": NS(leftBlinker=True, rightBlinker=False, vEgo=5.), "controlsState": NS(curvature=0.)}
  lanes.before_turn(sm)
  assert owner.starview_street is True and owner.starview_no_turn is False
  road.streets = []
  sm["carState"].leftBlinker = False
  lanes.before_turn(sm)
  sm["carState"].leftBlinker = True
  lanes.before_turn(sm)
  assert owner.starview_street is False and owner.starview_no_turn is False      # no say: upstream's forecast


def test_a_broken_map_is_no_say(tmp_path):
  owner = NS(automatic_turn_enabled=True)
  lanes = StarViewLanes("toyota", owner)
  lanes.signal.path, lanes.street = str(tmp_path / "none"), blinker_turn.BlinkerTurn(str(tmp_path / "none"))
  lanes.comma_map = NS(street=lambda *a: 1 / 0)
  lanes.before_turn({"carState": NS(leftBlinker=True, rightBlinker=False, vEgo=5.), "controlsState": NS(curvature=0.)})
  assert owner.starview_street is False and owner.starview_no_turn is False


def test_a_real_map_message():
  """mapd's own fields, through a real socket."""
  import time
  from openpilot.cereal import messaging
  from openpilot.starpilot.lateral.auto_lane_change import boottime_ns
  pub = messaging.pub_sock("mapdOut")
  asked = street_turn.CommaMap()
  cs = NS(leftBlinker=False, rightBlinker=True, vEgo=5.)
  asked.street(cs, 0.)                                                # makes its socket
  for _ in range(100):
    m = messaging.new_message("mapdOut")
    m.logMonoTime = boottime_ns()
    b = m.mapdOut.init("navigationBranches", 1)[0]
    b.distanceMeters, b.angleDegrees, b.junctionLatitude, b.junctionLongitude = 50., 88., 1., 2.
    pub.send(m.to_bytes())
    time.sleep(0.01)
    if asked.street(cs, 0.):
      break
  assert asked.left_m == pytest.approx(50., abs=1.)


def test_the_tablets_word_reaches_it(tmp_path):
  clock = [100.]
  owner = NS(automatic_turn_enabled=True)
  lanes = StarViewLanes("toyota", owner)
  lanes.signal.path = str(tmp_path / "signal")
  lanes.street = blinker_turn.BlinkerTurn(str(tmp_path / "turn"), clock=lambda: clock[0])
  sm = {"carState": NS(leftBlinker=True, rightBlinker=False, vEgo=5.)}
  for word, street in ((None, False), ("left", True), ("right", False), ("none", False)):
    blinker_turn.write(word, str(tmp_path / "turn"), clock=lambda: clock[0])
    lanes.before_turn(sm)
    assert owner.starview_street is street
  blinker_turn.write("left", str(tmp_path / "turn"), clock=lambda: clock[0])
  lanes.signal.for_blinker = lambda cs: "lane"                  # the tablet's own lane change: never a turn
  lanes.before_turn(sm)
  assert owner.starview_street is False and owner.starview_no_turn is True


def test_the_hook_is_in_place():
  text = open(intent.__file__).read()
  hook = "      if (street := street_turn.desire(self, sm, stop_ahead)) is not None:  # fork: ... or has one (patch 148)\n        return street\n"
  assert text.count(hook) == 1
  assert text.index("turn_pullaway.after_signal_latch(self") < text.index("'starview_no_turn', False)") < text.index(hook) < \
    text.index("      if self.signal_stop_hold or stop_ahead or cs.standstill or") < text.index("self.signal_model.current(sm, now_ns)")
