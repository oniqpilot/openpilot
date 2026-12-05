import os
from pathlib import Path
import re
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]


def test_launch_timing_preserves_status_and_reports_latest_attempt(tmp_path):
  # Substitute procfs inputs and the log path so this also runs off-device.
  helper = (ROOT / 'scripts/launch_timing.sh').read_text()
  helper = (helper.replace('/tmp/launch_timing.log', './timing.log')
            .replace('/proc/sys/kernel/random/boot_id', './boot_id')
            .replace('/proc/uptime', './uptime'))
  (tmp_path / 'boot_id').write_text('current\n')
  (tmp_path / 'timing.log').write_text('# boot_id=previous\nold boot\n')
  probe = r'''
set -eu
flock() { test "$*" = "-w 0.1 8"; }
printf '10.23 0.00\n' > uptime
launch_timing_init
tick() { printf '%s 0.00\n' "$1" > uptime; }
failure() { tick 12.34; return 17; }
if ! launch_timed pre_swap failure; then
  test "$launch_timing_rc" = 17
else
  exit 1
fi
launch_timing_resume_pid=$$
launch_timing_init
again() { tick 12.85; }
launch_timed pre_swap again
launch_timing_finish 0
'''
  subprocess.run(['bash', '-c', helper + probe], cwd=tmp_path, check=True, timeout=5)
  log = tmp_path / 'timing.log'
  lines = log.read_text().splitlines()
  assert lines[0] == '# boot_id=current'
  assert 'old boot' not in lines
  assert sum('startup start' in line for line in lines) == 1
  assert 'startup_ms=2620 kernel_to_launcher_ms=10230 kernel_to_end_ms=12850 rc=0 attempt=current:10230:' in lines[-1]

  report = ROOT / 'scripts/launch_timing_report.sh'
  result = subprocess.run(['bash', str(report), str(log)], capture_output=True, text=True, check=True, timeout=5)
  assert [line.split() for line in result.stdout.splitlines()[1:]] == [
    ['kernel_to_launcher', '10.230', '0'], ['pre_swap', '2.620', '17'], ['startup', '2.620', '0'],
  ]


def test_boot_rotation_preserves_records_after_competing_launcher_reads_old_header(tmp_path):
  helper = (ROOT / 'scripts/launch_timing.sh').read_text()
  helper = (helper.replace('/tmp/launch_timing.log', './timing.log')
            .replace('/proc/sys/kernel/random/boot_id', './boot_id')
            .replace('/proc/uptime', './uptime'))
  (tmp_path / 'boot_id').write_text('current\n')
  (tmp_path / 'uptime').write_text('10.23 0.00\n')
  (tmp_path / 'timing.log').write_text('# boot_id=previous\nold boot\n')

  # At the second launcher's lock boundary, let a fresh Bash process complete
  # the first launch. Both observed the old header before acquiring the lock.
  probe = tmp_path / 'rotate.sh'
  probe.write_text(helper + r'''
set -eu
flock() {
  test "$*" = '-w 0.1 8' || return 1
  test "$header" = '# boot_id=previous' || return 1
  if [[ $role == second ]]; then
    bash "$0" first || return 1
    cp timing.log first-launch.log || return 1
  fi
}
role=$1
launch_timing_init
launch_timing_event "$role" start
launch_timing_event "$role" end
launch_timing_finish 0
''')
  subprocess.run(['bash', str(probe), 'second'], cwd=tmp_path, check=True, timeout=5)

  first = (tmp_path / 'first-launch.log').read_text().splitlines()
  log = (tmp_path / 'timing.log').read_text().splitlines()
  assert first[0] == '# boot_id=current'
  assert any(' first end rc=0 ' in row for row in first)
  assert log[:len(first)] == first
  assert any(' second end rc=0 ' in row for row in log[len(first):])
  assert sum('startup start' in row for row in log) == 2
  assert len({row.split()[-1] for row in log[1:]}) == 2


def test_report_isolates_interleaved_attempts_and_accepts_equals_in_filename(tmp_path):
  (tmp_path / 'timing=boot.log').write_text('''[launch-timing] 1000 startup start rc=0 attempt=boot:0:123
[launch-timing] 1010 repository_lock start rc=0 attempt=boot:0:123
[launch-timing] 1080 repository_lock end rc=0 attempt=boot:0:123
[launch-timing] 1200 startup start rc=0 attempt=boot:200:124
[launch-timing] 1210 repository_lock start rc=0 attempt=boot:200:124
[launch-timing] 1300 startup end rc=17 attempt=boot:0:123
[launch-timing] 1320 repository_lock end rc=0 attempt=boot:200:124
[launch-timing] 1500 startup end rc=0 attempt=boot:200:124
''')
  result = subprocess.run(['bash', str(ROOT / 'scripts/launch_timing_report.sh'), 'timing=boot.log'],
                          cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=5)
  assert [line.split() for line in result.stdout.splitlines()[1:]] == [
    ['startup', '0.300', '0'], ['repository_lock', '0.110', '0'],
  ]


def test_unwritable_log_does_not_change_command_status(tmp_path):
  helper = (ROOT / 'scripts/launch_timing.sh').read_text()
  probe = '''
set -u
launch_timing_now() { launch_timing_ms=10; }
launch_timing_start=1
launch_timing_attempt=stub:1:1
launch_timing_epoch=1000
launch_timing_log=.
launch_timed command bash -c 'exit 47'
status=$?
launch_timing_finish "$status"
exit "$status"
'''
  result = subprocess.run(['bash', '-c', helper + probe], cwd=tmp_path, env=os.environ.copy(),
                          capture_output=True, text=True, timeout=5)
  assert result.returncode == 47
  assert not result.stderr


@pytest.mark.parametrize('overlay, failure_rc', [(True, 0), (False, 41)])
def test_launcher_reports_before_manager_or_recovery(tmp_path, overlay, failure_rc):
  data = tmp_path / 'data'
  staging = data / 'safe_staging'
  checkout = data / 'openpilot'
  boot_id = tmp_path / 'boot_id'
  uptime = tmp_path / 'uptime'
  log = tmp_path / 'timing.log'
  boot_id.write_text('test-boot\n')
  uptime.write_text('10.10 0.00\n')

  # Use the real launcher (including startup recovery and both overlay renames)
  # with paths mapped into the fixture and unrelated device commands stubbed.
  helper = (ROOT / 'scripts/launch_timing.sh').read_text()
  for original, path in [('/proc/uptime', uptime), ('/proc/sys/kernel/random/boot_id', boot_id), ('/tmp/launch_timing.log', log)]:
    helper = helper.replace(original, str(path))
  launcher = (ROOT / 'launch_chffrplus.sh').read_text()
  paths = {'/data/': f'{data}/', '/AGNOS': f'{tmp_path}/AGNOS', '/tmp/': f'{tmp_path}/'}
  launcher = re.sub(r'/data/|/AGNOS|/tmp/', lambda match: paths[match[0]], launcher)
  functions, entry = launcher.rsplit('\nlaunch\n', 1)
  assert not entry
  payload = functions + r'''
cleanup_stale_git_lfs_hooks() { :; }
start_carrot_recovery() { :; }
bootstrap_runtime_dependencies() { :; }
heal_scons_cache() { :; }
consume_rebuild_request() { :; }
start_carrot_web() { :; }
prepare_big_model_if_needed() { :; }
invalidate_modeld_build_if_needed() { :; }
invalidate_native_build_if_needed() { :; }
finish_build_marker() { :; }
start_big_model_update() { :; }
tmux() { :; }
flock() {
  if [[ $* == "-w 300 9" ]]; then
    printf '12.30 0.00\n' > "$TEST_UPTIME"
  fi
}
sleep() { exit 0; }
run_startup_command() { "$@"; }
python3() {
  case "$*" in
    *params_check.py) return "$TEST_FAILURE_RC" ;;
    *startup_recovery.py*)
      grep -q "summary .* rc=$TEST_FAILURE_RC attempt=" "$TEST_LOG" || exit 98
      printf 'recovery\n' > "$TEST_CALLED"
      exit 0 ;;
  esac
}
launch
'''
  for tree in ([checkout, staging / 'finalized'] if overlay else [checkout]):
    scripts = tree / 'scripts'
    scripts.mkdir(parents=True)
    (scripts / 'launch_timing.sh').write_text(helper)
    (scripts / 'ensure_params_build.sh').write_text('exit 0\n')
    (tree / 'prebuilt').touch()
    (tree / 'launch_env.sh').write_text(f'STAGING_ROOT="{staging}"\n')
    launch = tree / 'launch_chffrplus.sh'
    launch.write_text(payload)
    launch.chmod(0o755)
    manager = tree / 'openpilot/system/manager/manager.py'
    manager.parent.mkdir(parents=True)
    manager.write_text('#!/bin/bash\ngrep -q "summary .* rc=0 attempt=" "$TEST_LOG" || exit 99\nprintf "manager\\n" > "$TEST_CALLED"\n')
    manager.chmod(0o755)
  if overlay:
    (checkout / '.git').mkdir()
    (checkout / '.overlay_init').touch()

  params = data / 'params/d'
  params.mkdir(parents=True)
  (params / 'GithubSshKeys').touch()
  (params / 'SshEnabled').write_text('1')
  # Provide flock before the launcher has defined its isolated test functions.
  fake_bin = tmp_path / 'bin'
  fake_bin.mkdir()
  flock = fake_bin / 'flock'
  flock.write_text('#!/bin/bash\ntest "$*" = "-w 0.1 8"\n')
  flock.chmod(0o755)
  called = tmp_path / 'called'
  env = {**os.environ, 'PATH': f"{fake_bin}:{os.environ['PATH']}", 'TEST_UPTIME': str(uptime),
         'TEST_LOG': str(log), 'TEST_CALLED': str(called), 'TEST_FAILURE_RC': str(failure_rc),
         'CARROT_REPO_LOCK_PATH': str(tmp_path / 'checkout.lock')}
  result = subprocess.run([str(checkout / 'launch_chffrplus.sh')], cwd=checkout, env=env,
                          capture_output=True, text=True, timeout=5)
  assert result.returncode == 0, result.stdout + result.stderr
  assert called.read_text().strip() == ('recovery' if failure_rc else 'manager')
  events = log.read_text().splitlines()[1:]
  assert len({event.split()[-1] for event in events}) == 1
  assert sum('startup start' in event for event in events) == 1
  assert sum('repository_lock end' in event for event in events) == (2 if overlay else 1)
  summary, = (event for event in events if ' summary ' in event)
  assert f'rc={failure_rc} attempt=test-boot:10100:' in summary
  assert 'startup_ms=2200 kernel_to_launcher_ms=10100' in summary
  report = subprocess.run(['bash', str(ROOT / 'scripts/launch_timing_report.sh'), str(log)],
                          capture_output=True, text=True, check=True, timeout=5)
  assert ['repository_lock', '2.200', '0'] in [line.split() for line in report.stdout.splitlines()]
  if overlay:
    assert (staging / 'old_openpilot/.overlay_init').exists()
    assert any('overlay_install end rc=0' in event for event in events)
  else:
    assert any(f'params_final_check end rc={failure_rc}' in event for event in events)
