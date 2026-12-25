"""The manager's observers: off means nothing changed, on means one optional process that cannot take the drive down."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from openpilot.system.manager import process_config as pc
from openpilot.system.manager.process import PythonProcess

NOTICE, CLOSE_UP = 'OniqLightNotice', 'OniqCloseUp'


class TestObserverProcess(TestCase):
  def setUp(self):
    self.registry = dict(pc.managed_processes)
    pc._at_start.clear()
    self.addCleanup(pc._at_start.clear)
    patch.dict(pc.managed_processes).start()
    self.addCleanup(patch.stopall)

  def params(self, *on):
    return SimpleNamespace(get_bool=lambda key: key in on)

  def added(self):
    return pc.managed_processes.keys() - self.registry.keys()

  def test_off_leaves_the_registry_alone(self):
    for started in (False, True, False):
      pc.sync_observers(started, self.params())
      self.assertEqual(pc.managed_processes, self.registry)

  def test_the_settings_that_are_gone_start_nothing(self):
    """The people log and the red-light record (user decision 2026-12-25): a value still stored has no effect."""
    pc.sync_observers(True, self.params('OniqPersonShadow', 'OniqSignalShadow', 'OniqHotspotLogs'))
    self.assertEqual(pc.managed_processes, self.registry)

  def test_on_adds_only_itself(self):
    pc.sync_observers(False, self.params(NOTICE))
    self.assertEqual(pc.managed_processes, self.registry)
    pc.sync_observers(True, self.params(NOTICE))
    self.assertEqual(self.added(), {'signal6d'})
    self.assertEqual({k: pc.managed_processes[k] for k in self.registry}, self.registry)
    pc.sync_observers(False, self.params(NOTICE))
    self.assertEqual(pc.managed_processes, self.registry)

  def test_a_change_in_park_applies_from_the_next_ignition(self):
    pc.sync_observers(True, self.params(NOTICE))
    pc.sync_observers(True, self.params())  # switched off in P
    self.assertEqual(self.added(), {'signal6d'})
    self.assertTrue(pc.managed_processes['signal6d'].should_run(True, self.params(), None))
    pc.sync_observers(False, self.params())
    pc.sync_observers(True, self.params())
    self.assertEqual(self.added(), set())

  def test_the_observers_are_independent(self):
    pc.sync_observers(True, self.params(CLOSE_UP))
    self.assertEqual(self.added(), {'gapviewd'})

  def test_losing_it_changes_nothing(self):
    pc.sync_observers(True, self.params(NOTICE))
    process = pc.managed_processes['signal6d']
    with patch.object(PythonProcess, 'start', side_effect=OSError('no memory')) as start:
      process.start()
      process.start()
    self.assertEqual(start.call_count, 1)  # one attempt per drive
    self.assertFalse(process.get_process_state_msg().shouldBeRunning)

  def test_a_quick_restart_does_not_wait_for_the_old_process(self):
    process = pc.ObserverProcess('signal6d', 'openpilot.oniq.signal6.observer', NOTICE)
    process.proc, process.shutting_down = SimpleNamespace(exitcode=None), True  # last drive's, still ending
    with patch.object(PythonProcess, 'start') as start, patch.object(PythonProcess, 'stop') as stop:
      process.start()
      process.stop(block=False)
      self.assertEqual((start.call_count, stop.call_count), (0, 0))
      process.proc.exitcode = 0
      process.start()
      self.assertEqual(start.call_count, 1)
