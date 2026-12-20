import io
import json
import os
import urllib.request
from types import SimpleNamespace

import pytest

from openpilot.starpilot.system.starview import offline


class FakeIp:
  """The bits of `sudo ip` / sysctl / mount / systemctl offline.py uses, kept as a rule list."""

  def __init__(self):
    self.rules = {"-4": [], "-6": []}
    self.default_route = True
    self.calls = []
    self.timesync = "time.example.org\n"
    self.synced = "no\n"
    self.ports = True          # the kernel's rules know ipproto / dport

  def __call__(self, argv, **kw):
    stdin = kw.get("input")
    if argv[0] == "timedatectl":
      self.calls.append(argv)
      out = self.timesync if argv[1] == "show-timesync" else self.synced
      return SimpleNamespace(returncode=0, stdout=out, stderr="")
    assert argv[:2] == ["sudo", "-n"]
    cmd = argv[2:]
    self.calls.append(cmd)
    out = ""
    if cmd[0] == "ip" and "-batch" in cmd:
      fam = cmd[1]
      for line in (stdin or "").splitlines():
        if "dport" in line and not self.ports:
          return SimpleNamespace(returncode=2, stdout="", stderr='Error: argument "ipproto" is wrong')
        self._rule(fam, line.split())
    elif cmd[:4] in (["ip", "-4", "rule", "show"], ["ip", "-6", "rule", "show"]):
      out = "\n".join(f"{p}:\tfrom all {rest}" for p, rest in self.rules[cmd[1]]) + "\n"
    elif cmd[:3] == ["ip", "-4", "route"]:
      out = "default via 10.0.0.1 dev wlan0\n" if self.default_route else ""
    elif cmd[0] == "ip" and cmd[2] == "rule":
      self._rule(cmd[1], cmd[2:])
    return SimpleNamespace(returncode=0, stdout=out, stderr="")

  def _rule(self, fam, words):
    assert words[0] == "rule"
    prio = int(words[words.index("priority") + 1])
    rest = " ".join(words[words.index("priority") + 2:])
    if words[1] == "add":
      self.rules[fam].append((prio, rest))
    elif words[1] == "del":
      for i, (p, _) in enumerate(self.rules[fam]):
        if p == prio:
          del self.rules[fam][i]
          break

  def prio(self, p, fam="-4"):
    return [rest for q, rest in self.rules[fam] if q == p]


@pytest.fixture
def ip(tmp_path, monkeypatch):
  fake = FakeIp()
  monkeypatch.setattr(offline, "RUN", fake)
  monkeypatch.setattr(offline, "FLAG", str(tmp_path / "offline"))
  monkeypatch.setattr(offline, "CF_CACHE", str(tmp_path / "offline_cloudfront"))
  monkeypatch.setattr(offline, "GH_CACHE", str(tmp_path / "offline_github"))
  monkeypatch.setattr(offline, "DOOR_SETTINGS", str(tmp_path / "offline_door.json"))
  monkeypatch.setattr(offline, "DOOR_STATE", str(tmp_path / "door_state.json"))
  monkeypatch.setattr(offline, "DOOR_LOCK", str(tmp_path / "door.lock"))
  monkeypatch.setattr(offline, "UNIT", str(tmp_path / "sv-offline.service"))
  monkeypatch.setattr(offline, "AGNOS_MANIFEST", str(tmp_path / "agnos.json"))
  monkeypatch.setattr(offline, "cloudfront", lambda: ["13.32.0.0/15"])
  monkeypatch.setattr(offline, "github", lambda: offline.GITHUB4)
  addrs = {"github.com": ["140.82.112.3"], "api.mapbox.com": ["13.32.1.1"], "huggingface.co": ["3.167.112.38"],
           "time.example.org": ["203.0.113.5"], "time.google.com": ["216.239.35.4"],
           "us.aws.cdn.hf.co": ["98.90.123.60", "32.193.91.216"], "commadist.azureedge.net": ["13.107.246.40"],
           "files.firestar.link": ["104.21.5.6"]}
  monkeypatch.setattr(offline, "resolve", lambda hosts, wait=10: {h: addrs[h] for h in hosts if h in addrs})
  fake.addrs = addrs
  return fake


def test_on_lets_github_mapbox_and_the_local_networks_through_and_blocks_the_rest(ip):
  offline.on()
  assert "to 140.82.112.0/20 lookup main" in ip.prio(9000)
  assert "to 13.32.0.0/15 lookup main" in ip.prio(9000)
  assert ip.prio(9100) == ["lookup main suppress_prefixlength 0"]
  assert ip.prio(9200) == ["unreachable"]
  assert ip.prio(9200, "-6") == ["unreachable"]
  assert offline.enabled() and offline.active()
  assert not offline.door_status()["open"]
  offline.on()                                           # twice: same rules, not doubled
  assert ip.prio(9200) == ["unreachable"]
  offline.off()
  assert ip.rules == {"-4": [], "-6": []} and not offline.enabled()


def test_the_door_opens_only_with_offline_on(ip):
  assert offline.door_open("models") is False           # internet open anyway
  assert ip.prio(9050) == []
  offline.on()
  assert offline.door_open("models") is True
  assert sorted(ip.prio(9050)) == ["to 3.167.112.38 lookup main", "to 32.193.91.216 lookup main",
                                   "to 98.90.123.60 lookup main"]
  assert offline.door_status()["downloads"] == ["models"]


def test_new_addresses_are_added_once_and_the_door_closes_after_the_download(ip):
  offline.on()
  offline.door_open("models")
  ip.addrs["us.aws.cdn.hf.co"] = ["98.90.123.60", "100.50.185.240"]    # the CDN rotated
  assert offline.allow_hosts(offline.DOOR_HOSTS) == 1
  assert offline.allow_hosts(offline.DOOR_HOSTS) == 0
  offline.door_done("models")
  assert ip.prio(9050) == [] and not offline.door_status()["open"]
  assert offline.allow_hosts(offline.DOOR_HOSTS) == 0    # closed: nothing let through any more
  assert ip.prio(9200) == ["unreachable"]                 # the rest of offline mode untouched


def test_with_auto_close_off_it_stays_open_until_closed_or_an_hour(ip, monkeypatch):
  offline.on()
  offline.set_auto_close(False)
  offline.door_open("models")
  offline.door_done("models")
  st = offline.door_status()
  assert st["open"] and st["autoClose"] is False and 3590 <= st["closesIn"] <= 3600
  assert ip.prio(9050)
  assert offline.door_expire() is False
  t = offline.time.monotonic()
  assert offline.door_expire(now=t + 3601) is True
  assert ip.prio(9050) == [] and not offline.door_status()["open"]
  offline.door_open("sounds")
  offline.door_close()                                    # "Close now"
  assert ip.prio(9050) == [] and not offline.door_status()["open"]


def test_two_downloads_keep_it_open_until_both_end(ip):
  offline.on()
  offline.door_open("models")
  offline.door_open("sounds")
  offline.door_done("models")
  assert offline.door_status()["open"] and offline.door_status()["downloads"] == ["sounds"]
  offline.door_done("sounds")
  assert not offline.door_status()["open"]


def test_a_download_that_died_does_not_keep_it_open(ip):
  offline.on()
  offline.door_open("models")
  d = json.load(open(offline.DOOR_STATE))
  d["jobs"][0]["pid"] = 2 ** 22 + 12345                    # no such process
  json.dump(d, open(offline.DOOR_STATE, "w"))
  assert offline.door_expire() is True
  assert ip.prio(9050) == []


def test_off_and_a_restart_close_the_door(ip):
  offline.on()
  offline.door_open("models")
  offline.off()
  assert ip.rules["-4"] == [] and not offline.door_status()["open"]
  offline.on()
  offline.door_open("models")
  offline.clear()                                         # what a restart looks like: rules and /dev/shm gone, flag kept
  os.remove(offline.DOOR_STATE)
  ip.default_route = False
  offline.boot()
  assert ip.prio(9050) == [] and ip.prio(9200) == ["unreachable"] and not offline.door_status()["open"]
  assert not os.path.exists(offline.DOOR_STATE)          # boot runs as root: leaves /dev/shm to the comma user


def test_download_door_context(ip, monkeypatch):
  offline.on()
  with offline.download_door("models") as door:
    assert door.opened and offline.door_status()["open"]
  assert not offline.door_status()["open"]
  offline.off()
  with offline.download_door("models") as door:          # offline off: nothing to do
    assert not door.opened


def test_urlopen_lets_the_host_and_its_redirect_through(ip, monkeypatch):
  seen = []
  monkeypatch.setattr(offline, "allow_hosts", lambda hosts, wait=5: seen.append(list(hosts)) or 0)

  class Opener:
    def __init__(self, handler):
      self.handler = handler

    def open(self, url, timeout=None):
      req = urllib.request.Request(url)
      self.handler().redirect_request(req, io.BytesIO(), 302, "Found", {}, "https://us.aws.cdn.hf.co/xet/abc")
      return io.BytesIO(b"ok")

  monkeypatch.setattr(offline.urllib.request, "build_opener", lambda handler: Opener(handler))
  monkeypatch.setattr(offline.urllib.request, "urlopen", lambda url, timeout=None: io.BytesIO(b"plain"))
  url = "https://huggingface.co/buckets/StarPilot-Driving/StarPilot-Resources/resolve/manifests/x.json"
  assert offline.urlopen(url, timeout=5).read() == b"plain"           # door closed: plain urllib
  offline.on()
  offline.door_open("models")
  assert offline.urlopen(url, timeout=5).read() == b"ok"
  assert seen[-2:] == [["huggingface.co"], ["us.aws.cdn.hf.co"]]


def test_only_hugging_face_goes_through_the_door():
  assert offline._door_host("https://huggingface.co/x") == "huggingface.co"
  assert offline._door_host("https://us.aws.cdn.hf.co/x") == "us.aws.cdn.hf.co"
  assert offline._door_host("https://api.commadotai.com/x") is None
  assert offline._door_host("https://evilhf.co/x") is None


def test_boot_service_runs_this_file(ip):
  assert not offline.boot_installed()
  offline.install()
  open(offline.UNIT, "w").write(offline.unit_text())     # tee went to the fake
  assert offline.boot_installed()
  assert f"ExecStart=/usr/bin/python3 {offline.SCRIPT} boot" in offline.unit_text()
  open(offline.UNIT, "w").write(offline.unit_text("/data/tools/offline.py"))
  assert not offline.boot_installed()                    # the old /data/tools copy: starviewd reinstalls
  assert ["systemctl", "enable", "sv-offline.service"] in ip.calls
  assert os.path.basename(offline.SCRIPT) == "offline.py"


def test_time_servers_pass_ntp_only_and_boot_has_the_fixed_ones(ip):
  offline.on()
  t = ip.prio(9030)
  assert "to 216.239.35.0/28 ipproto udp dport 123 lookup main" in t
  assert "to 203.0.113.5/32 ipproto udp dport 123 lookup main" in t          # what timesyncd is set to use
  assert not any("216.239.35.4/32" in r for r in t)                         # already inside the fixed range
  assert ["sudo", "-n", "systemctl", "restart", "systemd-timesyncd"] in [["sudo", "-n", *c] for c in ip.calls]
  offline.time_allow()                                                       # every 30 min: replaced, not doubled
  assert sorted(ip.prio(9030)) == sorted(t)
  offline.clear()
  ip.default_route = False
  offline.boot()
  assert sorted(ip.prio(9030)) == sorted(f"to {n} ipproto udp dport 123 lookup main" for n in offline.TIME4)
  offline.off()
  assert ip.prio(9030) == []


def test_a_kernel_without_port_rules_lets_the_time_servers_through_whole(ip):
  ip.ports = False
  offline.on()
  assert "to 203.0.113.5/32 lookup main" in ip.prio(9030)
  assert ip.prio(9200) == ["unreachable"]                                   # offline mode itself untouched


def test_clock_set_from_github_only_when_off(ip, monkeypatch):
  real = 1_793_300_000.0
  monkeypatch.setattr(offline, "github_time", lambda timeout=5: real)
  assert offline.clock_fix(now=real - 30) == 0.0
  assert not any(c[0] == "date" for c in ip.calls)
  off = offline.clock_fix(now=real - 93 * 86400)                            # three months behind
  assert round(off) == 93 * 86400
  assert ["date", "-u", "-s", f"@{int(real)}"] in ip.calls


def test_github_time_reads_the_date_header_without_the_certificate(monkeypatch):
  seen = {}

  class Resp(io.BytesIO):
    headers = {"Date": "Thu, 29 Oct 2026 17:03:07 GMT"}

  def fake(req, timeout=None, context=None):
    seen.update(method=req.get_method(), verify=context.verify_mode)
    return Resp(b"")
  monkeypatch.setattr(offline.urllib.request, "urlopen", fake)
  assert offline.github_time() == 1793293387.0
  assert seen == {"method": "HEAD", "verify": offline.ssl.CERT_NONE}


def test_agnos_update_servers_get_through(ip, tmp_path):
  (tmp_path / "agnos.json").write_text(json.dumps([{"url": "https://files.firestar.link/x/a/boot.img.xz",
                                                    "alt": {"url": "https://files-east.firestar.link/x/b/boot.img.xz"}},
                                                   {"url": "https://other.cdn.example/x.img.xz"}]))
  assert offline.update_hosts() == ["commadist.azureedge.net", "files.firestar.link", "files-east.firestar.link",
                                    "other.cdn.example"]
  offline.on()
  assert "to 150.171.0.0/16 lookup main" in ip.prio(9000) and "to 13.107.0.0/16 lookup main" in ip.prio(9000)
  assert "to 13.107.246.40/32 lookup main" not in ip.prio(9000)     # inside Front Door's block already
  assert "to 104.21.5.6/32 lookup main" in ip.prio(9000)
  n = len(ip.prio(9000))
  ip.addrs["files.firestar.link"] = ["104.21.5.6", "172.67.1.2"]   # a host outside the blocks moved
  assert offline.update_allow() == 1
  assert "to 172.67.1.2/32 lookup main" in ip.prio(9000) and len(ip.prio(9000)) == n + 1
  assert offline.update_allow() == 0                     # nothing new: nothing added
  offline.off()
  assert offline.update_allow() == 0 and ip.rules == {"-4": [], "-6": []}


def test_github_moves_between_its_published_front_ends(ip):
  """Dec 20: an update stopped with "Failed to connect to github.com port 443 after 6 ms" with offline on - github.com
  had moved to one of GitHub's single front ends outside its big blocks."""
  offline.on()
  assert "to 140.82.112.0/20 lookup main" in ip.prio(9000)
  assert "to 172.182.252.133/32 lookup main" in ip.prio(9000)     # GitHub's US front ends on Azure
  assert "to 48.202.248.40/32 lookup main" in ip.prio(9000)
  n = len(ip.prio(9000))
  ip.addrs["github.com"] = ["140.82.112.3", "20.0.0.9"]          # one GitHub doesn't list yet: the 30-min lookup adds it
  assert offline.update_allow() == 1
  assert "to 20.0.0.9/32 lookup main" in ip.prio(9000) and len(ip.prio(9000)) == n + 1
  offline.off()


def test_githubs_list_is_fetched_saved_and_kept(tmp_path, monkeypatch):
  monkeypatch.setattr(offline, "GH_CACHE", str(tmp_path / "offline_github"))
  meta = {"web": ["140.82.112.0/20", "192.30.252.0/22", "4.249.131.164/32", "2606:50c0::/32"],
          "git": ["140.82.112.0/20", "143.55.64.0/20", "185.199.108.0/22", "48.204.201.5/32"],
          "api": ["140.82.112.0/20"], "hooks": ["9.9.9.0/24"]}

  class Response(io.BytesIO):
    def __enter__(self):
      return self

    def __exit__(self, *exc):
      return False

  seen = []
  def urlopen(url, timeout):
    seen.append(url)
    return Response(json.dumps(meta).encode())
  monkeypatch.setattr(offline.urllib.request, "urlopen", urlopen)
  nets = offline.github()
  assert seen == ["https://api.github.com/meta"]
  assert nets == ["4.249.131.164/32", "48.204.201.5/32", "140.82.112.0/20", "143.55.64.0/20", "185.199.108.0/22",
                  "192.30.252.0/22"]                             # IPv4 of web, git and api only
  assert offline.github_saved() == nets                          # saved for the boot
  def fails(url, timeout):
    raise OSError("unreachable")
  monkeypatch.setattr(offline.urllib.request, "urlopen", fails)
  assert offline.github() == nets                                # can't fetch: the saved one
  (tmp_path / "offline_github").unlink()
  assert offline.github() == offline.GITHUB4                      # nothing saved: the built-in one
