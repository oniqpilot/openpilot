"""Verified, cancellable managed installation. Never touches the manual installation."""
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import platform
import shutil
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.request import HTTPRedirectHandler, build_opener


@dataclass(frozen=True)
class Manifest:
  version: str
  size: int
  sha256: str
  expanded_limit: int = 80 * 1024 * 1024

  @property
  def archive_root(self) -> str:
    return f'tailscale_{self.version}_arm64'

  @property
  def url(self) -> str:
    return f'https://pkgs.tailscale.com/stable/{self.archive_root}.tgz'


PIN = Manifest('1.106.4', 38399642, '60f9338104b1fef6cb1a9bfc2343ada46af245f31ec725851df267b8fa4d987d')


class InstallError(Exception):
  def __init__(self, reason: str):
    self.reason = reason
    super().__init__(reason)


class Cancelled(InstallError):
  def __init__(self):
    super().__init__('cancelled')


def supported_platform() -> bool:
  return platform.system() == 'Linux' and platform.machine() in ('aarch64', 'arm64') and Path('/AGNOS').is_file()


def digest(path: Path) -> str:
  h = hashlib.sha256()
  with path.open('rb') as f:
    for chunk in iter(lambda: f.read(1024 * 1024), b''):
      h.update(chunk)
  return h.hexdigest()


class _NoRedirect(HTTPRedirectHandler):
  def redirect_request(self, *_args, **_kwargs):
    return None


class Installer:
  def __init__(self, root: Path = Path('/data/tailscale/managed'), *, manifest: Manifest = PIN,
               opener=None, platform_check: Callable[[], bool] = supported_platform,
               reserve_bytes: int = 256 * 1024 * 1024):
    self.root = Path(root)
    self.manifest = manifest
    self.opener = opener if opener is not None else build_opener(_NoRedirect()).open
    self.platform_check = platform_check
    self.reserve_bytes = reserve_bytes

  def _prepare(self):
    if self.root.is_symlink():
      raise InstallError('unsafe_directory')
    self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    self.root.chmod(0o700)

  @contextlib.contextmanager
  def _lock(self):
    self._prepare()
    fd = os.open(self.root / '.install.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
      try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      except BlockingIOError:
        raise InstallError('busy') from None
      yield
    finally:
      os.close(fd)

  def _read(self, name: str, *, legacy: bool = False) -> dict | None:
    try:
      selection = self.root / 'selection.json'
      combined = not legacy and (selection.exists() or selection.is_symlink())
      path = selection if combined else self.root / name
      if path.is_symlink() or path.stat().st_size > 4096:
        return None
      record = json.loads(path.read_text())
      if combined:
        record = record[name.removesuffix('.json')]
      if not isinstance(record, dict):
        return None
      version = record['directory']
      if not isinstance(version, str) or not version.startswith('release-') or Path(version).name != version:
        return None
      directory = self.root / version
      if directory.is_symlink() or not directory.is_dir():
        return None
      hashes = record['hashes']
      if not isinstance(hashes, dict) or hashes.keys() != {'tailscale', 'tailscaled'}:
        return None
      for binary, expected in hashes.items():
        p = directory / binary
        if p.is_symlink() or not p.is_file() or not os.access(p, os.X_OK) or digest(p) != expected:
          return None
      return record
    except (OSError, ValueError, KeyError, TypeError):
      return None

  def installed(self) -> Path | None:
    record = self._read('active.json')
    return self.root / record['directory'] if record else None

  def _write(self, name: str, record: dict, before_replace=lambda: None):
    fd, temporary = tempfile.mkstemp(prefix='.pointer-', dir=self.root)
    try:
      with os.fdopen(fd, 'w') as f:
        json.dump(record, f)
        f.flush()
        os.fsync(f.fileno())
      before_replace()
      os.replace(temporary, self.root / name)
      directory_fd = os.open(self.root, os.O_RDONLY)
      try:
        os.fsync(directory_fd)
      finally:
        os.close(directory_fd)
    finally:
      Path(temporary).unlink(missing_ok=True)

  def install(self, cancel: threading.Event, update: Callable[[str, int], None]) -> None:
    if not self.platform_check():
      raise InstallError('unsupported_platform')
    with self._lock():
      for abandoned in self.root.glob(".staging-*"):
        if abandoned.is_dir() and not abandoned.is_symlink():
          shutil.rmtree(abandoned)
      required = self.manifest.size + self.manifest.expanded_limit + self.reserve_bytes
      if shutil.disk_usage(self.root).free < required:
        raise InstallError('insufficient_space')
      with tempfile.TemporaryDirectory(prefix='.staging-', dir=self.root) as temporary:
        staging = Path(temporary)
        deadline = time.monotonic() + 180

        def check():
          if cancel.is_set():
            raise Cancelled()
          if time.monotonic() >= deadline:
            raise InstallError('timeout')

        check()
        archive = staging / 'archive.tgz'
        update('downloading', 0)
        total = 0
        sha = hashlib.sha256()
        check()
        try:
          with self.opener(self.manifest.url, timeout=5) as response, archive.open('xb') as output:
            # Redirects must retain HTTPS and the official artifact host.
            if hasattr(response, 'geturl') and response.geturl() != self.manifest.url:
              raise InstallError('unexpected_redirect')
            read_chunk = getattr(response, "read1", response.read)
            while True:
              check()
              chunk = read_chunk(64 * 1024)
              if not chunk:
                break
              total += len(chunk)
              if total > self.manifest.size:
                raise InstallError('size_mismatch')
              output.write(chunk)
              sha.update(chunk)
              update('downloading', total * 100 // self.manifest.size)
        except (OSError, ValueError):
          raise InstallError('download_failed') from None
        check()
        update('verifying', 100)
        if total != self.manifest.size or sha.hexdigest() != self.manifest.sha256:
          raise InstallError('integrity_failed')
        binaries = staging / 'bin'
        binaries.mkdir(mode=0o700)
        self._extract(archive, binaries, check)
        check()
        record = {'directory': 'release-' + staging.name.removeprefix('.staging-'),
                  'version': self.manifest.version,
                  'hashes': {name: digest(binaries / name) for name in ('tailscale', 'tailscaled')}}
        previous = self._read('active.json') or self._read('rollback.json')
        destination = self.root / record['directory']
        os.rename(binaries, destination)
        try:
          # Both selections change at the same rename, including the first legacy migration.
          self._write('selection.json', {'active': record, 'rollback': previous}, before_replace=check)
        except BaseException:
          # A pointer replacement can succeed before a directory fsync fails.
          # Keep the referenced release in that case so restart remains usable.
          active = self._read('active.json')
          if not active or active['directory'] != record['directory']:
            shutil.rmtree(destination)
          raise
        try:
          self._prune()
        except Exception:
          # The selection is committed. Retry cleanup on a later operation.
          logging.getLogger(__name__).warning("Remote diagnostics release cleanup deferred after activation")

  def _extract(self, archive: Path, destination: Path, check):
    prefix = self.manifest.archive_root
    allowed_files = {'tailscale', 'tailscaled', 'systemd/tailscaled.service', 'systemd/tailscaled.defaults',
                     'systemd/tailscale-online.target', 'systemd/tailscale-wait-online.service'}
    seen = set()
    total = 0
    try:
      with tarfile.open(archive, 'r:gz') as source:
        for member in source:
          check()
          if member.name in seen:
            raise InstallError('unsafe_archive')
          seen.add(member.name)
          if member.name in (prefix, prefix + '/systemd') and member.isdir():
            continue
          relative = member.name.removeprefix(prefix + '/')
          if member.name == relative or relative not in allowed_files or not member.isfile() or member.size <= 0:
            raise InstallError('unsafe_archive')
          total += member.size
          if total > self.manifest.expanded_limit:
            raise InstallError('unsafe_archive')
          # Unit files are validated but never installed or activated.
          if relative in ('tailscale', 'tailscaled'):
            stream = source.extractfile(member)
            if stream is None:
              raise InstallError('unsafe_archive')
            with stream, (destination / relative).open('xb') as output:
              while chunk := stream.read(64 * 1024):
                check()
                output.write(chunk)
              output.flush()
              os.fsync(output.fileno())
            (destination / relative).chmod(0o700)
      if not all((destination / name).is_file() for name in ('tailscale', 'tailscaled')):
        raise InstallError('unsafe_archive')
    except (tarfile.TarError, OSError, EOFError):
      raise InstallError('unsafe_archive') from None

  def _prune(self):
    # Keep verified legacy targets available if the application itself is rolled back.
    retained = {record['directory'] for name in ('active.json', 'rollback.json') for legacy in (False, True)
                if (record := self._read(name, legacy=legacy))}
    for p in self.root.glob('release-*'):
      if p.name not in retained and p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)

  def rollback(self):
    with self._lock():
      previous = self._read('rollback.json')
      current = self._read('active.json')
      if not previous:
        raise InstallError('rollback_unavailable')
      self._write('selection.json', {'active': previous, 'rollback': current})

  def remove(self) -> None:
    if not self.root.exists():
      return
    with self._lock():
      # Keep an atomic tombstone so a crash cannot revive legacy pointers.
      self._write('selection.json', {'active': None, 'rollback': None})
      for name in ('active.json', 'rollback.json'):
        (self.root / name).unlink(missing_ok=True)
      self._prune()
