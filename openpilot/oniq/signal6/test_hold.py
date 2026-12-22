from unittest import TestCase
from .hold import Hold


class TestHold(TestCase):
  def setUp(self):
    self.h = Hold()

  def step(self, t, base=-1., aspect='red', **kw):
    args = {'enabled': True, 'direction': 'straight', 'stopping': True, 'capture': t, 'aspect': aspect}
    args.update(kw)
    return self.h.update(t, base, **args)

  def test_observe(self):
    for flag in [{'enabled': False}, {'direction': None}, {'stopping': False}, {'capture': .1}]:
      self.assertEqual(self.step(1., **flag), -1.)
      self.assertIsNone(self.h.cap)
    self.assertEqual(self.step(2., .1), .1)
    self.assertIsNone(self.h.cap)

  def test_hold(self):
    for flag in [{'gas': True}, {'stopped': True}, {'aspect': 'green'}, {'direction': None}]:
      self.h = Hold()
      self.step(1., -2.)
      self.assertEqual(self.step(1.2, -3.), -3.)
      self.assertEqual(self.step(1.4), -2.)
      self.assertTrue(self.h.confirmed)
      self.assertEqual(self.step(2., capture=None), -2.)
      self.assertEqual(self.step(3., **flag), -1.)

  def test_timeout(self):
    self.step(1., -2.)
    for i in range(1, 34):
      value = self.step(1. + i*.05, capture=None)
      self.assertLessEqual(value, -1.)
    self.assertEqual(value, -1.)
    self.assertIsNone(self.h.cap)
    self.step(3.)
    self.assertIsNone(self.h.cap)

  def test_timestamps(self):
    self.step(0., -2.)
    self.step(.2)
    self.step(.4)
    self.assertTrue(self.h.confirmed)
    self.step(.5)
    self.assertEqual(self.step(.55, aspect='green', capture=.45), -2.)
    self.assertEqual(self.step(.6, aspect='green', capture=.1), -2.)
    self.assertEqual(self.step(.65, aspect='green'), -1.)

  def test_two_observations_at_low_rate(self):
    self.step(0., -2., slow=True)
    self.assertEqual(self.step(.4, slow=True), -2.)
    self.assertTrue(self.h.confirmed)
    self.assertEqual(self.step(.5, connected=False), -1.)
    self.assertIsNone(self.h.cap)

  def test_two_observations_at_high_rate(self):
    self.step(0., -2.)
    self.step(.4)
    self.assertFalse(self.h.confirmed)
    self.assertTrue(self.h.releasing)

  def test_excluded_states(self):
    for state in ('yellow', 'amber', 'red_left', 'green_left', 'unknown'):
      self.step(1., -2., state)
      self.assertIsNone(self.h.cap)
