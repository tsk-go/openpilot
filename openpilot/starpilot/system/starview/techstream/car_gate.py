"""Which car TechStream may open the panda in: a Toyota, nothing else (Ford patch F2).

The catalog, the trouble codes and the Active Tests are the 4th-gen Sienna's. Some of its addresses belong to other
modules in other cars: 0x730, one of the Sienna's power steering addresses, is also the power steering (PSCM) of the
owner's Ford, where a clear or a write meant for the Sienna would land. DiagSession.enter asks `refusal` before it
stops pandad or opens the panda, so in any other car no diagnostic frame is ever sent.

The car is the one in CarParams, which is cleared at every start of the comma and as the car turns on, so it is never
the last car's: moved from the Sienna to the Ford, TechStream stays shut until the comma has seen the car it is in. (Not
CarParamsPersistent: that one still names the last car.) A Toyota picked by hand is named in CarParams in any car, but
the firmware answers there are the real car's: one in Ford's part number form (L1MC-14D003-AL) refuses too.
"""
import re

TOYOTA = "toyota"
FORD_PART = re.compile(rb"^[0-9A-HJ-NP-Z]{4}-[0-9A-HJ-NP-Z]{5,6}-[A-HJ-NP-Z]{1,3}\x00*$")   # Toyota's have no dashes

UNKNOWN = "TechStream doesn't know which car this is yet. Turn the car on once, then try again."
ONLY_TOYOTA = "TechStream only works in a Toyota. "


def refusal(car_params) -> str:
  """Why TechStream may not open in this car ("" = it may). car_params: this start's CarParams, None = not known yet."""
  try:
    if car_params is None:
      return UNKNOWN
    brand, name = str(car_params.brand), str(car_params.carFingerprint)
    if brand != TOYOTA:
      return ONLY_TOYOTA + ("openpilot doesn't recognize this car." if name in ("", "MOCK") else f"This car is a {name}.")
    if any(FORD_PART.match(bytes(fw.fwVersion)) for fw in car_params.carFw):
      return ONLY_TOYOTA + f"The car model is set to {name}, but a Ford module answered."
    return ""
  except Exception:      # not readable: not known
    return UNKNOWN
