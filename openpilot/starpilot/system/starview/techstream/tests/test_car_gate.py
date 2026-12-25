"""TechStream opens in a Toyota only (Ford patch F2): nothing may reach another car's modules."""
import functools
import inspect
from pathlib import Path

import pytest

from opendbc.car.ford.fingerprints import FW_VERSIONS as FORD_FW
from opendbc.car.structs import CarParams
from opendbc.car.toyota.fingerprints import FW_VERSIONS as TOYOTA_FW
from openpilot.starpilot.system.starview.techstream import api, car_gate, catalog
from openpilot.starpilot.system.starview.techstream.session import DiagSession

FORD_FIRMWARE = ((0x730, b"L1MC-14D003-AL" + b"\x00" * 10), (0x760, b"L1MC-2D053-BJ" + b"\x00" * 11))    # the owner's Ford
SIENNA_FIRMWARE = ((0x7A1, b"8965B4509100\x00\x00\x00\x00"), (0x7B0, b"\x01F15260814300\x00\x00\x00\x00"))


def car_params(brand, name, firmware=()):
  fw = [CarParams.CarFw(address=address, fwVersion=version, brand=brand) for address, version in firmware]
  return CarParams(brand=brand, carFingerprint=name, carFw=fw)


SIENNA = car_params("toyota", "TOYOTA_SIENNA_4TH_GEN", SIENNA_FIRMWARE)
FORD = car_params("ford", "FORD_EXPLORER_MK6", FORD_FIRMWARE)
FORD_NOT_PICKED = car_params("mock", "MOCK", FORD_FIRMWARE)
FORD_WITH_SIENNA_PICKED = car_params("toyota", "TOYOTA_SIENNA_4TH_GEN", FORD_FIRMWARE)


class Broken:
  @property
  def brand(self):
    raise ValueError("unreadable")


def make_api(tmp_path, monkeypatch, cp):
  """The real create() and session, on a fake pandad and panda that note whether they were touched."""
  touched = []
  flag = tmp_path / "starview_diag"
  monkeypatch.setattr(api, "DiagSession", functools.partial(DiagSession, flag_path=str(flag)))
  monkeypatch.setattr(api, "BACKUP_DIR", str(tmp_path / "backups"))
  monkeypatch.setattr(api, "pandad_running", lambda: touched.append("pandad") and False)
  monkeypatch.setattr(api, "open_panda_link", lambda: touched.append("panda") or object())
  return api.create(lambda: True, lambda: True, lambda: cp), touched, flag


def test_a_toyota_opens(tmp_path, monkeypatch):
  assert car_gate.refusal(SIENNA) == ""
  ts, touched, flag = make_api(tmp_path, monkeypatch, SIENNA)
  status, body = ts.session_enter()
  assert status == 200 and body["state"] == "active" and "panda" in touched and flag.exists()


@pytest.mark.parametrize(("cp", "says"), [
  (FORD, "This car is a FORD_EXPLORER_MK6"),
  (FORD_NOT_PICKED, "doesn't recognize this car"),
  (FORD_WITH_SIENNA_PICKED, "a Ford module answered"),
  (car_params("honda", "HONDA_CIVIC"), "This car is a HONDA_CIVIC"),
  (None, "Turn the car on once"),
  (Broken(), "Turn the car on once"),
])
def test_any_other_car_is_refused_before_the_panda_is_touched(tmp_path, monkeypatch, cp, says):
  ts, touched, flag = make_api(tmp_path, monkeypatch, cp)
  status, body = ts.session_enter()
  assert status == 409 and says in body["error"]
  assert touched == [] and not flag.exists()           # pandad runs on, no panda opened
  _, snapshot = ts.session_get()
  assert snapshot["state"] == "idle" and says in snapshot["error"]     # the page shows it


def test_nothing_reaches_the_ford_after_a_refusal(tmp_path, monkeypatch):
  ts, touched, _ = make_api(tmp_path, monkeypatch, FORD)
  ts.session_enter()
  ecu = catalog.load_sienna()["ecus"][0]["id"]
  for status, _ in (ts.dtc_scan({"ecu": ecu}), ts.dtc_clear({"ecus": [ecu]}), ts.customizations_scan({"ecu": ecu})):
    assert status == 409
  assert touched == []


def test_a_catalog_address_is_the_fords_power_steering():
  """The reason for the gate: if this stops being true, it still stays - the others aren't checked against every car."""
  assert any(int(ecu["tx"], 16) == 0x730 for ecu in catalog.load_sienna()["ecus"])
  assert any(address == 0x730 for ecus in FORD_FW.values() for _, address, _ in ecus)


def test_ford_part_numbers_are_told_from_toyotas():
  ford = [v for ecus in FORD_FW.values() for versions in ecus.values() for v in versions]
  toyota = [v for ecus in TOYOTA_FW.values() for versions in ecus.values() for v in versions]
  assert len(ford) > 50 and len(toyota) > 500
  assert [v for v in ford if not car_gate.FORD_PART.match(v)] == []
  assert [v for v in toyota if car_gate.FORD_PART.match(v)] == []


def test_starviewd_hands_over_this_starts_car():
  """CarParams, cleared at every start and as the car turns on - never CarParamsPersistent, the last car's."""
  source = (Path(api.__file__).parents[1] / "starviewd.py").read_text()
  assert "car_params=hub.car_params)" in source
  body = source.split("  def car_params(self):", 1)[1].split("\n  def ", 1)[0]
  assert 'self.params.get("CarParams")' in body and "Persistent" not in body
  keys = (Path(api.__file__).parents[4] / "common" / "params_keys.h").read_text()
  assert '{"CarParams", {CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION, BYTES}}' in keys
  assert inspect.signature(api.create).parameters["car_params"].default is inspect.Parameter.empty   # can't be left out
