import asyncio
import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import types

import pytest

from openpilot.selfdrive.carrot.server.services.git_config import prepare_git_pull, repair_git_config


def git(repo, *args, check=True):
  proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
  if check:
    assert proc.returncode == 0, proc.stdout + proc.stderr
  return proc.stdout.strip() if check else proc


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch):
  monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
  monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
  monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


def checkout(tmp_path, branch="carrot-wip"):
  seed, remote, device = (tmp_path / name for name in ("seed", "origin.git", "device"))
  seed.mkdir()
  git(seed, "init", "-b", branch)
  git(seed, "config", "user.name", "Git repair test")
  git(seed, "config", "user.email", "test@example.invalid")
  (seed / "version.txt").write_text("old\n")
  git(seed, "add", "version.txt")
  git(seed, "commit", "-qm", "initial")
  git(tmp_path, "clone", "--bare", str(seed), str(remote))
  git(tmp_path, "clone", "--depth=1", "--branch", branch, remote.as_uri(), str(device))
  (seed / "version.txt").write_text("new\n")
  git(seed, "commit", "-qam", "update")
  git(seed, "push", str(remote), branch)
  return seed, remote, device


@pytest.mark.parametrize("branch", ["carrot-wip", "carrot-cinque-terre", "carrot-bmr_v6"])
def test_migrated_fetch_and_upstream_repaired_without_switching_model(tmp_path, branch):
  _, remote, device = checkout(tmp_path, branch)
  old_spec = "+refs/heads/release-tizi-staging:refs/remotes/origin/release-tizi-staging"
  git(device, "config", "--replace-all", "remote.origin.fetch", old_spec)
  git(device, "config", f"branch.{branch}.merge", "refs/heads/release-tizi-staging")
  before = git(device, "rev-parse", "HEAD")
  failed = git(device, "pull", "--ff-only", check=False)
  assert failed.returncode != 0
  assert "couldn't find remote ref refs/heads/release-tizi-staging" in failed.stderr

  rc, output = repair_git_config(str(device))

  assert rc == 0, output
  assert "Removed obsolete fetch ref" in output
  assert f"Upstream repaired: {branch} -> origin/{branch}" in output
  assert git(device, "branch", "--show-current") == branch
  assert git(device, "rev-parse", "HEAD") == before
  assert git(device, "remote", "get-url", "origin") == remote.as_uri()
  git(device, "pull", "--ff-only")
  assert git(device, "rev-parse", "HEAD") == git(remote, "rev-parse", f"refs/heads/{branch}")


def test_removes_duplicate_stale_refs_but_preserves_custom_mappings_and_changes(tmp_path):
  _, _, device = checkout(tmp_path)
  old_spec = "+refs/heads/deleted:refs/remotes/origin/deleted"
  for spec in [old_spec, old_spec, "+refs/tags/*:refs/tags/*", "^refs/heads/private/*"]:
    git(device, "config", "--add", "remote.origin.fetch", spec)
  (device / "version.txt").write_text("local staged change\n")
  git(device, "add", "version.txt")
  (device / "untracked.txt").write_text("keep me\n")
  status = git(device, "status", "--porcelain")
  index = git(device, "write-tree")
  head = git(device, "rev-parse", "HEAD")

  rc, output = repair_git_config(str(device))

  assert rc == 0, output
  specs = git(device, "config", "--get-all", "remote.origin.fetch").splitlines()
  assert old_spec not in specs
  assert "+refs/tags/*:refs/tags/*" in specs
  assert "^refs/heads/private/*" in specs
  assert git(device, "status", "--porcelain") == status
  assert git(device, "write-tree") == index
  assert git(device, "rev-parse", "HEAD") == head


def test_valid_differently_named_upstream_and_non_origin_remote_are_preserved(tmp_path):
  _, _, device = checkout(tmp_path)
  git(device, "remote", "rename", "origin", "my-fork")
  git(device, "branch", "-m", "my-local-branch")
  rc, output = repair_git_config(str(device))
  assert rc == 0, output
  assert git(device, "rev-parse", "--abbrev-ref", "@{upstream}") == "my-fork/carrot-wip"
  assert git(device, "branch", "--show-current") == "my-local-branch"
  before = (device / ".git/config").read_bytes()
  rc, output = repair_git_config(str(device))
  assert rc == 0, output
  assert (device / ".git/config").read_bytes() == before


def test_missing_upstream_reconnected_by_exact_current_branch_name(tmp_path):
  _, _, device = checkout(tmp_path)
  git(device, "branch", "--unset-upstream")
  rc, output = repair_git_config(str(device))
  assert rc == 0, output
  assert git(device, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/carrot-wip"


def test_missing_remote_branch_does_not_guess_a_model_or_modify_config(tmp_path):
  _, _, device = checkout(tmp_path)
  git(device, "branch", "-m", "carrot-missing-model")
  git(device, "config", "branch.carrot-missing-model.merge", "refs/heads/deleted")
  before = (device / ".git/config").read_bytes()
  rc, output = repair_git_config(str(device))
  assert rc != 0
  assert "No valid upstream or matching remote branch" in output
  assert (device / ".git/config").read_bytes() == before
  assert git(device, "branch", "--show-current") == "carrot-missing-model"


def test_unreachable_remote_preserves_config_and_worktree(tmp_path):
  _, _, device = checkout(tmp_path)
  git(device, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
  before = (device / ".git/config").read_bytes()
  (device / "version.txt").write_text("keep local change\n")
  rc, output = repair_git_config(str(device))
  assert rc != 0
  assert "Git configuration repair failed" in output
  assert (device / ".git/config").read_bytes() == before
  assert (device / "version.txt").read_text() == "keep local change\n"


def test_remote_change_can_repair_fetch_before_user_selects_a_new_branch(tmp_path):
  _, _, device = checkout(tmp_path)
  git(device, "branch", "-m", "release-tizi-staging")
  git(device, "config", "--replace-all", "remote.origin.fetch",
      "+refs/heads/release-tizi-staging:refs/remotes/origin/release-tizi-staging")
  rc, output = repair_git_config(str(device), remote="origin", repair_upstream=False)
  assert rc == 0, output
  assert git(device, "branch", "--show-current") == "release-tizi-staging"
  git(device, "fetch", "origin")
  assert git(device, "rev-parse", "--verify", "refs/remotes/origin/carrot-wip")


def test_detached_head_remains_detached(tmp_path):
  _, _, device = checkout(tmp_path)
  git(device, "checkout", "--detach")
  head = git(device, "rev-parse", "HEAD")
  rc, output = repair_git_config(str(device))
  assert rc == 0, output
  assert git(device, "branch", "--show-current") == ""
  assert git(device, "rev-parse", "HEAD") == head


def test_fetch_failure_does_not_reconnect_upstream(tmp_path, monkeypatch):
  _, _, device = checkout(tmp_path)
  git(device, "config", "branch.carrot-wip.merge", "refs/heads/deleted")
  real_run = subprocess.run

  def fail_fetch(argv, **kwargs):
    if argv[:2] == ["git", "fetch"]:
      return subprocess.CompletedProcess(argv, 1, "", "fetch failed")
    return real_run(argv, **kwargs)

  monkeypatch.setattr(subprocess, "run", fail_fetch)
  rc, output = repair_git_config(str(device))
  assert rc != 0
  assert "fetch failed" in output
  assert git(device, "config", "branch.carrot-wip.merge") == "refs/heads/deleted"


@pytest.fixture
def web_dispatcher(tmp_path, monkeypatch):
  """Load the real tool dispatcher without starting vehicle-only feature imports."""
  from openpilot.common import repo_update
  monkeypatch.setattr(repo_update, "LOCK_PATH", str(tmp_path / "repo.lock"))
  _, _, device = checkout(tmp_path)
  server_dir = Path(__file__).parents[1]
  base = "openpilot.selfdrive.carrot.server.features"
  for name, directory in [(base, server_dir / "features"), (base + ".tools", server_dir / "features/tools")]:
    package = types.ModuleType(name)
    package.__path__ = [str(directory)]
    monkeypatch.setitem(sys.modules, name, package)
  hardware = types.ModuleType("openpilot.system.hardware")
  hardware.HARDWARE = types.SimpleNamespace(get_device_type=lambda: "tici")
  monkeypatch.setitem(sys.modules, hardware.__name__, hardware)
  loaded = {}
  for name in ("jobs", "actions", "dispatcher"):
    module_name = f"{base}.tools.{name}"
    spec = importlib.util.spec_from_file_location(module_name, server_dir / f"features/tools/{name}.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)
    loaded[name] = module
  dispatcher = loaded["dispatcher"]
  monkeypatch.setattr(dispatcher.jobs, "persist_changed", lambda: None)
  monkeypatch.setattr(dispatcher, "write_git_pull_time", lambda: None)
  monkeypatch.setattr(dispatcher, "clear_recovered_git_ref_error", lambda: None)
  real_run = subprocess.run
  commands = []

  def run(argv, **kwargs):
    if kwargs.get("cwd") == "/data/openpilot":
      kwargs["cwd"] = str(device)
      commands.append(argv)
    return real_run(argv, **kwargs)

  async def capture(argv, *, cwd, **kwargs):
    result = run(argv, cwd=cwd, timeout=kwargs["timeout"], capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr

  async def stream(job, argv, *, cwd, **kwargs):
    rc, out = await capture(argv, cwd=cwd, **kwargs)
    dispatcher.jobs.append(job, out)
    return rc

  monkeypatch.setattr(subprocess, "run", run)
  monkeypatch.setattr(dispatcher.jobs, "capture_exec", capture)
  monkeypatch.setattr(dispatcher.jobs, "stream_exec", stream)
  return dispatcher, device, commands


@pytest.mark.parametrize('api', ['job', 'sync'])
@pytest.mark.parametrize('action', ['reboot', 'reset_calib', 'rebuild_all'])
def test_web_reboots_use_chime_helper(web_dispatcher, monkeypatch, api, action):
  dispatcher, _, _ = web_dispatcher
  calls = []
  real_popen = subprocess.Popen

  def popen(argv, **kwargs):
    if argv[0] == 'bash':
      calls.append(('command', argv))
      return None
    return real_popen(argv, **kwargs)

  monkeypatch.setattr(dispatcher, 'spawn_reboot', lambda **kw: calls.append(('reboot', kw)))
  monkeypatch.setattr(dispatcher, 'request_full_rebuild', lambda: calls.append(('request', None)))
  monkeypatch.setattr(dispatcher.subprocess, 'Popen', popen)
  monkeypatch.setattr(dispatcher.os, 'remove', lambda path: None)

  async def no_sleep(delay):
    pass

  monkeypatch.setattr(dispatcher.asyncio, 'sleep', no_sleep)
  result = dispatch(dispatcher, api, action)
  assert result['ok']
  delay = {'delay': 1.0} if action in ('reset_calib', 'rebuild_all') and api == 'sync' else {}
  # Rebuild All never runs SCons from the web server; it leaves a request for
  # the launcher and reboots.
  assert calls == ([('request', None)] if action == 'rebuild_all' else []) + [('reboot', delay)]


@pytest.mark.parametrize('api', ['job', 'sync'])
def test_rebuild_all_does_not_reboot_without_request(web_dispatcher, monkeypatch, api):
  dispatcher, _, _ = web_dispatcher
  calls = []

  def fail():
    raise OSError('read-only file system')

  monkeypatch.setattr(dispatcher, 'spawn_reboot', lambda **kw: calls.append(('reboot', kw)))
  monkeypatch.setattr(dispatcher, 'request_full_rebuild', fail)
  result = dispatch(dispatcher, api, 'rebuild_all')
  assert not result['ok'] and 'read-only file system' in result['error']
  assert calls == []


def dispatch(dispatcher, api, action, **payload):
  if api == "job":
    job = {"id": "git-repair-test", "action": action, "payload": payload}
    asyncio.run(dispatcher.run_tool_job(job))
    return job["result"]
  response = asyncio.run(dispatcher.dispatch_sync(None, {"action": action, **payload}))
  return json.loads(response.text)


@pytest.mark.parametrize("api", ["job", "sync"])
def test_manual_pull_recovers_orphaned_index_lock(web_dispatcher, api, monkeypatch):
  from openpilot.common import repo_update
  dispatcher, device, _ = web_dispatcher
  lock = device / ".git/index.lock"
  lock.write_bytes(b"interrupted Git operation")
  monkeypatch.setattr(repo_update, "STALE_INDEX_SECONDS", -1)
  monkeypatch.setattr(repo_update, "git_process_running", lambda: False)
  result = dispatch(dispatcher, api, "git_pull")
  assert result["ok"], result
  assert not lock.exists()


@pytest.mark.parametrize("api", ["job", "sync"])
def test_manual_git_waits_while_build_owns_checkout(web_dispatcher, api):
  from openpilot.common.repo_update import repo_lock
  dispatcher, _, commands = web_dispatcher
  with repo_lock():
    result = dispatch(dispatcher, api, "git_pull")
  assert not result["ok"]
  assert result["error_code"] == "GIT_BUSY"
  assert commands == []


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("mode", ["hard", "mixed", "soft"])
def test_web_reset_repairs_migration_before_requested_reset(web_dispatcher, api, mode):
  dispatcher, device, commands = web_dispatcher
  git(device, "config", "--replace-all", "remote.origin.fetch",
      "+refs/heads/release-tizi-staging:refs/remotes/origin/release-tizi-staging")
  git(device, "config", "branch.carrot-wip.merge", "refs/heads/release-tizi-staging")
  (device / "version.txt").write_text("user change\n")

  result = dispatch(dispatcher, api, "git_reset", mode=mode, target="HEAD")

  assert result["ok"], result
  assert git(device, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/carrot-wip"
  fetch = ["git", "fetch", "--prune", "--no-recurse-submodules", "origin", "+refs/heads/carrot-wip:refs/remotes/origin/carrot-wip"]
  assert commands.index(fetch) < commands.index(["git", "reset", f"--{mode}", "HEAD"])
  assert (device / "version.txt").read_text() == ("old\n" if mode == "hard" else "user change\n")


@pytest.mark.parametrize("api", ["job", "sync"])
def test_web_pull_repairs_config_and_updates_current_branch(web_dispatcher, api):
  dispatcher, device, _ = web_dispatcher
  git(device, "config", "--replace-all", "remote.origin.fetch",
      "+refs/heads/release-tizi-staging:refs/remotes/origin/release-tizi-staging")
  result = dispatch(dispatcher, api, "git_pull")
  assert result["ok"], result
  assert (device / "version.txt").read_text() == "new\n"
  assert git(device, "branch", "--show-current") == "carrot-wip"


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_reset", "git_pull"])
def test_web_repair_failure_does_not_reset_or_pull(web_dispatcher, api, action):
  dispatcher, device, commands = web_dispatcher
  git(device, "remote", "set-url", "origin", str(device / "missing.git"))
  (device / "version.txt").write_text("keep my changes\n")
  result = dispatch(dispatcher, api, action, mode="hard", target="HEAD")
  assert not result["ok"], result
  assert not any(cmd[:2] in (["git", "reset"], ["git", "pull"]) for cmd in commands)
  assert (device / "version.txt").read_text() == "keep my changes\n"


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_remote_set", "git_remote_add"])
def test_web_remote_change_removes_inherited_fetch_ref(web_dispatcher, api, action):
  dispatcher, device, _ = web_dispatcher
  url = git(device, "remote", "get-url", "origin")
  git(device, "config", "--replace-all", "remote.origin.fetch",
      "+refs/heads/release-tizi-staging:refs/remotes/origin/release-tizi-staging")
  result = dispatch(dispatcher, api, action, name="origin", url=url)
  assert result["ok"], result
  git(device, "fetch", "origin")


def add_other_model(device):
  seed = device.parent / "seed"
  remote = device.parent / "origin.git"
  git(seed, "checkout", "-b", "carrot-other", "HEAD~1")
  (seed / "other-model.txt").write_text("other model only\n")
  git(seed, "add", "other-model.txt")
  git(seed, "commit", "-qm", "other model")
  git(seed, "push", str(remote), "carrot-other")
  git(device, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
  return git(seed, "rev-parse", "carrot-wip")


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("duplicate_tracking", [False, True])
def test_pull_applies_only_selected_model_despite_multiple_fetch_heads(web_dispatcher, monkeypatch, api, duplicate_tracking):
  dispatcher, device, commands = web_dispatcher
  expected = add_other_model(device)
  if duplicate_tracking:
    git(device, "config", "--add", "branch.carrot-wip.merge", "refs/heads/carrot-other")
    failed = git(device, "pull", "--ff-only", check=False)
    assert failed.returncode != 0
    assert "Cannot fast-forward to multiple branches" in failed.stderr

  def prepare(repo):
    result = prepare_git_pull(repo)
    # Reproduce an unrelated fetch changing FETCH_HEAD after target selection.
    git(device, "fetch", "origin", "carrot-wip", "carrot-other")
    assert len((device / ".git/FETCH_HEAD").read_text().splitlines()) == 2
    return result

  monkeypatch.setattr(dispatcher, "prepare_git_pull", prepare)
  result = dispatch(dispatcher, api, "git_pull")
  assert result["ok"], result
  assert git(device, "rev-parse", "HEAD") == expected
  assert git(device, "branch", "--show-current") == "carrot-wip"
  assert git(device, "config", "--get-all", "branch.carrot-wip.merge") == "refs/heads/carrot-wip"
  assert not (device / "other-model.txt").exists()
  assert ["git", "merge", "--ff-only", expected] in commands


def test_ambiguous_tracking_without_exact_branch_does_not_guess_model(tmp_path):
  _, _, device = checkout(tmp_path)
  add_other_model(device)
  git(device, "branch", "-m", "unknown-model")
  git(device, "config", "--add", "branch.unknown-model.merge", "refs/heads/carrot-other")
  config = (device / ".git/config").read_bytes()
  before = git(device, "rev-parse", "HEAD")
  rc, output, target = prepare_git_pull(str(device))
  assert rc != 0 and not target, output
  assert (device / ".git/config").read_bytes() == config
  assert git(device, "rev-parse", "HEAD") == before


def test_auto_update_repairs_tracking_and_ignores_unrelated_fetch(web_dispatcher, monkeypatch):
  from openpilot.selfdrive.carrot.server.services import auto_update, git_status

  _, device, commands = web_dispatcher
  expected = add_other_model(device)
  git(device, "config", "--add", "branch.carrot-wip.merge", "refs/heads/carrot-other")
  events = []

  async def run_git(args, timeout=10):  # noqa: ASYNC109 -- matches the production Git adapter
    proc = await asyncio.to_thread(subprocess.run, ["git", *args], cwd="/data/openpilot", capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout + proc.stderr).strip()

  def prepare(repo):
    result = prepare_git_pull(repo)
    git(device, "fetch", "origin", "carrot-wip", "carrot-other")
    return result

  monkeypatch.setattr(git_status, "_git", run_git)
  monkeypatch.setattr(auto_update, "_git", run_git)
  monkeypatch.setattr(auto_update, "get_git_status", git_status._read_status)
  monkeypatch.setattr(auto_update, "prepare_git_pull", prepare)
  monkeypatch.setattr(auto_update, "read_auto_update_state", dict)
  monkeypatch.setattr(auto_update, "write_auto_update_event", lambda status, **fields: events.append(status) or {"status": status})
  monkeypatch.setattr(auto_update, "_set_auto_update_alert", lambda *args: None)
  monkeypatch.setattr(auto_update, "write_git_pull_time", lambda: None)
  monkeypatch.setattr(auto_update, "_last_pull_at", float("-inf"))
  assert asyncio.run(auto_update._attempt_update(types.SimpleNamespace(ready=lambda: True))) == (True, True, expected)
  assert events == ["pulling", "updated"]
  assert git(device, "rev-parse", "HEAD") == expected
  assert not (device / "other-model.txt").exists()
  assert ["git", "merge", "--ff-only", expected] in commands


def test_recovery_pull_uses_same_selected_branch_repair(tmp_path, monkeypatch):
  from openpilot.selfdrive.carrot.server.services import git_config
  _, _, device = checkout(tmp_path)
  expected = add_other_model(device)
  git(device, "config", "--add", "branch.carrot-wip.merge", "refs/heads/carrot-other")
  monkeypatch.chdir(device)
  assert git_config.main() == 0
  assert git(device, "rev-parse", "HEAD") == expected
  assert not (device / "other-model.txt").exists()


def test_duplicate_tracking_preserves_valid_renamed_branch_and_remote(tmp_path):
  _, _, device = checkout(tmp_path)
  git(device, "branch", "-m", "my-local-branch")
  git(device, "remote", "rename", "origin", "my-fork")
  git(device, "config", "--add", "branch.my-local-branch.merge", "refs/heads/carrot-wip")
  rc, output, target = prepare_git_pull(str(device))
  assert rc == 0, output
  assert target == git(device, "rev-parse", "refs/remotes/my-fork/carrot-wip")
  assert git(device, "config", "--get-all", "branch.my-local-branch.merge") == "refs/heads/carrot-wip"
  assert git(device, "branch", "--show-current") == "my-local-branch"


def test_duplicate_tracking_is_not_repaired_before_successful_fetch(tmp_path, monkeypatch):
  _, _, device = checkout(tmp_path)
  add_other_model(device)
  git(device, "config", "--add", "branch.carrot-wip.merge", "refs/heads/carrot-other")
  before = (device / ".git/config").read_bytes()
  original = subprocess.run

  def fail_fetch(args, **kwargs):
    if args[:2] == ["git", "fetch"]:
      return subprocess.CompletedProcess(args, 1, "", "offline")
    return original(args, **kwargs)

  monkeypatch.setattr(subprocess, "run", fail_fetch)
  rc, output, target = prepare_git_pull(str(device))
  assert rc != 0 and not target, output
  assert (device / ".git/config").read_bytes() == before


@pytest.mark.parametrize("api", ["job", "sync"])
def test_pull_refuses_divergence_without_merging_other_history(web_dispatcher, api):
  dispatcher, device, _ = web_dispatcher
  git(device, "config", "user.name", "Local change")
  git(device, "config", "user.email", "test@example.invalid")
  (device / "local.txt").write_text("local commit\n")
  git(device, "add", "local.txt")
  git(device, "commit", "-qm", "local commit")
  before = git(device, "rev-parse", "HEAD")
  result = dispatch(dispatcher, api, "git_pull")
  assert not result["ok"], result
  assert git(device, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("collector", ["", "https://collector.invalid"])
def test_server_tmux_log_needs_an_opt_in_collector(web_dispatcher, monkeypatch, api, collector):
  dispatcher, _, _ = web_dispatcher
  writes = []

  class RecordingParams:
    def put_nonblocking(self, key, value):
      writes.append((key, value))

  monkeypatch.setattr(dispatcher, "Params", RecordingParams)
  monkeypatch.setenv("ONIQPILOT_COLLECTOR_URL", collector)
  result = dispatch(dispatcher, api, "server_tmux_log")
  if collector:
    assert result["ok"], result
    assert writes == [("CarrotException", "tmux_send")]
  else:
    assert not result["ok"]
    assert result["error_code"] == "UPLOAD_NOT_CONFIGURED"
    assert result["error"] == dispatcher.optional_endpoints.UPLOAD_NOT_CONFIGURED
    assert writes == []


def reset_fetch_command(commands, url):
  matches = []
  for command in commands:
    args = command[1:]
    while args[:1] == ["-c"]:
      args = args[2:]
    if args[:5] == ["fetch", "--no-tags", "--no-write-fetch-head", "--refmap=", "origin"]:
      matches.append(command)
  assert len(matches) == 1, commands
  command, = matches
  if "-c" in command:
    assert f"remote.origin.url={url}" in command
  assert re.fullmatch(r"\+refs/heads/release:refs/oniqpilot-tmp/[0-9a-f]{32}", command[-1])
  return command


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_fetches_only_release_from_the_release_repository(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  assert dispatcher.RESET_REPO_URL == "https://github.com/oniqpilot/openpilot.git"
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())

  fetched = dispatch(dispatcher, api, "git_reset_repo_fetch")
  assert fetched["ok"] and fetched["branches"] == ["release"]
  assert git(device, "remote", "get-url", "origin") == remote.as_uri()
  assert git(device, "config", "--get-all", "remote.origin.fetch") == "+refs/heads/release:refs/remotes/origin/release"
  target_fetch = reset_fetch_command(commands, remote.as_uri())
  configure = ["git", "config", "--local", "--replace-all", "remote.origin.url", remote.as_uri()]
  temp_ref = target_fetch[-1].split(":", 1)[1]
  publish_ref = ["git", "update-ref", "--no-deref", "refs/remotes/origin/release", temp_ref]
  assert commands.index(target_fetch) < commands.index(configure) < commands.index(publish_ref)
  assert ["git", "update-ref", "-d", temp_ref] in commands
  assert git(device, "for-each-ref", "--format=%(refname)", "refs/oniqpilot-tmp/") == ""

  git(device, "branch", "release")
  git(device, "config", "branch.release.remote", "origin")
  git(device, "config", "branch.release.merge", "refs/heads/carrot-wip")
  (device / "version.txt").write_text("local change")
  (device / "discard.txt").write_text("untracked")
  result = dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")
  assert result["ok"], result
  assert git(device, "branch", "--show-current") == "release"
  assert git(device, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/release"
  assert git(device, "rev-parse", "HEAD") == git(remote, "rev-parse", "release")
  assert not (device / "discard.txt").exists()
  reset = next(command for command in commands if command[:3] == ["git", "reset", "--hard"])
  assert reset[3].startswith("refs/oniqpilot-tmp/")
  assert reset[3] != temp_ref
  assert git(device, "for-each-ref", "--format=%(refname)", "refs/oniqpilot-tmp/") == ""


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_rejects_a_different_branch_or_unprepared_origin(web_dispatcher, api):
  dispatcher, device, commands = web_dispatcher
  before = git(device, "rev-parse", "HEAD")
  assert not dispatch(dispatcher, api, "git_reset_repo_checkout", branch="other")["ok"]
  assert not dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")["ok"]
  assert git(device, "rev-parse", "HEAD") == before
  assert not any(command[:2] in (["git", "reset"], ["git", "clean"], ["git", "checkout"]) for command in commands)


def test_recovery_repository_reset_targets_release_and_stops_if_remote_setup_fails():
  from openpilot.selfdrive.carrot.recovery import server as recovery

  assert recovery._git_command("git_reset_repo", {"branch": "other"}) is None
  command = recovery._git_command("git_reset_repo", {"branch": "release"})
  assert "git remote set-url origin https://github.com/oniqpilot/openpilot.git && " in command
  assert "git remote set-branches origin release && " in command
  assert "git fetch --no-tags --force origin +refs/heads/release:refs/remotes/origin/release && " in command
  assert "git checkout -f -B release origin/release" in command
  assert "git reset --hard origin/release && git clean -xfd" in command


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_does_not_trust_a_stale_release_ref_after_a_failed_fetch(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  before = git(device, "rev-parse", "HEAD")
  git(device, "update-ref", "refs/remotes/origin/release", before)
  git(device, "pack-refs", "--all")
  (device / "version.txt").write_text("keep local edits")
  (device / "untracked.txt").write_text("keep untracked file")
  missing = (device.parent / "unavailable-origin.git").as_uri()
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", missing)

  assert not dispatch(dispatcher, api, "git_reset_repo_fetch")["ok"]
  assert git(device, "remote", "get-url", "origin") != missing
  assert git(device, "rev-parse", "origin/release") == before
  git(device, "remote", "set-url", "origin", missing)
  commands.clear()

  result = dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")
  assert not result["ok"]
  reset_fetch_command(commands, missing)
  assert not any(command[:2] in (["git", "reset"], ["git", "clean"], ["git", "checkout"]) for command in commands)
  assert git(device, "rev-parse", "HEAD") == before
  assert (device / "version.txt").read_text() == "keep local edits"
  assert (device / "untracked.txt").read_text() == "keep untracked file"


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_repairs_nonmatching_fetch_mapping_before_checkout(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())
  git(device, "config", "--replace-all", "remote.origin.fetch",
      "+refs/heads/carrot-wip:refs/remotes/origin/carrot-wip")
  (device / "version.txt").write_text("local edits")
  (device / "untracked.txt").write_text("untracked")

  result = dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")

  assert result["ok"], result
  assert git(device, "config", "--get-all", "remote.origin.fetch") == "+refs/heads/release:refs/remotes/origin/release"
  assert git(device, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/release"
  assert git(device, "rev-parse", "HEAD") == git(remote, "rev-parse", "release")
  repair = ["git", "remote", "set-branches", "origin", "release"]
  fetch = reset_fetch_command(commands, remote.as_uri())
  checkout_command = ["git", "checkout", "-f", "-B", "release", fetch[-1].split(":", 1)[1]]
  assert commands.index(fetch) < commands.index(repair) < commands.index(checkout_command)


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_preserves_worktree_when_fetch_mapping_repair_fails(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())
  git(device, "config", "--replace-all", "remote.origin.fetch",
      "+refs/heads/carrot-wip:refs/remotes/origin/carrot-wip")
  (device / "version.txt").write_text("keep local edits")
  (device / "untracked.txt").write_text("keep untracked")
  before = git(device, "rev-parse", "HEAD")
  before_status = git(device, "status", "--porcelain")
  config_lock = device / ".git/config.lock"
  config_lock.write_bytes(b"another configuration writer")
  commands.clear()

  result = dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")

  assert not result["ok"]
  assert "failed to configure release tracking" in result["error"]
  assert ["git", "remote", "set-branches", "origin", "release"] in commands
  assert not any(command[:2] in (["git", "reset"], ["git", "clean"], ["git", "checkout"]) for command in commands)
  assert git(device, "rev-parse", "HEAD") == before
  assert git(device, "status", "--porcelain") == before_status
  assert (device / "version.txt").read_text() == "keep local edits"
  assert (device / "untracked.txt").read_text() == "keep untracked"
  assert config_lock.read_bytes() == b"another configuration writer"


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_reset_repo_fetch", "git_reset_repo_checkout"])
def test_repository_reset_preserves_fetch_mapping_and_upstream_when_offline(web_dispatcher, monkeypatch, api, action):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())
  original_mapping = "+refs/heads/carrot-wip:refs/remotes/origin/carrot-wip"
  git(device, "config", "--replace-all", "remote.origin.fetch", original_mapping)
  (device / "version.txt").write_text("keep local edits")
  (device / "untracked.txt").write_text("keep untracked")
  before_head = git(device, "rev-parse", "HEAD")
  before_upstream = git(device, "rev-parse", "--abbrev-ref", "@{upstream}")
  before_config = (device / ".git/config").read_bytes()
  before_status = git(device, "status", "--porcelain")
  remote.rename(remote.with_name("offline-origin.git"))
  commands.clear()

  result = dispatch(dispatcher, api, action, branch="release")

  assert not result["ok"], result
  reset_fetch_command(commands, remote.as_uri())
  assert ["git", "remote", "set-branches", "origin", "release"] not in commands
  assert not any(command[:2] in (["git", "reset"], ["git", "clean"], ["git", "checkout"]) for command in commands)
  assert git(device, "config", "--get-all", "remote.origin.fetch") == original_mapping
  assert git(device, "rev-parse", "--abbrev-ref", "@{upstream}") == before_upstream
  assert (device / ".git/config").read_bytes() == before_config
  assert git(device, "rev-parse", "HEAD") == before_head
  assert git(device, "status", "--porcelain") == before_status
  assert (device / "version.txt").read_text() == "keep local edits"
  assert (device / "untracked.txt").read_text() == "keep untracked"


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_reset_repo_fetch", "git_reset_repo_checkout"])
def test_repository_reset_temp_ref_isolates_custom_mapping_and_locked_config(web_dispatcher, monkeypatch, api, action):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())
  before_head = git(device, "rev-parse", "HEAD")
  git(device, "branch", "release-copy")
  git(device, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/release:refs/heads/release-copy")
  git(device, "update-ref", "refs/remotes/origin/release", before_head)
  before_refs = git(device, "show-ref")
  before_config = (device / ".git/config").read_bytes()
  (device / "version.txt").write_text("keep local edits")
  (device / "untracked.txt").write_text("keep untracked")
  before_status = git(device, "status", "--porcelain")
  config_lock = device / ".git/config.lock"
  config_lock.write_bytes(b"another configuration writer")
  commands.clear()

  result = dispatch(dispatcher, api, action, branch="release")

  assert not result["ok"], result
  fetched = reset_fetch_command(commands, remote.as_uri())
  temp_ref = fetched[-1].split(":", 1)[1]
  assert ["git", "update-ref", "-d", temp_ref] in commands
  assert not any(command[:2] in (["git", "reset"], ["git", "clean"], ["git", "checkout"]) for command in commands)
  assert git(device, "show-ref") == before_refs
  assert (device / ".git/config").read_bytes() == before_config
  assert config_lock.read_bytes() == b"another configuration writer"
  assert git(device, "status", "--porcelain") == before_status
  assert (device / "version.txt").read_text() == "keep local edits"
  assert (device / "untracked.txt").read_text() == "keep untracked"
  assert git(device, "for-each-ref", "--format=%(refname)", "refs/oniqpilot-tmp/") == ""


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_reset_repo_fetch", "git_reset_repo_checkout"])
def test_repository_reset_uses_its_own_ref_when_another_fetch_replaces_fetch_head(web_dispatcher, monkeypatch, api, action):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  target = git(remote, "rev-parse", "release")
  old_head = git(device, "rev-parse", "HEAD")
  git(remote, "branch", "concurrent-fetch", old_head)
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())
  (device / ".git/FETCH_HEAD").write_text("existing fetch result")
  run = subprocess.run
  overwritten = []

  def after_fetch(argv):
    if "--no-write-fetch-head" in argv and "--refmap=" in argv:
      assert (device / ".git/FETCH_HEAD").read_text() == "existing fetch result"
      git(device, "fetch", "--no-tags", remote.as_uri(), "refs/heads/concurrent-fetch")
      overwritten.append(git(device, "rev-parse", "FETCH_HEAD"))

  def concurrent_fetch(argv, **kwargs):
    result = run(argv, **kwargs)
    after_fetch(argv)
    return result

  stream = dispatcher.jobs.stream_exec

  async def concurrent_stream(job, argv, **kwargs):
    result = await stream(job, argv, **kwargs)
    after_fetch(argv)
    return result

  if api == "job":
    monkeypatch.setattr(dispatcher.jobs, "stream_exec", concurrent_stream)
  else:
    monkeypatch.setattr(subprocess, "run", concurrent_fetch)
  result = dispatch(dispatcher, api, action, branch="release")

  assert result["ok"], result
  assert overwritten == [old_head]
  assert git(device, "rev-parse", "FETCH_HEAD") == old_head
  assert git(device, "rev-parse", "origin/release") == target
  if action == "git_reset_repo_checkout":
    assert git(device, "rev-parse", "HEAD") == target
  else:
    assert git(device, "rev-parse", "HEAD") == old_head
  fetched = reset_fetch_command(commands, remote.as_uri())
  temp_ref = fetched[-1].split(":", 1)[1]
  configure = (["git", "config", "--local", "--replace-all", "remote.origin.fetch",
                "+refs/heads/release:refs/remotes/origin/release"] if action == "git_reset_repo_fetch"
               else ["git", "remote", "set-branches", "origin", "release"])
  publish = ["git", "update-ref", "--no-deref", "refs/remotes/origin/release", temp_ref]
  assert commands.index(configure) < commands.index(publish)
  assert ["git", "update-ref", "-d", temp_ref] in commands
  assert git(device, "for-each-ref", "--format=%(refname)", "refs/oniqpilot-tmp/") == ""


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_reset_repo_fetch", "git_reset_repo_checkout"])
@pytest.mark.parametrize("target_exists", [False, True], ids=["dangling", "existing"])
def test_repository_reset_replaces_symbolic_tracking_ref_without_touching_its_target(web_dispatcher, monkeypatch, api, action, target_exists):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())
  before = git(device, "rev-parse", "HEAD")
  if target_exists:
    git(device, "branch", "release-copy")
  git(device, "symbolic-ref", "refs/remotes/origin/release", "refs/heads/release-copy")

  result = dispatch(dispatcher, api, action, branch="release")

  assert result["ok"], result
  assert git(device, "symbolic-ref", "-q", "refs/remotes/origin/release", check=False).returncode == 1
  assert git(device, "rev-parse", "origin/release") == git(remote, "rev-parse", "release")
  target = git(device, "rev-parse", "--verify", "refs/heads/release-copy", check=False)
  assert target.stdout.strip() == before if target_exists else target.returncode != 0
  delete = ["git", "update-ref", "-d", "--no-deref", "refs/remotes/origin/release"]
  assert delete in commands
  published = next(command for command in commands if command[:4] == ["git", "update-ref", "--no-deref", "refs/remotes/origin/release"])
  assert commands.index(delete) < commands.index(published)


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_fetch_rejects_a_rewritten_canonical_url(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  canonical = dispatcher.RESET_REPO_URL
  git(device, "remote", "set-url", "origin", (device.parent / "local-fork.git").as_uri())
  git(device, "config", f"url.{remote.as_uri()}.insteadOf", canonical)
  git(device, "config", f"url.{(device.parent / 'wrong-remote.git').as_uri()}.insteadOf", remote.as_uri())

  before_config = (device / ".git/config").read_bytes()
  before_refs = git(device, "show-ref")
  result = dispatch(dispatcher, api, "git_reset_repo_fetch")

  assert not result["ok"], result
  assert result["error"] == "release repository URL is overridden"
  assert (device / ".git/config").read_bytes() == before_config
  assert git(device, "show-ref") == before_refs
  assert git(device, "for-each-ref", "--format=%(refname)", "refs/oniqpilot-tmp/") == ""
  assert not any("--no-write-fetch-head" in command for command in commands)


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_reset_repo_fetch", "git_reset_repo_checkout"])
def test_repository_reset_preserves_named_origin_proxy(web_dispatcher, monkeypatch, api, action):
  from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
  import threading

  dispatcher, device, commands = web_dispatcher
  requests = []

  class Proxy(BaseHTTPRequestHandler):
    def log_message(self, _format, *args):
      pass

    def do_GET(self):
      requests.append(self.path)
      self.send_error(502, "local proxy regression")

  proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
  worker = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
  worker.start()
  canonical = "http://release-proxy-test.invalid/openpilot.git"
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", canonical)
  git(device, "remote", "set-url", "origin", canonical)
  git(device, "config", "remote.origin.proxy", f"http://127.0.0.1:{proxy.server_port}")
  for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NO_PROXY", "no_proxy"):
    monkeypatch.delenv(name, raising=False)
  monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
  before = (device / ".git/config").read_bytes()
  try:
    result = dispatch(dispatcher, api, action, branch="release")
    assert not result["ok"]
    assert requests == [canonical + "/info/refs?service=git-upload-pack"]
    assert (device / ".git/config").read_bytes() == before
    reset_fetch_command(commands, canonical)
  finally:
    proxy.shutdown()
    proxy.server_close()
    worker.join(1)
  assert not worker.is_alive()


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_rejects_multiple_origin_urls_before_fetch(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", remote.as_uri())
  git(device, "config", "--replace-all", "remote.origin.url", (device.parent / "wrong.git").as_uri())
  git(device, "config", "--add", "remote.origin.url", remote.as_uri())
  result = dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")
  assert not result["ok"]
  assert not any("--no-write-fetch-head" in command for command in commands)


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("existing_origin", [False, True], ids=["no-origin", "fork-origin"])
def test_repository_reset_fetch_uses_canonical_url_override_before_reconfiguring_origin(web_dispatcher, monkeypatch, api, existing_origin):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  canonical = remote.as_uri()
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", canonical)
  if existing_origin:
    git(device, "remote", "set-url", "origin", (device.parent / "legacy-offline.git").as_uri())
  else:
    git(device, "remote", "remove", "origin")

  result = dispatch(dispatcher, api, "git_reset_repo_fetch")

  assert result["ok"], (result, commands)
  command = reset_fetch_command(commands, canonical)
  assert command[:5] == ["git", "-c", "remote.origin.url=", "-c", f"remote.origin.url={canonical}"]
  assert git(device, "config", "--get-all", "remote.origin.url") == canonical
  assert git(device, "rev-parse", "origin/release") == git(remote, "rev-parse", "release")

@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_checkout_rejects_canonical_url_rewritten_to_a_mirror(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  canonical = dispatcher.RESET_REPO_URL
  git(device, "config", "--replace-all", "remote.origin.url", canonical)
  git(device, "config", f"url.{remote.as_uri()}.insteadOf", canonical)
  assert git(device, "config", "--get-all", "remote.origin.url") == canonical
  assert git(device, "remote", "get-url", "origin") == remote.as_uri()
  (device / "version.txt").write_text("keep local edits")
  (device / "untracked.txt").write_text("keep untracked")
  before_config = (device / ".git/config").read_bytes()
  before_refs = git(device, "show-ref")
  before_status = git(device, "status", "--porcelain")
  commands.clear()

  result = dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")

  assert not result["ok"], result
  assert ["git", "config", "--local", "--null", "--get-all", "remote.origin.url"] in commands
  assert ["git", "remote", "get-url", "origin"] in commands
  assert not any("--no-write-fetch-head" in command for command in commands)
  assert (device / ".git/config").read_bytes() == before_config
  assert git(device, "show-ref") == before_refs
  assert git(device, "status", "--porcelain") == before_status


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_fetch_replaces_all_origin_urls_before_checkout(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  canonical = remote.as_uri()
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", canonical)
  git(device, "config", "--replace-all", "remote.origin.url", (device.parent / "legacy-offline.git").as_uri())
  git(device, "config", "--add", "remote.origin.url", (device.parent / "second-offline.git").as_uri())
  git(device, "config", "remote.origin.proxy", "http://retained-proxy.invalid")
  before_head = git(device, "rev-parse", "HEAD")

  fetched = dispatch(dispatcher, api, "git_reset_repo_fetch")

  assert fetched["ok"], fetched
  assert git(device, "config", "--get-all", "remote.origin.url").splitlines() == [canonical]
  assert git(device, "remote", "get-url", "origin") == canonical
  assert git(device, "config", "--get", "remote.origin.proxy") == "http://retained-proxy.invalid"
  assert git(device, "rev-parse", "HEAD") == before_head
  assert dispatch(dispatcher, api, "git_reset_repo_checkout", branch="release")["ok"]
  assert git(device, "rev-parse", "HEAD") == git(remote, "rev-parse", "release")


@pytest.mark.parametrize("api", ["job", "sync"])
@pytest.mark.parametrize("action", ["git_reset_repo_fetch", "git_reset_repo_checkout"])
@pytest.mark.parametrize("config_source", ["environment", "include", "empty-environment"])
def test_repository_reset_rejects_an_additional_inherited_origin_url(web_dispatcher, monkeypatch, api, action, config_source):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  canonical = remote.as_uri()
  extra = "" if config_source == "empty-environment" else (device.parent / "untrusted.git").as_uri()
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", canonical)
  original_url = (device.parent / "local-fork.git").as_uri() if action == "git_reset_repo_fetch" else canonical
  git(device, "config", "--local", "--replace-all", "remote.origin.url", original_url)
  if config_source in ("environment", "empty-environment"):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "remote.origin.url")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", extra)
  else:
    included = device.parent / "included.gitconfig"
    included.write_text(f'[remote "origin"]\n\turl = {extra}\n')
    git(device, "config", "--local", "include.path", str(included))
  assert git(device, "config", "--local", "--get-all", "remote.origin.url") == original_url
  assert git(device, "config", "--null", "--get-all", "remote.origin.url") == f"{original_url}\0{extra}\0"
  if extra:
    assert git(device, "remote", "get-url", "origin") == original_url
  git(device, "remote", "add", "keep-remote", remote.as_uri())
  (device / "version.txt").write_text("keep local edits")
  (device / "untracked.txt").write_text("keep untracked")
  before_refs = git(device, "show-ref")
  before_config = (device / ".git/config").read_bytes()
  before_status = git(device, "status", "--porcelain")
  commands.clear()

  result = dispatch(dispatcher, api, action, branch="release")

  assert not result["ok"], result
  expected_checks = dispatcher._reset_origin_prepare_commands() if action == "git_reset_repo_fetch" else dispatcher.RESET_ORIGIN_CHECKS
  for command in expected_checks:
    assert list(command) in commands
  assert not any("--no-write-fetch-head" in command for command in commands)
  assert ["git", "config", "--local", "--replace-all", "remote.origin.url", canonical] not in commands
  assert git(device, "config", "--local", "--get-all", "remote.origin.url") == original_url
  assert (device / ".git/config").read_bytes() == before_config
  assert git(device, "show-ref") == before_refs
  assert git(device, "status", "--porcelain") == before_status
  assert git(device, "for-each-ref", "--format=%(refname)", "refs/oniqpilot-tmp/") == ""
  assert not any(command[:2] in (["git", "checkout"], ["git", "reset"], ["git", "clean"]) for command in commands)
  assert ["git", "remote", "remove", "keep-remote"] not in commands


@pytest.mark.parametrize("api", ["job", "sync"])
def test_repository_reset_refuses_an_origin_override_added_after_fetch(web_dispatcher, monkeypatch, api):
  dispatcher, device, commands = web_dispatcher
  remote = device.parent / "origin.git"
  git(remote, "branch", "release", "carrot-wip")
  canonical = remote.as_uri()
  fork_url = (device.parent / "local-fork.git").as_uri()
  monkeypatch.setattr(dispatcher, "RESET_REPO_URL", canonical)
  git(device, "config", "--local", "--replace-all", "remote.origin.url", fork_url)

  # The include has no URL at preflight. Another writer adds one after Git has fetched.
  included = device.parent / "included.gitconfig"
  included.write_text("# No remote override yet\n")
  git(device, "config", "--local", "include.path", str(included))
  tracking_ref = "refs/remotes/origin/release"
  original_tracking = git(device, "rev-parse", "HEAD")
  target = git(remote, "rev-parse", "release")
  assert original_tracking != target
  git(device, "update-ref", tracking_ref, original_tracking)
  before_config = (device / ".git/config").read_bytes()
  fetched_refs = []

  def add_override(argv, returncode):
    if returncode == 0 and "--no-write-fetch-head" in argv:
      temp_ref = argv[-1].split(":", 1)[1]
      assert git(device, "rev-parse", temp_ref) == target
      fetched_refs.append(temp_ref)
      included.write_text(f'[remote "origin"]\n\turl = {remote.as_uri()}\n')

  if api == "job":
    stream = dispatcher.jobs.stream_exec

    async def fetch_with_override(job, argv, **kwargs):
      rc = await stream(job, argv, **kwargs)
      add_override(argv, rc)
      return rc

    monkeypatch.setattr(dispatcher.jobs, "stream_exec", fetch_with_override)
  else:
    run = subprocess.run

    def fetch_with_override(argv, **kwargs):
      result = run(argv, **kwargs)
      add_override(argv, result.returncode)
      return result

    monkeypatch.setattr(subprocess, "run", fetch_with_override)

  result = dispatch(dispatcher, api, "git_reset_repo_fetch")

  assert not result["ok"]
  temp_ref, = fetched_refs
  assert git(device, "config", "--local", "--get-all", "remote.origin.url") == fork_url
  assert (device / ".git/config").read_bytes() == before_config
  assert git(device, "rev-parse", tracking_ref) == original_tracking
  assert not git(device, "for-each-ref", "--format=%(refname)", temp_ref)
  assert ["git", "config", "--local", "--replace-all", "remote.origin.url", canonical] not in commands
