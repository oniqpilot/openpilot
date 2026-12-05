#!/usr/bin/env bash
set -o pipefail

log=${1:-/tmp/launch_timing.log}
if [[ ! -r $log ]]; then
  printf '런처 시간 기록을 읽을 수 없습니다. (%s)\n' "$log" >&2
  exit 1
fi
printf '%-32s %10s %6s\n' 단계 초 종료코드
# Sum completed instances of each step in the latest launcher attempt. The
# overlay exec continues that attempt, and an unfinished step stays visible.
LC_ALL=C awk '
  $1 != "[launch-timing]" || $2 !~ /^[0-9]+$/ || $6 !~ /^attempt=.+$/ { next }
  $3 == "startup" && $4 == "start" {
    attempt = $6
    for (step in started) delete started[step]
    for (step in elapsed) delete elapsed[step]
    for (step in status) delete status[step]
  }
  $6 != attempt { next }
  $4 == "start" { started[$3] = $2 }
  $4 == "end" && $3 in started {
    elapsed[$3] += ($2 - started[$3]) / 1000
    rc = substr($5, 4)
    if (!($3 in status) || rc != "0") status[$3] = rc
    delete started[$3]
  }
  END {
    for (step in elapsed)
      if (!(step in started)) printf "%-32s %10.3f %6s\n", step, elapsed[step], status[step]
    for (step in started)
      printf "%-32s %10s %6s\n", step, "-", "진행 중"
  }
' < "$log" | LC_ALL=C sort -k2,2nr -k1,1
