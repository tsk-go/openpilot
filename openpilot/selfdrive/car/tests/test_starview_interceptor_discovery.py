"""The Interceptor's whole startup (branch ford-interceptor, patch F5): real VIN, firmware, CAN and car code, the OBD wires never used."""
from unittest import mock

import pytest

from opendbc.car import car_helpers, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.ford.values import CAR
from openpilot.selfdrive.car.tests.test_registered_ford_discovery import FordEcus, discover

VIN = '1FM5K8AW0LGA00001'
FIRMWARE = {(0x730, b'\x22\xf1\x88'): b'L1MC-14D003-AL', (0x760, b'\x22\xf1\x88'): b'L1MC-2D053-BJ',
            (0x730, b'\x22\xde\x01'): bytes.fromhex('ffffff00ff0000ffff00') + bytes(14)}
CAR_BUS = [CanData(address, bytes(8), 0) for address in (0x7E, 0x82, 0x83, 0x91, 0x165, 0x176, 0x202, 0x204, 0x213, 0x217, 0x3CC, 0x415)]


def test_picked_by_hand_it_starts_without_the_obd_wires():
  transport = FordEcus(firmware=dict(FIRMWARE), vin=VIN, background=list(CAR_BUS))
  CP = discover(transport, CAR.FORD_EXPLORER_MK6).CP
  assert transport.mux_calls and set(transport.mux_calls) == {False}
  assert {frame.src for frame in transport.sent} <= {0, 4}  # nothing on bus 1
  assert CP.carFingerprint == CAR.FORD_EXPLORER_MK6 and CP.carVin == VIN
  assert CP.fingerprintSource == structs.CarParams.FingerprintSource.fixed
  assert {fw.fwVersion for fw in CP.carFw} >= {b'L1MC-14D003-AL', b'L1MC-2D053-BJ'}
  assert CP.radarUnavailable and not CP.dashcamOnly and CP.transmissionType == 'automatic'  # still taken for the Interceptor
  assert not CP.openpilotLongitudinalControl


def test_with_our_panda_speaking_for_the_camera():
  # relay closed: the camera's side hears the car's bus and what the panda sends on it (patches F8, F10); its own are echoes on 128
  idle = [(address, bytes(8)) for address in (0x186, 0x187, 0x18A, 0x451)]
  bus = [*CAR_BUS, *(CanData(m.address, m.dat, 2) for m in CAR_BUS), *(CanData(a, d, src) for a, d in idle for src in (2, 128))]
  CP = discover(FordEcus(firmware=dict(FIRMWARE), vin=VIN, background=bus), CAR.FORD_EXPLORER_MK6).CP
  assert CP.carFingerprint == CAR.FORD_EXPLORER_MK6 and CP.radarUnavailable and CP.transmissionType == 'automatic'


def test_upstream_alone_switches_to_them():
  # the premise: once upstream keeps a picked Explorer off the OBD wires by itself, our line in car_helpers can go
  transport = FordEcus(firmware=dict(FIRMWARE), vin=VIN, background=list(CAR_BUS))
  with mock.patch.object(car_helpers, 'ford_starview_normal_bus0', return_value=False), pytest.raises(AssertionError, match='OBD'):
    discover(transport, CAR.FORD_EXPLORER_MK6)
