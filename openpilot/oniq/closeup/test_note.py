"""When the driving screen says that closing up is off."""
from types import SimpleNamespace as NS
import unittest

from openpilot.oniq.closeup.note import State, Status


def processes(running):
  return [NS(name='plannerd', running=True), NS(name='gapviewd', running=running)]


class TestState(unittest.TestCase):
  def play(self, *rows):
    """Rows of (time, time of the newest message that says break or None, processes)."""
    state = State()
    return [state.update(*row) for row in rows]

  def test_nothing_while_it_works(self):
    self.assertEqual(self.play(*[(t, None, processes(True)) for t in range(20)]), [None]*20)

  def test_a_break_is_said_as_long_as_the_watcher_says_so(self):
    self.assertEqual(self.play((10., 9.5, processes(True)), (12., 9.5, processes(True)), (13., 9.5, processes(True))), [Status.rests, Status.rests, None])

  def test_an_ended_watcher_is_said_after_the_time_it_may_take_to_start(self):
    self.assertEqual(self.play((0., None, processes(False)), (4., None, processes(False)), (6., None, processes(False))), [None, None, Status.ended])
    self.assertEqual(self.play((0., None, processes(False)), (4., None, processes(True)), (6., None, processes(False)), (12., None, processes(False))),
                     [None, None, None, Status.ended])

  def test_ended_during_a_break(self):
    self.assertEqual(self.play((0., 0., processes(False)), (6., 5., processes(False))), [Status.rests, Status.ended])

  def test_an_unknown_manager_or_no_such_process_says_nothing(self):
    others = [NS(name='plannerd', running=False)]
    self.assertEqual(self.play((0., None, None), (9., None, None), (18., None, others), (27., None, others)), [None]*4)


if __name__ == '__main__':
  unittest.main()
