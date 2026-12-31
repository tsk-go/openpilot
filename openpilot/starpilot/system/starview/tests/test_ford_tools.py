"""tools/ford_interceptor (branch ford-interceptor, patch F11): the notes and the scripts used on the car."""
import ast
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
TOOLS = REPO / "tools" / "ford_interceptor"
SCRIPTS = sorted(TOOLS.glob("*.py"))
SENDS = {"brakes.py", "starts.py", "dash.py"}


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_every_script_reads_and_is_in_the_notes(script):
  assert ast.get_docstring(ast.parse(script.read_text()))
  assert f"`{script.name}`" in (TOOLS / "README.md").read_text()


def test_only_the_parked_experiments_send():
  sending = {p.name for p in SCRIPTS if re.search(r"can_send|allOutput", p.read_text())}
  assert sending == SENDS
  for name in SENDS:
    text = (TOOLS / name).read_text()
    assert "Not in Park any more. Stopped." in text and "SafetyModel.silent" in text and "SENDS" in ast.get_docstring(ast.parse(text))


def test_nothing_that_tells_whose_car_it_is():
  # this repo is public: no VIN (17 of its letters and digits, some of each), no position
  for path in (REPO / "CLAUDE.md", *TOOLS.iterdir()):
    if path.is_file():
      text = path.read_text()
      vins = [w for w in re.findall(r"\b[0-9A-HJ-NPR-Z]{17}\b", text, re.I) if re.search(r"\d", w) and re.search(r"[A-Z]", w, re.I)]
      assert not vins, path.name
      assert not re.search(r"-?\d{2,3}\.\d{4,}\s*,\s*-?\d{2,3}\.\d{4,}", text), path.name


def test_the_log_packers_leave_the_vin_out():
  for name in ("pack_drive.py", "pack_steer.py"):
    text = (TOOLS / name).read_text()
    assert 'pop("carVin", 0)' in text and "gpsLocation" not in text


def frame(us, addr, bus, data):
  return struct.pack("<QHBB", us, addr, bus, len(data)) + data


def test_read_can(tmp_path):
  # DesiredTorqBrk: the brakes ready, then refusing; another message in between and a value that stays don't count
  ready, refusing = bytes(8), bytes([0, 0, 0, 0, 0, 4, 0, 0])
  log = tmp_path / "x.can"
  log.write_bytes(frame(1_000_000, 0x213, 0, ready) + frame(1_020_000, 0x415, 0, refusing) + frame(1_500_000, 0x213, 0, ready) +
                  frame(2_000_000, 0x213, 0, refusing))
  run = subprocess.run([sys.executable, str(TOOLS / "read_can.py"), str(log), "DesiredTorqBrk", "AccBrkDeny_B_Actl"], capture_output=True, text=True)
  assert run.returncode == 0, run.stderr
  assert [line.split() for line in run.stdout.splitlines()] == [
    ["1.000", "bus", "0", "AccBrkDeny_B_Actl", "=", "0", "No"], ["2.000", "bus", "0", "AccBrkDeny_B_Actl", "=", "1", "Yes"]]
