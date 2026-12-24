import http.server
import json
import threading
import time
import urllib.error

import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import release_info
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.release_info import MAX_BYTES, RELEASE_PATH, local_release, parse_release, refresh_new_release, release_at
from openpilot.oniq.update.tests.fakes import git, make_repo


def doc(**kw):
  return json.dumps({"version": "1.0.2", "channel": ONIQ_CHANNEL, "notes_ko": ["새 기능"], **kw}, ensure_ascii=False).encode()


def test_this_tree_carries_a_release_for_the_channel():
  release = local_release()
  assert release is not None
  assert release.channel == "release"  # the name our release tool checks, not the branch
  assert release.version.count(".") == 2 and release.notes_ko and release.notes_en


def test_parse_valid_and_optional_fields():
  r = parse_release(doc(base="openpilot v1.0", notes_en=["new"]))
  assert (r.version, r.channel, r.base, r.notes_ko, r.notes_en) == ("1.0.2", ONIQ_CHANNEL, "openpilot v1.0", ("새 기능",), ("new",))
  r = parse_release(doc())
  assert r.base is None and r.notes_en is None


@pytest.mark.parametrize("raw", [
  b"", b"[]", b"{", "\ud800".encode("utf-8", "surrogatepass"),
  json.dumps({"channel": "c", "notes_ko": []}).encode(),                 # no version
  doc(notes_ko="x"), doc(notes_ko=["x"] * 11), doc(notes_ko=["x" * 201]),
  doc(notes_en=[1]), doc(base=""), doc(version="x" * 41),
  b"[" * 100000,                                                          # too large (and too deep)
])
def test_parse_refuses(raw):
  assert parse_release(raw) is None


def test_size_limit():
  big = doc(notes_ko=["가" * 200] * 10, notes_en=["가" * 200] * 10)
  assert len(big) > MAX_BYTES and parse_release(big) is None
  fits = doc(notes_ko=["가" * 200] * 10)
  assert len(fits) <= MAX_BYTES and parse_release(fits) is not None


def test_lone_surrogate_is_replaced():
  r = parse_release(b'{"version": "1.0.2", "channel": "c", "notes_ko": ["\\ud83d"]}')
  assert r.notes_ko == ("?",)


@pytest.fixture
def params(tmp_path):
  return Params(str(tmp_path / "params"))


def test_refresh_reads_the_remote_release_from_git(tmp_path, params):
  repo = tmp_path / "repo"
  head = make_repo(repo, files={RELEASE_PATH: doc(notes_en=["new"]).decode()})
  release_info.forget()
  refresh_new_release(params, "0" * 40, head, ONIQ_CHANNEL, repo_dir=repo)
  assert params.get("OniqNewRelease") == {"branch": ONIQ_CHANNEL, "commit": head, "version": "1.0.2",
                                          "notes": ["새 기능"], "notes_en": ["new"]}
  refresh_new_release(params, head, head, ONIQ_CHANNEL, repo_dir=repo)  # up to date: cleared
  assert params.get("OniqNewRelease") is None


def test_refresh_without_metadata_clears_and_never_raises(tmp_path, params, monkeypatch):
  repo = tmp_path / "repo"
  make_repo(repo)
  params.put("OniqNewRelease", {"branch": ONIQ_CHANNEL}, block=True)

  def http_404(url, *, timeout):
    raise urllib.error.HTTPError(url, 404, "nope", {}, None)
  monkeypatch.setattr(release_info, "_urlopen", http_404)
  release_info.forget()
  refresh_new_release(params, "0" * 40, "a" * 40, ONIQ_CHANNEL, repo_dir=repo)  # commit not in the repo: HTTP, 404
  assert params.get("OniqNewRelease") is None
  refresh_new_release(params, None, None, ONIQ_CHANNEL)
  refresh_new_release(None, "x", "y" * 40, ONIQ_CHANNEL)  # broken params: logged, not raised


def test_fetch_release_rejects_a_non_commit():
  assert release_info.fetch_release("HEAD") is None
  assert release_info.fetch_release("--upload-pack=x") is None


def test_git_release_reads_a_staged_tree(tmp_path):
  repo = tmp_path / "repo"
  make_repo(repo, files={RELEASE_PATH: doc().decode()})
  assert local_release(repo).version == "1.0.2"
  git(repo, "rm", "-q", RELEASE_PATH)
  assert local_release(repo) is None


@pytest.fixture
def http_server(monkeypatch):
  """A local release endpoint: the real urllib path, sockets and deadline, no network."""
  for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
    monkeypatch.delenv(name, raising=False)
  state = {"body": b"", "stall": threading.Event(), "stalled": False, "paths": []}

  class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
      state["paths"].append(self.path)
      self.send_response(200)
      self.send_header("Content-Length", str(len(state["body"]) + (MAX_BYTES if state["stalled"] else 0)))
      self.end_headers()
      self.wfile.write(state["body"])
      self.wfile.flush()
      # A slow drip: every read gets a byte before the socket timeout, so only the overall deadline ends it.
      while state["stalled"] and not state["stall"].wait(0.1):
        try:
          self.wfile.write(b" ")
          self.wfile.flush()
        except OSError:
          return

    def log_message(self, *args):
      pass

  server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
  server.daemon_threads = True
  threading.Thread(target=server.serve_forever, daemon=True).start()
  monkeypatch.setattr(release_info, "RELEASE_URL", f"http://127.0.0.1:{server.server_port}/{{commit}}/" + RELEASE_PATH)
  release_info.forget()
  yield state
  state["stall"].set()
  server.shutdown()
  server.server_close()


def test_refresh_reads_a_commit_missing_from_git_over_http(tmp_path, params, http_server):
  repo = tmp_path / "repo"
  make_repo(repo)
  commit = "b" * 40  # not in the repo: only the release endpoint knows it
  http_server["body"] = doc(notes_en=["new"])
  refresh_new_release(params, "0" * 40, commit, ONIQ_CHANNEL, repo_dir=repo)
  assert http_server["paths"] == [f"/{commit}/{RELEASE_PATH}"]
  assert params.get("OniqNewRelease") == {"branch": ONIQ_CHANNEL, "commit": commit, "version": "1.0.2",
                                          "notes": ["새 기능"], "notes_en": ["new"]}


def test_a_stalled_response_returns_by_the_deadline(tmp_path, params, http_server, monkeypatch):
  repo = tmp_path / "repo"
  make_repo(repo)
  monkeypatch.setattr(release_info, "TIMEOUT_S", 0.5)
  params.put("OniqNewRelease", {"branch": ONIQ_CHANNEL}, block=True)
  http_server["body"], http_server["stalled"] = doc()[:10], True
  start = time.monotonic()
  worker = threading.Thread(target=refresh_new_release, args=(params, "0" * 40, "c" * 40, ONIQ_CHANNEL),
                            kwargs={"repo_dir": repo}, daemon=True)
  worker.start()
  worker.join(2.0)
  assert not worker.is_alive(), "still reading the stalled response"
  assert time.monotonic() - start < 2.0
  assert http_server["paths"] == [f"/{'c' * 40}/{RELEASE_PATH}"]
  assert params.get("OniqNewRelease") is None  # no half-read release: cleared, not offered (받을 업데이트 없음)


def http_404(monkeypatch):
  def respond(url, *, timeout):
    raise urllib.error.HTTPError(url, 404, "nope", {}, None)
  monkeypatch.setattr(release_info, "_urlopen", respond)


@pytest.mark.parametrize("files, offered", [
  ({"README": "x"}, False),                                  # no RELEASE.json (the 12.16 line kept it elsewhere)
  ({RELEASE_PATH: doc(version="2026.12.16").decode()}, False),  # a calendar version of the 12.16 line
  ({RELEASE_PATH: doc(version="1.0").decode()}, False),
  ({RELEASE_PATH: doc(version="1.0.3").decode()}, True),
])
def test_refresh_offers_only_an_oniq_release(tmp_path, params, monkeypatch, files, offered):
  http_404(monkeypatch)
  repo = tmp_path / "repo"
  head = make_repo(repo, files=files)
  params.put("OniqNewRelease", {"branch": ONIQ_CHANNEL}, block=True)
  release_info.forget()
  release = refresh_new_release(params, "0" * 40, head, ONIQ_CHANNEL, repo_dir=repo)
  assert (release is not None) is offered
  record = params.get("OniqNewRelease")
  assert (record["version"] if record else None) == ("1.0.3" if offered else None)


def test_release_at_reads_a_revision(tmp_path):
  repo = tmp_path / "repo"
  make_repo(repo, files={RELEASE_PATH: doc().decode()})
  assert release_at("HEAD", repo).version == "1.0.2"
  git(repo, "rm", "-q", RELEASE_PATH)
  git(repo, "commit", "-q", "-m", "drop")
  assert release_at("HEAD", repo) is None
  assert release_at("FETCH_HEAD", repo) is None  # no such revision
  assert release_at("HEAD", tmp_path / "missing") is None
