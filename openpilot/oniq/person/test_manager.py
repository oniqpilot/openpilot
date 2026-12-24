"""The manager's side: off means nothing changed, on means one optional process that cannot take the drive down."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from openpilot.common.params import Params
from openpilot.system.manager import process_config as pc
from openpilot.system.manager.process import PythonProcess


class TestObserverProcess(TestCase):
  def setUp(self):
    self.registry = dict(pc.managed_processes)
    pc._at_start.clear()
    self.addCleanup(pc._at_start.clear)
    patch.dict(pc.managed_processes).start()
    self.addCleanup(patch.stopall)

  def params(self, *on):
    return SimpleNamespace(get_bool=lambda key: key in on)

  def test_default_is_off(self):
    self.assertEqual(Params().get_default_value('OniqPersonShadow'), False)

  def test_off_leaves_the_registry_alone(self):
    for started in (False, True, False):
      pc.sync_observers(started, self.params())
      self.assertEqual(pc.managed_processes, self.registry)

  def test_on_adds_only_itself(self):
    pc.sync_observers(False, self.params('OniqPersonShadow'))
    self.assertEqual(pc.managed_processes, self.registry)
    pc.sync_observers(True, self.params('OniqPersonShadow'))
    self.assertEqual(pc.managed_processes.keys() - self.registry.keys(), {'persond'})
    self.assertEqual({k: pc.managed_processes[k] for k in self.registry}, self.registry)
    pc.sync_observers(False, self.params('OniqPersonShadow'))
    self.assertEqual(pc.managed_processes, self.registry)

  def test_a_change_in_park_applies_from_the_next_ignition(self):
    pc.sync_observers(True, self.params('OniqPersonShadow'))
    swapped = self.params('OniqSignalShadow')  # one switched off, the other on
    pc.sync_observers(True, swapped)
    self.assertEqual(pc.managed_processes.keys() - self.registry.keys(), {'persond'})
    self.assertTrue(pc.managed_processes['persond'].should_run(True, swapped, None))
    pc.sync_observers(False, swapped)
    pc.sync_observers(True, swapped)
    self.assertEqual(pc.managed_processes.keys() - self.registry.keys(), {'signal6d'})

  def test_the_two_observers_are_independent(self):
    pc.sync_observers(True, self.params('OniqSignalShadow'))
    self.assertEqual(pc.managed_processes.keys() - self.registry.keys(), {'signal6d'})

  def test_losing_it_changes_nothing(self):
    pc.sync_observers(True, self.params('OniqPersonShadow'))
    process = pc.managed_processes['persond']
    with patch.object(PythonProcess, 'start', side_effect=OSError('no memory')) as start:
      process.start()
      process.start()
    self.assertEqual(start.call_count, 1)  # one attempt per drive
    self.assertFalse(process.get_process_state_msg().shouldBeRunning)

  def test_a_quick_restart_does_not_wait_for_the_old_process(self):
    process = pc.ObserverProcess('persond', 'openpilot.oniq.person.observer', 'OniqPersonShadow')
    process.proc, process.shutting_down = SimpleNamespace(exitcode=None), True  # last drive's, still ending
    with patch.object(PythonProcess, 'start') as start, patch.object(PythonProcess, 'stop') as stop:
      process.start()
      process.stop(block=False)
      self.assertEqual((start.call_count, stop.call_count), (0, 0))
      process.proc.exitcode = 0
      process.start()
      self.assertEqual(start.call_count, 1)
