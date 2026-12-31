"""The tablet's Wi-Fi and tethering page through upstream's networkd (patch 143): the answers are the ones the app knows."""
from pathlib import Path

import pytest

from openpilot.starpilot.system.starview import starviewd, wifi
from openpilot.starpilot.system.tests.fake_networkd import FakeNetworkd, profile

WPA2, OPEN = "[WPA2-PSK-CCMP][ESS]", "[ESS]"


class Comma(FakeNetworkd):
  """Upstream's fake, with the fields the tablet's page reads, a hotspot and a wrong password."""
  def __init__(self, *profiles, right="right password", **state):
    super().__init__(*profiles, **({"ip": "", "metered": 0, "wrong_password": "", "hotspot_password": "swagswagcomma",
                                    "saved": [row["ssid"] for row in profiles]} | state))
    self.right, self.opened, self.closed = right, 0, 0

  def __call__(self):
    self.opened += 1
    return self

  def close(self):
    self.closed += 1

  def on_activate(self, ssid):
    super().on_activate(ssid)
    self.now["ip"] = "192.168.1.5" if self.now["connected"] else ""

  def on_connect(self, ssid, password, hidden):
    self.now["wrong_password"] = ""
    if password not in ("", self.right):
      self.now.update(ssid=None, connected=False, ip="", wrong_password=ssid)
      return
    self.on_activate(ssid)

  def on_forget(self, ssid):
    super().on_forget(ssid)
    self.now["saved"] = [name for name in self.now["saved"] if name != ssid]

  def on_metered(self, ssid, value):
    for row in self.now["profiles"]:
      if row["ssid"] == ssid:
        row["metered"] = value

  def on_hotspot(self, on, ssid, share):
    assert share is True
    on = on and "hotspot" not in self.refuse
    self.now.update(hotspot=on, connected=on, ssid=ssid if on else None, ip="192.168.43.1" if on else "")

  def on_hotspot_password(self, ssid, password):
    self.now["hotspot_password"] = password


@pytest.fixture(autouse=True)
def no_radio(monkeypatch):
  monkeypatch.setattr(wifi, "radio", lambda interface: {"signal": 88})


def page(comma):
  return wifi.Wifi(lambda: "weedle-1234", comma)


def test_status_as_the_app_reads_it():
  comma = Comma(profile("Home net", "a", metered=1), ssid="Home net", connected=True, ip="192.168.1.5")
  assert page(comma).status() == {"ok": True, "ssid": "Home net", "state": "connected", "ip": "192.168.1.5", "tethering": False,
                                  "tether_ssid": "weedle-1234", "metered": "yes", "connecting": False}
  assert comma.opened == comma.closed == 1                       # nothing stays open between actions
  assert page(Comma()).status()["state"] == "disconnected"
  joining = page(Comma(ssid="Home net")).status()
  assert joining["connecting"] and joining["state"] == "connecting"
  spot = page(Comma(ssid="weedle-1234", connected=True, hotspot=True, ip="192.168.43.1")).status()
  assert (spot["tethering"], spot["ssid"], spot["ip"], spot["connecting"]) == (True, "", "192.168.43.1", False)


def test_scan_lists_each_network_once_strongest_first():
  comma = Comma(profile("Home net", "a"), ssid="Home net", connected=True)
  now = comma.clock()
  comma.on_scan = lambda: comma.now.update(scanned=now, heard=[
    ["Home net", -70, WPA2, now], ["Cafe", -60, OPEN, now], ["Cafe", -50, OPEN, now], ["Next door", -45, "[RSN-SAE-CCMP][ESS]", now],
    ["weedle-1234", -40, WPA2, now], ["", -40, WPA2, now], ["Long gone", -40, WPA2, now - 600]])
  got = page(comma).scan(rescan=True)
  assert got["ok"] and got["ssid"] == "Home net"
  rows = [(n["ssid"], n["strength"], n["secured"], n["security"], n["connected"], n["saved"]) for n in got["networks"]]
  assert rows == [("Home net", 88, True, "WPA2", True, True), ("Next door", 92, True, "WPA3", False, False), ("Cafe", 83, False, "", False, False)]
  assert comma.names().count("scan") == 1
  page(comma).scan()                                             # a list is there: no new scan
  assert comma.names().count("scan") == 1


def test_connect():
  comma = Comma(profile("Home net", "a"))
  comma.hear(**{"Home net": -50, "Locked": -60})
  comma.now["heard"].append(["Cafe", -60, OPEN, comma.clock()])
  p = page(comma)
  assert p.connect("Home net") == {"ok": True, "ssid": "Home net"} and comma.calls[-1] == ("activate", "Home net")
  asked = p.connect("Locked")
  assert asked["need_auth"] and not asked["ok"] and comma.names().count("connect") == 0     # asks before it drops the network
  assert p.connect("Locked", "short")["need_auth"] and comma.names().count("connect") == 0
  assert p.connect("Locked", "wrong password")["need_auth"]
  assert p.connect("Locked", "right password") == {"ok": True, "ssid": "Locked"}
  assert p.connect("Cafe") == {"ok": True, "ssid": "Cafe"}
  assert p.connect("Quiet", "right password", hidden=True)["ok"] and comma.calls[-1] == ("connect", "Quiet", "right password", True)
  assert not p.connect("")["ok"]


def test_a_network_that_never_answers_is_given_up():
  comma = Comma(profile("Home net", "a"))
  comma.stuck = True
  got = page(comma).connect("Home net")
  assert not got["ok"] and not got["need_auth"] and got["error"] and comma.calls[-1] == ("cancel",)


def test_forget_and_metered():
  comma = Comma(profile("Home net", "a"), ssid="Home net", connected=True)
  p = page(comma)
  assert p.metered("no")["ok"] and p.status()["metered"] == "no"
  assert p.metered("unknown")["ok"] and p.status()["metered"] == "unknown"
  assert not p.metered("sometimes")["ok"]
  assert p.forget("Home net")["ok"] and comma.now["saved"] == []
  assert not page(Comma()).metered("yes")["ok"]


def test_tethering():
  comma = Comma()
  p = page(comma)
  assert p.tether(True) == {"ok": True, "tethering": True, "error": ""} and p.status()["tethering"]
  assert p.tether(False)["ok"] and not p.status()["tethering"]
  assert p.tether_password() == {"ok": True, "password": "swagswagcomma", "ssid": "weedle-1234"}
  assert not p.tether_password("short")["ok"] and p.tether_password("a new password")["ok"]
  assert p.tether_password()["password"] == "a new password"
  comma.refuse = {"hotspot"}
  assert p.tether(True)["ok"] is False


def test_no_service_is_an_answer_not_a_crash():
  comma = Comma()
  comma.down = True
  p = page(comma)
  for got in (p.status(), p.scan(), p.connect("Home net"), p.forget("Home net"), p.metered("yes"), p.tether(True), p.tether_password()):
    assert got["ok"] is False and got["error"]
  assert comma.opened == comma.closed


def test_starviewd_uses_it_and_nmcli_is_gone():
  """Upstream masks NetworkManager. When it doesn't any more, look at this again."""
  src = Path(starviewd.__file__).read_text()
  assert "nmcli" not in src
  for action in ("status()", "scan(", "connect(", "forget(", "metered(", "tether(", "tether_password("):
    assert f"self.ops.wifi.{action}" in src
  networkd = (Path(starviewd.__file__).resolve().parents[3] / "system/networkd.py").read_text()
  assert '"mask", "--runtime", "--now", "NetworkManager"' in networkd
  modem = (Path(starviewd.__file__).resolve().parents[3] / "common/hardware/comma/modem.py").read_text()
  assert 'new_apn = self._read_param("GsmApn")' in modem        # the modem service follows the cellular settings by itself
