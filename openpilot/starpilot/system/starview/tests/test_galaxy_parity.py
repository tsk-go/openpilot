"""StarView draws Galaxy's settings rows natively (GalaxyRows.kt / GalaxySettingsView.kt), so whatever Galaxy's web
page does to a row before showing it has to be done there too. Oct 26: Galaxy showed Lane Centering Strength as 1-10
(galaxy-setting-row.js presentedSetting) while StarView kept the saved "%" unit and upstream's old "100% is normal"
text, so the top of the scale read "10 %".

These tests fail when upstream changes that presentation code or adds a new kind of display scale. Then: mirror the
change in StarView (GalaxyRows.kt bounds / shown / saved / withUnit / shownReason, GalaxySettingsView.kt), ship the
app, and record the new fingerprint here. Nothing in this file runs on the car.
"""
import hashlib
import re
from pathlib import Path

GALAXY = Path(__file__).resolve().parents[3] / "galaxy"
ROW_JS = GALAXY / "web" / "js" / "galaxy-setting-row.js"

# What StarView mirrors (as of StarView 2.81.3: Galaxy's Nov 4 "heading" rows are section titles; "coordinate" only
# labels the manual steering coordinates on Galaxy's FLM page, which StarView doesn't draw; "previewSound" (upstream
# 359cb9fda, Nov 6) - Galaxy's play button on a volume row - StarView calls the same /api/sounds/preview by itself when
# a volume slider is let go; "collapsed" (upstream d4b781ab, Nov 8) - a heading whose card stays folded until opened -
# no row sets it, see test_no_row_is_collapsed_yet; the "compact" prop (upstream 10b9c7aef, Nov 11: first sentence of the
# text with "What this changes" for the rest, bare numbers) - only flm.js passes it, for the FLM page's manual steering
# rows, which StarView doesn't draw; StarPilot testing, Nov 18 - mirrored in StarView 2.90.1, GalaxyMirror.kt: "selected-profile"
# (upstream 76cf9331e: the global acceleration / deceleration profile selectors show "StarPilot Default" as "Normal" and
# don't offer it), "learnedValue" (upstream 3ac334352: Developer Parameters' learned value beside the slider's), and
# "acceptedFindingValue" (upstream 40a5b52dd: marks a manual FLM coordinate that matches an accepted finding - the FLM
# page's rows, which StarView doesn't draw); the slider's range line rounds to 7 digits in Galaxy now, which StarView's
# fmt already did; Nov 22 sync: "coordinateLocked" / "learningEligible" (upstream 06f2da46a: the FLM page's status chip
# on the same manual coordinates - "Manual override", "Change confirmed" - again rows StarView doesn't draw); Nov 24
# sync: "status" (a read-only status row Galaxy never grays out - Tesla's "CAN add-on cable: Detected") and "links"
# ([{label, url}] https buttons under the row) - mirrored in GalaxyMirror.kt (status rows count as available; the link
# buttons under readout rows), StarView 2.90.13 on starview-data scene-street); Nov 29 sync: "level" (Galaxy's Simple /
# Advanced, upstream settings-levels.js: in Simple the rows marked advanced are hidden, page links by their "levels") -
# mirrored in GalaxyMirror.kt (visible / hubRows / modeBar), starview-data galaxy-nov29 - and "id" (the row's key,
# which StarView doesn't need)
MIRRORED_SCALES = {"lane-strength", "selected-profile"}
# Dec 31 sync: confirmOn (a switch that asks before it goes on; GalaxyMirror.asksFirst, starview-data galaxy-dec30) and
# tuningReview (the FLM page's "Steering setup changed", which StarView doesn't draw)
ROW_FIELDS = {"acceptedFindingValue", "action", "available", "choices", "collapsed", "confirm", "confirmOn", "coordinate",
              "coordinateLocked", "defaultValue", "displayScale", "heading", "id", "label", "learnedValue",
              "learningEligible", "level", "links", "maximum", "minimum", "page", "previewSound", "reason", "repairValue",
              "resetAvailable", "status", "step", "tuningReview", "unit", "url", "value"}
# Dec 17 sync: Alpha Longitudinal's description keeps its paragraph breaks (`gx-row__desc--paragraphs`, white-space
# pre-line). StarView already shows every description's line breaks as they are (a plain TextView), so no app change.
# Dec 19 sync: upstream f438c3441 ("Unify Galaxy styles and shared components") gives the compact rows' "What this
# changes" disclosure a shared class (`gx-disclosure`) - only the FLM page's manual rows are compact, which StarView
# doesn't draw, so no app change.
# Dec 22 sync: upstream e67f103847 ("Galaxy: Reorganize settings, navigation and Home shortcuts, and unify the design"):
# the row's "brief" (the first sentence with "More" for setting-groups.js BRIEF rows), "Reset" with its arrow as a small
# text button for "Default", a slider's value beside its label and its two ends under it ("%" without a space) instead
# of "min to max · step", "Adv" for advanced rows, a chevron for groups - mirrored in StarView 2.99.0 (GalaxyCards.kt,
# starview-data galaxy-dec22).
# Dec 29 sync: whole numbers sent as "5.0" compared as numbers with the slider's 5 (sameValue); GalaxyRow always did.
PRESENTATION_SHA256 = "72f91593d4d72b7e9616ebd89c36ccd880bfb3c03d43bd62396d983f50acac76"
# Dec 22 sync: setting-groups.js arranges each page's rows - CARDS (titled cards, terse and folded ones), CHILDREN
# (settings nested under their switch, hidden while it is off), BRIEF. StarView 2.99.0 copies the three tables
# (GalaxyCards.kt CARDS / CHILDREN / BRIEF): when this file changes, copy them again.
SETTING_GROUPS = GALAXY / "web" / "js" / "setting-groups.js"
# Dec 29 sync: "Auto Resume for stopsigns" in the Stopping card, nested under Enhanced Stops (starview-data route-prompts).
SETTING_GROUPS_SHA256 = "bc78d6042aed51b013c4c104f05912594fa0302477777d8cb370f36c7cf79372"
# rows Galaxy starts folded, which StarView folds the same way (GalaxyCards.foldHeadings, 2.99.0): the StarPort
# experimental-fix headings
FOLDED_ROW_FILES = {"galaxy/device_settings.py"}
# Dec 15 sync: marks settings.py page() lays over each row beside _projection (upstream e1b138d36 / d64c43fa6, Galaxy's
# alpha-why.js: "alphaLong" / "cableRequired" - a lock and its explanation - and "alphaLongChoices", the choices Galaxy
# greys under "Alpha Long Required"), mirrored in StarView 2.95.2 (GalaxyMirror.locks, starview-data galaxy-dec15);
# "revision" is the row's change stamp, which StarView doesn't read
ROW_MARKS = {"alphaLong", "alphaLongChoices", "cableRequired", "revision"}


def presentation_source() -> str:
  """The functions that turn a row into what's shown, plus the template lines for the value, slider range and text."""
  src = ROW_JS.read_text()
  start, end = src.index("export function numericBounds"), src.index("export const GalaxySettingRow")
  shown = [line.strip() for line in src[end:].splitlines()
           if any(k in line for k in ("bounds()", "displayValue", "presentedRow.unit", "presentedRow.reason", "numericMax",
                                      "laneStrengthSaved", "repairValue === 'Reset'"))]
  return src[start:end] + "\n".join(shown)


def test_galaxy_row_presentation_unchanged():
  sha = hashlib.sha256(presentation_source().encode()).hexdigest()
  assert sha == PRESENTATION_SHA256, (
    f"Galaxy's setting-row presentation changed (galaxy-setting-row.js, sha256 {sha}): mirror it in StarView's " +
    "GalaxyRows.kt / GalaxySettingsView.kt, then record the new sha256 in this test")


def test_no_display_scale_starview_does_not_know():
  scales = set()
  for f in list(GALAXY.glob("*.py")) + list((GALAXY / "web" / "js").glob("*.js")):
    scales |= set(re.findall(r"""displayScale["']?\s*(?:[:=]=?=?|!==|===)\s*["']([a-z0-9-]+)["']""", f.read_text()))
  assert scales and scales <= MIRRORED_SCALES, f"new Galaxy display scale(s) StarView doesn't mirror: {sorted(scales - MIRRORED_SCALES)}"


def test_row_fields_starview_reads():
  """A new field in the rows Galaxy sends (settings.py _projection) may carry presentation StarView would miss."""
  src = (GALAXY / "settings.py").read_text()
  start = src.index("def _projection(")
  body = src[start:src.index("\ndef ", start + 10)]
  fields = set(re.findall(r'"([A-Za-z]+)":', body))
  assert fields == ROW_FIELDS, f"Galaxy's row fields changed: new {sorted(fields - ROW_FIELDS)}, gone {sorted(ROW_FIELDS - fields)}"


def test_row_marks_starview_reads():
  """Galaxy also adds fields to each row in page() itself, outside _projection - the Dec 15 locks came that way and
  test_row_fields_starview_reads didn't see them."""
  src = (GALAXY / "settings.py").read_text()
  start = src.index("  def page(self, page: str")
  body = src[start:src.index("for row in state.rows]", start)]   # the rows list's end (Dec 20: "view" moved after it)
  rows = body[body.index('"rows": [') + len('"rows": ['):]
  marks = set(re.findall(r'"([A-Za-z]+)":', rows))
  assert marks == ROW_MARKS, f"Galaxy's per-row marks changed: new {sorted(marks - ROW_MARKS)}, gone {sorted(ROW_MARKS - marks)}"


def test_folded_rows_starview_folds():
  """Galaxy's rows carry "collapsed" since Nov 8 (upstream d4b781ab): a heading whose rows stay folded until it's opened.
  Dec 22: the StarPort experimental-fix headings (device_settings.py) set it; StarView 2.99.0 folds them the same way
  (GalaxyCards.foldHeadings: the first one open, one at a time, as rowCards in galaxy/web/js/settings.js). A new place
  that sets it has to be checked there."""
  kwarg = re.compile(r"[(,]\s*collapsed\s*=\s*(?!False\b)")
  users = {str(f.relative_to(GALAXY.parent)) for f in GALAXY.parent.rglob("*.py")
           if "tests" not in f.parts and kwarg.search(f.read_text(errors="ignore"))}
  assert users <= FOLDED_ROW_FILES, f"Galaxy rows that start folded, not yet checked in StarView: {sorted(users - FOLDED_ROW_FILES)}"


def test_setting_groups_unchanged():
  sha = hashlib.sha256(SETTING_GROUPS.read_bytes()).hexdigest()
  assert sha == SETTING_GROUPS_SHA256, (
    f"Galaxy's setting-groups.js changed (sha256 {sha}): copy its CARDS / CHILDREN / BRIEF into StarView's " +
    "GalaxyCards.kt, then record the new sha256 in this test")
