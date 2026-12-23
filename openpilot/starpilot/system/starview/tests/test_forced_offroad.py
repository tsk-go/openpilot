"""Galaxy's replays and replay exports with Force Offroad, not only with the car turned off (forced_offroad.py, patch 122)."""
import inspect
import re
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.starpilot.replay import owner as replay_owner
from openpilot.starpilot.replay.owner import LiveAuthority
from openpilot.starpilot.system.starview import forced_offroad

MONO, BOOT = 1_000_000_000_000, 1_120_000_000_000


@pytest.fixture
def world(tmp_path, monkeypatch):
  """Upstream's own authority test's evidence: a fresh offroad comma, every panda in noOutput (test_owner.py)."""
  for mod in ("openpilot.starpilot.replay.owner", "openpilot.starpilot.system.starview.forced_offroad"):
    monkeypatch.setattr(mod + ".time.monotonic_ns", lambda: MONO)
    monkeypatch.setattr(mod + ".time.clock_gettime_ns", lambda _: BOOT)
  params = SimpleNamespace(get_param_path=lambda key: str(tmp_path / key))
  (tmp_path / "IsOffroad").write_bytes(b"1")
  (tmp_path / "IsEngaged").write_bytes(b"0")
  panda = SimpleNamespace(pandaType="dos", safetyModel="noOutput", controlsAllowed=False, ignitionLine=False, ignitionCan=False)

  class Snapshot(dict):
    pass

  sm = Snapshot(deviceState=SimpleNamespace(started=False), pandaStates=[panda])
  sm.seen = dict.fromkeys(sm, True)
  sm.alive = dict.fromkeys(sm, True)
  sm.valid = dict.fromkeys(sm, True)
  sm.logMonoTime = {"deviceState": MONO - 100_000_000, "pandaStates": BOOT - 100_000_000}
  sm.recv_time = dict.fromkeys(sm, (MONO - 10_000_000) / 1e9)
  sm.device_offset_ns = BOOT - MONO
  sm.after_mono_ns = MONO - 2_000_000_000
  inner = object.__new__(LiveAuthority)
  inner.params = params
  inner.evidence = SimpleNamespace(snapshot=lambda: sm)
  mode = {"offroad": True}
  closed = []
  inner.close = lambda: closed.append(1)
  auth = forced_offroad.Authority(inner, params, mode=lambda p: mode["offroad"])
  return SimpleNamespace(auth=auth, inner=inner, panda=panda, sm=sm, mode=mode, params=tmp_path, closed=closed)


def test_the_car_off_is_upstreams_answer(world):
  world.mode["offroad"] = False
  assert world.inner.allowed() and world.auth.allowed()


def test_force_offroad_with_the_ignition_on_lets_a_replay_run(world):
  world.panda.ignitionCan = True
  assert not world.inner.allowed()        # upstream: "Turn off the vehicle before replaying a drive"
  assert world.auth.allowed()             # ours, with Force Offroad
  world.mode["offroad"] = False           # Auto, the car on and not onroad yet: still upstream's no
  assert not world.auth.allowed()


@pytest.mark.parametrize("field,bad", [("controlsAllowed", True), ("safetyModel", "toyota"), ("safetyModel", "elm327"),
                                       ("pandaType", "unknown")])
def test_openpilot_able_to_drive_is_never_enough(world, field, bad):
  world.panda.ignitionLine = True
  setattr(world.panda, field, bad)
  assert not world.auth.allowed()


def test_upstreams_other_checks_still_hold(world):
  world.panda.ignitionLine = True
  assert world.auth.allowed()
  world.sm["deviceState"].started = True
  assert not world.auth.allowed()
  world.sm["deviceState"].started = False
  (world.params / "IsOffroad").write_bytes(b"0")
  assert not world.auth.allowed()
  (world.params / "IsOffroad").write_bytes(b"1")
  (world.params / "IsEngaged").write_bytes(b"1")
  assert not world.auth.allowed()
  (world.params / "IsEngaged").write_bytes(b"0")
  (world.params / "DoReboot").write_bytes(b"1")
  assert not world.auth.allowed()
  (world.params / "DoReboot").write_bytes(b"0")
  world.sm.alive["deviceState"] = False
  assert not world.auth.allowed()
  world.sm.alive["deviceState"] = True
  world.inner.evidence = world.auth.evidence = SimpleNamespace(snapshot=lambda: None)
  assert not world.auth.allowed()


def test_close_closes_upstreams(world):
  world.auth.close()
  assert world.closed == [1]


def test_the_force_drive_state_is_read_from_the_managers_record(monkeypatch):
  from openpilot.starpilot.drive_state import owner as ds
  from openpilot.starpilot.drive_state.resolver import Mode
  for mode, want in ((Mode.OFFROAD, True), (Mode.AUTO, False), (Mode.ONROAD, False)):
    monkeypatch.setattr(ds.DriveStateOwner, "snapshot", lambda self, m=mode: ds.State(m, "a" * 32, True))
    assert forced_offroad.forced_offroad(object()) is want
  monkeypatch.setattr(ds.DriveStateOwner, "snapshot", lambda self: ds.State(Mode.OFFROAD, None, False))
  assert forced_offroad.forced_offroad(object()) is False      # no manager: not available
  monkeypatch.setattr(ds.DriveStateOwner, "snapshot", lambda self: (_ for _ in ()).throw(OSError("x")))
  assert forced_offroad.forced_offroad(object()) is False


def _norm(src: str) -> str:
  return re.sub(r"\s+", " ", src).strip()


def test_the_copy_is_upstreams_allowed_with_fresh_offroad():
  """If this fails after a sync, upstream changed LiveAuthority.allowed: copy it again into _allowed_offroad."""
  theirs = textwrap.dedent(inspect.getsource(LiveAuthority.allowed))
  theirs = theirs.replace("def allowed(self):", "def _allowed_offroad(self):").replace("fresh_parked", "fresh_offroad")
  ours = inspect.getsource(forced_offroad._allowed_offroad)
  assert _norm(ours) == _norm(theirs)
  # and upstream's own rule is still "ignition off": fresh_parked is fresh_offroad plus no ignition
  from openpilot.starpilot import parked_evidence
  assert "not any(evidence.panda_ignition) and fresh_offroad(" in inspect.getsource(parked_evidence.fresh_parked)


def test_the_hook_is_in_place():
  src = Path(replay_owner.__file__).read_text()
  assert "from openpilot.starpilot.system.starview import forced_offroad  # fork" in src
  main = inspect.getsource(replay_owner.main)
  lines = [line.strip() for line in main.splitlines()]
  i = lines.index("authority = LiveAuthority(params)")
  assert lines[i + 1].startswith("authority = forced_offroad.Authority(authority, params)  # fork")
  assert "authority=authority.allowed" in main and "authority.close()" in main
