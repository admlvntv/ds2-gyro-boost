#!/usr/bin/env python3
"""Horizontal gyro multiplier for DEATH STRANDING 2 on Linux (Steam Input path).

  python3 -I gyro_boost.py 2.0              apply / change multiplier (0.1 to 10)
  python3 -I gyro_boost.py off              restore the original code
  python3 -I gyro_boost.py status           show state, change nothing
  python3 -I gyro_boost.py --check DS2.exe  test a game file, change nothing

Finds the code by pattern, so it can survive updates that only move it.
Only the running process is modified. Exit codes: 0 ok, 2 game not running,
3 code not recognised, 4 no permission, 1 anything else."""
import math, os, re, signal, struct, sys, time

GAME = 'DS2.exe'
# The game converts raw gyro units to radians per second like this:
#     raw / 32767 * 2000 * pi / 180
# BASE_SCALE is the "2000 * pi / 180" part. Storing BASE_SCALE * multiplier
# in its place is what speeds up the horizontal axis.
BASE_SCALE = 2000.0 * math.pi / 180.0
# The patch. The original code uses two multiplications for the yaw axis, 4 bytes
# each. They are replaced by one 8-byte multiplication that reads its value from
# memory, so nothing around it has to move.
ORIG = bytes.fromhex('c5ea59c5c5fa59dc')   # vmulss xmm0,xmm2,xmm5 ; vmulss xmm3,xmm0,xmm4
NEW_OP = bytes.fromhex('c5ea591d')         # vmulss xmm3,xmm2,[rip+disp32]

def rx(s):
    """Hex pattern to regex: '??' any byte, '<name' and '>' delimit a named group."""
    out = b''
    for t in s.split():
        if t == '??': out += b'.'
        elif t[0] == '<': out += b'(?P' + t.encode() + b'>'
        elif t == '>': out += b')'
        else: out += re.escape(bytes.fromhex(t))
    return out

# The machine code of the conversion, with '??' where bytes may differ between
# builds (stack positions and distances to constants). Named groups:
#   full, dps, rad  distances to the constants 32767, 2000 and pi/180
#   z, y            stack positions of the yaw and roll rates
#   patch           the 8 bytes to replace (original or already patched)
PATTERN = re.compile(
    rx('c5 fa 10 35 <full ?? ?? ?? ?? > c5 fa 10 2d <dps ?? ?? ?? ?? > c5 fa 10 25 <rad ?? ?? ?? ?? >')
    + b'.{40,160}?'                                         # accelerometer maths and pitch axis
    + rx('c5 fa 10 4c 24 <z ?? > c5 ea 59 c4 c5 f2 5e d6 '  # load yaw rate, finish pitch, yaw / 32767
         'c5 fa 10 4c 24 <y ?? > c5 fa 11 43 0c')           # load roll rate, store pitch
    + b'(?P<patch>' + re.escape(ORIG) + b'|' + re.escape(NEW_OP) + b'.{4})'
    + rx('c5 f2 5e c6 c5 f8 28 74 24 ?? c5 fa 59 d5 c5 f8 10 44 24 ?? '
         'c5 fa 11 5b 10 c5 ea 59 dc c5 fa 11 5b 14'),      # store yaw, store roll
    re.S)

# An expected problem: a message for the user plus the exit code to return.
class Fail(Exception):
    def __init__(self, code, msg): super().__init__(msg); self.code = code

def text_section(read):
    """Return (rva, size, file offset, raw size) of .text from PE headers."""
    if read(0, 2) != b'MZ': raise Fail(3, 'Not a Windows executable.')
    # Offset 0x3C of every Windows executable points to its PE header.
    pe = struct.unpack('<I', read(0x3C, 4))[0]
    if read(pe, 4) != b'PE\0\0': raise Fail(3, 'PE header not found.')
    n, opt = struct.unpack('<H', read(pe + 6, 2))[0], struct.unpack('<H', read(pe + 20, 2))[0]
    # Each 40-byte section entry starts with: name, size, RVA, file size, file offset.
    secs = [struct.unpack('<8sIIII', read(pe + 24 + opt + 40 * i, 24)) for i in range(n)]
    for name, vsize, rva, rsize, roff in secs:
        if name.rstrip(b'\0') == b'.text': return rva, vsize, roff, rsize, secs
    raise Fail(3, 'No .text section.')

def locate(text, rva, read_rva):
    """Find the one gyro conversion. Returns (patch rva, constant rva, current multiplier or None)."""
    good = []
    for m in PATTERN.finditer(text):
        # Follow each instruction's reference to the constant it loads. The distance
        # is counted from the end of the instruction.
        vals = [struct.unpack('<f', read_rva(rva + m.end(g) + struct.unpack('<i', m[g])[0], 4))[0]
                for g in ('full', 'dps', 'rad')]
        want = (32767.0, 2000.0, math.pi / 180)
        # Steam stores pitch, roll, yaw rates as consecutive floats: yaw must follow roll.
        if all(abs(v - w) <= w * 1e-4 for v, w in zip(vals, want)) and m['z'][0] == m['y'][0] + 4:
            good.append(m)
    # Anything other than exactly one match is too risky to patch.
    if len(good) != 1:
        raise Fail(3, f'Gyro code not recognised ({len(good)} matches). The game was probably updated; nothing changed.')
    at, code = good[0].start('patch'), good[0]['patch']
    # Already patched: read the current multiplier back from where it is stored.
    if code != ORIG:
        c = at + 8 + struct.unpack('<i', code[4:])[0]
        if not 0 <= c <= len(text) - 4: raise Fail(3, 'Existing patch looks wrong; nothing changed.')
        k = struct.unpack_from('<f', text, c)[0] / BASE_SCALE
        if not 0.099 <= k <= 10.01: raise Fail(3, 'Existing patch looks wrong; nothing changed.')
        return rva + at, rva + c, k
    # Unused int3 padding between functions, near the patch, holds the 4-byte multiplier.
    for p in re.finditer(b'\xcc{8,}', text[at:at + 0x100000]):
        # Round up to a multiple of 4, so the value can be replaced in one step.
        c = (rva + at + p.start() + 3) & ~3
        if c + 4 <= rva + at + p.end(): return rva + at, c, None
    raise Fail(3, 'No free space near the gyro code; nothing changed.')

# Return (process ID, address where DS2.exe is loaded).
def find_game():
    hits = []
    for p in filter(str.isdigit, os.listdir('/proc')):
        try:
            # crs-handler.exe (crash reporter) maps the same file, so match the process name.
            if open(f'/proc/{p}/comm').read().strip() != GAME: continue
            # The mapping at file offset 0 is the start of the loaded executable.
            for line in open(f'/proc/{p}/maps'):
                f = line.rstrip('\n').split(None, 5)
                if len(f) == 6 and f[5].endswith('/' + GAME) and int(f[2], 16) == 0:
                    hits.append((int(p), int(f[0].split('-')[0], 16))); break
        except OSError: pass
    if not hits: raise Fail(2, 'Game is not running.')
    if len(hits) > 1: raise Fail(1, f'More than one game process: {hits}')
    return hits[0]

# True once the process is paused. The state follows the name in /proc/PID/stat.
def stopped(pid):
    try: return open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[0] == 'T'
    except OSError: return False

# Run the same search on a DS2.exe on disk, without the game running.
def check_file(path):
    d = open(path, 'rb').read()
    rva, _, roff, rsize, secs = text_section(lambda o, n: d[o:o + n])
    def read_rva(r, n):
        for _, _, va, rs, ro in secs:
            if va <= r and r + n <= va + rs: return d[ro + r - va:ro + r - va + n]
        raise Fail(3, 'Constant lies outside the file.')
    at, c, k = locate(d[roff:roff + rsize], rva, read_rva)
    return f'compatible: gyro code at RVA {at:#x}, storage at {c:#x}'

# Apply a multiplier, restore the original code, or report the current state.
def run(arg):
    k = None
    if arg not in ('off', 'status'):
        try: k = float(arg)
        except ValueError: raise Fail(1, __doc__)
        if not 0.1 <= k <= 10: raise Fail(1, 'Multiplier must be between 0.1 and 10.')
    pid, base = find_game()
    # /proc/PID/mem gives access to another process's memory as if it were a file.
    try: m = open(f'/proc/{pid}/mem', 'rb' if arg == 'status' else 'r+b', buffering=0)
    except PermissionError: raise Fail(4, 'No permission to access the game; try again with sudo.')
    with m:
        # Addresses are RVAs: offsets from where the executable is loaded.
        def read(r, n):
            m.seek(base + r); b = b''
            while len(b) < n:
                part = m.read(n - len(b))
                if not part: raise Fail(1, 'Could not read game memory.')
                b += part
            return b
        def write(r, b):
            m.seek(base + r); m.write(b)
            if read(r, len(b)) != b: raise Fail(1, 'Write did not stick.')
        rva, size, *_ = text_section(read)
        at, c, cur = locate(read(rva, size), rva, read)
        if arg == 'status': return f'pid {pid}: ' + (f'horizontal gyro x{cur:g}' if cur else 'not patched')
        if arg == 'off' and cur is None: return f'pid {pid}: already original'
        # Pause the game while its code is being changed, and always resume it.
        os.kill(pid, signal.SIGSTOP)
        try:
            for _ in range(100):
                if stopped(pid): break
                time.sleep(0.01)
            else: raise Fail(1, 'Could not pause the game; nothing changed.')
            if arg == 'off': write(at, ORIG); write(c, b'\xcc' * 4)
            else:
                # Store the value before the code that uses it. If the game is already
                # patched, updating the value is enough.
                write(c, struct.pack('<f', BASE_SCALE * k))
                if cur is None: write(at, NEW_OP + struct.pack('<i', c - (at + 8)))
        finally: os.kill(pid, signal.SIGCONT)
    return f'pid {pid}: ' + ('original code restored' if arg == 'off' else f'horizontal gyro x{k:g} (code at RVA {at:#x})')

def main():
    a = sys.argv[1:]
    try:
        if len(a) == 2 and a[0] == '--check': print(check_file(a[1]))
        elif len(a) == 1: print(run(a[0]))
        else: raise Fail(1, __doc__)
    except Fail as e: print(e, file=sys.stderr); sys.exit(e.code)
    except OSError as e: print(f'Error: {e}', file=sys.stderr); sys.exit(1)

if __name__ == '__main__': main()
