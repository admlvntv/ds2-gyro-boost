#!/bin/bash
# Starts the game normally and applies the horizontal gyro multiplier once it is running.
#
# Steam launch options:  [your options] /path/to/ds2-launch.sh 2.0 %command%

SECONDS_BETWEEN_TRIES=3
MAX_TRIES=100               # about 5 minutes for the game to appear
MAX_REFUSALS=5              # stop early if the game is running but can't be patched
EXIT_NOT_RUNNING=2          # gyro_boost.py returns this until the game has started

# The folder this script is in, so both files can live anywhere.
script_dir="$(dirname "$(readlink -f "$0")")"

# The first argument is the multiplier. The rest is the game command from Steam.
multiplier="$1"
shift

apply_when_running() {
  # Steam's library settings are meant for the game and can break system Python.
  unset LD_PRELOAD LD_LIBRARY_PATH

  local refusals=0 message exit_code
  for _ in $(seq "$MAX_TRIES"); do
    sleep "$SECONDS_BETWEEN_TRIES"

    message="$(python3 -I "$script_dir/gyro_boost.py" "$multiplier" 2>&1)"
    exit_code=$?

    if [ "$exit_code" -eq 0 ]; then
      echo "$(date '+%F %T') OK $message"
      return
    fi
    if [ "$exit_code" -ne "$EXIT_NOT_RUNNING" ]; then
      refusals=$((refusals + 1))
      [ "$refusals" -ge "$MAX_REFUSALS" ] && break
    fi
  done
  echo "$(date '+%F %T') FAILED $message"
}

# Runs in the background, so it doesn't delay the game.
apply_when_running >"$script_dir/last-launch.log" 2>&1 &

# Replace this script with the game command, so Steam tracks the game as usual.
exec "$@"
