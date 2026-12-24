"""The comma four's model confidence for the tablet's Model confidence widget (confidence.py, patch 92)."""
import inspect
from pathlib import Path

from openpilot.cereal import messaging
from openpilot.starpilot.system.starview import confidence as cf
from openpilot.starpilot.system.starview import starviewd

ROOT = Path(cf.__file__).resolve().parents[3]


def _model(brake=0.05, steer=0.05, t_ns=1_000_000_000):
  m = messaging.new_message("modelV2")
  m.logMonoTime = t_ns
  p = m.modelV2.meta.disengagePredictions
  p.brakeDisengageProbs = [brake / 2, brake]
  p.steerOverrideProbs = [steer, steer / 2]
  return m.to_bytes()


def _selfdrive(enabled=True, state="enabled"):
  m = messaging.new_message("selfdriveState")
  m.selfdriveState.enabled = enabled
  m.selfdriveState.state = state
  return m.to_bytes()


def _cc(lat=True):
  m = messaging.new_message("carControl")
  m.carControl.latActive = lat
  return m.to_bytes()


def _raw(now, *, model=None, selfdrive=None, cc=None):
  out = {}
  for name, raw in (("modelV2", model), ("selfdriveState", selfdrive), ("carControl", cc)):
    if raw is not None:
      out[name] = (now, raw)
  return out


def _run(c, seconds, start=0.0, **kw):
  """10x a second like starviewd's edge_tick; the model's stamp moves with the clock."""
  out = []
  for i in range(int(seconds * 10)):
    now = start + i / 10
    model = kw.get("model", lambda t: _model(t_ns=int(t * 1e9) + 1))
    out.append(c.update(_raw(now, model=model(now) if model else None, selfdrive=kw.get("selfdrive", _selfdrive()),
                             cc=kw.get("cc", _cc())), now))
  return out


def test_nothing_without_a_drive():
  c = cf.Confidence()
  assert c.update({}, 1.0) == ("", None)
  assert c.update(_raw(1.0, model=_model()), 1.0) == ("", None)      # no selfdriveState: car off / openpilot down
  stale = _raw(0.0, selfdrive=_selfdrive(), model=_model())
  assert c.update(stale, 0.0 + cf.FRESH_S + 0.1) == ("", None)


def test_engaging_rises_red_yellow_green_like_the_comma():
  """The ball starts low (-0.5) and rises toward the model's value with the 0.5 s filter: red, then yellow, then green."""
  c = cf.Confidence()
  out = _run(c, 3.0)
  levels = [lv for lv, _ in out]
  assert levels[0] == "lo" and "mid" in levels and levels[-1] == "hi"
  assert levels.index("mid") < levels.index("hi")
  expected = (1 - 0.05) * (1 - 0.05)
  assert abs(out[-1][1] - round(expected, 2)) <= 0.01
  assert all(0 <= v <= 1 for _, v in out)


def test_levels_and_colours_follow_mici():
  assert cf.level(0.9, value=0.9, engaged=True, overriding=False) == "hi"
  assert cf.level(0.5, value=0.5, engaged=True, overriding=False) == "mid"   # over 0.5 for green
  assert cf.level(0.21, value=0.2, engaged=True, overriding=False) == "mid"
  assert cf.level(0.2, value=0.2, engaged=True, overriding=False) == "lo"
  assert cf.level(0.9, value=0.9, engaged=False, overriding=False) == "off"
  assert cf.level(0.9, value=None, engaged=True, overriding=False) == "off"
  assert cf.level(0.9, value=0.9, engaged=True, overriding=True) == "over"


def test_disengaged_sinks_and_always_on_lateral_counts_as_engaged():
  c = cf.Confidence()
  _run(c, 3.0)
  lv, v = c.update(_raw(3.0, model=_model(t_ns=3_000_000_001), selfdrive=_selfdrive(False, "disabled"), cc=_cc(False)), 3.0)
  assert (lv, v) == ("off", None) and c.x < 0.9
  c2 = cf.Confidence()     # cruise on, not set: openpilot steers (latActive) with selfdrive disabled
  out = _run(c2, 3.0, selfdrive=_selfdrive(False, "disabled"), cc=_cc(True))
  assert out[-1][0] == "hi"


def test_override_is_white_with_the_value():
  c = cf.Confidence()
  _run(c, 3.0)
  lv, v = c.update(_raw(3.0, model=_model(t_ns=3_000_000_001), selfdrive=_selfdrive(True, "overriding")), 3.0)
  assert lv == "over" and v is not None and v > 0.8


def test_unsure_model_and_bad_numbers():
  c = cf.Confidence()
  out = _run(c, 3.0, model=lambda t: _model(brake=0.8, steer=0.2, t_ns=int(t * 1e9) + 1))
  assert out[-1] == ("lo", 0.16)    # (1 - 0.8) x (1 - 0.2): red
  out = _run(cf.Confidence(), 3.0, model=lambda t: _model(brake=0.5, steer=0.1, t_ns=int(t * 1e9) + 1))
  assert out[-1] == ("mid", 0.45)   # 0.5 x 0.9: yellow
  assert cf.model_value(messaging.log_from_bytes(_model(brake=1.5)).modelV2) is None
  c = cf.Confidence()
  assert c.update(_raw(0.0, model=_model(brake=1.5), selfdrive=_selfdrive(), cc=_cc()), 0.0) == ("off", None)


def test_a_model_gap_or_a_stamp_back_in_time_sinks_it_again():
  c = cf.Confidence()
  _run(c, 3.0)
  assert c.x > 0.8
  c.update(_raw(3.0, model=_model(t_ns=1), selfdrive=_selfdrive(), cc=_cc()), 3.0)   # back in time
  assert c.x < 0
  _run(c, 3.0, start=3.1)
  assert c.x > 0.8
  c.update(_raw(7.0, selfdrive=_selfdrive(), cc=_cc()), 7.0)                         # no model at all
  assert c.x == cf.SINK


def test_upstream_rules_are_still_these():
  """confidence.py copies upstream's value, engaged / overriding and colour thresholds: re-check them at every sync."""
  snapshot = (ROOT / "starpilot/ui/runtime_snapshot.py").read_text()
  ours = inspect.getsource(cf.model_value)
  start = snapshot.index("def _model_confidence(")
  theirs = snapshot[start:snapshot.index("\n\n\n", start)]
  body = lambda s: s[s.index("  try:"):]  # noqa: E731
  assert body(theirs).rstrip() == body(ours).rstrip()
  # Dec 23: upstream's own branch for Rivian factory cruise (rivian_factory_cruise); every other car is as before
  assert ("model_confidence_engaged=(display_lat_active if rivian_factory_cruise else " +
          "bool(getattr(display_selfdrive, 'enabled', False)))") in snapshot
  assert ("model_confidence_overriding=(not rivian_factory_cruise or display_lat_active) and\n" +
          "                           str(getattr(display_selfdrive, 'state', '')) in ('preEnabled', 'overriding')") in snapshot
  assert "rivian_factory_cruise = cp is not None and getattr(cp, 'brand', '') == 'rivian'" in snapshot
  widget = (ROOT / "starpilot/ui/onroad_compact_widgets.py").read_text()
  assert "engaged = state.model_confidence_engaged or state.lateral_active" in widget
  assert "target = value if value is not None and (engaged or overriding) else -0.5" in widget
  colours = (ROOT / "selfdrive/ui/mici/onroad/__init__.py").read_text()
  i = colours.index("def confidence_colors(")
  rules = [line.strip() for line in colours[i:colours.index("\n\n\n", i)].splitlines()[1:] if line.strip().startswith("if ")]
  assert rules == ["if overriding:", "if not engaged:", "if value > 0.5:", "if value > 0.2:"]


def test_starviewd_sends_it():
  src = Path(starviewd.__file__).read_text()
  assert "self.conf = self.conf_state.update(self.last_raw, now)" in src           # 10x a second in edge_tick
  assert "**self.live_info()," in src                                               # the "i" block
  assert '"confLv": lv, "conf": value' in src                                      # live_info, laid over at pushes
  assert set(cf.SOURCES) <= {"modelV2", "selfdriveState", "carControl"}            # the tablet subscribes to these


def test_a_new_colour_goes_out_at_once_without_rebuilding_the_snapshot(monkeypatch):
  """The real data socket: the once-a-second snapshot, then a colour change pushed within ~0.2 s, laid over the cached
  snapshot (no new build)."""
  import asyncio
  import json
  import time
  from aiohttp import web
  from aiohttp.test_utils import TestClient, TestServer

  class Hub:
    builds = 0
    live = {"edge": "", "confLv": "lo", "conf": 0.10}

    def params_snapshot(self):
      Hub.builds += 1 if not hasattr(self, "_snap") else 0
      self._snap = getattr(self, "_snap", {"type": "params", "p": {"A": 1}, "i": {"onroad": True, "edge": "", "confLv": "", "conf": None}})
      return self._snap

    def live_info(self):
      return dict(self.live)

    def add_data(self, c): pass
    def remove_data(self, c): pass
    def recompute_wanted(self): pass

  monkeypatch.setattr(starviewd, "require_paired", lambda request: None)
  monkeypatch.setattr(starviewd, "hello", lambda hub: {"type": "hello"})

  async def main():
    app = web.Application()
    app["hub"] = hub = Hub()
    app.add_routes([web.get("/data", starviewd.ws_data)])
    async with TestClient(TestServer(app)) as client:
      ws = await client.ws_connect("/data")
      assert json.loads((await ws.receive()).data)["type"] == "hello"
      first = json.loads((await ws.receive(timeout=2)).data)
      assert first["i"]["confLv"] == "lo" and first["i"]["conf"] == 0.10 and first["i"]["onroad"] and first["p"] == {"A": 1}
      await asyncio.sleep(0.3)
      t0 = time.monotonic()
      hub.live = {"edge": "", "confLv": "mid", "conf": 0.21}        # a new colour: at once
      msg = json.loads((await ws.receive(timeout=2)).data)
      assert msg["i"]["confLv"] == "mid" and msg["i"]["conf"] == 0.21 and time.monotonic() - t0 < 0.4
      assert hub.builds == 1                                         # laid over the cached snapshot
      await ws.close()
  asyncio.run(main())
