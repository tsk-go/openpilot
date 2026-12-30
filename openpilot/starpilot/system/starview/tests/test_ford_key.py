"""The Ford on steady power goes by the car's own key (branch ford-interceptor, patch F7): StarPilot's "Use CAN Ignition
Only", GM's until now, offered for the Explorer too (panda_wake.py's hook), and the panda image it picks. The key logic
itself: opendbc/safety/tests/test_ford_starview_key.py."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car.ford.values import CAR as FORD
from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.starpilot import panda_wake
from openpilot.starpilot.panda_wake import FirmwareChoice, firmware_path, resolve, startup_choice, supported_keys
from openpilot.starpilot.schema_cache import put_cache

REPO = Path(panda_wake.__file__).resolve().parents[2]
IMAGE = "panda_h7_can_ignition_only.bin.signed"


def cp(name=FORD.FORD_EXPLORER_MK6, brand="ford"):
  return SimpleNamespace(notCar=False, brand=brand, carFingerprint=name, flags=0)


@pytest.fixture
def params(tmp_path):
  p = Params(str(tmp_path / "params"))
  saved = car.CarParams.new_message(brand="ford", carFingerprint=str(FORD.FORD_EXPLORER_MK6), radarUnavailable=True)
  put_cache(p, "CarParamsPersistent", saved.as_reader(), block=True)
  return p


def test_only_the_explorer_gets_it():
  assert supported_keys(cp()) == ("IgnoreIgnitionLine",)
  assert all(supported_keys(cp(name)) == () for name in FORD if name != FORD.FORD_EXPLORER_MK6)
  assert supported_keys(cp("TOYOTA_SIENNA_4TH_GEN", "toyota")) == ()
  assert supported_keys(SimpleNamespace(notCar=True, brand="ford", carFingerprint=FORD.FORD_EXPLORER_MK6)) == ()


def test_the_switch_picks_the_image_without_the_wire(params):
  assert startup_choice(params) == FirmwareChoice()            # off: the ordinary image, the wire counts
  params.put_bool("IgnoreIgnitionLine", True, block=True)
  choice = startup_choice(params)
  assert choice == FirmwareChoice(can_only=True)
  assert choice.filename("panda_h7.bin.signed") == IMAGE       # the comma 3X's panda
  assert Path(firmware_path(REPO / "panda" / "board" / "obj", "panda_h7.bin.signed", choice)).name == IMAGE


def test_other_switches_do_nothing_on_the_ford():
  on = tuple((key, b"1", True) for key in panda_wake.KEYS)
  assert resolve(cp(), on) == FirmwareChoice(can_only=True)


def test_hook_in_place():
  text = Path(panda_wake.__file__).read_text()
  assert "    if starview_interceptor.key_on_can(cp):  # fork\n      return ('IgnoreIgnitionLine',)\n" in text
