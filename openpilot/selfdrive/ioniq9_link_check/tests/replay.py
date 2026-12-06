"""Offline test adapter. Never imported by the managed capture process."""
from pathlib import Path

from openpilot.selfdrive.ioniq9_link_check.observations import ObservationAccumulator, panda_observation


def replay_window(path: Path) -> dict:
  import capnp
  import zstandard

  root = Path(__file__).resolve().parents[3]
  schema = capnp.load(str(root / "cereal/log.capnp"), imports=[str(root / "cereal"), str(root.parent / "opendbc_repo/opendbc/car")])
  with path.open("rb") as source, zstandard.ZstdDecompressor().stream_reader(source) as stream:
    raw = stream.read()
  accumulator = ObservationAccumulator()
  health_facts = {"busOff": False, "heartbeatLost": False, "warningBuses": set(), "faults": set()}
  start = None
  for event in schema.Event.read_multiple_bytes(raw):
    kind = event.which()
    if start is None:
      if kind != "can":
        continue
      start = event.logMonoTime
    t = (event.logMonoTime - start) / 1e9
    if t < 0:
      continue
    if t >= 10:
      break
    if kind == "can":
      accumulator.add_can(t, ((frame.src, frame.address, len(frame.dat)) for frame in event.can), valid=event.valid)
    elif kind == "pandaStates" and event.valid:
      accumulator.add_panda(t, [panda_observation(panda) for panda in event.pandaStates])
      for panda in event.pandaStates:
        health_facts["heartbeatLost"] |= panda.heartbeatLost
        health_facts["faults"].update(str(fault) for fault in panda.faults)
        for index in range(3):
          channel = getattr(panda, f"canState{index}")
          health_facts["busOff"] |= channel.busOff
          if channel.errorWarning:
            health_facts["warningBuses"].add(index)
    elif kind == "carState":
      car = event.carState
      accumulator.add_car_state(t, valid=event.valid and car.canValid, speed=car.vEgo, gear=str(car.gearShifter))
  result = accumulator.finish(duration=10)
  result["replayHealthFacts"] = health_facts
  return result
