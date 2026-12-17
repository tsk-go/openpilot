"""Start the route's turn when pulling away (patch 106): the stop just left, still in the planner's last samples as the
van moves off, no longer holds the route's turn back for the whole turn; and (patch 111) a stop ahead that has been gone
a second while rolling - a line of cars moving on, a light turning green - lets it go too. Through upstream's real
TurnIntent."""
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.starpilot.navigation.intent import TurnIntent
from openpilot.starpilot.system.starview import turn_pullaway as tp

OPENPILOT = Path(__file__).resolve().parents[4]
T0 = 20_000_000_000
STEP = 50_000_000                     # modeld's frame
LEFT, NONE = log.Desire.turnLeft, log.Desire.none


class Drive:
  """A route's left turn 30 m ahead, the blinker on; every sample is one modeld frame later."""
  def __init__(self, tmp_path):
    class SM(dict):
      valid = dict.fromkeys(('starpilotNavigation', 'deviceState', 'carState', 'carControl', 'longitudinalPlan'), True)
      alive = dict(valid)
      logMonoTime = dict.fromkeys(valid, T0)
    instruction = NS(maneuverType='turn', maneuverModifier='left', distanceMeters=30.)
    self.nav = NS(enabled=True, controlValid=True, status='guiding', sessionId='producer', revision='one', frameMonoTime=T0,
                  startedMonoTime=10_000_000_000, locationMonoTime=T0, instruction=instruction, nextManeuver=instruction)
    self.nav.version = 2
    self.sm = SM(starpilotNavigation=NS(navigation=self.nav), deviceState=NS(started=True, startedMonoTime=10_000_000_000),
                 carState=NS(canValid=True, canTimeout=False, gearShifter='drive', vEgo=3., standstill=False, leftBlinker=True,
                             rightBlinker=False, leftBlindspot=False, rightBlindspot=False, gasPressed=False, brakePressed=False),
                 carControl=NS(latActive=True, longActive=True), longitudinalPlan=NS(modelMonoTime=T0, shouldStop=False))
    params = Params(str(tmp_path))
    params.put_bool('AutomaticTurnInitiation', True, block=True)
    self.intent = TurnIntent(params)
    assert self.intent.guidance is not None and self.intent.guidance.sample(T0)
    self.intent.steering_capable = True
    self.now = T0

  def frame(self, *, v=3., standstill=False, plan_stop=False, model_stop=False):
    self.now += STEP
    for name in self.sm.logMonoTime:
      self.sm.logMonoTime[name] = self.now
    self.nav.frameMonoTime = self.nav.locationMonoTime = self.sm['longitudinalPlan'].modelMonoTime = self.now
    cs = self.sm['carState']
    cs.vEgo, cs.standstill = v, standstill
    self.sm['longitudinalPlan'].shouldStop = plan_stop
    return self.intent.select(self.sm, self.now, NONE, supported=True, model_stop=model_stop)

  def frames(self, n, **kw):
    return [self.frame(**kw) for _ in range(n)]


@pytest.fixture
def off_file(tmp_path, monkeypatch):
  path = tmp_path / "turn_pullaway_off"
  monkeypatch.setattr(tp, "OFF_FILE", str(path))
  return path


def red_light(d):
  """Rolling up to the light (the planner stopping), standing 5 s, then pulling away with the stop still in the
  model's and the planner's last samples for 0.2 s - the owner's drive (0.18 / 0.20 s)."""
  assert d.frame() == LEFT                                   # near the turn, moving: upstream's turn
  assert d.frames(10, v=2., plan_stop=True) == [NONE] * 10   # stopping before the turn: held back, as upstream
  assert d.frames(100, v=0., standstill=True, plan_stop=True, model_stop=True) == [NONE] * 100
  return d.frames(4, v=.4, plan_stop=True, model_stop=True)   # moving, the stop not cleared yet


def test_pulling_away_from_a_stop_starts_the_turn(tmp_path, off_file):
  d = Drive(tmp_path)
  assert red_light(d) == [NONE] * 4
  out = d.frames(60, v=2.)                                   # the stop cleared: 3 s of the turn
  assert out == [LEFT] * 60
  assert tp.state(d.intent).released == 1


def test_upstream_alone_holds_the_turn_back_for_the_whole_turn(tmp_path, off_file):
  off_file.write_text("off\n")
  d = Drive(tmp_path)
  red_light(d)
  assert d.frames(60, v=2.) == [NONE] * 60                   # the drive of Dec 16: no turn until the next stop
  assert d.frame(v=0., standstill=True) == NONE
  assert d.frame(v=1.) == LEFT                               # only after another standstill


def test_a_real_stop_ahead_after_pulling_away_holds_it_back_while_it_lasts(tmp_path, off_file):
  d = Drive(tmp_path)
  red_light(d)
  assert d.frames(30, v=1., plan_stop=True) == [NONE] * 30   # the planner keeps saying stop past the first second
  assert d.frames(20, v=1.) == [NONE] * 20                   # cleared, but not a second yet: still held
  assert tp.state(d.intent).released == 0
  assert d.frame(v=1.) == LEFT                               # a full second clear while rolling: the turn (patch 111)
  assert tp.state(d.intent).released == 1


def test_a_stop_while_moving_later_is_upstreams_latch_until_it_has_cleared_a_second(tmp_path, off_file):
  d = Drive(tmp_path)
  red_light(d)
  assert d.frames(40, v=2.) == [LEFT] * 40                   # released, turning
  assert d.frames(3, v=2., plan_stop=True) == [NONE] * 3     # a new stop 2 s after pulling away: upstream's latch
  assert d.frames(19, v=2.) == [NONE] * 19
  assert tp.state(d.intent).released == 1
  assert d.frames(2, v=2.) == [NONE, LEFT]                   # a second clear: let go (patch 111)
  assert tp.state(d.intent).released == 2


def test_a_line_of_cars_that_moves_on_before_a_full_stop(tmp_path, off_file):
  """Rolling up to the corner behind stopped cars: the planner says stop (the car ahead) and the latch holds the turn
  back. The line moves on before the van quite stops; upstream alone held the turn until the next standstill - through
  the corner. Now a second after the stop clears, the turn goes."""
  d = Drive(tmp_path)
  assert d.frame() == LEFT
  assert d.frames(60, v=1., plan_stop=True) == [NONE] * 60  # creeping behind the line, never standing still
  assert d.frames(20, v=2.) == [NONE] * 20                   # the line moves: a second to make sure
  assert d.frames(30, v=3.) == [LEFT] * 30
  assert tp.state(d.intent).released == 1
  assert d.frames(5, v=3., model_stop=True) == [NONE] * 5   # a stop again: held again at once
  off_file.write_text("off\n")
  d = Drive(tmp_path)
  assert d.frame() == LEFT
  d.frames(60, v=1., plan_stop=True)
  assert d.frames(60, v=3.) == [NONE] * 60                   # upstream alone: held through the corner


class SignalDrive(Drive):
  """No destination (no tablet): the left blinker alone - upstream's signal path (Turn Signal Guidance)."""
  def __init__(self, tmp_path):
    super().__init__(tmp_path)
    self.nav.enabled = False
    self.sm['deviceState'].startedMonoTime = 10_000_000_000
    for name in ('deviceState',):
      self.sm.valid[name] = self.sm.alive[name] = True


def test_a_signalled_turn_in_a_line_of_cars_without_a_route(tmp_path, off_file):
  """The driver's own blinker, no route: rolling behind stopped cars holds the turn back (upstream's signal latch); the
  line moves on before a full stop - a second later the turn goes. Upstream alone: held until a full stop."""
  d = SignalDrive(tmp_path)
  assert d.frame() == LEFT
  assert d.frames(60, v=1., plan_stop=True) == [NONE] * 60
  assert d.frames(20, v=2.) == [NONE] * 20
  assert d.frames(20, v=3.) == [LEFT] * 20
  assert tp.state(d.intent).released == 1
  off_file.write_text("off\n")
  d = SignalDrive(tmp_path)
  assert d.frame() == LEFT
  d.frames(60, v=1., plan_stop=True)
  assert d.frames(60, v=3.) == [NONE] * 60
  assert d.frame(v=0., standstill=True) == NONE              # upstream's own release: after a completed stop
  assert d.frame(v=1.) == LEFT


def test_the_switch_is_read_at_most_once_a_second(tmp_path, off_file):
  d = Drive(tmp_path)
  d.frame()
  off_file.write_text("off\n")
  st = tp.state(d.intent)
  assert st.on
  d.frames(19)
  assert st.on
  d.frames(2)
  assert not st.on


def test_upstreams_premises():
  """The latch this releases, and upstream's own release for signal-only turns it mirrors. If upstream changes them,
  look at turn_pullaway again (and drop it if upstream releases the route turn's latch itself)."""
  intent = (OPENPILOT / "starpilot/navigation/intent.py").read_text()
  assert ("    if cs.standstill or cs.leftBlinker == cs.rightBlinker:\n      self.stop_hold = False\n" +
          "    elif model_stop or (plan_valid and plan.shouldStop):\n      self.stop_hold = True\n") in intent
  assert "# A completed stop may release after its final planner sample clears." in intent
  select = intent[intent.index("  def select("):intent.index("  def signal_desire(")]
  assert select.count("self.stop_hold = False") == 1        # upstream still has no release while moving
  assert "model_stop=bool(prev_action.shouldStop)" in (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  signal = intent[intent.index("  def signal_desire("):]
  assert ("      elif self.signal_stop_completed:\n        # A completed stop may release after its final planner sample " +
          "clears.\n        self.signal_stop_hold = self.signal_stop_completed = False\n" +
          "      turn_pullaway.after_signal_latch(self, cs, now_ns, bool(model_stop or plan.shouldStop))  # fork") in signal


def test_galaxy_row(tmp_path, monkeypatch):
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.toyota.values import CAR
  monkeypatch.setattr(tp, "OFF_FILE", str(tmp_path / "turn_pullaway_off"))

  class Owner:
    def __init__(self):
      cp = interfaces[CAR.TOYOTA_SIENNA_4TH_GEN].get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN)
      cp.secOcKeyAvailable = True
      self.cp = cp.as_reader()

    def vehicle_params(self):
      return self.cp

    def vehicle_fingerprint(self):
      return str(self.cp.carFingerprint)

    def authority(self, group):
      return group in ("preferences", "torque")

  def request(owner, row, value):
    return NS(key=tp.KEY, value=value, expected=row.source, vehicle_fingerprint=owner.vehicle_fingerprint(),
              capability=row.capability, related_source=None, dependencies=(), display_unit="", direction=0)

  owner = Owner()
  (row,) = tp.rows(owner, True)
  assert (row.key, row.label, row.value, row.available, row.default_value) == (tp.KEY, tp.LABEL, "On", True, "On")
  assert tp.apply(owner, request(owner, row, "Off")) and not tp.switched_on()
  (row,) = tp.rows(owner, True)
  assert row.value == "Off"
  assert not tp.apply(owner, request(owner, row, "Maybe"))
  assert tp.apply(owner, request(owner, row, "On")) and tp.switched_on()


def test_the_hooks_are_in_place():
  intent = (OPENPILOT / "starpilot/navigation/intent.py").read_text()
  assert "from openpilot.starpilot.system.starview import turn_pullaway  # fork" in intent
  assert ("      self.stop_hold = True\n" +
          "    turn_pullaway.after_latch(self, cs, now_ns, bool(model_stop or (plan_valid and plan.shouldStop)))  # fork: patch 106\n" +
          "    if self.stop_hold or not plan_valid:\n") in intent
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "      rows.extend(turn_pullaway.rows(self, configurable))  # fork\n" in owner
  assert "      return turn_pullaway.apply(self, request)  # fork\n" in owner
  assert owner.index("turn_hold.rows(") < owner.index("turn_pullaway.rows(")
