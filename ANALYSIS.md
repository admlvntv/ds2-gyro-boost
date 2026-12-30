# How the gyro patch was found

These are notes on how *Death Stranding 2* reads the gyro through Steam Input,
what the patch changes, and how to find the code again after an update.

They describe one version of the game: Steam build 23923251, `DS2.exe` with
SHA-256 `bf3d1c665545930bc850d8f5df486f7395885bb729d4fd408fdb03390de0765b`.
Addresses assume the default load address, `0x140000000`. Subtract that to get
the RVAs that `gyro_boost.py` prints.

## The symptom

Horizontal motion aiming felt too slow, even with the slider at its maximum
of 10. The slider did work, since moving it changed the speed.

One test in the game explained it. With the X-axis mode set to yaw only and the
slider at 10, turning the controller 180° turned the camera 180°. So the gyro
was not broken: the slider's maximum is 1:1, and the goal became going past it.

## The config file does not help

The setting is stored as plain text in `game_settings.cfg`:

```
"MotionAimingHorizontalSensitiveness" "10"
```

With 20 there instead, aiming stayed at 1:1. The game left the 20 in the file,
so it seems to limit or ignore the value after reading it. We did not find the
code responsible.

## Where the gyro data comes in

The game uses Steam Input (the interface string is `SteamInput006`). The
function at `0x140d5dd50` calls `GetMotionData` through offset `0xe8` of the
interface's function table. Steam fills in an `InputMotionData_t`, which the
game converts into its own structure:

| Value | Steam's field | Stack position | Conversion | Stored at |
|---|---|---|---|---|
| Pitch rate | `rotVelX` | `rsp+0x3c` | to radians per second | `rbx+0x0c` |
| **Yaw rate** | `rotVelZ` | `rsp+0x44` | to radians per second | `rbx+0x10` |
| Roll rate | `rotVelY` | `rsp+0x40` | to radians per second | `rbx+0x14` |

It also handles the accelerometer and orientation, which the patch leaves alone.

All three rates use the same formula, so horizontal is not weakened here:

```
raw / 32767 * 2000 * pi / 180
```

Each axis is calculated separately. That makes this a good place for a patch:
yaw can be changed without touching pitch or roll, and the in-game slider still
applies afterwards.

## The patch

When the yaw calculation reaches `0x140d5de32`, `xmm2` holds `raw / 32767`,
`xmm5` holds 2000 and `xmm4` holds pi / 180. Two 4-byte instructions finish it:

```
140d5de32:  c5 ea 59 c5               vmulss xmm0, xmm2, xmm5    ; * 2000
140d5de36:  c5 fa 59 dc               vmulss xmm3, xmm0, xmm4    ; * pi / 180
```

One 8-byte instruction replaces both:

```
140d5de32:  c5 ea 59 1d 6e 00 00 00   vmulss xmm3, xmm2, [0x140d5dea8]
```

- **The new value** is a 4-byte float, `2000 * pi / 180 * multiplier`. That is
  about 34.907 for 1x and 69.813 for 2x.
- **Its location**, `0x140d5dea8`, is in unused padding (`cc` bytes) after the
  next small function.
- **Nothing has to move**, because the new instruction is exactly as long as the
  two it replaces.
- **Skipping `xmm0` is safe**, because the next instruction overwrites it.

The script pauses the game, writes the float, then the instruction, and resumes
the game. `DS2.exe` on disk is never changed.

## Finding it again after an update

First run `gyro_boost.py --check` on the new `DS2.exe`. If it says `compatible`,
the code still matches and nothing needs doing.

If not, search for the constants. The `GetMotionData` call is a poor starting
point: this build has 742 calls through offset `0xe8`, nearly all unrelated. But
only **one** place loads 32767, 2000 and pi / 180 within 256 bytes. This script
finds it:

```python
import re, struct, sys

data = open(sys.argv[1], 'rb').read()
pe = struct.unpack_from('<I', data, 0x3C)[0]
count = struct.unpack_from('<H', data, pe + 6)[0]
table = pe + 24 + struct.unpack_from('<H', data, pe + 20)[0]
sections = [struct.unpack_from('<8sIIII', data, table + 40 * i) for i in range(count)]

def read_float(rva):
    for _, _, start, size, offset in sections:
        if start <= rva <= start + size - 4:
            return struct.unpack_from('<f', data, offset + rva - start)[0]
    return 0.0

_, _, text_rva, size, offset = next(s for s in sections if s[0].startswith(b'.text'))
text = data[offset:offset + size]
constants = {32767.0: [], 2000.0: [], 0.0174533: []}

# Every "vmovss xmmN, [constant]" instruction
for m in re.finditer(rb'\xc5[\xfa\x7a]\x10[\x05\x0d\x15\x1d\x25\x2d\x35\x3d](.{4})', text, re.S):
    value = read_float(text_rva + m.end() + struct.unpack('<i', m[1])[0])
    for constant, places in constants.items():
        if abs(value - constant) < constant * 1e-5:
            places.append(text_rva + m.start())

full_scale, degrees, radians = constants.values()
for place in full_scale:
    if all(any(abs(place - p) < 256 for p in group) for group in (degrees, radians)):
        print(hex(0x140000000 + place))
```

For this build it prints `0x140d5ddbb`, just after the `GetMotionData` call. To
read the code there:

```
objdump -d -M intel --start-address=0x140d5dd50 --stop-address=0x140d5de82 DS2.exe
```

Then look for the value loaded from `rotVelZ`, follow it to its two
multiplications, and update `GYRO_PATTERN` in `gyro_boost.py`. If the instructions
or registers have changed, `ORIGINAL_CODE` and `PATCH_OPCODE` need updating too.

If the script prints nothing, the compiler may have merged or reordered the
constants. Look for code that refers to `SteamInput006` and work from there.

## Dead ends

- **Other calls through offset `0xe8`.** Many unrelated interfaces use the same
  offset. One promising function turned out to be Direct3D setup, and a cluster
  of similar maths turned out to be path following.
- **A table that seemed to hold the live slider values.** It only described the
  settings' types.
- **Full Ghidra analysis.** It ran out of memory with a 2 GB limit. `objdump` and
  small Python scans were enough.
- **Finding the process by its loaded file.** The crash reporter,
  `crs-handler.exe`, also loads `DS2.exe`, so the script checks the process name.

## What is still unknown

- Where and why the game keeps the horizontal setting at 1:1.
- How scoped aiming feels with a multiplier. It has not been tested separately.
- Whether vertical aiming feels exactly the same. The patch does not change the
  pitch value, and nothing seemed off in play, but it was not measured.
- How the game handles controllers read through Sony's `libScePad`. That is a
  separate path, which this patch does not cover.
- Whether the pattern survives a real update. It has only been tested on altered
  copies of the current version.
- Anti-tamper, online features and licence terms. None of these were checked.
