"""StarView's live video kept on against webrtcd's start-up teardown (live_hold.py, patch 90)."""
import asyncio
import os
from pathlib import Path

from openpilot.starpilot.system.starview import live_hold, starviewd


def test_hold_is_fresh_only_while_renewed(tmp_path):
  hold = str(tmp_path / "hold")
  assert not live_hold.held(hold)
  live_hold.mark(True, hold)
  assert live_hold.held(hold)
  live_hold.mark(True, hold, now=100.0)
  assert live_hold.held(hold, now=100.0 + live_hold.FRESH_S - 0.1)
  assert not live_hold.held(hold, now=100.0 + live_hold.FRESH_S + 0.1)    # starviewd gone: webrtcd as upstream's
  live_hold.mark(False, hold)
  assert not os.path.exists(hold)
  live_hold.mark(False, hold)                                              # nothing to remove: no error
  Path(hold).write_text("garbage")
  assert not live_hold.held(hold)


def _run_teardown(webrtcd, monkeypatch, held, streams=()):
  """webrtcd's own schedule_teardown on a real event loop; what it writes to IsLiveStreaming."""
  writes = []

  class FakeParams:
    def put_bool(self, key, value):
      writes.append((key, value))

  monkeypatch.setattr(webrtcd, "Params", FakeParams)
  monkeypatch.setattr(webrtcd.live_hold, "held", lambda: held)
  state = webrtcd.ServerState()
  state.streams.update({f"s{i}": s for i, s in enumerate(streams)})

  async def go():
    webrtcd.schedule_teardown(state, 0.01)
    await asyncio.sleep(0.05)
  asyncio.run(go())
  return writes


def test_webrtcd_leaves_starviews_live_video_on(monkeypatch):
  from openpilot.system.webrtc import webrtcd
  assert _run_teardown(webrtcd, monkeypatch, held=True) == []
  assert _run_teardown(webrtcd, monkeypatch, held=False) == [("IsLiveStreaming", False)]   # upstream's teardown


def test_webrtcd_hook_in_place():
  src = Path(__file__).parents[5].joinpath("openpilot/system/webrtc/webrtcd.py").read_text()
  assert "from openpilot.starpilot.system.starview import live_hold  # fork" in src
  clear = src[src.index("def schedule_teardown"):src.index("state.teardown = asyncio.get_running_loop()")]
  assert clear.index("if live_hold.held():") < clear.index('Params().put_bool("IsLiveStreaming", False)')
  # upstream's start-up teardown this guards against (12cd7385a9); if it goes, this hook may go too
  assert "loop.call_soon(schedule_teardown, state, 30.0)" in src


def test_starviewd_renews_the_hold_every_second():
  src = Path(starviewd.__file__).read_text()
  tick = src[src.index("  def openpilot_tick(self):"):src.index("  def drive_hold_tick(self):")]
  assert "live_hold.mark(bool(self.live) and not down)" in tick
  loop = src[src.index("def tablet_flag_thread(hub):"):]
  assert "hub.openpilot_tick()" in loop[:loop.index("\ndef ")]
