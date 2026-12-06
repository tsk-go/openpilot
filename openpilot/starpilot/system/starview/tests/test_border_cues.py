"""The status border's pulse for the tablet (border_cues.py): upstream's curve-slowdown and Boost cues (Dec 6)."""
from pathlib import Path

from openpilot.cereal import messaging
from openpilot.starpilot.system.starview import border_cues as bc, starviewd

NOW = 100.0


def ev(service, fill=None, t=NOW):
  m = messaging.new_message(service)
  if fill is not None:
    fill(getattr(m, service))
  return (t, m.to_bytes())


def base(*, long_active=True, experimental=True, alert="none", gas=False, v_ego=20.0, v_cruise_kph=100.0):
  def sd(s):
    s.experimentalMode = experimental
    s.alertSize = alert

  def cc(c):
    c.longActive = long_active
    c.enabled = long_active

  def cs(c):
    c.gasPressed = gas
    c.vEgo = v_ego
    c.vCruise = v_cruise_kph
  return {"selfdriveState": ev("selfdriveState", sd), "carControl": ev("carControl", cc), "carState": ev("carState", cs)}


def boost_plans(raw, *, boost=0.3, a_target=0.5, should_stop=False, version=1):
  def lp(p):
    p.version = version
    p.extraBoostMps2 = boost

  def plan(p):
    p.aTarget = a_target
    p.shouldStop = should_stop
  raw["starpilotLongitudinalPlan"] = ev("starpilotLongitudinalPlan", lp)
  raw["longitudinalPlan"] = ev("longitudinalPlan", plan)
  return raw


def slc(raw, *, glow=False, configured=True, reason="", status_code=0, choice="conditionalExperimental", traffic=False):
  def fill(s):
    c = s.curve
    c.version, c.sessionId, c.sequence = 1, "abc", 5
    c.observedMonoTime, c.validUntilMonoTime, c.modelMonoTime = 2_000_000_000, 2_050_000_000, 1_990_000_000
    c.configured, c.documentValid, c.glow = configured, True, glow
    c.comfortAccel = 2.0
    c.reason, c.plannerStatus, c.persistenceStatus = "x", "y", "z"
    m = s.conditionalMode
    m.choice = choice
    m.reason = reason
    m.statusCode = status_code
    s.trafficMode.effective = traffic
  raw["slcState"] = ev("slcState", fill)
  return raw


def test_nothing_without_the_drive():
  assert bc.cue({}, NOW) == bc.NONE
  assert bc.cue(base(long_active=False), NOW) == bc.NONE


def test_boost_while_end_to_end_pushes():
  assert bc.cue(boost_plans(base()), NOW) == bc.BOOST
  assert bc.cue(boost_plans(base(), boost=0.05), NOW) == bc.NONE          # under upstream's 0.08 m/s2
  assert bc.cue(boost_plans(base(), a_target=-0.2), NOW) == bc.NONE       # the plan slows
  assert bc.cue(boost_plans(base(), should_stop=True), NOW) == bc.NONE
  assert bc.cue(boost_plans(base(), version=0), NOW) == bc.NONE
  assert bc.cue(boost_plans(base(experimental=False)), NOW) == bc.NONE   # Chill: no Boost
  assert bc.cue(boost_plans(base(gas=True)), NOW) == bc.NONE             # the driver's foot
  assert bc.cue(boost_plans(base(alert="small")), NOW) == bc.NONE
  assert bc.cue(slc(boost_plans(base()), traffic=True), NOW) == bc.NONE  # Traffic Mode
  assert bc.cue(slc(boost_plans(base()), reason="cem_hold", status_code=8), NOW) == bc.NONE   # CEM stop


def test_curve_glow_and_cem_curve():
  assert bc.cue(slc(base(), glow=True), NOW) == bc.CURVE
  assert bc.cue(slc(base(), glow=True, configured=False), NOW) == bc.NONE
  assert bc.cue(slc(base(long_active=False), glow=True), NOW) == bc.NONE
  # Conditional Mode holding for a curve, under the set speed by more than 1 m/s
  assert bc.cue(slc(base(v_ego=20.0, v_cruise_kph=100.0), reason="cem_hold", status_code=3), NOW) == bc.CURVE
  assert bc.cue(slc(base(v_ego=27.5, v_cruise_kph=100.0), reason="cem_hold", status_code=3), NOW) == bc.NONE
  assert bc.cue(slc(base(), reason="cem_curve"), NOW) == bc.CURVE
  assert bc.cue(slc(base(gas=True), reason="cem_curve"), NOW) == bc.NONE


def test_curve_wins_over_boost():
  assert bc.cue(slc(boost_plans(base()), glow=True), NOW) == bc.CURVE


def test_stale_inputs_give_nothing():
  raw = boost_plans(base())
  raw["carControl"] = (NOW - 5, raw["carControl"][1])
  assert bc.cue(raw, NOW) == bc.NONE
  raw = boost_plans(base())
  raw["starpilotLongitudinalPlan"] = (NOW - 5, raw["starpilotLongitudinalPlan"][1])
  assert bc.cue(raw, NOW) == bc.NONE


def test_unreadable_bytes_give_nothing():
  raw = base()
  raw["carState"] = (NOW, b"\x00garbage")
  assert bc.cue(raw, NOW) == bc.NONE


def test_starviewd_sends_the_cue():
  """10x a second from the relay loop into the params snapshot's \"i\" block, pushed at once when it changes."""
  src = Path(starviewd.__file__).read_text()
  assert "self.edge_tick(now)" in src
  assert "border_cues.cue(self.last_raw, now)" in src
  assert 'edge=getattr(self, "edge_cue", border_cues.NONE)' in src     # in the "i" block
  assert "hub.invalidate_params_snapshot()" in src                    # a new cue goes out at once
  assert set(bc.SOURCES) <= set(starviewd.compat.BUILT["starpilotPlan"]) | {"longitudinalPlan", "carState", "carControl",
                                                                              "selfdriveState"}
