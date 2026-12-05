# Linux boot uptime is monotonic across wall-clock corrections by build_time.py.
# Anchor it once to epoch milliseconds for the log format. Reads and writes
# along the startup path use Bash builtins only.
function launch_timing_now {
  local uptime seconds fraction
  read -r uptime _ < /proc/uptime || return 1
  seconds=${uptime%.*}
  fraction=${uptime#*.}000
  fraction=${fraction:0:3}
  [[ $seconds =~ ^[0-9]+$ && $fraction =~ ^[0-9]{3}$ ]] || return 1
  launch_timing_ms=$((10#$seconds * 1000 + 10#$fraction))
}

function launch_timing_event {
  [[ -n ${launch_timing_log:-} ]] || return 0
  launch_timing_now 2>/dev/null || return 0
  printf '[launch-timing] %s %s %s rc=%s attempt=%s\n' \
    "$((launch_timing_epoch + launch_timing_ms))" "$1" "$2" "${3:-0}" "$launch_timing_attempt" \
    2>/dev/null >> "$launch_timing_log" || true
}

function launch_timing_init {
  local boot_id header clock seconds fraction log=/tmp/launch_timing.log
  launch_timing_log=
  read -r boot_id < /proc/sys/kernel/random/boot_id || return 0
  launch_timing_now || return 0
  [[ ! -L $log && ( ! -e $log || -f $log ) ]] || return 0
  # Overlay installation execs the replacement launcher in the same process.
  if [[ ${launch_timing_resume_pid:-} == "$$" &&
        ${launch_timing_epoch:-} =~ ^[0-9]+$ && ${launch_timing_start:-} =~ ^[0-9]+$ &&
        ${launch_timing_attempt:-} == "$boot_id:$launch_timing_start:$$" ]]; then
    unset launch_timing_resume_pid
    launch_timing_log=$log
    return 0
  fi

  launch_timing_start=$launch_timing_ms
  launch_timing_attempt="$boot_id:$launch_timing_start:$$"
  clock=${EPOCHREALTIME:-}
  if [[ -z $clock ]]; then
    clock=$(date +%s.%N) || return 0
  fi
  [[ $clock == *.* ]] || return 0
  seconds=${clock%.*}
  fraction=${clock#*.}
  fraction=${fraction:0:3}
  [[ $seconds =~ ^[0-9]+$ && $fraction =~ ^[0-9]{3}$ ]] || return 0
  launch_timing_epoch=$((10#$seconds * 1000 + 10#$fraction - launch_timing_start))

  header=
  if [[ -f $log ]]; then
    read -r header < "$log" || true
  fi
  if [[ $header != "# boot_id=$boot_id" ]]; then
    # Serialize only boot rotation, then recheck in case another launcher won.
    (
      umask 077
      [[ ! -L $log.rotate.lock && ( ! -e $log.rotate.lock || -f $log.rotate.lock ) ]] || exit 1
      exec 8>> "$log.rotate.lock" || exit 1
      flock -w 0.1 8 || exit 1
      [[ ! -L $log && ( ! -e $log || -f $log ) ]] || exit 1
      header=
      if [[ -f $log ]]; then
        read -r header < "$log" || true
      fi
      if [[ $header != "# boot_id=$boot_id" ]]; then
        printf '# boot_id=%s\n' "$boot_id" > "$log"
      fi
    ) || return 0
  fi
  launch_timing_log=$log
  local start_epoch=$((launch_timing_epoch + launch_timing_start))
  printf '[launch-timing] %s startup start rc=0 attempt=%s\n' "$start_epoch" "$launch_timing_attempt" >> "$log" || true
  printf '[launch-timing] %s kernel_to_launcher start rc=0 attempt=%s\n[launch-timing] %s kernel_to_launcher end rc=0 attempt=%s\n' \
    "$launch_timing_epoch" "$launch_timing_attempt" "$start_epoch" "$launch_timing_attempt" >> "$log" || true
}

function launch_timed {
  local timing_step=$1 timing_rc
  shift
  launch_timing_event "$timing_step" start
  "$@"
  timing_rc=$?
  launch_timing_event "$timing_step" end "$timing_rc"
  # Read by the launcher after a negated conditional.
  # shellcheck disable=SC2034
  launch_timing_rc=$timing_rc
  return "$timing_rc"
}

function launch_timing_finish {
  [[ -n ${launch_timing_log:-} ]] || return 0
  launch_timing_now 2>/dev/null || return 0
  launch_timing_event startup end "$1"
  printf '[launch-timing] summary startup_ms=%s kernel_to_launcher_ms=%s kernel_to_end_ms=%s rc=%s attempt=%s\n' \
    "$((launch_timing_ms - launch_timing_start))" "$launch_timing_start" "$launch_timing_ms" "$1" "$launch_timing_attempt" \
    2>/dev/null >> "$launch_timing_log" || true
  launch_timing_log=
}
