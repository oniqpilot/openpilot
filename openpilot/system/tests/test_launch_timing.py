import os
from pathlib import Path
import subprocess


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
  assert lines[-1].endswith('startup_ms=2620 kernel_to_launcher_ms=10230 kernel_to_end_ms=12850 rc=0')

  report = ROOT / 'scripts/launch_timing_report.sh'
  result = subprocess.run(['bash', str(report), str(log)], capture_output=True, text=True, check=True, timeout=5)
  assert [line.split() for line in result.stdout.splitlines()[1:]] == [
    ['kernel_to_launcher', '10.230', '0'], ['pre_swap', '2.620', '17'], ['startup', '2.620', '0'],
  ]

  with log.open('a') as f:
    f.write('[launch-timing] 20000 startup start rc=0\n[launch-timing] 20010 repository_lock start rc=0\n')
  result = subprocess.run(['bash', str(report), str(log)], capture_output=True, text=True, check=True, timeout=5)
  assert 'pre_swap' not in result.stdout
  assert 'repository_lock' in result.stdout and '진행 중' in result.stdout


def test_unwritable_log_does_not_change_command_status(tmp_path):
  helper = (ROOT / 'scripts/launch_timing.sh').read_text()
  probe = '''
set -u
launch_timing_now() { launch_timing_ms=10; }
launch_timing_start=1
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
