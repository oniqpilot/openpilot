"""Is the car in an underground or indoor car park? Three things have to agree, so that no road or tunnel passes for one:

- the camera sees a car park (scene.py),
- it is dark: the camera needs a long exposure, unlike anywhere outside by day, and
- the car got there like one gets into a car park: down a steep ramp in this drive, seen by garaged.
  Pictures alone are not enough: at dusk a yard or a narrow street passes for a car park. Nor is where the last drive ended:
  openpilot is often up only after the car has moved off, so it cannot know that the car is still there.

A flat way in and a start inside are not recognised until the next down ramp; the car then drives as it does without this.
No position, map or stored place is used."""
from openpilot.oniq.garage.scene import CLASSES, GAP, STREETS

GARAGE = CLASSES.index('garage')
SEEN = .85  # score that counts as a car park
STREET = .8
CONFIRM = 3.  # s of car park pictures
SLOW = 30/3.6  # m/s; nothing begins above this
FAST = 40/3.6  # m/s; nobody drives like this in a car park, whatever the picture says
SLOPE = 4.  # deg; road tunnels and underpasses stay below this
RAMP = 8.  # m of slope in one piece that make a ramp
LEVEL = 2.  # m of flatter ground that end a slope
MEMORY = 60.  # m after the ramp in which the pictures must agree
UNWATCHED = 5.  # s without a picture after which the car may have left: a new ramp is needed
OUTSIDE = 8  # street pictures in a row after which a new ramp is needed
MOVED = .5  # m between two street pictures that both count
CLIMBED = 3  # the same just after an up ramp
DARK = .8  # %, camera exposure. Inside the car parks 1-17, by day outside 0-0.6
BRIGHT = .7  # two pictures in a row below this are outside


class Slope:
  """Metres of the slope the car is on, one direction."""
  def __init__(self, sign):
    self.sign, self.length, self.flat = sign, 0., 0.

  def update(self, pitch, step):
    if self.sign*pitch > SLOPE:
      self.length, self.flat = self.length + step, 0.
    else:
      self.flat += step
      if self.flat > LEVEL:
        self.length = 0.
    return self.length >= RAMP


class Place:
  def __init__(self):
    self.inside = False
    self.down, self.up = Slope(-1), Slope(1)
    self.climbed = None  # driven at the last moment on an up ramp
    self.driven = 0.
    self.ramp = None  # driven at the last moment on a down ramp
    self.entitled = False  # came down a ramp and has not been outside since
    self.since = self.last = None
    self.streets = self.brights = 0
    self.seen = 0.  # driven at the last picture

  def _leave(self):
    self.inside, self.since = False, None

  def move(self, v, pitch, dt):
    """Every step. pitch in degrees, up positive."""
    step = max(0., v)*dt
    self.driven += step
    if self.down.update(pitch, step):
      self.ramp = self.driven
    if self.up.update(pitch, step):
      self.climbed = self.driven
    if v > FAST:
      self.entitled, self.ramp = False, None
      self._leave()

  def see(self, now, v, scores, exposure):
    """Every picture. exposure in percent, as the camera reports it."""
    if self.last is not None and not 0 < now - self.last <= GAP:
      self._leave()
      if not 0 < now - self.last <= UNWATCHED:
        self.entitled, self.ramp = False, None
    self.last = now
    street = max(scores[i] for i in STREETS)
    if int(scores.argmax()) not in STREETS:
      self.streets = 0
    elif self.driven - self.seen >= MOVED or self.streets < 2:  # a parked car sees one picture over and over
      self.streets += 1
    self.seen = self.driven
    self.brights = self.brights + 1 if exposure < BRIGHT else 0
    climbed = self.climbed is not None and self.driven - self.climbed <= MEMORY
    if self.streets >= (CLIMBED if climbed else OUTSIDE) or self.brights >= 2:
      self.entitled = False
      self._leave()
    if self.streets >= 2 or (street >= STREET and not self.entitled):
      self._leave()
      return
    if self.inside:
      return
    if v > SLOW or scores[GARAGE] < SEEN or exposure < DARK:
      self.since = None
      return
    self.since = now if self.since is None else self.since
    if self.entitled or now - self.since >= CONFIRM:  # back after a picture or two of something else: at once
      if self.ramp is not None and self.driven - self.ramp <= MEMORY:
        self.entitled = True
      self.inside = self.entitled
