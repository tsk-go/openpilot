"""The star beside our switches (patch 127, starview/ours.py): which rows get it, that the StarPilot rows we name still
exist, and that Galaxy's page draws it (one tag in galaxy-setting-row.js)."""
import re
from pathlib import Path

from openpilot.starpilot.system.starview import ours

STARPILOT = Path(__file__).resolve().parents[3]
JS = STARPILOT / "galaxy" / "web" / "js"


def row(key):
  return {"id": key, **ours.mark(key)}


def test_our_own_switches_get_the_solid_star():
  for key in ("starview:low_speed_smoothing", "starview:eps_limit", "starview:turn_lead", "starview:anything_new"):
    assert row(key)["ours"] == {"kind": "added", "note": ours.ADDED_NOTE}


def test_starpilots_switches_we_changed_get_the_hollow_star_and_say_how():
  assert row("TurnAssist")["ours"]["kind"] == "changed" and "1500" in row("TurnAssist")["ours"]["note"]
  for key, note in ours.CHANGED.items():
    assert row(key)["ours"] == {"kind": "changed", "note": note}
    assert note.endswith(".") and len(note) <= 130, key        # a few words: it is a small bubble


def test_starpilots_own_rows_carry_nothing():
  for key in ("HighwaySmoothing", "ExperimentalMode", "lane_change:delay", "", "heading:x", "StandardJerkSpeed"):
    assert "ours" not in row(key)


def test_every_row_of_ours_has_our_prefix():
  """So a new switch gets its star by itself: a row made in our files is keyed "starview:"."""
  files = [*(STARPILOT / "system" / "starview").glob("*.py"), STARPILOT / "lateral" / "low_speed_smoothing.py"]
  makers = [f for f in files if "FeatureRow(" in f.read_text()]
  assert len(makers) >= 8
  for f in makers:
    keys = re.findall(r'^(?:[A-Z]+_)?KEY = "([^"]+)"', f.read_text(), re.M)
    assert keys and all(key.startswith(ours.PREFIX) for key in keys), f.name


def test_the_rows_we_name_are_still_starpilots():
  """If this fails after a sync, StarPilot renamed or dropped that setting: follow it in ours.CHANGED."""
  source = "\n".join(f.read_text() for f in (STARPILOT / "ui").glob("*.py"))
  for key in ours.CHANGED:
    personality = re.fullmatch(r"(Traffic|Aggressive|Standard|Relaxed)(Follow|FollowHigh)", key)
    wanted = f'("{personality[2]}", ' if personality else f'"{key}"'
    assert wanted in source, key


def test_galaxy_sends_and_draws_it():
  settings = (STARPILOT / "galaxy" / "settings.py").read_text()
  assert "from openpilot.starpilot.system.starview import ours  # fork" in settings
  body = settings[settings.index("def _projection("):]
  assert "          **ours.mark(row.key)}  # fork" in body[:body.index("\ndef ")]
  js = (JS / "galaxy-setting-row.js").read_text()
  assert 'import { OursStar } from "./starview-ours.js"  // fork' in js
  assert "components: { GalaxySelect, OursStar }," in js
  assert js.count('<OursStar :ours="row.ours" :label="row.label" />') == 1
  assert (JS / "starview-ours.js").is_file()
