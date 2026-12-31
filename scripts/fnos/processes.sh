# Linux fnOS process bookkeeping. Inputs: PYTHON, RUN_DIR, LOG_DIR, started.
# PID stays on line one for downgrade compatibility. Start time and boot ID
# on line two prevent an old PID file from targeting a reused process number.
process_id() {
  local pid="$1" stat boot fields
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
  IFS= read -r stat < "/proc/$pid/stat" 2>/dev/null || return 1
  read -ra fields <<< "${stat##*) }"
  [[ "${fields[0]:-Z}" != Z && -n "${fields[19]:-}" ]] || return 1
  IFS= read -r boot < /proc/sys/kernel/random/boot_id || return 1
  printf '%s:%s' "$boot" "${fields[19]}"
}

process_gone() {
  local pid="$1" stat fields
  [[ -d "/proc/$pid" ]] || return 0
  IFS= read -r stat < "/proc/$pid/stat" 2>/dev/null || return 1
  read -ra fields <<< "${stat##*) }"
  [[ "${fields[0]:-}" == Z || "${fields[0]:-}" == X ]]
}

# An unreadable but potentially live instance is distinct from a stale one.
# Preserve its record and require retry instead of launching twice.
owned_record() {
  local name="$1" file="$RUN_DIR/$1.pid" pid marker gate_fd gate_link actual args wanted
  [[ -f "$file" ]] || return 1
  { IFS= read -r pid && { IFS= read -r marker || marker=""; } && { read -r gate_fd gate_link || true; }; } < "$file" || return 2
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 2
  if ! actual="$(process_id "$pid" 2>/dev/null)"; then
    if process_gone "$pid"; then return 1; else return 2; fi
  fi
  if [[ -n "$marker" ]]; then
    [[ "$marker" == "$actual" ]] || return 1
    # A registered child may still be waiting for permission; it is not yet
    # a launched service.
    if [[ -n "${gate_fd:-}" ]]; then
      [[ "$gate_fd" =~ ^[0-9]+$ && -n "$gate_link" ]] || return 2
      [[ -r "/proc/$pid/fd" && -x "/proc/$pid/fd" ]] || return 2
      if [[ "$(readlink "/proc/$pid/fd/$gate_fd" 2>/dev/null)" == "$gate_link" ]]; then return 2; fi
    fi
  else
    case "$name" in
      api) wanted=uvicorn ;;
      worker|dispatcher) wanted=angemedia_gateway.cli.$name ;;
      *) return 2 ;;
    esac
    mapfile -d '' -t args < "/proc/$pid/cmdline" || return 2
    [[ "${args[0]:-}" == "$PYTHON" && "${args[1]:-}" == -m && "${args[2]:-}" == "$wanted" ]] || return 1
    [[ "$name" != api || "${args[3]:-}" == "angemedia_gateway.server:app" ]] || return 1
  fi
  printf '%s %s' "$pid" "$actual"
}

owned_pid() {
  local record
  record="$(owned_record "$1")" || return $?
  printf '%s' "${record%% *}"
}

lifecycle_error() {
  printf '%s\n' "$1" >> "${TRIM_TEMP_LOGFILE:-/tmp/angemedia-main.log}"
}

lock_lifecycle() {
  if ! process_id "$$" >/dev/null 2>&1; then
    lifecycle_error 'Process identity is unavailable. Retry or check system process access.'
    return 1
  fi
  if ! mkdir -p "$RUN_DIR" || ! command -v flock >/dev/null; then
    lifecycle_error 'Application lifecycle lock is unavailable.'
    return 1
  fi
  local old_umask
  old_umask="$(umask)"
  umask 077
  if ! exec {lifecycle_fd}>>"$RUN_DIR/lifecycle.lock"; then
    umask "$old_umask"
    lifecycle_error 'Unable to open the application lifecycle lock.'
    return 1
  fi
  umask "$old_umask"
  if ! flock -w 60 "$lifecycle_fd"; then
    lifecycle_error 'Another application lifecycle operation is in progress. Retry shortly.'
    return 1
  fi
}

write_pid_record() {
  local name="$1" pid="$2" stamp="$3" gate_fd="$4" gate_link="$5" tmp
  tmp="$(mktemp "$RUN_DIR/.${name}.pid.XXXXXXXX")" || return 1
  if ! printf '%s\n%s\n%s %s\n' "$pid" "$stamp" "$gate_fd" "$gate_link" > "$tmp" || ! mv -f -- "$tmp" "$RUN_DIR/$name.pid"; then
    rm -f -- "$tmp"
    return 1
  fi
}

start_one() {
  local name="$1" pid stamp state gate_dir gate gate_fd gate_link permission; shift
  if owned_pid "$name" >/dev/null; then return 0; else state=$?; fi
  if [ "$state" -ne 1 ]; then
    lifecycle_error "$name has a pending or unreadable process record. Retry before starting another instance."
    return 1
  fi

  # Open both ends before creating the child, then remove the filesystem name.
  # The child cannot execute a service before registration or wait forever for
  # an absent parent. It inherits only the gate, not the lifecycle lock.
  if ! gate_dir="$(mktemp -d "$RUN_DIR/.launch.XXXXXXXX")"; then
    lifecycle_error "$name launch gate could not be allocated."
    return 1
  fi
  gate="$gate_dir/permit"
  if ! mkfifo -m 600 "$gate" || ! exec {gate_fd}<>"$gate"; then
    rm -f -- "$gate"
    rmdir -- "$gate_dir"
    lifecycle_error "$name launch gate could not be created."
    return 1
  fi
  if ! rm -f -- "$gate" || ! rmdir -- "$gate_dir"; then
    exec {gate_fd}>&-
    lifecycle_error "$name launch gate could not be secured."
    return 1
  fi
  if ! gate_link="$(readlink "/proc/$$/fd/$gate_fd")"; then
    exec {gate_fd}>&-
    lifecycle_error "$name launch gate identity is unavailable."
    return 1
  fi
  (
    if [[ -n "${lifecycle_fd:-}" ]]; then exec {lifecycle_fd}>&-; fi
    if read -r -t 10 -u "$gate_fd" permission && [[ "$permission" == go ]]; then
      exec {gate_fd}>&-
      exec nohup "$@"
    fi
    exit 1
  ) >> "$LOG_DIR/$name.log" 2>&1 &
  pid=$!

  if ! stamp="$(process_id "$pid" 2>/dev/null)" || ! write_pid_record "$name" "$pid" "$stamp" "$gate_fd" "$gate_link"; then
    printf 'cancel\n' >&"$gate_fd" || true
    exec {gate_fd}>&-
    wait "$pid" 2>/dev/null || true
    lifecycle_error "$name could not register its process identity. Service launch was cancelled."
    return 1
  fi

  started[$name]="$pid $stamp"
  if ! printf 'go\n' >&"$gate_fd"; then
    exec {gate_fd}>&-
    lifecycle_error "$name could not receive launch permission."
    return 1
  fi
  exec {gate_fd}>&-
  sleep 1
  if owned_pid "$name" >/dev/null; then return 0; fi
  lifecycle_error "$name failed to start. Check its application log."
  return 1
}

same_process() {
  local pid="$1" stamp="$2" actual
  if actual="$(process_id "$pid" 2>/dev/null)"; then
    [[ "$actual" == "$stamp" ]]
  elif process_gone "$pid"; then
    return 1
  else
    return 2
  fi
}

stop_exact() {
  local pid="$1" stamp="$2" count=0 state
  if same_process "$pid" "$stamp"; then
    kill -TERM "$pid" 2>/dev/null || true
  else
    state=$?
    [[ "$state" -eq 1 ]]
    return $?
  fi

  while [ "$count" -lt 10 ]; do
    if same_process "$pid" "$stamp"; then
      sleep 1; count=$((count+1))
    else
      state=$?
      [[ "$state" -eq 1 ]]
      return $?
    fi
  done
  if same_process "$pid" "$stamp"; then
    kill -KILL "$pid" 2>/dev/null || true
    # Do not discard a record until an exit or PID reuse is verifiable.
    for count in 1 2 3 4 5; do
      sleep 0.2
      if same_process "$pid" "$stamp"; then continue; else state=$?; fi
      [[ "$state" -eq 1 ]]
      return $?
    done
    return 1
  else
    state=$?
    [[ "$state" -eq 1 ]]
    return $?
  fi
}

stop_one() {
  local name="$1" file="$RUN_DIR/$1.pid" pid stamp original record state
  [[ -f "$file" ]] || return 0
  original="$(cat "$file")" || return 1
  if record="$(owned_record "$name")"; then
    read -r pid stamp <<< "$record"
    if ! stop_exact "$pid" "$stamp"; then
      lifecycle_error "$name stop could not be verified. Its process record was retained."
      return 1
    fi
  else
    state=$?
    if [ "$state" -ne 1 ]; then
      lifecycle_error "$name process identity is unavailable. Its record was retained."
      return 1
    fi
  fi
  if [[ -f "$file" && "$(cat "$file")" == "$original" ]]; then rm -f -- "$file"; fi
}

rollback_start() {
  local name pid stamp file failed=0
  for name in dispatcher worker api; do
    [[ -n "${started[$name]:-}" ]] || continue
    read -r pid stamp <<< "${started[$name]}"
    if ! stop_exact "$pid" "$stamp"; then
      lifecycle_error "$name rollback could not verify the stop. Its process record was retained."
      failed=1
      continue
    fi
    file="$RUN_DIR/$name.pid"
    if [[ -f "$file" && "$(head -n 2 "$file")" == "$(printf '%s\n%s' "$pid" "$stamp")" ]]; then rm -f -- "$file"; fi
  done
  return "$failed"
}
