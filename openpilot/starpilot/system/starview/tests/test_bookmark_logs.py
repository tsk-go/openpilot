"""The comma's logs for StarView's bookmark export (patch 113): which pieces, and only with the car off."""
import os

from openpilot.starpilot.system.starview import bookmark_logs
from openpilot.starpilot.system.starview.tests.test_starviewd_control import make_hub

T0 = 1_797_528_000.0   # a drive's first minute ends here


def drive(root, n=10, start=T0, route="000001c6--8409464079", log="rlog.zst"):
  """n one-minute segments of a drive, each log's file time its segment's end."""
  for i in range(n):
    d = root / f"{route}--{i}"
    d.mkdir()
    f = d / log
    f.write_bytes(b"x" * (100 + i))
    os.utime(f, (start + 60 * i, start + 60 * i))


def names(r, t_ms):
  return [p["name"] for p in r["logs"][str(t_ms)]]


def test_a_bookmark_gets_the_minute_and_a_half_before_it_and_its_own(tmp_path):
  drive(tmp_path)
  # pressed 20 s into segment 5 (T0 + 240 - 300): 90 s back is T0 + 170, inside segment 3 (T0 + 120 - 180)
  t = (T0 + 260) * 1000
  r = bookmark_logs.find([t], str(tmp_path))
  assert r["ok"]
  assert names(r, int(t)) == [f"000001c6--8409464079--{i}--rlog.zst" for i in (3, 4, 5)]
  first = r["logs"][str(int(t))][0]
  assert first["path"] == str(tmp_path / "000001c6--8409464079--3" / "rlog.zst") and first["size"] == 103


def test_the_next_piece_only_when_the_bookmark_is_in_its_first_seconds(tmp_path):
  drive(tmp_path)
  # 5 s before segment 5 ends: its 15 s after reach 10 s into segment 6
  t = (T0 + 295) * 1000
  assert names(bookmark_logs.find([t], str(tmp_path)), int(t))[-1].startswith("000001c6--8409464079--6")
  # 30 s before it ends: segment 5 is the last
  t = (T0 + 270) * 1000
  assert names(bookmark_logs.find([t], str(tmp_path)), int(t))[-1].startswith("000001c6--8409464079--5")


def test_several_bookmarks_each_get_their_own_list(tmp_path):
  drive(tmp_path)
  a, b = int((T0 + 130) * 1000), int((T0 + 500) * 1000)
  r = bookmark_logs.find([a, b], str(tmp_path))
  assert names(r, a)[0].endswith("--1--rlog.zst") and names(r, a)[-1].endswith("--3--rlog.zst")
  assert names(r, b)[0].endswith("--7--rlog.zst") and names(r, b)[-1].endswith("--9--rlog.zst")


def test_one_made_by_itself_needs_less_before_it(tmp_path):
  drive(tmp_path)
  # taking the wheel 25 s into segment 5, and 10 s into segment 8 (20 s back is in 7)
  a, b = int((T0 + 265) * 1000), int((T0 + 430) * 1000)
  r = bookmark_logs.find([a, b], str(tmp_path), short=[a, b])
  assert [n.split("--")[2] for n in names(r, a)] == ["5"] and [n.split("--")[2] for n in names(r, b)] == ["7", "8"]
  r = bookmark_logs.find([a, b], str(tmp_path), short=[b])
  assert [n.split("--")[2] for n in names(r, a)] == ["3", "4", "5"]              # his own beside it: as before
  for none in (None, [], "x"):
    assert bookmark_logs.find([a], str(tmp_path), short=none) == bookmark_logs.find([a], str(tmp_path))
  assert not bookmark_logs.find([a], str(tmp_path), short=["x"])["ok"]


def test_a_bookmark_the_comma_has_no_drive_for_gets_nothing(tmp_path):
  drive(tmp_path)
  t = int((T0 + 5000) * 1000)
  assert bookmark_logs.find([t], str(tmp_path))["logs"] == {str(t): []}
  assert bookmark_logs.find([t], str(tmp_path / "gone"))["logs"] == {str(t): []}


def test_the_small_log_when_the_full_one_is_gone(tmp_path):
  drive(tmp_path, log="qlog.zst")
  t = int((T0 + 260) * 1000)
  assert names(bookmark_logs.find([t], str(tmp_path)), t)[-1] == "000001c6--8409464079--5--qlog.zst"


def test_other_folders_and_empty_segments_are_left_out(tmp_path):
  drive(tmp_path, n=3)
  (tmp_path / "boot").mkdir()
  (tmp_path / "crash").mkdir()
  (tmp_path / "000001c6--8409464079--3").mkdir()   # no log in it
  (tmp_path / "stray--file").write_text("x")
  assert [s[1] for s in sorted(bookmark_logs.segments(str(tmp_path)))] == [f"000001c6--8409464079--{i}" for i in range(3)]


def test_bad_times_are_refused(tmp_path):
  for bad in (None, [], "123", ["x"], [None], {"t": 1}):
    assert not bookmark_logs.find(bad, str(tmp_path))["ok"]


def test_starviewd_answers_only_with_the_car_off(tmp_path, monkeypatch):
  drive(tmp_path)
  monkeypatch.setattr(bookmark_logs, "ROOT", str(tmp_path))
  monkeypatch.setattr(bookmark_logs.find, "__defaults__", (str(tmp_path), None))
  t = int((T0 + 260) * 1000)
  r = make_hub(onroad=True, started=True).control({"action": "bookmark_logs", "times": [t]})
  assert not r["ok"] and r["carOn"]
  r = make_hub(onroad=False, started=False).control({"action": "bookmark_logs", "times": [t]})
  assert r["ok"] and len(r["logs"][str(t)]) == 3
