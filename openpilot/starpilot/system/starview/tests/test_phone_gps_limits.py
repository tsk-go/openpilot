"""Map speed limits on the phone GPS handoff (StarView's RTK receiver). mapd writes gpsSource 4 (GpsSourcePhone) while
Galaxy's GPS source uses the phone handoff. Fork fix 6 (patch 74, Nov 11) added `phone @4` and a 'phone' age to
map_source because without them every such frame was dropped; upstream has both since Dec 23 (`31e7cbc4ac` "External
intents", for its phone companion apps), so ours was dropped at that sync. Upstream has no test that the source is
read, so this one stays: it checks the RTK handoff still reaches the speed-limit side with upstream's lines."""
import base64
import json
from dataclasses import replace
from pathlib import Path

from openpilot.starpilot.speed_limits import map_source as ms

ROOT = Path(__file__).resolve().parents[5]
RTK_HANDOFF_PERIOD_NS = 200_000_000   # rtk.py writes the handoff fix 5x a second


def test_phone_gps_handoff_is_read_and_kept_by_upstreams_age():
  fixture = json.loads((ROOT / 'mapd_repo/cereal/testdata/mapd_v1_wire.json').read_text())
  from openpilot.cereal import log
  with log.Event.from_bytes(base64.b64decode(fixture['event_base64'])) as event:
    builder = event.as_builder()
  builder.mapdOut.gpsSource = 'phone'
  builder.mapdOut.sampleVersion = 2
  frame = ms.decode_event(builder.to_bytes())
  assert frame.source == 'phone'
  age = ms.GPS_MAX_AGE_NS['phone']
  now = frame.gps_mono_ns + age - 100_000_000
  frame = replace(frame, event_mono_ns=now - 10_000_000, computed_mono_ns=now - 20_000_000)
  assert ms.MapTracker().step(frame, received=True, now_boot_ns=now).kind == 'matched_limit_unqualified'
  assert ms.MapTracker().step(frame, received=True, now_boot_ns=frame.gps_mono_ns + age + 1).kind == 'stale'


def test_upstreams_phone_source_fits_the_rtk_handoff():
  assert 'phone @4' in (ROOT / 'openpilot/cereal/custom.capnp').read_text()
  # a fresh RTK fix every 0.2 s stays well inside upstream's age for the phone source
  assert ms.GPS_MAX_AGE_NS['phone'] >= 5 * RTK_HANDOFF_PERIOD_NS
