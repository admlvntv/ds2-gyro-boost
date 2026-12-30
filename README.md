# DS2 Gyro Boost

Faster horizontal gyro aiming for **Death Stranding 2: On the Beach** on Linux.

In the game's motion aiming options, horizontal sensitivity 10 is 1:1: turn the
controller 180° and the camera turns 180°. That is the maximum, and putting a
higher number in `game_settings.cfg` has no effect. This tool multiplies the
horizontal gyro speed, so 2.0 turns the camera 180° for a 90° turn.

It changes the running game's memory only. No game files are modified, and
closing the game removes the change.

## Before you use it

- **Use at your own risk.** This edits the memory of a running game. It has not
  been checked against any anti-tamper measures, the game's online features or
  its licence terms. Playing offline is the cautious choice.
- This is an unofficial project, not affiliated with or endorsed by the game's
  developers or publishers.

## Requirements

- Linux, with the Steam version of the game running through Proton
- Python 3 (no extra packages)
- A controller going through **Steam Input**. Controllers the game reads through
  Sony's own library (`libScePad`), such as a natively connected DualSense, are
  not affected by this tool.

Tested on one PC: Steam build 23923251, Proton 11.0, the new Steam Controller,
CachyOS, X-axis mode set to yaw only. Other setups may work but are untested.

## Setup

1. Put `gyro_boost.py` and `ds2-launch.sh` in the same folder, and make the
   launcher executable:

   ```
   chmod +x ds2-launch.sh
   ```

2. In Steam, open the game's **Properties > General > Launch Options** and add
   the launcher directly before `%command%`, with its full path:

   ```
   /path/to/ds2-gyro-boost/ds2-launch.sh 2.0 %command%
   ```

   With other launch options, keep them in front:

   ```
   SOME_VAR=1 gamescope -f -- /path/to/ds2-gyro-boost/ds2-launch.sh 2.0 %command%
   ```

3. In the game, turn motion aiming on, set horizontal sensitivity to 10 and set
   the X-axis mode to yaw. The slider still works; the tool multiplies its result.

After launching, `last-launch.log` next to the scripts should contain `OK`.

## Commands

These work while the game is running:

```
python3 -I gyro_boost.py 1.5       # change the multiplier (0.1 to 10)
python3 -I gyro_boost.py status    # show the current state, change nothing
python3 -I gyro_boost.py off       # restore the original code
```

To test a game file, for example after an update:

```
python3 -I gyro_boost.py --check "/path/to/DS2.exe"
```

## Troubleshooting

- **`Gyro code not recognised`**: the game was probably updated. Nothing was
  changed and the game runs normally at 1:1.
- **`No permission to access the game`**: your system restricts access to other
  processes' memory. Running the command with `sudo` may work.
- **`Game is not running`**: start the game first. The launcher keeps trying for
  about five minutes.
- **It says `OK` but nothing changed**: your controller may not be going through
  Steam Input, or the X-axis mode may be set to roll.

To remove it, delete the launcher from the launch options and restart the game.

## How it works

The game reads motion data with Steam Input's `GetMotionData` and converts each
axis from raw units to radians per second:

```
raw / 32767 * 2000 * pi / 180
```

The tool finds that conversion by its instruction pattern and checks that the
constants it uses are the expected ones. It then replaces the last two
multiplications for the yaw axis with a single one of the same length, which
uses `2000 * pi / 180 * multiplier`. That value is stored in unused padding
between functions. If there is not exactly one match, it changes nothing.

Because it searches by pattern, it can survive updates that only move the code.
Updates that change the function itself need a new pattern.

[ANALYSIS.md](ANALYSIS.md) explains how the code was found, what the patch changes
and how to find it again after an update.

## Support

Provided as is. Fixes after game updates are not guaranteed.

## Licence

[MIT](LICENSE)
