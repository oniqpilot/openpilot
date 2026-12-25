"""「신호등 알림」, an experiment (param OniqLightNotice): while we stand first in line, shows and says which light has come on.

It only informs. No message goes out: it writes a small file that the right panel (oniq_signal.py) and soundd read, and the log. Nothing
here reaches the planner, the state machine or the car. It runs inside the red-light observer, which has nothing to do for the brakes
while the car stands: one model call at a time serves both, and the observer has the model back as soon as the car moves."""
import time
import wave
from collections import deque
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .detect import boxes
from .lights import GREEN, GREEN_LEFT, RED, RED_LEFT, STRAIGHT, WINDOWS, Lights

PARAM = 'OniqLightNotice'
RED_PARAM = 'OniqSignalShadow'
LOG_EVENT = 'oniq_light_notice'
PATH = Path('/dev/shm/oniq-light-notice')
VOICE = Path(__file__).with_name('voice')

GREEN_ON, ARROW_ON, BOTH_ON, RED_AGAIN = KINDS = 'green', 'arrow', 'both', 'red'
SHOWN_NS = 1_400_000_000  # after the picture, as status.py
SPEAK_NS = 1_000_000_000  # a word not begun by then is not said
AGE_NS = 1_000_000_000  # an older result says nothing
PAUSE_S = 2.  # without a picture: start over
AGAIN_S = 20.  # before the same words
SHOWS = {GREEN_ON: {GREEN, GREEN_LEFT}, ARROW_ON: {RED_LEFT, GREEN_LEFT}, BOTH_ON: {GREEN_LEFT}}

STILL_V = .1  # m/s
LEAD_NEAR = 40.  # m; a car this near is in front of us
LEAD_S = 5.  # the radar loses and finds a car at rest: what it said for most of this time counts
LEAD_MIN_S = 1.  # of radar before we believe that nobody is in front
FRAMES = 8


class First:
  """Do we stand first in line? In D, at rest, and for most of the last LEAD_S no car near on the radar."""
  def __init__(self):
    self.near: deque[tuple[float, bool]] = deque()

  def update(self, car, radar, now):
    """radar: radarState, or None when it is not alive and valid."""
    if radar is None:
      self.near.clear()
      return False
    if not self.near or now - self.near[-1][0] >= .1:
      self.near.append((now, bool(radar.leadOne.present and radar.leadOne.dRel < LEAD_NEAR)))
    while now - self.near[0][0] > LEAD_S:
      self.near.popleft()
    alone = now - self.near[0][0] >= LEAD_MIN_S and 2*sum(near for _, near in self.near) <= len(self.near)
    return alone and abs(car.vEgo) < STILL_V and str(car.gearShifter) == 'drive'


class Words:
  """What to say, from the readings of one rest. "Red" only after a go-light was announced: until then the driver knows."""
  def __init__(self):
    self.last: str | None = None  # the light announced last
    self.said: dict[str, float] = {}
    self.reds = 0

  def update(self, reading, now):
    """(the go-light that is on or None, the words to say now or None)"""
    self.reds = self.reds + 1 if reading.lights == {RED} else 0
    kind = None
    if reading.go:
      kind = BOTH_ON if len(reading.go) == 2 else GREEN_ON if STRAIGHT in reading.go else ARROW_ON
    new = kind or (RED_AGAIN if self.reds >= 2 and self.last not in (None, RED_AGAIN) else None)
    if new is None or new == self.last:
      return kind, None
    self.last = new
    if now - self.said.get(new, float('-inf')) < AGAIN_S:
      return kind, None
    self.said[new] = now
    return kind, new


class Status(NamedTuple):
  capture_ns: int  # of the picture that showed the go-light; 0: none is on
  kind: str
  said_ns: int  # when the words were given out; 0: nothing said yet
  words: str


NOTHING = Status(0, '-', 0, '-')


def publish(status):
  tmp = PATH.with_suffix('.tmp')
  tmp.write_text(' '.join(map(str, status)))
  tmp.replace(PATH)


def latest():
  try:
    capture, kind, said, words = PATH.read_text().split()
    return Status(int(capture), kind, int(said), words)
  except (ValueError, OSError):
    return NOTHING


def visible():
  """The go-light to show, or None."""
  s = latest()
  return s.kind if s.kind in KINDS and s.capture_ns > 0 and 0 <= time.monotonic_ns() - s.capture_ns <= SHOWN_NS else None


def crop(buf, window):
  """A window of either camera as the model wants it: 1 x 3 x 192 x 416, blue green red. Half size is the mean of 2 x 2 converted pixels."""
  if (buf.width, buf.height) != (1344, 760) or buf.stride < 1344 or buf.uv_offset < buf.stride * 760:
    raise ValueError('unexpected camera geometry')
  k, x0, y0 = window.scale, window.x, window.y
  y = np.ndarray((192*k, 416*k), np.uint8, buf.data, offset=y0*buf.stride + x0, strides=(buf.stride, 1))
  uv = np.ndarray((96*k, 208*k, 2), np.uint8, buf.data, offset=buf.uv_offset + y0//2*buf.stride + x0, strides=(buf.stride, 2, 1)).astype(np.int32) - 128
  if k == 1:
    uv = uv.repeat(2, 0).repeat(2, 1)
  u, v = uv[..., 0], uv[..., 1]
  color = 516*u, -100*u - 208*v, 409*v
  out = np.zeros((3, 192, 416), np.int32)
  for i in range(k):
    for j in range(k):
      luma = 298 * np.maximum(y[i::k, j::k].astype(np.int32) - 16, 0) + 128
      for c in range(3):
        out[c] += np.clip((luma + color[c]) >> 8, 0, 255)
  return (out / k**2).astype(np.float32)[None]


def in_camera(found, window):
  k, x0, y0 = window.scale, window.x, window.y
  return [(round(x0 + k*x), round(y0 + k*y), round(x0 + k*u), round(y0 + k*v), light, round(score, 2)) for x, y, u, v, light, score in found]


class Notice:
  """The observer's work while we stand first in line."""
  def __init__(self, messaging, narrow, wide, infer, publish_red):
    self.sm = messaging.SubMaster(['radarState'])
    self.cameras = {False: narrow, True: wide}
    self.infer, self.publish_red = infer, publish_red
    self.first = First()
    self.active = False
    self.next_frame = 0  # the observer's own: one model call per FRAMES, whoever makes it
    self.red_at = 0

  def standing(self, car, now):
    self.sm.update(0)
    usable = self.sm.all_alive() and self.sm.all_valid()
    return self.first.update(car, self.sm['radarState'] if usable else None, now)

  def _start(self, now, red_at):
    self.active, self.lights, self.words, self.red_at = True, Lights(), Words(), red_at
    self.taken, self.status = now, NOTHING

  def stop(self):
    """The rest is over, or something else needs the model. The red text stays as it is: the caller goes on from the picture given back
    (0: no text)."""
    red_at, self.red_at = self.red_at, 0
    if self.active:
      self.active = False
      publish(NOTHING)
    return red_at

  def _red(self, capture, known, seen):
    """The red text: comes with a known red head. Then any red head keeps it, a picture without a light lets it run out (the head may hang
    in the other window), and another light takes it away."""
    if known == {RED} or (self.red_at and not known and seen == {RED}):
      self.red_at = capture
      self.publish_red(capture)
    elif self.red_at and (known or seen or capture - self.red_at > SHOWN_NS):
      self.red_at = 0
      self.publish_red(0)

  def look(self, now, red_at, log):
    """Takes and reads one picture if one is due. red_at: the picture behind the observer's red text as we take over, 0 without text."""
    if not self.active:
      self._start(now, red_at)
    if now - self.taken > PAUSE_S:
      raise TimeoutError('no fresh camera frame')
    name = self.lights.window()
    window = WINDOWS[name]
    client = self.cameras[window.wide]
    buf = client.recv()
    if buf is None or client.frame_id < self.next_frame:
      return
    frame, capture = int(client.frame_id), int(client.timestamp_sof)
    image = crop(buf, window)
    self.next_frame = frame + FRAMES
    if int(buf.frame_id) != frame:  # overwritten while it was copied
      return
    started = time.monotonic_ns()
    output = self.infer(image)
    ended = time.monotonic_ns()
    found = in_camera(boxes(output), window)
    age, words, kind, over = ended - capture, None, None, False
    if 0 <= age <= AGE_NS:
      reading = self.lights.update(name, found)
      kind, words = self.words.update(reading, ended/1e9)
      over = bool(reading.lights - SHOWS.get(self.status.kind, set()))  # the head shows another light now
      self._red(capture, reading.lights, {b[4] for b in found if b[4] <= GREEN_LEFT})
    else:
      self.lights.missed()
    self.taken = started/1e9
    if kind is not None or words is not None or self.status.capture_ns:
      said = (ended, words) if words is not None else (self.status.said_ns, self.status.words)
      # A picture that shows nothing (a dark LED) leaves the last one to run out; another light takes it away at once.
      on = (capture, kind) if kind is not None else (0, '-') if over else self.status[:2]
      self.status = Status(*on, *said)
      publish(self.status)
    log.event(LOG_EVENT, capture_ns=capture, frame=frame, window=name, locked=self.lights.locked, age_ms=round(age/1e6),
              infer_ms=round((ended - started)/1e6), on=kind, say=words, boxes=[list(b) for b in found])


class Voice:
  """soundd's side: plays the words once each, only while no alert sounds. Without the files it stays silent."""
  RATE = 48000

  def __init__(self):
    self.files: dict[str, np.ndarray] | None = None
    self.done = 0
    self.playing: np.ndarray | None = None

  def _load(self, name):
    try:
      with wave.open(str(VOICE/f'{name}.wav')) as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, self.RATE):
          raise ValueError('not 48 kHz mono 16 bit')
        return np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 2**15
    except Exception as exc:
      from openpilot.common.swaglog import cloudlog
      cloudlog.warning(f'light notice: no voice for {name}: {exc!s}')
      return np.zeros(0, np.float32)

  def poll(self, alert):
    """Called by soundd's own loop. alert: a sound of the car's own is on."""
    s = latest()
    if s.capture_ns or s.said_ns:
      if self.files is None:
        self.files = {name: self._load(name) for name in KINDS}
      if s.said_ns != self.done and s.words in self.files:
        self.done = s.said_ns
        if not alert and 0 <= time.monotonic_ns() - s.said_ns <= SPEAK_NS:
          self.playing = self.files[s.words]
    if alert:
      self.playing = None

  def data(self, frames):
    """Called from the audio thread."""
    out, playing = np.zeros(frames, np.float32), self.playing
    if playing is not None:
      n = min(frames, len(playing))
      out[:n] = playing[:n]
      self.playing = playing[n:] if len(playing) > n else None
    return out
