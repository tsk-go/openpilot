"""The comma's new status border on the tablet: which pulse to show (patch 89, Dec 6; upstream's Dec 7 rules).

Upstream's border (starpilot/ui/status_edge.py) pulses red / orange / yellow five times when a curve slowdown starts
and breathes green while Extra Boost pushes. The tablet draws the border itself; what it can't see is when the comma's
own UI would pulse, so starviewd works that out here, 10x a second, from the messages it already relays to the tablet,
and sends it as "edge" in the params snapshot's "i" block - pushed at once when it changes.

Upstream's rules as the comma four draws them (onroad.py `_compact`: `compact_edge_state`, `_boost_state`;
onroad_conditional's `boost_display_allowed`, `BoostDisplay`; runtime_snapshot's `extra_boost_valid` and
`e2e_slowdown`), from slcState, starpilotLongitudinalPlan, longitudinalPlan, carState, carControl and selfdriveState:
  curve  the curve controller's glow (configured + glow) while openpilot drives the pedals, or Conditional Mode
         holding the van under the set speed for a curve (CEM "curve" hold, more than 1 m/s under the set speed);
  boost  Boost shown: Extra Boost at least 0.12 m/s2 for 1.25 s turns it on, under 0.06 m/s2 for 0.5 s turns it off
         (upstream's BoostDisplay, Dec 6 "Smooth the comma four Boost indicator"); any moment Boost isn't valid (End to
         End off, a slowdown shown, the plan not accelerating, a brake / gas press...) turns it off at once;
  ""     no pulse, but a Boost breath under way may finish (upstream's glow finishes the breath it is in);
  off    Boost not allowed now (openpilot off the pedals, the driver's foot or hands, Traffic Mode, a slowdown or stop
         shown, an alert, a curve): a breath under way stops at once.
A curve wins over Boost. Alerts stop both, except the notices the comma four keeps its border animated through (a
personality or drive-mode change, a bookmark: small or mid, not critical, no prompt, no visual alert; upstream Dec 6
"Keep the comma four border animated through informational notices"). Anything stale or unreadable -> "off".
Upstream's timestamp pairing between the plans is left out: the tablet's pulse is a picture, not a control input.

The border's colour (Dec 18, owner: "add it back but to make sure it's the same way that's on the device of course don't
use the same pixels"): StarView 2.97.0 had taken the border away - the tablet worked its colour out itself and with End
to End always on (Dec 16) it was always orange. Now the comma works it out as the comma four does (onroad.py
`displayed_edge_color` / `axis_status_color` on `compact_edge_state`, runtime_snapshot's inputs) and sends it as "edgeC"
(rrggbb) in the "i" block; the tablet draws it in its own frame. `Cues.color`:
  off       dark blue (18, 40, 57): openpilot not steering or driving the pedals, or an alert showing (not the notices
            above; with Always On Lateral latched or the driver overriding only a critical or full-screen one);
  override  grey: the driver steering while openpilot steers, or the gas while openpilot (or stock cruise) drives the
            pedals - not the first moments of a hand-over (the gas already down as cruise engages, the wheel held as
            Always On Lateral takes it);
  slow      orange: openpilot drives the pedals and End to End shows a slowdown - a stop, a slower lead, the curve
            controller, a speed-limit ceiling, or a plain slowdown deep or long enough (runtime_snapshot's e2e_slowdown
            with _show_generic_slowdown);
  traffic   red: Traffic Mode while openpilot drives the pedals;
  engaged   green: steering and pedals (or steering with the car's own cruise);
  aol       teal: Always On Lateral steering alone;
  long      pink: the pedals alone.
Left out as they never show on this fork's comma four: Conditional Mode's colours (gone upstream Dec 16; its border
state only comes from replays), the Ioniq 6's switchback purple and the Subaru-only "AOL armed at a stop".
Always On Lateral's latch comes from aolAxisState (desiredLateral; selfdrived sends it only while AOL runs: none = not
known, which counts as latched, as upstream's None does). "" = nothing to show (the car off, inputs stale).
"""
from __future__ import annotations

import json
import math
import time

from openpilot.cereal import messaging
from openpilot.starpilot.saved_source import read_saved

NONE, CURVE, BOOST, OFF = "", "curve", "boost", "off"
FRESH_S = 1.0                   # every input is 10 - 100 Hz; older = not driving / not known
CURVE_SLOWING_DELTA_MPS = 1.0   # upstream's onroad_conditional.CURVE_SLOWING_DELTA_MPS
CEM_HOLD_CURVE, CEM_HOLD_STOP = 3, 8   # onroad_conditional._CEM_HOLD_REASONS
SLOWDOWN_A = -0.15              # runtime_snapshot: a plan target under this is a slowdown shown ...
GENERIC_SHOW_A, GENERIC_HOLD_A, GENERIC_HOLD_S = -0.45, -0.30, 0.75   # ... a plain one only this deep / this long
INFO_NOTICES = ("personalityChanged/warning", "driveModeChanged/warning", "userBookmark/permanent", "turnLeft/info",
                "turnRight/info")   # onroad.compact_edge_state's notices (is_personality_notice + info_notice)
# onroad.axis_status_color's colours, by name (the tablet gets the rgb)
COLORS = {"off": (18, 40, 57), "override": (145, 155, 149), "slow": (218, 111, 37), "traffic": (201, 34, 49),
          "engaged": (22, 127, 64), "aol": (10, 186, 181), "long": (255, 105, 180)}
SOURCES = ("slcState", "starpilotLongitudinalPlan", "longitudinalPlan", "carState", "carControl", "selfdriveState",
           "aolAxisState")
LAYOUT_KEY, LAYOUT_MAX_BYTES = "OnroadCustomizations", 512 * 1024   # Galaxy's onroad layout (onroad_customization.py)
COMPACT_WIDTH = 80              # onroad_border.compact_border's default "borderWidth" (the comma four)
WIDTH_EVERY_S = 5.0


class BorderWidth:
  """Galaxy's onroad layout "Border width" (50 - 100 %, steps of 5) for the tablet's frame (StarView 2.92.2 scales the
  comma four's border to the tablet with it, "edgeW" in the "i" block), and from the same layout its border animations
  (Visuals, Dec 22 sync: "Reduce border animations" - one sweep per change, glows kept - and "Turn off border
  animations" - the gradient alone; "edgeM" "reduce" / "off" / ""). Read at most every 5 s; unset or unreadable -> the
  comma four's 80 and full animations. Not through onroad_customization: that module pulls in raylib."""

  def __init__(self) -> None:
    self.value, self.motion, self._t = COMPACT_WIDTH, "", -1e9

  def _refresh(self, params, now: float | None) -> None:
    now = time.monotonic() if now is None else now
    if now - self._t >= WIDTH_EVERY_S:
      self._t = now
      layout = self._layout(params)
      self.value, self.motion = self._width(layout), self._motion(layout)

  def get(self, params, now: float | None = None) -> int:
    self._refresh(params, now)
    return self.value

  def motion_of(self, params, now: float | None = None) -> str:
    self._refresh(params, now)
    return self.motion

  @staticmethod
  def _layout(params) -> dict:
    try:
      raw, readable = read_saved(params, LAYOUT_KEY, LAYOUT_MAX_BYTES)
      layout = json.loads(raw) if readable and raw else {}
    except (AttributeError, OSError, TypeError, ValueError, UnicodeError, RecursionError):
      return {}
    return layout if isinstance(layout, dict) else {}

  @staticmethod
  def _width(layout: dict) -> int:
    width = layout.get("borderWidth", COMPACT_WIDTH)
    return width if type(width) is int and 50 <= width <= 100 and width % 5 == 0 else COMPACT_WIDTH

  @staticmethod
  def _motion(layout: dict) -> str:
    # status_edge.draw: "disableBorderAnimations" wins over "reduceBorderAnimations" (onroad_customization keeps only True)
    if layout.get("disableBorderAnimations") is True:
      return "off"
    return "reduce" if layout.get("reduceBorderAnimations") is True else ""

  @staticmethod
  def read(params) -> int:
    return BorderWidth._width(BorderWidth._layout(params))

  @staticmethod
  def read_motion(params) -> str:
    return BorderWidth._motion(BorderWidth._layout(params))


def width_for(hub) -> int:
  """starviewd's "i" block: the hub's BorderWidth (a hub built without one, as some tests do, gets the default)."""
  keeper = getattr(hub, "edge_width", None)
  return keeper.get(getattr(hub, "params", None)) if keeper is not None else COMPACT_WIDTH


def motion_for(hub) -> str:
  """starviewd's "i" block: the comma's border animations ("" full, "reduce", "off") from the hub's BorderWidth."""
  keeper = getattr(hub, "edge_width", None)
  return keeper.motion_of(getattr(hub, "params", None)) if keeper is not None else ""


class BoostDisplay:
  """Upstream's onroad_conditional.BoostDisplay (Dec 6), copied as it is: that module pulls in raylib."""

  def __init__(self) -> None:
    self.active = False
    self.edge_ns: int | None = None
    self.last_ns: int | None = None

  def update(self, now_ns: int, boost: float) -> bool:
    if (self.last_ns is not None and not 0 <= now_ns - self.last_ns <= 250_000_000) or not 0. < boost < float('inf'):
      self.active = False
      self.edge_ns = None
    self.last_ns = now_ns
    eligible = 0. < boost < float('inf') and (boost < .06 if self.active else boost >= .12)
    if not eligible:
      self.edge_ns = None
    elif self.edge_ns is None:
      self.edge_ns = now_ns
    elif now_ns - self.edge_ns >= (500_000_000 if self.active else 1_250_000_000):
      self.active = not self.active
      self.edge_ns = None
    return self.active


def _decode(last_raw: dict, name: str, now: float):
  t, raw = last_raw.get(name, (None, None))
  if t is None or raw is None or not 0 <= now - t < FRESH_S:
    return None
  return getattr(messaging.log_from_bytes(raw), name)


def _cem_reason(slc) -> str:
  try:
    mode = slc.conditionalMode
    if str(mode.choice) != "conditionalExperimental":
      return ""
    reason = str(mode.reason)
    if reason == "cem_hold":
      return {CEM_HOLD_CURVE: "cem_curve", CEM_HOLD_STOP: "cem_stop"}.get(int(mode.statusCode), "")
    return reason
  except Exception:
    return ""


def _curve(slc):
  try:
    from openpilot.starpilot.curve_speed.status import observation
    return observation(slc, int(slc.curve.observedMonoTime))   # judged when it was made; freshness is checked above
  except Exception:
    return None


def alert_shown(selfdrive) -> bool:
  """An alert that stops the border's pulses (compact_edge_state: the comma four keeps pulsing through notices)."""
  size = str(selfdrive.alertSize)
  if size == "none":
    return False
  status = int(selfdrive.alertStatus.raw) if hasattr(selfdrive.alertStatus, "raw") else int(selfdrive.alertStatus)
  visual = selfdrive.alertHudVisual
  visual = int(visual.raw) if hasattr(visual, "raw") else int(visual)
  notice = (str(selfdrive.alertType) in INFO_NOTICES and size in ("small", "mid") and status == 0 and visual == 0)
  return not notice


class SlowdownRule:
  """runtime_snapshot's e2e_slowdown while openpilot drives the pedals in End to End (the force-stop branch is covered by
  "Slowing"): a stop, a slower lead, the curve controller in charge, a speed-limit ceiling, or a plain slowdown deep or
  long enough (_show_generic_slowdown: -0.45 m/s2 at once, -0.30 held 0.75 s). Its own timer for each user."""

  def __init__(self) -> None:
    self.since: float | None = None   # a plain slowdown at -0.30 m/s2 or more since

  def check(self, plan, car, slc, curve, now: float) -> bool:
    if plan.shouldStop:
      self.since = None
      return True
    target = float(plan.aTarget)
    if not math.isfinite(target) or target >= SLOWDOWN_A:
      self.since = None
      return False
    source = str(plan.longitudinalPlanSource)
    if source in ("lead0", "lead1"):
      self.since = None
      return True
    if source == "cruise" and curve is not None and curve.applied and curve.controlling:
      self.since = None
      return True
    v_cruise = float(car.vCruise) / 3.6
    known = 0 < v_cruise < 250 / 3.6
    limit_braking = bool(slc is not None and known and slc.hasCeiling and float(slc.effectiveCap) < v_cruise)
    if source == "cruise" and known and float(car.vEgo) > v_cruise and not limit_braking:
      self.since = None
      return False                                       # coming down to the set speed: no slowdown shown
    if limit_braking:
      self.since = None
      return True
    if target > GENERIC_HOLD_A:
      self.since = None
      return False
    if self.since is None:
      self.since = now
    return target <= GENERIC_SHOW_A or now - self.since >= GENERIC_HOLD_S


def axis_color(*, lateral: bool, longitudinal_active: bool, overridden: bool, driver_override: bool, slowdown: bool,
               traffic: bool, stock_cruise: bool, initial_gas: bool = False, initial_steering: bool = False) -> str:
  """onroad.axis_status_color, by name (the branches this fork's comma four can show; see the module's notes)."""
  longitudinal = longitudinal_active or (initial_gas and overridden)
  if not (initial_gas or initial_steering) and (driver_override or overridden):
    return "override"
  if longitudinal and slowdown:
    return "slow"
  if longitudinal and traffic:
    return "traffic"
  if lateral and longitudinal:
    return "engaged"
  if lateral:
    return "engaged" if stock_cruise else "aol"
  if longitudinal:
    return "long"
  return "off"


def rgb(name: str) -> str:
  r, g, b = COLORS[name]
  return f"{r:02x}{g:02x}{b:02x}"


class Cues:
  """starviewd's border cue, kept between ticks (Boost's on / off timing), and the border's colour (`color`)."""

  def __init__(self) -> None:
    self.boost = BoostDisplay()
    self._slow = SlowdownRule()          # the pulse's
    self._color_slow = SlowdownRule()    # the colour's
    self.color = ""                      # rrggbb, "" = nothing to show
    self.long_control: bool | None = None   # CarParams.openpilotLongitudinalControl (starviewd, per drive); None = yes
    self._last_cruise: bool | None = None
    self._last_aol: bool | None = None
    self._initial_gas = False
    self._initial_steering = False

  def update(self, last_raw: dict, now: float) -> str:
    """last_raw: starviewd's {service: (arrival monotonic s, raw Event bytes)}; now: monotonic s."""
    try:
      cue, sample = self._judge(last_raw, now)
    except Exception:
      cue, sample = OFF, 0.
    try:
      self.color = self._color(last_raw, now)
    except Exception:
      self.color = ""
    active = self.boost.update(int(now * 1e9), sample)
    if cue == NONE and active:
      return BOOST
    return cue

  def _slowdown(self, plan, car, now: float, slc=None, curve=None) -> bool:
    return self._slow.check(plan, car, slc, curve, now)

  def _color(self, last_raw: dict, now: float) -> str:
    """displayed_edge_color(compact_edge_state(state)) for the comma four, as a rrggbb for the tablet."""
    selfdrive = _decode(last_raw, "selfdriveState", now)
    control = _decode(last_raw, "carControl", now)
    car = _decode(last_raw, "carState", now)
    if selfdrive is None or control is None or car is None:
      self._color_slow.since = None
      self._last_cruise = self._last_aol = None
      self._initial_gas = self._initial_steering = False
      return ""
    axis = _decode(last_raw, "aolAxisState", now)
    aol_latched = bool(axis.desiredLateral) if axis is not None else None
    long_control = self.long_control is not False
    lat_active = bool(control.latActive)
    long_active = bool(control.longActive)
    gas, steering = bool(car.gasPressed), bool(car.steeringPressed)
    overridden = bool(gas and selfdrive.enabled and str(selfdrive.state) == "overriding" and long_control)
    stock_cruise = bool(car.cruiseState.enabled and not long_control)
    cruise_active = long_active or overridden or stock_cruise
    # the first moments of a hand-over (runtime_snapshot's _initial_gas / _initial_steering)
    if not cruise_active or not gas or self._last_cruise is None:
      self._initial_gas = False
    elif not self._last_cruise:
      self._initial_gas = True
    self._last_cruise = cruise_active
    aol_active = lat_active and aol_latched is not False and not cruise_active
    if not aol_active or not steering:
      self._initial_steering = False
    elif self._last_aol is not True:
      self._initial_steering = self._last_aol is False
    self._last_aol = aol_active
    slc = _decode(last_raw, "slcState", now)
    plan = _decode(last_raw, "longitudinalPlan", now)
    slowdown = False
    if bool(selfdrive.experimentalMode) and long_active and not overridden and plan is not None:
      slowdown = self._color_slow.check(plan, car, slc, _curve(slc) if slc is not None else None, now)
    else:
      self._color_slow.since = None
    traffic = bool(slc is not None and slc.trafficMode.effective)
    driver_override = bool(lat_active and steering or cruise_active and gas)
    size = str(selfdrive.alertSize)
    critical = str(selfdrive.alertStatus) == "critical"
    alert = alert_shown(selfdrive)
    if alert and (not (driver_override or aol_latched) or critical or size == "full"):
      return rgb("off")
    handoff = not alert and not critical
    return rgb(axis_color(lateral=lat_active and aol_latched is not False, longitudinal_active=long_active,
                          overridden=overridden, driver_override=driver_override, slowdown=slowdown, traffic=traffic,
                          stock_cruise=stock_cruise, initial_gas=self._initial_gas and not steering and handoff,
                          initial_steering=self._initial_steering and handoff))

  def _judge(self, last_raw: dict, now: float) -> tuple[str, float]:
    selfdrive = _decode(last_raw, "selfdriveState", now)
    control = _decode(last_raw, "carControl", now)
    car = _decode(last_raw, "carState", now)
    if selfdrive is None or control is None or car is None:
      self._slow.since = None
      return OFF, 0.
    if alert_shown(selfdrive) or not control.longActive:
      self._slow.since = None
      return OFF, 0.
    overridden = bool(car.gasPressed)
    slc = _decode(last_raw, "slcState", now)
    reason = _cem_reason(slc) if slc is not None else ""
    curve = _curve(slc) if slc is not None else None
    if curve is not None and curve.configured and curve.glow:
      return CURVE, 0.
    v_cruise = float(car.vCruise)   # km/h
    if (reason == "cem_curve" and not overridden and 0 < v_cruise < 250 and
        float(car.vEgo) < v_cruise / 3.6 - CURVE_SLOWING_DELTA_MPS):
      return CURVE, 0.
    plan = _decode(last_raw, "longitudinalPlan", now)
    lp = _decode(last_raw, "starpilotLongitudinalPlan", now)
    e2e = bool(selfdrive.experimentalMode)
    slowdown = e2e and not overridden and plan is not None and self._slowdown(plan, car, now, slc, curve)
    steering = bool(control.latActive and car.steeringPressed)
    if (overridden or steering or slowdown or reason == "cem_stop" or
        (slc is not None and slc.trafficMode.effective)):
      return OFF, 0.
    # allowed: what Extra Boost adds now (0 = none, Boost goes off at once)
    if not e2e or plan is None or lp is None or lp.version != 1 or car.brakePressed:
      return NONE, 0.
    boost = float(lp.extraBoostMps2)
    if not (math.isfinite(boost) and boost > 0.) or plan.shouldStop or not float(plan.aTarget) > 0.:
      return NONE, 0.
    return NONE, boost
