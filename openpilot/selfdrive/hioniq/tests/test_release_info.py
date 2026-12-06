"""Release metadata comes from local Git objects and is validated before publishing to Params."""
import io
import json
import socket
import ssl
import subprocess
import threading
import time
from urllib.error import HTTPError
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from openpilot.common.params import Params
from openpilot.selfdrive.hioniq import release_info
from openpilot.selfdrive.hioniq.release_info import MAX_BYTES, Release, local_release, parse_release, refresh_new_release

HTTP_OPEN = release_info._urlopen

CURRENT = "a" * 40
NEW = "0123456789abcdef0123456789abcdef01234567"
GOOD = {"version": "2026.12.1-beta.3", "channel": "beta", "carrot": "0.11.1",
        "notes_ko": ["후방 차량 표시를 더 빨리 보여줘요", "핫스팟에서는 자동으로 받지 않아요"]}


class FakeGit:
  """Records the Git size check and serves a bounded blob stream."""

  def __init__(self, body: bytes | None = None, error: Exception | None = None):
    self.body = body if body is not None else json.dumps(GOOD).encode()
    self.error = error
    self.requests: list[tuple[list[str], object, float]] = []
    self.read_sizes: list[int] = []
    self.opened = 0

  def __call__(self, argv, *, cwd, timeout, capture_output, check):
    self.requests.append((argv, cwd, timeout))
    assert capture_output and check
    if self.error is not None:
      raise self.error
    return subprocess.CompletedProcess(argv, 0, stdout=str(len(self.body)).encode())

  def popen(self, argv, *, cwd, stdout, stderr):
    self.opened += 1
    fake = self

    class Stream(io.BytesIO):
      def read(self, size=-1):
        fake.read_sizes.append(size)
        return super().read(size)

    class Process:
      args = argv
      returncode = 0
      stdout = Stream(fake.body)

      def wait(self, timeout=None):
        return self.returncode

      def poll(self):
        return self.returncode

      def kill(self):
        self.returncode = -9

    return Process()


@pytest.fixture(autouse=True)
def forget(monkeypatch):
  def unavailable(*args, **kwargs):
    raise OSError("network disabled in tests")
  monkeypatch.setattr(release_info, "_urlopen", unavailable)
  release_info.forget()
  yield
  release_info.forget()


@pytest.fixture
def net(monkeypatch):
  def use(fake: FakeGit) -> FakeGit:
    monkeypatch.setattr(release_info.subprocess, "run", fake)
    monkeypatch.setattr(release_info.subprocess, "Popen", fake.popen)
    return fake
  return use


def written() -> tuple:
  record = Params().get("IonpilotNewRelease")
  return (record["version"], record["notes"]) if record else (None, None)


def put_stale():
  Params().put("IonpilotNewRelease", {"branch": "ionpilot", "commit": "9" * 40, "version": "2026.11.9", "notes": ["예전 버전"]})


def test_a_new_commit_writes_its_version_and_notes(net):
  fake = net(FakeGit())
  refresh_new_release(Params(), CURRENT, NEW, "ionpilot")
  assert written() == (GOOD["version"], GOOD["notes_ko"])
  assert fake.requests == [(["git", "cat-file", "-s", f"{NEW}:{release_info.RELEASE_PATH}"], release_info.REPO_ROOT, 10)]
  assert fake.read_sizes == [MAX_BYTES + 1]


def test_pending_release_keeps_both_languages_in_one_record(net):
  notes_en = ["Rear vehicles appear sooner"]
  net(FakeGit(json.dumps({**GOOD, "notes_en": notes_en}).encode()))
  params = Params()
  refresh_new_release(params, CURRENT, NEW, "ionpilot")
  assert params.get("IonpilotNewRelease") == {
    "branch": "ionpilot", "commit": NEW, "version": GOOD["version"], "notes": GOOD["notes_ko"], "notes_en": notes_en,
  }


@pytest.mark.parametrize("notes_en", ["not a list", [1], ["a" * 201], ["note"] * 11])
def test_english_notes_have_the_same_shape_and_limits_as_korean(notes_en):
  assert parse_release(json.dumps({**GOOD, "notes_en": notes_en}).encode()) is None


def test_the_same_commit_is_fetched_once(net):
  fake = net(FakeGit())
  for _ in range(3):
    refresh_new_release(Params(), CURRENT, NEW, "ionpilot")
  assert len(fake.requests) == 1
  assert written() == (GOOD["version"], GOOD["notes_ko"])


def test_a_failure_is_retried_on_the_next_check(net):
  net(FakeGit(error=TimeoutError("timed out")))
  refresh_new_release(Params(), CURRENT, NEW, "ionpilot")
  assert written() == (None, None)
  fake = net(FakeGit())
  refresh_new_release(Params(), CURRENT, NEW, "ionpilot")
  assert len(fake.requests) == 1 and written()[0] == GOOD["version"]


BAD_BODIES = {
  "not json": b"<html>rate limited</html>",
  "not utf-8": b"\xff\xfe{}",
  "oversize": json.dumps({**GOOD, "notes_ko": ["가" * 100] * 10, "pad": "x" * MAX_BYTES}).encode(),
  "a list": json.dumps([GOOD]).encode(),
  "no version": json.dumps({k: v for k, v in GOOD.items() if k != "version"}).encode(),
  "empty version": json.dumps({**GOOD, "version": ""}).encode(),
  "version not a string": json.dumps({**GOOD, "version": 2026.12}).encode(),
  "no channel": json.dumps({k: v for k, v in GOOD.items() if k != "channel"}).encode(),
  "no carrot": json.dumps({k: v for k, v in GOOD.items() if k != "carrot"}).encode(),
  "carrot not a string": json.dumps({**GOOD, "carrot": None}).encode(),
  "notes not a list": json.dumps({**GOOD, "notes_ko": "한 줄"}).encode(),
  "a note not a string": json.dumps({**GOOD, "notes_ko": ["좋아요", 3]}).encode(),
  "too many notes": json.dumps({**GOOD, "notes_ko": ["줄"] * 11}).encode(),
  "a note too long": json.dumps({**GOOD, "notes_ko": ["가" * 201]}).encode(),
  "version too long": json.dumps({**GOOD, "version": "9" * 41}).encode(),
}


@pytest.mark.parametrize("body", BAD_BODIES.values(), ids=BAD_BODIES.keys())
def test_a_bad_body_writes_nothing_and_clears_stale_info(net, body):
  put_stale()
  net(FakeGit(body=body))
  refresh_new_release(Params(), CURRENT, NEW, "ionpilot")
  assert written() == (None, None)


@pytest.mark.parametrize("error", [
  TimeoutError("timed out"),
  OSError("Git unavailable"),
  subprocess.CalledProcessError(128, ["git", "show"]),
  subprocess.TimeoutExpired(["git", "show"], 10),
], ids=["timeout", "unavailable", "missing object", "git timeout"])
def test_a_git_failure_writes_nothing_and_clears_stale_info(net, error):
  put_stale()
  net(FakeGit(error=error))
  refresh_new_release(Params(), CURRENT, NEW, "ionpilot")  # never raises: updated would count a failed update
  assert written() == (None, None)


@pytest.mark.parametrize("target", [None, "", CURRENT, NEW[:7], NEW.upper(), NEW + "0", "../../etc/passwd" + "0" * 24])
def test_no_pending_commit_means_no_fetch_and_no_info(net, target):
  """None: the target branch is not on the remote. CURRENT: up to date. The rest are not a full commit hash."""
  put_stale()
  fake = net(FakeGit())
  refresh_new_release(Params(), CURRENT, target, "ionpilot")
  assert fake.requests == []
  assert written() == (None, None)


def test_up_to_date_after_a_pending_release_clears_it(net):
  net(FakeGit())
  refresh_new_release(Params(), CURRENT, NEW, "ionpilot")
  refresh_new_release(Params(), NEW, NEW, "ionpilot")
  assert written() == (None, None)


def test_a_params_failure_does_not_escape():
  class BrokenParams:
    def put(self, *args):
      raise OSError("read-only")
    remove = put
  refresh_new_release(BrokenParams(), CURRENT, None, "ionpilot")


def test_parse_accepts_the_published_shape_and_extra_keys():
  assert parse_release(json.dumps({**GOOD, "date": "2026-12-03"}).encode()) == \
    Release(GOOD["version"], GOOD["channel"], GOOD["carrot"], tuple(GOOD["notes_ko"]))


def test_the_local_manifest_has_a_calendar_release_version():
  release = local_release()
  assert release is not None
  year, month, sequence = release.version.split(".")
  assert len(year) == 4 and year.isascii() and year.isdecimal()
  assert month in {str(month) for month in range(1, 13)}
  assert sequence == str(int(sequence)) and int(sequence) > 0
  assert release.channel == "release"


def test_parse_rejects_a_valid_document_over_the_cap():
  """The parser refuses an oversized local Git blob or release file."""
  body = BAD_BODIES["oversize"]
  assert len(body) > MAX_BYTES and json.loads(body)
  assert parse_release(body) is None


def test_the_release_is_one_record_tagged_with_its_branch_and_commit(net):
  """r2 scenario 5: the tag and the metadata are one write, so no paused writer can pair one channel's tag with
  another channel's version."""
  net(FakeGit())
  puts = []

  class Spy:
    def __init__(self):
      self.params = Params()

    def put(self, key, value):
      puts.append(key)
      self.params.put(key, value)

    def remove(self, key):
      puts.append(f"remove {key}")
      self.params.remove(key)
  refresh_new_release(Spy(), CURRENT, NEW, "ionpilot-beta")
  assert Params().get("IonpilotNewRelease") == {"branch": "ionpilot-beta", "commit": NEW, "version": GOOD["version"],
                                                "notes": GOOD["notes_ko"]}
  assert puts == ["IonpilotNewRelease"]


@pytest.mark.parametrize("key", ["IonpilotNewVersion", "IonpilotNewNotes", "IonpilotNewBranch", "IonpilotUpdateChecked"])
def test_the_split_keys_are_gone(key):
  from openpilot.common.params import UnknownKeyName
  with pytest.raises(UnknownKeyName):
    Params().get(key)


# --- gate r4 item 1: everything the parser accepts can be written as UTF-8 (the staged record, the params record)


@pytest.mark.parametrize("escaped", ['"\\ud83d"', '"\\ude97"', '"a\\ud83db"', '"\\ude97\\ud83d"'])
def test_an_unpaired_surrogate_is_replaced_at_parse(escaped):
  raw = ('{"version": ' + escaped + ', "channel": "c", "carrot": "c", "notes_ko": [' + escaped + ', "\\ud83d\\ude97"]}').encode()
  release = parse_release(raw)
  assert release is not None
  for text in (release.version, *release.notes_ko):
    text.encode("utf-8")  # raises on a lone surrogate
  assert "?" in release.version and release.notes_ko[1] == "\U0001F697", "a paired surrogate is one emoji, kept"
  assert "\ufffd" not in release.version + "".join(release.notes_ko)


def test_the_replacement_draws_on_the_device():
  """The device font atlases (assets/fonts/process.py) hold printable ASCII, the Korean ranges and the .po characters;
  U+FFFD is not among them, '?' is in both."""
  from openpilot.selfdrive.assets.fonts.process import _char_sets
  base, unifont = _char_sets()
  assert ord(release_info.REPLACEMENT) in base and ord(release_info.REPLACEMENT) in unifont
  assert 0xFFFD not in base and 0xFFFD not in unifont


@pytest.mark.parametrize("manifest", release_info.RELEASE_PATHS)
def test_fetch_reads_the_exact_commit_from_a_local_checkout(tmp_path, monkeypatch, manifest):
  repo = tmp_path / "repo"
  repo.mkdir()
  def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
  git("init", "-q")
  git("config", "user.name", "Release test")
  git("config", "user.email", "release@example.invalid")
  path = repo / manifest
  path.parent.mkdir(parents=True)
  path.write_text(json.dumps(GOOD))
  git("add", ".")
  git("commit", "-qm", "release A")
  first = git("rev-parse", "HEAD")
  path.write_text(json.dumps({**GOOD, "version": "next"}))
  git("commit", "-qam", "release B")
  monkeypatch.setattr(release_info, "REPO_ROOT", repo)
  assert release_info.fetch_release(first, repo_dir=tmp_path / "missing-overlay").version == GOOD["version"]
  assert release_info.fetch_release(git("rev-parse", "HEAD")).version == "next"
  assert release_info.fetch_release("f" * 40) is None


def test_fetch_rejects_invalid_commit_without_invoking_git(monkeypatch):
  def unexpected(*args, **kwargs):
    raise AssertionError("invalid commit reached git")
  monkeypatch.setattr(release_info.subprocess, "run", unexpected)
  assert release_info.fetch_release("../../metadata") is None


def test_oversized_git_blob_is_rejected_before_opening_stdout(net, monkeypatch):
  fake = net(FakeGit(body=b"x" * (MAX_BYTES + 1)))
  def unexpected(*args, **kwargs):
    raise AssertionError("resolved oversized Git blob reached HTTP")
  monkeypatch.setattr(release_info, "_urlopen", unexpected)
  assert release_info.fetch_release(NEW) is None
  assert fake.opened == 0 and fake.read_sizes == []


def test_git_stdout_stays_bounded_if_blob_grows_after_the_size_check(net, monkeypatch):
  fake = net(FakeGit(body=b"x" * (MAX_BYTES + 100)))
  def small_size(argv, *, cwd, timeout, capture_output, check):
    return subprocess.CompletedProcess(argv, 0, stdout=b"1")
  monkeypatch.setattr(release_info.subprocess, "run", small_size)
  assert release_info.fetch_release(NEW) is None
  assert fake.read_sizes == [MAX_BYTES + 1]


def test_invalid_local_blob_never_falls_back_to_remote_metadata(net, monkeypatch):
  net(FakeGit(body=b"not json"))
  def unexpected(*args, **kwargs):
    raise AssertionError("resolved invalid Git blob reached HTTP")
  monkeypatch.setattr(release_info, "_urlopen", unexpected)
  assert release_info.fetch_release(NEW) is None


@pytest.mark.parametrize("oversized", [False, True])
def test_missing_git_object_uses_bounded_canonical_metadata(net, monkeypatch, oversized):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  calls = []
  class Response(io.BytesIO):
    def read(self, size=-1):
      calls.append(size)
      return super().read(size)
    read1 = read
  def remote(url, *, timeout):
    assert url == release_info.RELEASE_URL.format(commit=NEW)
    assert timeout == release_info.TIMEOUT_S
    return Response(b"x" * (MAX_BYTES + 100) if oversized else json.dumps(GOOD).encode())
  monkeypatch.setattr(release_info, "_urlopen", remote)
  release = release_info.fetch_release(NEW)
  assert release is None if oversized else release.version == GOOD["version"]
  assert calls == ([MAX_BYTES + 1] if oversized else [MAX_BYTES + 1, MAX_BYTES + 1 - len(json.dumps(GOOD).encode())])


def test_remote_lookup_tries_old_manifest_after_a_404(net, monkeypatch):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  calls = []

  def remote(url, *, timeout):
    calls.append(url)
    if url.endswith(release_info.RELEASE_PATH):
      raise HTTPError(url, 404, "Not Found", None, io.BytesIO())
    assert 0 < timeout <= release_info.TIMEOUT_S
    return io.BytesIO(json.dumps(GOOD).encode())

  monkeypatch.setattr(release_info, "_urlopen", remote)
  assert release_info.fetch_release(NEW).version == GOOD["version"]
  assert calls == [
    release_info.RELEASE_URL.format(commit=NEW),
    release_info.RELEASE_URL.format(commit=NEW).removesuffix(release_info.RELEASE_PATH) + release_info.LEGACY_RELEASE_PATH,
  ]


def test_legacy_manifest_is_a_regular_byte_identical_copy():
  legacy = release_info.REPO_ROOT / release_info.LEGACY_RELEASE_PATH
  assert not legacy.is_symlink()
  assert legacy.read_bytes() == (release_info.REPO_ROOT / release_info.RELEASE_PATH).read_bytes()


@pytest.mark.parametrize("git_environment", ["overlay", "GIT_DIR", "GIT_ALTERNATE_OBJECT_DIRECTORIES"])
def test_local_object_lookup_uses_the_overlay_and_inherited_git_object_configuration(tmp_path, monkeypatch, git_environment):
  repo = tmp_path / "metadata"
  running = tmp_path / "running"
  for directory in (repo, running):
    directory.mkdir()
    subprocess.run(["git", "init", "-q", str(directory)], check=True)
  path = repo / release_info.RELEASE_PATH
  path.parent.mkdir(parents=True)
  path.write_text(json.dumps(GOOD))
  def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
  git("-c", "user.name=Release test", "-c", "user.email=release@example.invalid", "add", ".")
  git("-c", "user.name=Release test", "-c", "user.email=release@example.invalid", "commit", "-qm", "metadata")
  commit = git("rev-parse", "HEAD")
  monkeypatch.setattr(release_info, "REPO_ROOT", running)
  repo_dir = None
  if git_environment == "overlay":
    repo_dir = repo
  elif git_environment == "GIT_DIR":
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
  else:
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", str(repo / ".git/objects"))
  assert release_info.fetch_release(commit, repo_dir).version == GOOD["version"]


def test_absent_overlay_still_reads_the_running_object(net, tmp_path):
  fake = net(FakeGit())
  assert release_info.fetch_release(NEW, tmp_path / "absent").version == GOOD["version"]
  assert len(fake.requests) == 1 and fake.requests[0][1] == release_info.REPO_ROOT


@pytest.mark.parametrize("mode", ["content-length", "chunked", "headers"])
def test_http_slow_drip_stops_at_the_total_deadline(net, monkeypatch, mode):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  stop = threading.Event()
  sent = []
  payload = json.dumps(GOOD).encode()

  class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *args):
      pass

    def do_GET(self):
      if mode == "headers":
        self.wfile.write(b"HTTP/1.0 200 OK\r\nX-Drip: ")
        self.wfile.flush()
      else:
        self.send_response(200)
        self.send_header("Connection", "close")
        self.send_header("Transfer-Encoding" if mode == "chunked" else "Content-Length",
                         "chunked" if mode == "chunked" else str(len(payload)))
        self.end_headers()
      for byte in payload:
        try:
          self.wfile.write(b"1\r\n" + bytes([byte]) + b"\r\n" if mode == "chunked" else bytes([byte]))
          self.wfile.flush()
          sent.append(byte)
        except (BrokenPipeError, ConnectionResetError):
          return
        if stop.wait(0.03):
          return
      if mode == "chunked":
        self.wfile.write(b"0\r\n\r\n")

  server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
  server.daemon_threads = True
  worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
  worker.start()

  def local_metadata(url, *, timeout):
    assert url == release_info.RELEASE_URL.format(commit=NEW)
    return HTTP_OPEN(f"http://127.0.0.1:{server.server_port}/", timeout=timeout)

  monkeypatch.setattr(release_info, "_urlopen", local_metadata)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 0.15)
  started = time.monotonic()
  try:
    assert release_info.fetch_release(NEW) is None
    elapsed = time.monotonic() - started
    assert 0.1 <= elapsed < 0.8
    assert 2 <= len(sent) < len(payload)
  finally:
    stop.set()
    server.shutdown()
    server.server_close()
    worker.join(1)
    for thread in threading.enumerate():
      if thread.name in ("release-metadata", "release-metadata-close"):
        thread.join(1)
  assert not worker.is_alive()
  assert not release_info._http_lookups


def test_https_metadata_uses_the_environment_proxy(net, monkeypatch):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  tunnels = []

  class Proxy(BaseHTTPRequestHandler):
    def log_message(self, _format, *args):
      pass

    def do_CONNECT(self):
      tunnels.append(self.path)
      self.send_error(502, "local proxy test")

  server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
  worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
  worker.start()
  for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
    monkeypatch.delenv(key, raising=False)
  monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{server.server_port}")
  monkeypatch.setattr(release_info.urllib.request, "_opener", None)
  monkeypatch.setattr(release_info, "_urlopen", HTTP_OPEN)
  try:
    assert release_info.fetch_release(NEW) is None
    assert tunnels == ["raw.githubusercontent.com:443"]
  finally:
    server.shutdown()
    server.server_close()
    worker.join(1)
  assert not worker.is_alive()


def test_dns_that_outlives_the_timeout_does_not_block_updated_or_spawn_more_lookups(net, monkeypatch):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  started = threading.Event()
  finish_dns = threading.Event()
  calls = []

  def slow_dns(*args, **kwargs):
    calls.append(args)
    started.set()
    finish_dns.wait(2)
    raise OSError("local DNS test")

  for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
    monkeypatch.delenv(key, raising=False)
  monkeypatch.setenv("NO_PROXY", "*")
  monkeypatch.setattr(release_info.urllib.request, "_opener", None)
  monkeypatch.setattr(socket, "getaddrinfo", slow_dns)
  monkeypatch.setattr(release_info, "_urlopen", HTTP_OPEN)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 0.1)
  before = time.monotonic()
  try:
    assert release_info.fetch_release(NEW) is None
    assert started.is_set()
    assert time.monotonic() - before < 0.5
    before = time.monotonic()
    assert release_info.fetch_release(NEW) is None
    assert time.monotonic() - before < 0.05
    assert len(calls) == 1
    assert any(t.name == "release-metadata" and t.daemon for t in threading.enumerate())
  finally:
    finish_dns.set()
    for thread in threading.enumerate():
      if thread.name == "release-metadata":
        thread.join(1)
  assert not release_info._http_lookups



def test_a_late_response_is_closed_without_publishing_metadata(net, monkeypatch):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  finish_open = threading.Event()
  response = io.BytesIO(json.dumps(GOOD).encode())

  def delayed_open(url, *, timeout):
    finish_open.wait(2)
    return response

  monkeypatch.setattr(release_info, "_urlopen", delayed_open)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 0.05)
  try:
    assert release_info.fetch_release(NEW) is None
  finally:
    finish_open.set()
    for thread in threading.enumerate():
      if thread.name == "release-metadata":
        thread.join(1)
  assert response.closed
  assert not release_info._http_lookups


def test_worker_start_failure_releases_the_lookup_gate(net, monkeypatch):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))

  def cannot_start(_thread):
    raise RuntimeError("thread unavailable")

  monkeypatch.setattr(threading.Thread, "start", cannot_start)
  assert release_info.fetch_release(NEW) is None
  assert not release_info._http_lookups


@pytest.mark.parametrize("slow_count", [1, 16])
def test_timed_out_headers_close_the_workers_before_a_new_commit(net, monkeypatch, slow_count):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  stop = threading.Event()
  slow_commits = [f"{index + 1:040x}" for index in range(slow_count)]
  second = "b" * 40
  requests = []
  payload = json.dumps(GOOD).encode()

  class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *args):
      pass

    def do_GET(self):
      requests.append(self.path)
      if self.path.removeprefix("/") in slow_commits:
        self.wfile.write(b"HTTP/1.0 200 OK\r\nX-Drip: ")
        self.wfile.flush()
        while not stop.is_set():
          try:
            self.wfile.write(b"x")
            self.wfile.flush()
          except (BrokenPipeError, ConnectionResetError):
            return
          stop.wait(0.02)
        return
      self.send_response(200)
      self.send_header("Content-Length", str(len(payload)))
      self.end_headers()
      self.wfile.write(payload)

  server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
  server.daemon_threads = True
  worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
  worker.start()

  def local_metadata(url, *, timeout):
    commit = url.split("/")[5]
    return HTTP_OPEN(f"http://127.0.0.1:{server.server_port}/{commit}", timeout=timeout)

  monkeypatch.setattr(release_info, "_urlopen", local_metadata)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 0.15)
  try:
    for commit in slow_commits:
      assert release_info.fetch_release(commit) is None
      workers = [thread for thread in threading.enumerate() if thread.name == "release-metadata"]
      assert len(workers) <= release_info.MAX_HTTP_LOOKUPS
      for thread in workers:
        thread.join(0.1)
      assert not any(thread.is_alive() for thread in workers), "timeout must interrupt the header read"
      assert not release_info._http_lookups
      assert release_info._http_lookup_count == 0
    before = time.monotonic()
    next_release = release_info.fetch_release(second)
    assert next_release is not None
    assert next_release.version == GOOD["version"]
    assert time.monotonic() - before < release_info.TIMEOUT_S
    assert not release_info._http_lookups
    assert requests == [*(f"/{commit}" for commit in slow_commits), f"/{second}"]
  finally:
    stop.set()
    server.shutdown()
    server.server_close()
    worker.join(1)
    for thread in threading.enumerate():
      if thread.name in ("release-metadata", "release-metadata-close"):
        thread.join(1)
  assert not release_info._http_lookups


def test_concurrent_http_callers_have_a_fixed_limit(net, monkeypatch):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  finish_open = threading.Event()
  all_open = threading.Event()
  opened = []

  def delayed_open(url, *, timeout):
    opened.append(url)
    if len(opened) == release_info.MAX_HTTP_LOOKUPS:
      all_open.set()
    finish_open.wait(2)
    raise OSError("local pending lookup test")

  monkeypatch.setattr(release_info, "_urlopen", delayed_open)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 1)
  callers = [threading.Thread(target=release_info.fetch_release, args=(f"{index:040x}",), daemon=True)
             for index in range(release_info.MAX_HTTP_LOOKUPS)]
  try:
    for caller in callers:
      caller.start()
    assert all_open.wait(0.5)
    assert release_info._http_lookup_count == release_info.MAX_HTTP_LOOKUPS
    before = time.monotonic()
    assert release_info.fetch_release("f" * 40) is None
    assert time.monotonic() - before < 0.1
    assert len(opened) == release_info.MAX_HTTP_LOOKUPS
  finally:
    finish_open.set()
    for caller in callers:
      caller.join(1)
    for thread in threading.enumerate():
      if thread.name == "release-metadata":
        thread.join(1)
  assert not release_info._http_lookups
  assert release_info._http_lookup_count == 0


def test_late_dns_worker_holds_capacity_until_it_finishes(net, monkeypatch):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  first_commit, second_commit = NEW, "b" * 40
  finish_first, finish_second, second_open = (threading.Event() for _ in range(3))

  def delayed_open(url, *, timeout):
    if f"/{first_commit}/" in url:
      finish_first.wait(2)
      raise OSError("first lookup finally returned")
    second_open.set()
    finish_second.wait(2)
    return io.BytesIO(json.dumps(GOOD).encode())

  monkeypatch.setattr(release_info, "_urlopen", delayed_open)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 0.05)
  second_result = []
  second_caller = threading.Thread(target=lambda: second_result.append(release_info.fetch_release(second_commit)), daemon=True)
  try:
    assert release_info.fetch_release(first_commit) is None
    first_worker, = [thread for thread in threading.enumerate() if thread.name == "release-metadata"]
    assert release_info._http_lookup_count == 1

    monkeypatch.setattr(release_info, "TIMEOUT_S", 1)
    second_caller.start()
    assert second_open.wait(0.5)
    assert release_info._http_lookup_count == 2
    finish_first.set()
    first_worker.join(1)
    assert not first_worker.is_alive()
    assert release_info._http_lookup_count == 1, "only the second worker remains alive"
    assert second_commit in release_info._http_lookups

    finish_second.set()
    second_caller.join(1)
    assert not second_caller.is_alive()
    assert second_result[0].version == GOOD["version"]
  finally:
    finish_first.set()
    finish_second.set()
    if second_caller.ident is not None:
      second_caller.join(1)
    for thread in threading.enumerate():
      if thread.name == "release-metadata":
        thread.join(1)
  assert not release_info._http_lookups
  assert release_info._http_lookup_count == 0


def make_localhost_certificate(tmp_path):
  key = ec.generate_private_key(ec.SECP256R1())
  identity = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
  now = datetime.now(UTC)
  certificate = (
    x509.CertificateBuilder()
    .subject_name(identity)
    .issuer_name(identity)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1))
    .not_valid_after(now + timedelta(days=1))
    .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
    .sign(key, hashes.SHA256())
  )
  cert_path, key_path = tmp_path / "localhost.pem", tmp_path / "localhost-key.pem"
  cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
  key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
  return cert_path, key_path


@pytest.mark.parametrize("slow_headers", [False, True], ids=["metadata", "slow-headers"])
def test_trusted_tls_metadata_and_header_cancellation(net, monkeypatch, tmp_path, slow_headers):
  net(FakeGit(error=subprocess.CalledProcessError(128, ["git", "cat-file"])))
  certificate, key = make_localhost_certificate(tmp_path)
  monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
  monkeypatch.setenv("NO_PROXY", "*")
  server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  server_context.load_cert_chain(str(certificate), str(key))
  stop = threading.Event()
  slow_finished = threading.Event()
  paths, tls_versions, bound_sockets = [], [], []
  payload = json.dumps(GOOD).encode()

  class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *args):
      pass

    def do_GET(self):
      paths.append(self.path)
      tls_versions.append(self.connection.version())
      if self.path == "/slow":
        try:
          self.wfile.write(b"HTTP/1.0 200 OK\r\nX-Drip: ")
          self.wfile.flush()
          while not stop.wait(0.02):
            self.wfile.write(b"x")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
          pass
        finally:
          slow_finished.set()
        return
      self.send_response(200)
      self.send_header("Content-Length", str(len(payload)))
      self.end_headers()
      self.wfile.write(payload)

  server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
  server.daemon_threads = True
  server.socket = server_context.wrap_socket(server.socket, server_side=True)
  server_worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
  server_worker.start()
  bind = release_info._HttpRequest.bind

  def capture_socket(request, sock):
    bound_sockets.append(sock)
    return bind(request, sock)

  def local_metadata(url, *, timeout):
    route = "slow" if slow_headers and f"/{NEW}/" in url else "healthy"
    return HTTP_OPEN(f"https://localhost:{server.server_port}/{route}", timeout=timeout)

  monkeypatch.setattr(release_info._HttpRequest, "bind", capture_socket)
  monkeypatch.setattr(release_info, "_urlopen", local_metadata)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 0.3)
  try:
    started = time.monotonic()
    result = release_info.fetch_release(NEW)
    if slow_headers:
      assert result is None
      assert 0.2 <= time.monotonic() - started < 0.8
      workers = [thread for thread in threading.enumerate() if thread.name == "release-metadata"]
      for worker in workers:
        worker.join(0.3)
      assert not any(worker.is_alive() for worker in workers), "TLS header cancellation must stop its worker"
      assert slow_finished.wait(0.3)
      assert not release_info._http_lookups and release_info._http_lookup_count == 0
      tls_socket, = [sock for sock in bound_sockets if isinstance(sock, ssl.SSLSocket)]
      assert tls_socket.fileno() == -1
      assert release_info.fetch_release("b" * 40).version == GOOD["version"]
      assert paths == ["/slow", "/healthy"]
    else:
      assert result == parse_release(payload)
      assert paths == ["/healthy"]
    assert all(version in ("TLSv1.2", "TLSv1.3") for version in tls_versions)
    tls_sockets = [sock for sock in bound_sockets if isinstance(sock, ssl.SSLSocket)]
    assert tls_sockets
    assert all(sock.context.verify_mode == ssl.CERT_REQUIRED and sock.context.check_hostname for sock in tls_sockets)
  finally:
    stop.set()
    server.shutdown()
    server.server_close()
    server_worker.join(1)
    for worker in threading.enumerate():
      if worker.name == "release-metadata":
        worker.join(1)
  assert not server_worker.is_alive()
  assert not release_info._http_lookups and release_info._http_lookup_count == 0
