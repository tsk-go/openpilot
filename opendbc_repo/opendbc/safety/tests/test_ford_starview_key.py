"""The comma on steady power goes by the Ford's own key: modes/ford_starview_key.h in ignition.h (branch
ford-interceptor, patch F7), only in the panda images that don't look at the ignition wire."""
import ctypes
import shutil
import subprocess
from pathlib import Path

import pytest

SAFETY = Path(__file__).resolve().parents[1]
ROOT = SAFETY.parents[1]
KEY, SPEED, STEERING = 0x3B3, 0x415, 0x82
OFF, ACCESSORY, RUN, START, UNKNOWN, INVALID = 1, 2, 4, 8, 0, 15

WRAPPER = """
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include "opendbc/safety/ignition.h"
void rx(uint32_t addr, uint8_t bus, const uint8_t *data, uint8_t dlc) {
  CANPacket_t m;
  (void)memset(&m, 0, sizeof(m));
  m.addr = addr; m.bus = bus; m.data_len_code = dlc;
  (void)memcpy(m.data, data, 8);
  ignition_can_hook(&m);
}
void second(void) {            /* what the panda's main.c does once a second */
  if (ignition_can_cnt > 2U) { ignition_can = false; }
  ignition_can_cnt += 1U;
}
bool on(void) { return ignition_can; }
void reset(void) { ignition_can = false; ignition_can_cnt = 0U; }
"""


def build(tmp, *flags):
  compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
  if compiler is None:
    pytest.skip("no C compiler")
  source, lib = tmp / "key.c", tmp / "key.so"
  source.write_text(WRAPPER)
  subprocess.run([compiler, "-shared", "-fPIC", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", f"-I{ROOT}",
                  *flags, str(source), "-o", str(lib)], check=True)
  return ctypes.CDLL(str(lib))


class Panda:
  def __init__(self, lib):
    self.lib = lib
    lib.on.restype = ctypes.c_bool
    lib.reset()

  def send(self, addr, first=0, bus=0, dlc=8):
    self.lib.rx(addr, bus, bytes([first]) + bytes(7), dlc)
    return self.on

  def key(self, status, low=0):
    return self.send(KEY, status << 4 | low)

  def seconds(self, n, *addrs):
    for _ in range(n):
      for addr in addrs:
        self.send(addr)
      self.lib.second()
    return self.on

  @property
  def on(self):
    return self.lib.on()


@pytest.fixture(scope="module")
def key_lib(tmp_path_factory):
  return build(tmp_path_factory.mktemp("key"), "-DPANDA_IGNORE_IGNITION_LINE")


@pytest.fixture
def panda(key_lib):
  return Panda(key_lib)


def test_the_key_turns_it_on_and_off_at_once(panda):
  assert not panda.on
  for low in range(16):          # the low four bits are other signals
    assert panda.key(RUN, low) and not panda.key(OFF, low) and panda.key(START, low) and not panda.key(ACCESSORY, low)


def test_the_owners_first_log(panda):
  """Run, off for 3.8 seconds with the bus still talking, run again (Dec 30, route 1); the wire said on all along."""
  for _ in range(90):
    assert panda.key(RUN)
  for _ in range(7):
    assert not panda.key(OFF) and not panda.send(SPEED)
  assert not panda.seconds(4, SPEED)
  assert panda.key(RUN)


def test_unknown_changes_nothing(panda):
  for status in (UNKNOWN, INVALID, 3, 5, 9):
    assert not panda.key(status)
  panda.key(RUN)
  for status in (UNKNOWN, INVALID, 3, 5, 9):
    assert panda.key(status)
  assert not panda.seconds(4)      # and doesn't count as fresh either
  panda.key(OFF)
  assert not panda.key(INVALID)


def test_driving_on_without_the_key_message_stays_on(panda):
  panda.key(RUN)
  assert panda.seconds(600, SPEED)
  assert not panda.key(OFF)


def test_a_quiet_bus_is_off_after_three_seconds(panda):
  panda.key(RUN)
  assert panda.seconds(3) and not panda.seconds(1)
  assert not panda.seconds(5, SPEED)          # the car's computers waking up are not the key
  assert panda.key(RUN)


def test_only_its_own_message_on_the_cars_bus(panda):
  for addr in range(0x800):
    if addr not in (KEY, 0x1F1, 0x9E):         # GM's and Mazda's are upstream's
      assert not panda.send(addr, RUN << 4), hex(addr)
  assert not panda.send(KEY, RUN << 4, bus=1) and not panda.send(KEY, RUN << 4, bus=2)
  assert not panda.send(KEY, RUN << 4, dlc=7)


def test_the_ordinary_images_dont_know_it(tmp_path):
  panda = Panda(build(tmp_path))
  assert not panda.key(RUN) and not panda.seconds(1, SPEED)
  assert panda.send(0x1F1, 2)                  # upstream's GM key still works there


def test_gm_in_the_wireless_image_is_as_before(panda):
  assert panda.send(0x1F1, 2) and not panda.send(0x1F1, 0)


def test_hooks_in_place():
  text = (SAFETY / "ignition.h").read_text()
  assert text.count("ford_starview_key(") == 1 and text.count("#ifdef PANDA_IGNORE_IGNITION_LINE") == 2
  panda_root = ROOT.parent / "panda"
  if panda_root.is_dir():
    line = (panda_root / "board" / "main_comms.h").read_text()
    assert "#ifdef PANDA_IGNORE_IGNITION_LINE\n  return false;" in line
    main = (panda_root / "board" / "main.c").read_text()
    assert "if (ignition_can_cnt > 2U) {\n        ignition_can = false;" in main and "panda_ignition_line() || ignition_can" in main
    assert '("can_ignition_only", ["-DPANDA_IGNORE_IGNITION_LINE"])' in (panda_root / "SConscript").read_text()
