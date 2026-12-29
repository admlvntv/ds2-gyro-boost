#!/bin/bash
# Steam launch options:  [your options] /path/to/ds2-launch.sh 2.0 %command%
# Starts the game normally and applies the horizontal gyro multiplier once it is running.
# Folder this script is in, so both files can live anywhere.
dir="$(dirname "$(readlink -f "$0")")"
# The first argument is the multiplier. The rest is the game command from Steam.
mult="$1"; shift
# Runs in the background, so it doesn't delay the game. Output goes to the log.
(
  # Steam's library settings are meant for the game and can break system Python.
  unset LD_PRELOAD LD_LIBRARY_PATH
  bad=0
  for _ in $(seq 100); do                     # up to about 5 minutes for the game to appear
    sleep 3
    out="$(python3 -I "$dir/gyro_boost.py" "$mult" 2>&1)"; rc=$?
    [ $rc -eq 0 ] && { echo "$(date '+%F %T') OK $out"; exit; }
    [ $rc -ne 2 ] && bad=$((bad+1))           # game found but patch refused: retry a few times only
    [ $bad -ge 5 ] && break
  done
  echo "$(date '+%F %T') FAILED $out"
) >"$dir/last-launch.log" 2>&1 &
# Replace this script with the game command, so Steam tracks the game as usual.
exec "$@"
