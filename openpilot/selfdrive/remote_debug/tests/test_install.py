import hashlib
import io
import tarfile
import threading
from dataclasses import replace

import pytest

from openpilot.selfdrive.remote_debug.install import Cancelled, InstallError, Installer, Manifest, PIN


def archive(entries=None):
  data = io.BytesIO()
  with tarfile.open(fileobj=data, mode='w:gz') as tar:
    for name, kind, content in entries or [('tailscale', tarfile.REGTYPE, b'cli'), ('tailscaled', tarfile.REGTYPE, b'daemon')]:
      item = tarfile.TarInfo('tailscale_1.106.4_arm64/' + name)
      item.type = kind
      item.size = len(content) if kind == tarfile.REGTYPE else 0
      item.linkname = '/tmp/escape'
      tar.addfile(item, io.BytesIO(content))
  return data.getvalue()


def installer(tmp_path, payload=None, **kwargs):
  payload = archive() if payload is None else payload
  manifest = Manifest('1.106.4', len(payload), hashlib.sha256(payload).hexdigest())
  return Installer(tmp_path / 'managed', manifest=manifest, opener=lambda *a, **kw: io.BytesIO(payload),
                   platform_check=lambda: True, reserve_bytes=0, **kwargs)


def test_pin():
  assert PIN.size == 38399642
  assert PIN.sha256 == '60f9338104b1fef6cb1a9bfc2343ada46af245f31ec725851df267b8fa4d987d'


def test_absent_remove_noop(tmp_path):
  instance = installer(tmp_path)
  assert instance.installed() is None
  instance.remove()
  assert not instance.root.exists()


def test_install_remove_preserves_manual(tmp_path):
  manual = tmp_path / 'tailscaled'
  manual.write_text('manual')
  instance = installer(tmp_path)
  updates = []
  instance.install(threading.Event(), lambda *args: updates.append(args))
  active = instance.installed()
  assert (active / 'tailscale').read_bytes() == b'cli'
  assert active.stat().st_mode & 0o077 == 0
  assert updates[-1] == ('verifying', 100)
  instance.remove()
  assert instance.installed() is None
  assert manual.read_text() == 'manual'
  assert not list(instance.root.glob('release-*'))


def test_cancel_retry(tmp_path):
  instance = installer(tmp_path)
  cancel = threading.Event()
  def update(*args):
    cancel.set()
  with pytest.raises(Cancelled):
    instance.install(cancel, update)
  assert instance.installed() is None
  assert not list(instance.root.glob('.staging-*'))
  cancel.clear()
  instance.install(cancel, lambda *a: None)
  assert instance.installed()


@pytest.mark.parametrize('change', ['hash', 'short', 'long'])
def test_integrity(tmp_path, change):
  instance = installer(tmp_path)
  manifest = instance.manifest
  instance.manifest = replace(manifest, sha256='0' * 64) if change == 'hash' else replace(manifest, size=manifest.size + (1 if change == 'short' else -1))
  with pytest.raises(InstallError):
    instance.install(threading.Event(), lambda *a: None)
  assert not instance.installed()
  assert not list(instance.root.glob('.staging-*'))


@pytest.mark.parametrize('entry', [('../escape', tarfile.REGTYPE, b'x'), ('tailscale', tarfile.SYMTYPE, b''),
                                  ('tailscale', tarfile.LNKTYPE, b''), ('tailscale', tarfile.FIFOTYPE, b''),
                                  ('unexpected', tarfile.REGTYPE, b'x')])
def test_unsafe_extraction(tmp_path, entry):
  instance = installer(tmp_path, archive([entry]))
  with pytest.raises(InstallError, match='unsafe_archive'):
    instance.install(threading.Event(), lambda *a: None)
  assert instance.installed() is None
  assert not (tmp_path / 'escape').exists()


def test_duplicate_and_missing_binary(tmp_path):
  for entries in [[('tailscale', tarfile.REGTYPE, b'x')] * 2, [('tailscale', tarfile.REGTYPE, b'x')]]:
    instance = installer(tmp_path, archive(entries))
    with pytest.raises(InstallError, match='unsafe_archive'):
      instance.install(threading.Event(), lambda *a: None)


def test_rollback_and_failed_update(tmp_path):
  first = installer(tmp_path)
  first.install(threading.Event(), lambda *a: None)
  original = first.installed()
  second = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'new'), ('tailscaled', tarfile.REGTYPE, b'new-daemon')]))
  second.install(threading.Event(), lambda *a: None)
  replacement = second.installed()
  assert replacement != original
  second.rollback()
  assert second.installed() == original
  second.manifest = replace(second.manifest, sha256='0' * 64)
  with pytest.raises(InstallError):
    second.install(threading.Event(), lambda *a: None)
  assert second.installed() == original
  (original / 'tailscale').write_bytes(b'corrupt')
  assert second.installed() is None


def test_platform_space_and_redirect(tmp_path, monkeypatch):
  instance = installer(tmp_path)
  instance.platform_check = lambda: False
  with pytest.raises(InstallError, match='unsupported_platform'):
    instance.install(threading.Event(), lambda *a: None)
  instance.platform_check = lambda: True
  instance.reserve_bytes = 10**30
  with pytest.raises(InstallError, match='insufficient_space'):
    instance.install(threading.Event(), lambda *a: None)
  instance.reserve_bytes = 0
  class Response(io.BytesIO):
    def geturl(self):
      return 'http://untrusted/archive'
  instance.opener = lambda *a, **k: Response(archive())
  with pytest.raises(InstallError, match='unexpected_redirect'):
    instance.install(threading.Event(), lambda *a: None)


def test_serialization(tmp_path):
  instance = installer(tmp_path)
  with instance._lock():
    with pytest.raises(InstallError, match='busy'):
      instance.install(threading.Event(), lambda *a: None)


def test_offline_retains_install(tmp_path):
  instance = installer(tmp_path)
  instance.install(threading.Event(), lambda *a: None)
  original = instance.installed()
  def offline(*args, **kwargs):
    raise OSError('offline-private-details')
  instance.opener = offline
  with pytest.raises(InstallError, match='^download_failed$'):
    instance.install(threading.Event(), lambda *a: None)
  assert instance.installed() == original
  assert not list(instance.root.glob('.staging-*'))


def test_symlink_rejected(tmp_path):
  target = tmp_path / 'manual'
  target.mkdir()
  instance = installer(tmp_path)
  instance.root.symlink_to(target, target_is_directory=True)
  with pytest.raises(InstallError, match='unsafe_directory'):
    instance.install(threading.Event(), lambda *a: None)
  assert not list(target.iterdir())


def test_expanded_limit_and_cancel_at_verification(tmp_path):
  instance = installer(tmp_path)
  instance.manifest = replace(instance.manifest, expanded_limit=2)
  with pytest.raises(InstallError, match='unsafe_archive'):
    instance.install(threading.Event(), lambda *a: None)
  instance = installer(tmp_path)
  event = threading.Event()
  def update(state, progress):
    if state == 'verifying':
      event.set()
  with pytest.raises(Cancelled):
    instance.install(event, update)
  assert instance.installed() is None


def test_retry_cleans_stage_left_by_manager_crash(tmp_path):
  instance = installer(tmp_path)
  instance.root.mkdir(mode=0o700)
  old_stage = instance.root / ".staging-abandoned"
  old_stage.mkdir()
  (old_stage / "archive.tgz").write_bytes(b"incomplete")
  instance.install(threading.Event(), lambda *_: None)
  assert not old_stage.exists()
  assert instance.installed()


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('failure', ['cancel', 'replace', 'after_replace'])
def test_activation_preserves_atomic_active_rollback_pair(tmp_path, monkeypatch, legacy, failure):
  import json
  import os

  first = installer(tmp_path)
  first.install(threading.Event(), lambda *_: None)
  release_a = first.installed()
  second = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'B'), ('tailscaled', tarfile.REGTYPE, b'B-daemon')]))
  second.install(threading.Event(), lambda *_: None)
  release_b = second.installed()
  selection = first.root / 'selection.json'
  before = json.loads(selection.read_text())
  if legacy:
    for name, record in before.items():
      (first.root / (name + '.json')).write_text(json.dumps(record))
    selection.unlink()
    assert second.installed() == release_b

  third = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'C'), ('tailscaled', tarfile.REGTYPE, b'C-daemon')]))
  cancel = threading.Event()
  replace_pointer = os.replace

  def replacement(source, target):
    if target == selection and failure == 'replace':
      raise OSError('injected activation failure')
    replace_pointer(source, target)
    if target == selection and failure == 'after_replace':
      raise OSError('injected directory durability failure')

  write_pointer = third._write

  def write(name, record, before_replace=lambda: None):
    def check():
      if failure == 'cancel':
        cancel.set()
      before_replace()
    return write_pointer(name, record, before_replace=check)

  monkeypatch.setattr(os, 'replace', replacement)
  monkeypatch.setattr(third, '_write', write)
  with pytest.raises(Cancelled if failure == 'cancel' else OSError):
    third.install(cancel, lambda *_: None)

  # A process restart reads one complete selection. Failure after rename has
  # committed C/B; earlier failures preserve B/A, including legacy migration.
  restarted = installer(tmp_path)
  if failure == 'after_replace':
    assert restarted.installed() not in (release_a, release_b)
    expected_rollback = release_b
  else:
    assert restarted.installed() == release_b
    expected_rollback = release_a
  monkeypatch.undo()
  restarted.rollback()
  assert restarted.installed() == expected_rollback
  assert (restarted.installed() / 'tailscale').is_file()
  assert not list(first.root.glob('.pointer-*'))


def test_invalid_combined_pointer_cannot_revive_legacy_install(tmp_path):
  import json

  instance = installer(tmp_path)
  instance.install(threading.Event(), lambda *_: None)
  selection = instance.root / 'selection.json'
  record = json.loads(selection.read_text())['active']
  (instance.root / 'active.json').write_text(json.dumps(record))
  selection.write_text('invalid')
  assert instance.installed() is None


def test_remove_prevents_legacy_revival_after_interruption(tmp_path, monkeypatch):
  import json
  from pathlib import Path

  instance = installer(tmp_path)
  instance.install(threading.Event(), lambda *_: None)
  selection = instance.root / 'selection.json'
  record = json.loads(selection.read_text())['active']
  legacy = instance.root / 'active.json'
  legacy.write_text(json.dumps(record))
  selection.unlink()
  unlink = Path.unlink

  def interrupted(path, *args, **kwargs):
    if path == legacy:
      raise OSError('injected interruption')
    return unlink(path, *args, **kwargs)

  monkeypatch.setattr(Path, 'unlink', interrupted)
  with pytest.raises(OSError):
    instance.remove()
  assert installer(tmp_path).installed() is None


@pytest.mark.parametrize('legacy', [False, True])
def test_corrupt_active_retains_verified_rollback_during_upgrade(tmp_path, legacy):
  import json

  first = installer(tmp_path)
  first.install(threading.Event(), lambda *_: None)
  release_a = first.installed()
  second = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'B'), ('tailscaled', tarfile.REGTYPE, b'B-daemon')]))
  second.install(threading.Event(), lambda *_: None)
  release_b = second.installed()
  if legacy:
    selection = second.root / 'selection.json'
    for name, record in json.loads(selection.read_text()).items():
      (second.root / (name + '.json')).write_text(json.dumps(record))
    selection.unlink()
  (release_b / 'tailscale').write_bytes(b'corrupt')
  assert second.installed() is None
  third = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'C'), ('tailscaled', tarfile.REGTYPE, b'C-daemon')]))
  third.install(threading.Event(), lambda *_: None)
  assert third.installed() not in (release_a, release_b)
  restarted = installer(tmp_path)
  restarted.rollback()
  assert restarted.installed() == release_a
  assert (release_a / 'tailscale').read_bytes() == b'cli'


def test_upgrade_preserves_legacy_targets_for_application_rollback_and_remove(tmp_path):
  import json

  first = installer(tmp_path)
  first.install(threading.Event(), lambda *_: None)
  release_a = first.installed()
  second = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'B'), ('tailscaled', tarfile.REGTYPE, b'B')]))
  second.install(threading.Event(), lambda *_: None)
  release_b = second.installed()
  selection = second.root / 'selection.json'
  legacy = json.loads(selection.read_text())
  for name, record in legacy.items():
    (second.root / (name + '.json')).write_text(json.dumps(record))
  selection.unlink()

  for content in (b'C', b'D'):
    newer = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, content), ('tailscaled', tarfile.REGTYPE, content)]))
    newer.install(threading.Event(), lambda *_: None)
    assert newer.installed() not in (release_a, release_b)
  # C and D now occupy the new pointers. A survives through the legacy rollback alone.
  selected = json.loads(selection.read_text())
  assert release_a.name not in {record['directory'] for record in selected.values()}
  assert newer._read('active.json', legacy=True) == legacy['active']
  assert newer._read('rollback.json', legacy=True) == legacy['rollback']
  assert (release_a / 'tailscale').read_bytes() == b'cli'
  assert (release_b / 'tailscale').read_bytes() == b'B'
  newer.remove()
  assert not (first.root / 'active.json').exists()
  assert not (first.root / 'rollback.json').exists()
  assert not list(first.root.glob('release-*'))
  assert newer.installed() is None


def test_malformed_legacy_hash_list_does_not_fail_committed_install(tmp_path, caplog):
  import json

  first = installer(tmp_path)
  first.install(threading.Event(), lambda *_: None)
  release_a = first.installed()
  selection = first.root / 'selection.json'
  legacy = first.root / 'active.json'
  record_a = json.loads(selection.read_text())['active']
  legacy.write_text(json.dumps(record_a))
  selection.unlink()

  second = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'B'), ('tailscaled', tarfile.REGTYPE, b'B')]))
  second.install(threading.Event(), lambda *_: None)
  release_b = second.installed()
  record_a['hashes'] = ['tailscale', 'tailscaled']
  legacy.write_text(json.dumps(record_a))
  assert second._read('active.json', legacy=True) is None

  third = installer(tmp_path, archive([('tailscale', tarfile.REGTYPE, b'C'), ('tailscaled', tarfile.REGTYPE, b'C')]))
  third.install(threading.Event(), lambda *_: None)
  assert (third.installed() / 'tailscale').read_bytes() == b'C'
  assert not release_a.exists()
  assert 'release cleanup deferred' not in caplog.text
  third.rollback()
  assert third.installed() == release_b


def test_prune_error_reports_success_after_selection_commit(tmp_path, monkeypatch, caplog):
  instance = installer(tmp_path)

  def fail_cleanup():
    raise PermissionError('cleanup blocked')

  monkeypatch.setattr(instance, '_prune', fail_cleanup)
  instance.install(threading.Event(), lambda *_: None)
  assert instance.installed() is not None
  assert 'release cleanup deferred' in caplog.text
  assert 'cleanup blocked' not in caplog.text
