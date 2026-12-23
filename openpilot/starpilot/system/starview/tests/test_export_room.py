"""Room for Galaxy's replay exports on a comma its deleter keeps full (export_room.py, patch 123)."""
import inspect
from collections import namedtuple
from pathlib import Path

import pytest

from openpilot.starpilot.replay import export
from openpilot.starpilot.system.starview import export_room

Usage = namedtuple("Usage", "total used free")
GB, MB = 1024 ** 3, 1024 ** 2


def budget(monkeypatch, total, free):
  monkeypatch.setattr(export.shutil, "disk_usage", lambda d: Usage(total, total - free, free))
  return export.disk_budget(Path("/data"))


def test_the_owners_comma_now_has_room(monkeypatch):
  # Dec 23: 9.5 GB free of 94.5 GB (decimal), upstream left an export 6 MB and one segment needs 29 MB
  total, free = int(94.5e9), int(9.5e9)
  segment = 60 * export.BITRATE_KBPS * 1000 // 8
  monkeypatch.setattr(export_room, "reserve", lambda usage, upstream: upstream)
  assert budget(monkeypatch, total, free) < segment              # upstream alone: refused
  monkeypatch.undo()
  room = budget(monkeypatch, total, free)
  assert room == (free - 5 * GB) // 2 and room > 2e9 and room > 60 * segment   # ~2 GB: an hour of video


def test_never_more_than_upstream_keeps(monkeypatch):
  # a small disk: upstream's 5 GB floor already, nothing changes
  assert budget(monkeypatch, 32 * GB, 6 * GB) == (6 * GB - 5 * GB) // 2
  assert budget(monkeypatch, 32 * GB, 4 * GB) == 0
  assert export_room.reserve(None, 3 * GB) == 3 * GB


def test_the_floor_is_the_deleters():
  from openpilot.system.loggerd import deleter
  assert export_room.FLOOR == deleter.MIN_BYTES
  # and the reason: upstream's export reserve is the deleter's own line, max(5 GB, 10 %)
  assert deleter.MIN_PERCENT == 10
  src = inspect.getsource(export.disk_budget)
  assert "max(5 * 1024 ** 3, math.ceil(usage.total * .1))" in src


def test_the_hook_is_in_place():
  src = Path(export.__file__).read_text()
  assert "from openpilot.starpilot.system.starview import export_room  # fork" in src
  lines = [line.strip() for line in inspect.getsource(export.disk_budget).splitlines()]
  i = next(n for n, line in enumerate(lines) if line.startswith("reserve = max("))
  assert lines[i + 1].startswith("reserve = export_room.reserve(usage, reserve)  # fork")
  assert lines[i + 2].startswith("return max(0, min(MAX_EXPORT_BYTES, (usage.free - reserve) // 2))")
  # the owner and the render worker both go through it
  from openpilot.starpilot.replay import owner
  assert owner.disk_budget is export.disk_budget
