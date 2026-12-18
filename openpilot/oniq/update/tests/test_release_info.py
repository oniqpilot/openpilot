import json
import urllib.error

import pytest

from openpilot.common.params import Params
from openpilot.oniq.update import release_info
from openpilot.oniq.update.policy import ONIQ_CHANNEL
from openpilot.oniq.update.release_info import MAX_BYTES, RELEASE_PATH, local_release, parse_release, refresh_new_release
from openpilot.oniq.update.tests.fakes import git, make_repo


def doc(**kw):
  return json.dumps({"version": "2026.12.18", "channel": ONIQ_CHANNEL, "notes_ko": ["새 기능"], **kw}, ensure_ascii=False).encode()


def test_this_tree_carries_a_release_for_the_channel():
  release = local_release()
  assert release is not None
  assert release.channel == ONIQ_CHANNEL
  assert release.version.count(".") == 2 and release.notes_ko and release.notes_en


def test_parse_valid_and_optional_fields():
  r = parse_release(doc(base="openpilot v1.0", notes_en=["new"]))
  assert (r.version, r.channel, r.base, r.notes_ko, r.notes_en) == ("2026.12.18", ONIQ_CHANNEL, "openpilot v1.0", ("새 기능",), ("new",))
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
  r = parse_release(b'{"version": "2026.12.18", "channel": "c", "notes_ko": ["\\ud83d"]}')
  assert r.notes_ko == ("?",)


@pytest.fixture
def params(tmp_path):
  return Params(str(tmp_path / "params"))


def test_refresh_reads_the_remote_release_from_git(tmp_path, params):
  repo = tmp_path / "repo"
  head = make_repo(repo, files={RELEASE_PATH: doc(notes_en=["new"]).decode()})
  release_info.forget()
  refresh_new_release(params, "0" * 40, head, ONIQ_CHANNEL, repo_dir=repo)
  assert params.get("OniqNewRelease") == {"branch": ONIQ_CHANNEL, "commit": head, "version": "2026.12.18",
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
  assert local_release(repo).version == "2026.12.18"
  git(repo, "rm", "-q", RELEASE_PATH)
  assert local_release(repo) is None
