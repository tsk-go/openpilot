"""The comma four's model confidence on the tablet (patch 92, Dec 9; owner: "under device something that it's not on
the tablet ... confidence ball").

The comma four shows how sure the driving model is as a ball on its side rail (StarPilot's rail widget,
onroad_compact_widgets.MiciSidebarWidgets._confidence_ball; comma's own moving ball is mici's confidence_ball.py, same
colours): green when sure, yellow, red when very unsure, grey with openpilot off, white while the driver overrides. The
tablet draws its own widget for it (StarView's "Model confidence"), so starviewd works out the comma's value and colour
here, 10x a second, from messages it already relays to the tablet (modelV2, selfdriveState, carControl), and sends them
as "conf" / "confLv" in the params snapshot's "i" block.

Upstream's rules (runtime_snapshot `_model_confidence`, `model_confidence_engaged` / `_overriding`, the rail widget):
  value     (1 - max(brakeDisengageProbs)) x (1 - max(steerOverrideProbs)) of the newest modelV2 (None if missing or
            out of 0..1)
  engaged   selfdriveState.enabled, or openpilot steering (carControl.latActive: Always On Lateral too)
  overriding selfdriveState.state preEnabled / overriding
  filter    first order, 0.5 s, toward the value while engaged or overriding, else toward -0.5 (the ball sinks); back
            to -0.5 at once when the model's messages jump (back in time, or a gap: 0.2 s on the comma, which sees every
            frame; 0.5 s here, sampling 10x a second)
  colour    overriding -> "over" (white to grey); not engaged or no value -> "off" (dark grey); else the filtered value
            over 0.5 -> "hi" (cyan to green), over 0.2 -> "mid" (yellow to orange), else "lo" (red to pink)
"conf" is the filtered value (0 - 1, two decimals) while engaged or overriding, else None; nothing fresh from selfdriveState (car
off, openpilot down) -> confLv "" and the tablet shows nothing.
"""
from __future__ import annotations

import math

from openpilot.cereal import messaging

FRESH_S = 1.0          # selfdriveState / carControl: 10 - 100 Hz; older = not driving
MODEL_FRESH_S = 0.5    # modelV2 is 20 Hz
RC_S = 0.5             # upstream's FirstOrderFilter(-0.5, 0.5, 1 / fps)
SINK = -0.5
JUMP_NS = 500_000_000  # the rail widget resets on a stamp back in time or 0.2 s on (it sees every frame; this samples 10x a second)
SOURCES = ("modelV2", "selfdriveState", "carControl")
NONE, OFF, OVER, HI, MID, LO = "", "off", "over", "hi", "mid", "lo"


def _decode(last_raw: dict, name: str, now: float, fresh: float):
  t, raw = last_raw.get(name, (None, None))
  if t is None or raw is None or not 0 <= now - t < fresh:
    return None
  return messaging.log_from_bytes(raw)


def model_value(model) -> float | None:
  """runtime_snapshot._model_confidence (the same lines: a test compares them)"""
  try:
    predictions = model.meta.disengagePredictions
    brake = [float(value) for value in predictions.brakeDisengageProbs]
    steer = [float(value) for value in predictions.steerOverrideProbs]
    if not brake or not steer or any(not math.isfinite(value) or not 0 <= value <= 1 for value in (*brake, *steer)):
      return None
    return (1 - max(brake)) * (1 - max(steer))
  except (AttributeError, TypeError, ValueError, OverflowError):
    return None


def level(x: float, *, value: float | None, engaged: bool, overriding: bool) -> str:
  """mici's confidence_colors, by name"""
  if value is not None and overriding:
    return OVER
  if value is None or not engaged:
    return OFF
  return HI if x > 0.5 else MID if x > 0.2 else LO


class Confidence:
  def __init__(self) -> None:
    self.x = SINK
    self._t: float | None = None
    self._stamp: int | None = None
    self.level, self.value = NONE, None

  def update(self, last_raw: dict, now: float) -> tuple[str, float | None]:
    """last_raw: starviewd's {service: (arrival monotonic s, raw Event bytes)}; now: monotonic s."""
    try:
      self.level, self.value = self._judge(last_raw, now)
    except Exception:
      self.level, self.value = NONE, None
    return self.level, self.value

  def _judge(self, last_raw: dict, now: float) -> tuple[str, float | None]:
    sd = _decode(last_raw, "selfdriveState", now, FRESH_S)
    if sd is None:
      self.x, self._t, self._stamp = SINK, None, None
      return NONE, None
    selfdrive = sd.selfdriveState
    cc = _decode(last_raw, "carControl", now, FRESH_S)
    model = _decode(last_raw, "modelV2", now, MODEL_FRESH_S)
    stamp = int(model.logMonoTime) if model is not None else None
    value = model_value(model.modelV2) if model is not None else None
    if value is None or self._stamp is not None and stamp is not None and (stamp < self._stamp or stamp - self._stamp > JUMP_NS):
      self.x = SINK
    self._stamp = stamp
    engaged = bool(selfdrive.enabled) or bool(cc is not None and cc.carControl.latActive)
    overriding = str(selfdrive.state) in ("preEnabled", "overriding")
    target = value if value is not None and (engaged or overriding) else SINK
    dt = 0.1 if self._t is None else min(max(now - self._t, 0.0), 0.5)
    self._t = now
    self.x += (target - self.x) * dt / (RC_S + dt)
    lv = level(self.x, value=value, engaged=engaged, overriding=overriding)
    return lv, (round(min(max(self.x, 0.0), 1.0), 2) if lv != OFF else None)
