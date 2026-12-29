"""The tablet's Wi-Fi and tethering page on upstream's networkd (patch 143, Dec 29).

Upstream took NetworkManager off the comma (Dec 28, #39719): its own networkd runs Wi-Fi and the hotspot, NetworkManager is
masked at its start, so every nmcli call of the tablet's page failed. The same actions, answered the same way (the app needs
no change), now go through networkd's socket with StarPilot's own client. The cellular settings need nothing from us: the
modem service reads GsmApn / GsmRoaming itself, and the metered setting is read where it is used.

Each action opens its own connection and closes it: a client that stays makes networkd read every scan and send it.
"""
import time

from openpilot.starpilot.system.networkd_client import HEARD_MAX_AGE_S, NetworkdClient, radio, strength

JOIN_S = 50.0                   # networkd gives a network 30 s to let us in; its hotspot and the address come after
SCAN_S = 7.0
METERED = ("unknown", "yes", "no")   # networkd's 0 / 1 / 2


def kind(flags: str) -> str:
  """The access point's security as the tablet shows it, "" for an open one."""
  if "SAE" in flags and "PSK" not in flags:
    return "WPA3"
  if "PSK" in flags:
    return "WPA2" if "WPA2" in flags or "RSN" in flags else "WPA"
  return "" if not any(name in flags for name in ("WPA", "RSN", "WEP", "OWE")) else "other"


class Wifi:
  def __init__(self, tether_ssid, client=NetworkdClient):
    self._tether_ssid, self._client = tether_ssid, client

  def _with(self, work):
    """One action on a connection of its own; an error in words when networkd doesn't answer."""
    client = self._client()
    try:
      return work(client)
    except (OSError, KeyError, TypeError, ValueError) as error:
      return {"ok": False, "error": str(error)[:200] or "The comma's Wi-Fi service didn't answer"}
    finally:
      client.close()

  def _status(self, state) -> dict:
    hotspot, up = bool(state["hotspot"]), bool(state["connected"])
    ssid = "" if hotspot else state["ssid"] or ""
    metered = next((row["metered"] for row in state.get("profiles", ()) if row["ssid"] == ssid), state.get("metered", 0)) if ssid else 0
    return {"ok": True, "ssid": ssid, "state": "connected" if up else "connecting" if ssid or hotspot else "disconnected",
            "ip": state["ip"] or "", "tethering": hotspot, "tether_ssid": self._tether_ssid(),
            "metered": METERED[metered] if metered in (0, 1, 2) else "unknown", "connecting": bool((ssid or hotspot) and not up)}

  def status(self):
    return self._with(lambda client: self._status(client.state()))

  def scan(self, rescan=False):
    def work(client):
      state = client.state()
      if rescan or not state["heard"]:
        before = state["scanned"]
        client.request("scan")
        client.wait(lambda now: now["scanned"] > before, SCAN_S)
        state = client.state()
      status, saved, since, nets = self._status(state), set(state["saved"]), time.monotonic() - HEARD_MAX_AGE_S, {}
      for ssid, dbm, flags, heard_at in state["heard"]:
        if heard_at < since or not ssid.strip("\0") or ssid == self._tether_ssid():
          continue
        if ssid not in nets or strength(dbm) > nets[ssid]["strength"]:
          nets[ssid] = {"ssid": ssid, "strength": strength(dbm), "secured": bool(kind(flags)), "security": kind(flags),
                        "connected": False, "saved": ssid in saved}
      if (on := status["ssid"]) and status["state"] == "connected":
        row = nets.setdefault(on, {"ssid": on, "strength": 0, "secured": False, "security": "", "saved": on in saved})
        row.update(connected=True, strength=radio("wlan0").get("signal", row["strength"]))
      return {**status, "networks": sorted(nets.values(), key=lambda n: (not n["connected"], -n["strength"]))}
    return self._with(work)

  def connect(self, ssid, password="", hidden=False):
    if not ssid:
      return {"ok": False, "error": "no ssid"}
    ask = {"ok": False, "need_auth": True, "ssid": ssid}
    if password and not 8 <= len(password.encode()) <= 64:
      return {**ask, "error": "the password must be 8 to 63 characters"}

    def work(client):
      state = client.state()
      if password:
        client.request("connect", ssid, password, bool(hidden))
      elif ssid in state["saved"]:
        client.request("activate", ssid)
      elif any(name == ssid and kind(flags) for name, _, flags, _ in state["heard"]):
        return {**ask, "error": "password required"}
      else:
        client.request("connect", ssid, "", bool(hidden))
      done = client.wait(lambda now: now["connected"] or now["ssid"] != ssid or now["wrong_password"] == ssid, JOIN_S)
      now = client.state()
      if now["ssid"] == ssid and now["connected"] and not now["hotspot"]:
        return {"ok": True, "ssid": ssid}
      if now["wrong_password"] == ssid:
        return {**ask, "error": "wrong password"}
      if not done:
        client.request("cancel")
      return {"ok": False, "need_auth": False, "ssid": ssid, "error": f"{ssid} didn't let the comma in"}
    return self._with(work)

  def forget(self, ssid):
    def work(client):
      gone = ssid not in client.request("forget", ssid)["saved"]
      return {"ok": gone, "ssid": ssid, "error": "" if gone else "couldn't forget it"}
    return self._with(work)

  def metered(self, mode):
    def work(client):
      ssid = self._status(client.state())["ssid"]
      if not ssid:
        return {"ok": False, "error": "not connected to Wi-Fi"}
      value = METERED.index(mode)
      ok = any(row["ssid"] == ssid and row["metered"] == value for row in client.request("metered", ssid, value)["profiles"])
      return {"ok": ok, "error": "" if ok else "couldn't save it"}
    return self._with(work)

  def tether(self, on):
    def work(client):
      client.request("hotspot", bool(on), self._tether_ssid(), True)
      if not on:
        return {"ok": not client.state()["hotspot"], "tethering": False, "error": ""}
      if client.wait(lambda now: now["connected"] or not now["hotspot"], JOIN_S) and client.state()["hotspot"]:
        return {"ok": True, "tethering": True, "error": ""}
      client.request("hotspot", False, self._tether_ssid(), True)
      return {"ok": False, "tethering": False, "error": "the hotspot didn't start"}
    return self._with(work)

  def tether_password(self, password=None):
    if password is None:
      return self._with(lambda client: {"ok": True, "password": client.state()["hotspot_password"], "ssid": self._tether_ssid()})
    if not 8 <= len(password.encode()) <= 63:
      return {"ok": False, "error": "password must be at least 8 characters"}

    def work(client):       # networkd restarts a hotspot that is on with the new one
      ok = client.request("hotspot_password", self._tether_ssid(), password)["hotspot_password"] == password
      return {"ok": ok, "error": "" if ok else "couldn't save it"}
    return self._with(work)
