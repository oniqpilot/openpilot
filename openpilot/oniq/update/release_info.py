"""The version and localized notes of a pending ONIQPILOT release, without downloading the tree.

Ported from the 12.16 release line (selfdrive/hioniq/release_info.py). Every published commit of the channel carries
openpilot/oniq/update/RELEASE.json. After updated's check finds a new remote
commit, refresh_new_release reads its metadata from Git objects or the bounded release endpoint and writes one record.
It returns that release only when it is an ONIQPILOT release (a MAJOR.MINOR.PATCH version): updated offers and
downloads nothing else. No file, a calendar version (the 12.16 line), or any failure to read it (no network) clears
the record and returns None, so the card shows 받을 업데이트 없음 until a later check reads it.
It never raises: an exception inside updated's loop counts as a failed update.
"""
import http.client
import json
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from openpilot.common.swaglog import cloudlog
from openpilot.oniq.update.versions import is_oniq_version

RELEASE_PATH = "openpilot/oniq/update/RELEASE.json"
RELEASE_PATHS = (RELEASE_PATH,)
REPO_ROOT = Path(__file__).resolve().parents[3]
RELEASE_URL = "https://raw.githubusercontent.com/oniqpilot/openpilot/{commit}/" + RELEASE_PATH
TIMEOUT_S = 10
MAX_BYTES = 8 * 1024
MAX_NOTES = 10
MAX_NOTE_CHARS = 200
MAX_FIELD_CHARS = 40
COMMIT = re.compile(r"[0-9a-f]{40}")
REPLACEMENT = "?"  # for an unpaired surrogate: printable ASCII is in every device font atlas, U+FFFD is not


@dataclass(frozen=True)
class Release:
  version: str
  channel: str
  base: str | None
  notes_ko: tuple[str, ...]
  notes_en: tuple[str, ...] | None = None


def _short_text(value) -> bool:
  return isinstance(value, str) and 0 < len(value) <= MAX_FIELD_CHARS


def _writable(text: str) -> str:
  """JSON may escape an unpaired surrogate ("\\ud83d"), which no UTF-8 writer accepts: replaced here, once, so every
  release this parser accepts can be written (the staged record, the OniqNewRelease record) and drawn."""
  return "".join(REPLACEMENT if 0xD800 <= ord(c) <= 0xDFFF else c for c in text)


def _parse_notes(notes: object) -> tuple[str, ...] | None:
  if not isinstance(notes, list) or len(notes) > MAX_NOTES or \
     not all(isinstance(note, str) and len(note) <= MAX_NOTE_CHARS for note in notes):
    return None
  return tuple(_writable(note) for note in notes)


def parse_release(raw: bytes) -> Release | None:
  """RELEASE.json's bytes, or None unless the shape is {"version","channel","notes_ko":[...]} within the limits.
  "base" (what the release is built on, e.g. "openpilot v1.0") and "notes_en" are optional."""
  if len(raw) > MAX_BYTES:
    return None
  try:
    data = json.loads(raw.decode("utf-8"))
  except (UnicodeDecodeError, ValueError, RecursionError):
    return None
  if not isinstance(data, dict) or not all(_short_text(data.get(key)) for key in ("version", "channel")):
    return None
  if "base" in data and not _short_text(data["base"]):
    return None
  notes_ko = _parse_notes(data.get("notes_ko"))
  notes_en = _parse_notes(data.get("notes_en"))
  if notes_ko is None or ("notes_en" in data and notes_en is None):
    return None
  base = _writable(data["base"]) if "base" in data else None
  return Release(_writable(data["version"]), _writable(data["channel"]), base, notes_ko, notes_en)


def local_release(root: Path = REPO_ROOT) -> Release | None:
  """Read the release of a running or staged tree."""
  for path in RELEASE_PATHS:
    try:
      return parse_release((root / path).read_bytes())
    except FileNotFoundError:
      continue
    except OSError:
      return None
  return None


def _git_release(commit: str, repo: Path, path: str) -> bytes:
  target = f"{commit}:{path}"
  size = subprocess.run(
    ["git", "cat-file", "-s", target], cwd=repo, capture_output=True, timeout=TIMEOUT_S, check=True,
  )
  if not 0 <= int(size.stdout) <= MAX_BYTES:
    return b""
  proc = subprocess.Popen(["git", "show", target], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
  timer = threading.Timer(TIMEOUT_S, proc.kill)
  timer.daemon = True
  timer.start()
  try:
    raw = proc.stdout.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
      return b""
    if proc.wait(timeout=TIMEOUT_S) != 0:
      raise subprocess.CalledProcessError(proc.returncode, proc.args)
    return raw
  finally:
    timer.cancel()
    if proc.poll() is None:
      proc.kill()
    proc.wait()
    proc.stdout.close()


_http_lookup_lock = threading.Lock()
_http_lookups: set[str] = set()
_http_lookup_count = 0
_http_request = threading.local()
MAX_HTTP_LOOKUPS = 4


class _HttpRequest:
  def __init__(self):
    self.aborted = threading.Event()
    self.lock = threading.Lock()
    self.sock = None

  def bind(self, sock):
    with self.lock:
      self.sock = sock
      if self.aborted.is_set():
        self._close_socket()
        raise TimeoutError("release metadata deadline expired")
    return sock

  def _close_socket(self):
    if self.sock is not None:
      try:
        self.sock.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
      self.sock.close()

  def abort(self):
    with self.lock:
      self.aborted.set()
      self._close_socket()


def _urlopen(url: str, *, timeout: float):
  request = _http_request.current

  def tracked_socket(*args, **kwargs):
    return request.bind(socket.create_connection(*args, **kwargs))

  class HttpConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
      super().__init__(*args, **kwargs)
      self._create_connection = tracked_socket

  class HttpsConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
      super().__init__(*args, **kwargs)
      self._create_connection = tracked_socket

    def connect(self):
      # Register the TCP socket before a proxy CONNECT can wait for headers.
      http.client.HTTPConnection.connect(self)
      hostname = self._tunnel_host or self.host
      self.sock = request.bind(self._context.wrap_socket(
        self.sock, server_hostname=hostname, do_handshake_on_connect=False,
      ))
      self.sock.do_handshake()

  class HttpHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
      return self.do_open(HttpConnection, req)

  class HttpsHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
      return self.do_open(HttpsConnection, req, context=self._context)

  # ProxyHandler and proxy_bypass retain urllib's environment and NO_PROXY rules.
  return urllib.request.build_opener(HttpHandler(), HttpsHandler()).open(url, timeout=timeout)


def _http_release(commit: str) -> Release | None:
  # DNS may outlive an abort. Keep the hard cap until each worker exits.
  global _http_lookup_count
  with _http_lookup_lock:
    if commit in _http_lookups or _http_lookup_count >= MAX_HTTP_LOOKUPS:
      return None
    _http_lookups.add(commit)
    _http_lookup_count += 1
  deadline = time.monotonic() + TIMEOUT_S
  request = _HttpRequest()
  result: list[Release | None] = []

  def release_slot():
    global _http_lookup_count
    with _http_lookup_lock:
      _http_lookups.discard(commit)
      _http_lookup_count -= 1

  def read_metadata() -> None:
    _http_request.current = request
    try:
      url = RELEASE_URL.format(commit=commit)
      try:
        response = _urlopen(url, timeout=TIMEOUT_S)
      except urllib.error.HTTPError as error:
        error.close()  # a private repository or an unpublished commit: not offered, the card says 받을 업데이트 없음
        return

      with response:
        raw = bytearray()
        read = getattr(response, "read1", response.read)
        while not request.aborted.is_set() and time.monotonic() < deadline:
          chunk = read(MAX_BYTES + 1 - len(raw))
          if not chunk:
            if not request.aborted.is_set() and time.monotonic() < deadline:
              result.append(parse_release(raw))
            return
          raw.extend(chunk)
          if len(raw) > MAX_BYTES:
            return
    except Exception:
      cloudlog.exception(f"oniq update: no release info for {commit[:7]}")
    finally:
      del _http_request.current
      release_slot()

  worker = threading.Thread(target=read_metadata, name="release-metadata", daemon=True)
  try:
    worker.start()
  except Exception:
    release_slot()
    cloudlog.exception("oniq update: cannot start release metadata lookup")
    return None
  worker.join(max(0.0, deadline - time.monotonic()))
  if worker.is_alive():
    request.abort()
    return None
  return result[0] if result else None


def release_at(rev: str, repo: str | Path) -> Release | None:
  """The release of a revision in `repo` (e.g. FETCH_HEAD after a fetch), from Git objects only; None on any failure."""
  try:
    return parse_release(_git_release(rev, Path(repo), RELEASE_PATH))
  except Exception:
    return None


def fetch_release(commit: str, repo_dir: str | Path | None = None) -> Release | None:
  if not COMMIT.fullmatch(commit):
    return None
  # The overlay has its own Git objects before the staged tree is finalized.
  # Inherited GIT_DIR and GIT_ALTERNATE_OBJECT_DIRECTORIES also apply to Git.
  repos = dict.fromkeys((Path(repo_dir), REPO_ROOT) if repo_dir is not None else (REPO_ROOT,))
  for repo in repos:
    if not repo.is_dir():
      continue
    for path in RELEASE_PATHS:
      try:
        return parse_release(_git_release(commit, repo, path))
      except subprocess.CalledProcessError:
        continue  # The path or the commit object is absent.
      except Exception:
        cloudlog.exception(f"oniq update: cannot read release info for {commit[:7]}")
        return None
  return _http_release(commit)


_known: dict[str, Release] = {}  # the last commit fetched successfully; a failure is retried on the next check


def forget() -> None:
  _known.clear()


def refresh_new_release(params, current_commit: str | None, target_commit: str | None, branch: str,
                        repo_dir: str | Path | None = None) -> Release | None:
  """Called after every check that reached the remote: publish the pending release of `branch` (the pass's pick) as one
  record with Korean notes and optional notes_en while target_commit differs from the running one, else clear it.
  One write (params are temp file + rename), so no reader ever pairs one branch's tag with another's version.
  Returns the published release; None when nothing is pending or the pending commit is not an ONIQPILOT release."""
  try:
    pending = target_commit if target_commit and COMMIT.fullmatch(target_commit) and target_commit != current_commit else None
    release = (_known.get(pending) or fetch_release(pending, repo_dir)) if pending else None
    _known.clear()
    if pending is None or release is None or not is_oniq_version(release.version):
      params.remove("OniqNewRelease")
      return None
    _known[pending] = release
    record = {"branch": branch, "commit": pending, "version": release.version, "notes": list(release.notes_ko)}
    if release.notes_en is not None:
      record["notes_en"] = list(release.notes_en)
    params.put("OniqNewRelease", record, block=True)
    return release
  except Exception:
    cloudlog.exception("oniq update: release info")
    return None
