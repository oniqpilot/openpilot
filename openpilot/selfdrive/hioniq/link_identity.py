"""The comma's side of the encrypted app link: its key, its self-signed certificate and the pairing secret.

  <directory>/comma.pem   private key and certificate, for ssl.SSLContext.load_cert_chain
  <directory>/link.json   {"secret", "pin", "legacy"}
  <directory>.lock        held by whoever makes or changes it; outside, because a damaged directory is replaced
  <directory>.damaged     the replaced one, until its replacement is stored: proof that the plain link may be off already

The QR carries the secret and the pin (SHA-256 of the certificate); a phone accepts that certificate and nothing else. The
certificate never expires, so neither side's clock matters. `legacy` says whether the plain link of 1.0.25 still shows the
scene to phones paired before; it only ever goes from true to false.

Not params: Params::clearAll deletes keys the running version does not know, so a rollback would lose the pairing. The
directory is outside the updated tree, params and the logs. Only the bridge makes it, in a temporary directory renamed into
place; the UI reads it and may replace the secret. Never log what is in here.
"""
from __future__ import annotations

import base64
import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import ssl
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from openpilot.common.hardware import PC
from openpilot.common.hardware.hw import Paths

SECRET = re.compile(r"[A-Za-z0-9_-]{22}")  # 128 bits
PIN = re.compile(r"[A-Za-z0-9_-]{43}")  # SHA-256
PEM, STATE = "comma.pem", "link.json"


def default_directory() -> Path:
  return Path(Paths.comma_home()) / "hioniq_link" if PC else Path("/data/hioniq_link")


class Damaged(Exception):
  """The files are there and readable, but not an identity."""


@dataclass(frozen=True)
class Identity:
  directory: Path
  pin: str
  legacy: bool
  secret: str = field(repr=False)

  @property
  def pem(self) -> Path:
    return self.directory / PEM


def pin_of(der: bytes) -> str:
  return base64.urlsafe_b64encode(hashlib.sha256(der).digest()).rstrip(b"=").decode()


def load(directory: Path) -> Identity | None:
  """None when none was made yet. Damaged when it cannot be used; OSError when it could not be read this time."""
  try:
    state = json.loads((directory / STATE).read_text())
    pem = (directory / PEM).read_text()
  except FileNotFoundError:
    if directory.exists():
      raise Damaged("a file is missing") from None
    return None
  except ValueError:  # not JSON, not text
    raise Damaged("unreadable content") from None
  if (not isinstance(state, dict) or not isinstance(state.get("legacy"), bool)
      or not all(isinstance(state.get(k), str) and rule.fullmatch(state[k]) for k, rule in (("secret", SECRET), ("pin", PIN)))):
    raise Damaged("unexpected content")
  try:
    der = ssl.PEM_cert_to_DER_cert(pem[pem.index("-----BEGIN CERTIFICATE-----"):])
  except ValueError:
    raise Damaged("no certificate") from None
  if pin_of(der) != state["pin"]:
    raise Damaged("the certificate is not the pinned one")
  return Identity(directory, state["pin"], state["legacy"], state["secret"])


def ensure(directory: Path, had_token: bool) -> Identity:
  """The identity, made now when there is none. had_token: a phone may be paired over the plain link, so a new identity
  leaves that link its display. A damaged identity is replaced without it: it may have been switched off already."""
  try:
    found = _usable(directory)
  except Damaged:
    found = None
  damaged = _damaged(directory)
  if found is not None and not damaged.exists():
    return found
  with _locked(directory):
    try:
      found = _usable(directory)
    except Damaged:
      if damaged.exists():
        shutil.rmtree(damaged)
      directory.rename(damaged)
      _sync(directory.parent)
      found = None
    if found is None:
      found = _make(directory, had_token and not damaged.exists())
    if damaged.exists():
      _sync(directory.parent)  # the replacement may be from an earlier try whose sync failed
      shutil.rmtree(damaged)
    return found


def never_made(directory: Path) -> bool:
  """Certainly none so far, so the plain link was never switched off. OSError when that cannot be told."""
  for path in (directory, _damaged(directory)):
    try:
      path.stat()
      return False
    except FileNotFoundError:
      pass
  return True


def _damaged(directory: Path) -> Path:
  return directory.with_name(directory.name + ".damaged")


def _usable(directory: Path) -> Identity | None:
  """load(), and the key belongs to the certificate."""
  found = load(directory)
  if found is not None:
    try:
      server_context(found)
    except ssl.SSLError:
      raise Damaged("the key does not fit the certificate") from None
  return found


def _make(directory: Path, legacy: bool) -> Identity:
  from cryptography import x509
  from cryptography.hazmat.primitives import hashes, serialization
  from cryptography.hazmat.primitives.asymmetric import ec
  from cryptography.x509.oid import NameOID

  key = ec.generate_private_key(ec.SECP256R1())
  name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "comma")])
  certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                 .serial_number(x509.random_serial_number())
                 .not_valid_before(datetime.datetime(1970, 1, 1)).not_valid_after(datetime.datetime(9999, 12, 31, 23, 59, 59))
                 .sign(key, hashes.SHA256()))
  pem = (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
         + certificate.public_bytes(serialization.Encoding.PEM))
  identity = Identity(directory, pin_of(certificate.public_bytes(serialization.Encoding.DER)), legacy, secrets.token_urlsafe(16))

  new = directory.with_name(directory.name + ".new")
  shutil.rmtree(new, ignore_errors=True)  # a power cut before the rename
  new.mkdir(mode=0o700, parents=True)
  _write(new / PEM, pem)
  _write(new / STATE, _state(identity))
  _sync(new)
  new.rename(directory)
  _sync(directory.parent)
  return identity


def new_secret(directory: Path) -> Identity:
  """A new QR: every phone paired so far, over either link, is turned away."""
  return _change(directory, lambda now: replace(now, secret=secrets.token_urlsafe(16), legacy=False))


def end_legacy(directory: Path) -> Identity:
  return _change(directory, lambda now: replace(now, legacy=False))


class NotSynced(OSError):
  """The change is stored and in force, but a power cut now could still bring the old state back. Repeating it helps."""


def _change(directory: Path, change: Callable[[Identity], Identity]) -> Identity:
  with _locked(directory):
    now = load(directory)
    if now is None:
      raise FileNotFoundError(directory)
    changed = change(now)
    if changed != now:
      new = directory / (STATE + ".new")
      new.unlink(missing_ok=True)
      _write(new, _state(changed))
      new.replace(directory / STATE)
    try:
      _sync(directory)  # also when there was nothing to change: the last sync may have failed
      _sync(directory.parent)  # and so may the one that made the directory
    except OSError as e:
      raise NotSynced(e.errno, e.strerror) from None
    return changed


def _state(identity: Identity) -> bytes:
  return json.dumps({"secret": identity.secret, "pin": identity.pin, "legacy": identity.legacy}).encode()


@contextmanager
def _locked(directory: Path):
  """The bridge and the UI both change the state file."""
  directory.parent.mkdir(parents=True, exist_ok=True)
  fd = os.open(directory.with_name(directory.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    yield
  finally:
    os.close(fd)


def _write(path: Path, data: bytes) -> None:
  fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  with os.fdopen(fd, "wb") as f:
    f.write(data)
    f.flush()
    os.fsync(f.fileno())


def _sync(directory: Path) -> None:
  fd = os.open(directory, os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def server_context(identity: Identity) -> ssl.SSLContext:
  """TLS 1.3 only. No session tickets: every connection proves the key again."""
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  context.minimum_version = ssl.TLSVersion.TLSv1_3
  context.num_tickets = 0
  context.load_cert_chain(identity.pem)
  return context
