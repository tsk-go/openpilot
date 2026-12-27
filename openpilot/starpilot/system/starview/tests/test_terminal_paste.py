"""StarView's terminal: a paste longer than the shell's input buffer (about 4 KB) arrives whole."""
import asyncio
import os
import time

import pytest

from openpilot.starpilot.system.starview import starviewd


def in_a_session(do):
  async def run():
    s = starviewd.TermSession("test", "test")
    try:
      return await do(s)
    finally:
      s.close()
  return asyncio.run(run())


async def until(what, seconds=20.):
  end = time.monotonic() + seconds
  while not what():
    assert time.monotonic() < end, "nothing within %g s" % seconds
    await asyncio.sleep(.02)


@pytest.mark.parametrize("lines", [3, 60, 700])
def test_a_long_paste_arrives_whole(tmp_path, lines):
  out = tmp_path / "pasted"
  text = "".join("line %d: %s\n" % (i, "x" * (i % 150)) for i in range(lines))

  async def do(s):
    s.write(("cat > %s <<'E'\n%sE\necho done > %s.ok\n" % (out, text, out)).encode())
    await until((tmp_path / "pasted.ok").exists)
  in_a_session(do)
  assert out.read_text() == text


def test_keys_typed_during_a_paste_stay_behind_it(tmp_path):
  out = tmp_path / "order"

  async def do(s):
    s.write(b"sleep .5\n")                                      # the shell isn't reading yet
    for i in range(400):
      s.write(b"echo %03d_%s >> %s\n" % (i, b"y" * 40, str(out).encode()))
    assert s.typed                                              # more than its input holds
    s.write(b"touch %s.ok\n" % str(out).encode())
    await until((tmp_path / "order.ok").exists)
  in_a_session(do)
  assert [line[:3] for line in out.read_text().splitlines()] == ["%03d" % i for i in range(400)]


def test_ctrl_c_gives_up_the_rest_of_a_paste(tmp_path):
  async def do(s):
    s.write(b"sleep 60\n")
    await asyncio.sleep(.7)
    s.write(b"touch %s/late\n" % str(tmp_path).encode() * 3000)
    assert s.typed
    cpu = time.process_time()
    await asyncio.sleep(.5)
    assert time.process_time() - cpu < .2                       # waiting costs next to nothing
    s.write(b"\x03")
    await asyncio.sleep(.3)
    s.write(b"touch %s/after\n" % str(tmp_path).encode())
    await until((tmp_path / "after").exists, 10.)                # not after the 60 s sleep
  in_a_session(do)
  assert not (tmp_path / "late").exists()                       # nor any of the paste


def test_the_queue_has_an_end():
  async def do(s):
    s.write(b"z" * (starviewd.TERM_PASTE_MAX + 1))
    return len(s.typed)
  assert in_a_session(do) == 0 and os.path.exists("/bin/bash")
