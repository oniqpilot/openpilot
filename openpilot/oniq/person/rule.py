"""The pedestrian study's "person coming in" rule, fed one camera result at a time. It returns what it would have asked for.

Positions are metres from the camera, x to the right. The same person is followed over results by ground position.
  in     three results in a row, at 2.5 Hz, with the person within 1.2 m of the planned path
  enter  the distance to the path fell by 0.4 m or more within 0.55-1.05 s, and the person arrives within 1.2 m or crosses it
Both need a pedestrian (not a rider), at most 22 m and 4 s away, 5.4-40 km/h, and a steering angle under 200 degrees."""
FOCAL, CX, CY, CAMERA_TO_BUMPER = 1141.5, 672, 380, 1.7
PATH_X = (0, 5, 10, 15, 20, 30, 40)
SCORE, V_MIN, V_MAX, STEER_MAX, FAR, ARRIVE = .45, 1.5, 11., 200., 22., 4.
SOFTEST, GAP, HOLD = 1., 2., .9  # m/s2, metres left in front of the person, seconds a request outlives its last result
ROW = 1.1  # seconds three results in a row can span. One missing result makes it 1.2


def ground(box, rpy, height):
  """(distance, x, body height) of the person whose feet are at the bottom of the box, or None near the horizon."""
  below = box[3] - (CY - FOCAL*rpy[1])
  if below < 10:
    return None
  z = FOCAL*height/below
  if box[3] > 590:  # feet cut off by the crop
    z = min(z, FOCAL*1.65/(box[3]-box[1]))
  return z, ((box[0]+box[2])/2 - (CX + FOCAL*rpy[2]))/FOCAL*z, (box[3]-box[1])*z/FOCAL


def path_y(path, z):
  z = min(z, 40)
  i = max(j for j in range(len(PATH_X)-1) if PATH_X[j] <= z)
  return path[i] + (path[i+1]-path[i])*(z-PATH_X[i])/(PATH_X[i+1]-PATH_X[i])


def riding(box, found):
  w = box[2]-box[0]
  return any(c in 'bm' and min(box[2], q[2])-max(box[0], q[0]) > .4*min(w, q[2]-q[0]) and
             q[3] > box[3]-.35*(box[3]-box[1]) and q[1] < box[3] for c, _, q in found)


def radar_match(z, x, v, tracks):
  """Track at the person's place that moves at walking speed over the ground: (id, dRel, vRel) or None. yRel is to the left."""
  near = [t for t in tracks if abs(t[1]+CAMERA_TO_BUMPER-z) < 1+.2*z and abs(-t[2]-x) < .8+.04*z and abs(t[3]+v) < 2.2]
  best = min(near, key=lambda t: abs(t[1]+CAMERA_TO_BUMPER-z) + abs(-t[2]-x), default=None)
  return None if best is None else (int(best[0]), round(float(best[1]), 1), round(float(best[3]), 1))


class Rule:
  def __init__(self):
    self.people = []  # per person: [(t, z, x, offset, counts as evidence), ...]
    self.request = 0.
    self.until = 0.

  def update(self, t, v, steer, path, found, tracks, rpy, height):
    """t in seconds of capture, path = planned lateral position at PATH_X (right positive)."""
    seen, best = [], None
    acting = V_MIN <= v <= V_MAX and abs(steer) <= STEER_MAX
    if not acting:
      self.request = 0.
    for kind, score, box in found:
      place = ground(box, rpy, height) if kind == 'p' else None
      if place is None or not .9 < place[2] < 2.4 or place[0] > 26:
        continue
      z, x, _ = place
      offset = x - path_y(path, z)
      rider = riding(box, found)
      radar = radar_match(z, x, v, tracks)
      person = {'box': [round(b) for b in box], 'score': round(score, 2), 'z': round(z, 1), 'x': round(x, 1), 'offset': round(offset, 1),
                'rider': rider, 'radar': radar, 'rule': None}
      seen.append(person)
      if score < SCORE:
        continue
      same = [p for p in self.people if 0 < t-p[-1][0] <= .45*2 and abs(p[-1][1]-v*(t-p[-1][0])-z) < 1.2+.1*z and
              abs(p[-1][2]-x) < 3*(t-p[-1][0])+.5]
      track = min(same, key=lambda p: abs(p[-1][2]-x)) if same else []
      if not same:
        self.people.append(track)
      track.append((t, z, x, offset, acting and not rider))
      del track[:-12]
      if not acting or rider or z/v > ARRIVE or z > FAR:
        continue
      person['rule'] = self._state(track, t, z, offset, v)
      if person['rule'] and (best is None or z < best['z']):
        best = person
    self.people = [p for p in self.people if t-p[-1][0] < 1]
    if best:
      distance = best['radar'][1] if best['radar'] else best['z']-CAMERA_TO_BUMPER
      self.request = -min(SOFTEST, v*v/2/max(distance-GAP, .3))
      self.until = t+HOLD
    elif t > self.until:
      self.request = 0.
    return seen, best, round(self.request, 2)

  @staticmethod
  def _state(track, t, z, offset, v):
    if len(track) >= 3 and t-track[-3][0] <= ROW and all(p[4] and abs(p[3]) < 1.2 for p in track[-3:]):
      return 'in'
    old = [p for p in track if p[4] and .55 <= t-p[0] <= 1.05]
    if not old:
      return None
    arrive = offset + (offset-old[0][3])/(t-old[0][0])*min((z-CAMERA_TO_BUMPER)/v, 2.5)
    if abs(old[0][3])-abs(offset) >= .4 and abs(offset) < 4 and (abs(arrive) < 1.2 or arrive*offset < 0):
      return 'enter'
    return None
