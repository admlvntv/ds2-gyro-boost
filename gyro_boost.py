#!/usr/bin/env python3
"""Horizontal gyro multiplier for DEATH STRANDING 2 on Linux (Steam Input path).

  python3 -I gyro_boost.py 2.0              apply / change multiplier (0.1 to 10)
  python3 -I gyro_boost.py off              restore the original code
  python3 -I gyro_boost.py status           show state, change nothing
  python3 -I gyro_boost.py --check DS2.exe  test a game file, change nothing

Finds the code by pattern, so it can survive updates that only move it.
Only the running process is modified. Exit codes: 0 ok, 2 game not running,
3 code not recognised, 4 no permission, 1 anything else."""

# How it works
#
# The game converts each gyro axis from raw units to radians per second:
#
#     raw / 32767 * 2000 * pi / 180
#
# For the horizontal (yaw) axis, this script replaces the "* 2000 * pi / 180"
# part with "* 2000 * pi / 180 * multiplier".
#
# Addresses called "rva" are relative to where DS2.exe is loaded in memory.

import math
import os
import re
import signal
import struct
import sys
import time
from typing import NamedTuple, Optional

GAME_NAME = 'DS2.exe'

MIN_MULTIPLIER = 0.1
MAX_MULTIPLIER = 10

EXIT_ERROR = 1
EXIT_NOT_RUNNING = 2
EXIT_NOT_RECOGNISED = 3
EXIT_NO_PERMISSION = 4

RAW_FULL_SCALE = 32767.0           # largest raw gyro value
DEGREES_PER_SECOND = 2000.0        # rotation speed that value stands for
RADIANS_PER_DEGREE = math.pi / 180
NORMAL_SCALE = DEGREES_PER_SECOND * RADIANS_PER_DEGREE

# The original yaw code is two 4-byte multiplications:
#     vmulss xmm0, xmm2, xmm5    (* 2000)
#     vmulss xmm3, xmm0, xmm4    (* pi / 180)
ORIGINAL_CODE = bytes.fromhex('c5ea59c5 c5fa59dc')

# The patch is one 8-byte multiplication, so nothing around it has to move:
#     vmulss xmm3, xmm2, [address of our own scale value]
# These are its first 4 bytes. The other 4 are the distance to the scale value.
PATCH_OPCODE = bytes.fromhex('c5ea591d')

# x86 fills unused space between functions with this byte (int3). We keep our
# 4-byte scale value in such a gap.
PADDING_BYTE = b'\xcc'
MIN_PADDING_LENGTH = 8
PADDING_SEARCH_RANGE = 0x100000


class GyroBoostError(Exception):
    """An expected problem: a message for the user and the exit code to return."""

    def __init__(self, exit_code, message):
        super().__init__(message)
        self.exit_code = exit_code


class Section(NamedTuple):
    """One section of a Windows executable, such as .text (the program code)."""
    name: bytes
    memory_size: int
    rva: int
    file_size: int
    file_offset: int


class GyroCode(NamedTuple):
    """Where the gyro code is, and whether it is already patched."""
    patch_rva: int                 # the 8 bytes we replace
    scale_rva: int                 # where our scale value is stored
    multiplier: Optional[float]    # None if the code is original


# --- Finding the gyro code ---------------------------------------------------

def hex_to_regex(hex_pattern):
    """Turn a readable hex pattern into a regular expression for bytes.

    '??' matches any byte. '<name ... >' captures the bytes in between.
    """
    regex = b''
    for token in hex_pattern.split():
        if token == '??':
            regex += b'.'
        elif token.startswith('<'):
            regex += b'(?P' + token.encode() + b'>'
        elif token == '>':
            regex += b')'
        else:
            regex += re.escape(bytes.fromhex(token))
    return regex


# The machine code around the yaw conversion. Bytes that may differ between
# game versions (stack positions, distances to constants) are '??'.
GYRO_PATTERN = re.compile(
    # Load the three constants. We capture the distance to each one.
    hex_to_regex('c5 fa 10 35 <full_scale ?? ?? ?? ?? >')
    + hex_to_regex('c5 fa 10 2d <degrees ?? ?? ?? ?? >')
    + hex_to_regex('c5 fa 10 25 <radians ?? ?? ?? ?? >')

    # Skip the accelerometer maths and most of the pitch axis.
    + b'.{40,160}?'

    + hex_to_regex('c5 fa 10 4c 24 <yaw_position ?? >')     # load raw yaw
    + hex_to_regex('c5 ea 59 c4')                           # finish pitch
    + hex_to_regex('c5 f2 5e d6')                           # yaw / 32767
    + hex_to_regex('c5 fa 10 4c 24 <roll_position ?? >')    # load raw roll
    + hex_to_regex('c5 fa 11 43 0c')                        # store pitch

    # The 8 bytes we replace: either original or already patched.
    + b'(?P<yaw_scaling>'
    + re.escape(ORIGINAL_CODE) + b'|' + re.escape(PATCH_OPCODE) + b'.{4}'
    + b')'

    + hex_to_regex('c5 f2 5e c6')                           # roll / 32767
    + hex_to_regex('c5 f8 28 74 24 ??')                     # restore a register
    + hex_to_regex('c5 fa 59 d5')                           # roll * 2000
    + hex_to_regex('c5 f8 10 44 24 ??')                     # load orientation
    + hex_to_regex('c5 fa 11 5b 10')                        # store yaw
    + hex_to_regex('c5 ea 59 dc')                           # roll * pi / 180
    + hex_to_regex('c5 fa 11 5b 14'),                       # store roll
    re.DOTALL)


def read_sections(read):
    """List the sections of a Windows executable.

    read(offset, size) must return bytes counted from the start of the file
    or of the loaded program. The headers are the same in both.
    """
    if read(0, 2) != b'MZ':
        raise GyroBoostError(EXIT_NOT_RECOGNISED, 'Not a Windows executable.')

    # Offset 0x3C always holds the position of the PE header.
    pe_header = struct.unpack('<I', read(0x3C, 4))[0]
    if read(pe_header, 4) != b'PE\0\0':
        raise GyroBoostError(EXIT_NOT_RECOGNISED, 'PE header not found.')

    section_count = struct.unpack('<H', read(pe_header + 6, 2))[0]
    optional_header_size = struct.unpack('<H', read(pe_header + 20, 2))[0]
    section_table = pe_header + 24 + optional_header_size

    sections = []
    for index in range(section_count):
        # Entries are 40 bytes long. We only need the first 24.
        entry = read(section_table + 40 * index, 24)
        name, *numbers = struct.unpack('<8sIIII', entry)
        sections.append(Section(name.rstrip(b'\0'), *numbers))
    return sections


def find_code_section(sections):
    for section in sections:
        if section.name == b'.text':
            return section
    raise GyroBoostError(EXIT_NOT_RECOGNISED, 'No .text section.')


def is_gyro_conversion(match, code_rva, read_rva):
    """Check that a pattern match really is the gyro conversion."""
    expected_constants = {
        'full_scale': RAW_FULL_SCALE,
        'degrees': DEGREES_PER_SECOND,
        'radians': RADIANS_PER_DEGREE,
    }
    for group, expected in expected_constants.items():
        # x86 counts the distance to a constant from the end of the instruction.
        distance = struct.unpack('<i', match[group])[0]
        constant_rva = code_rva + match.end(group) + distance
        value = struct.unpack('<f', read_rva(constant_rva, 4))[0]
        if abs(value - expected) > expected * 1e-4:
            return False

    # Steam stores the pitch, roll and yaw rates one after another as 4-byte
    # numbers, so yaw must come right after roll.
    yaw_position = match['yaw_position'][0]
    roll_position = match['roll_position'][0]
    return yaw_position == roll_position + 4


def read_existing_patch(code, code_rva, patch_offset):
    """Describe a patch that an earlier run already applied."""
    patch_end = patch_offset + len(ORIGINAL_CODE)
    distance = struct.unpack_from('<i', code, patch_offset + len(PATCH_OPCODE))[0]
    scale_offset = patch_end + distance

    if 0 <= scale_offset <= len(code) - 4:
        scale = struct.unpack_from('<f', code, scale_offset)[0]
        multiplier = scale / NORMAL_SCALE
        # Allow for tiny rounding differences at both ends of the range.
        if MIN_MULTIPLIER * 0.99 <= multiplier <= MAX_MULTIPLIER * 1.001:
            return GyroCode(code_rva + patch_offset, code_rva + scale_offset, multiplier)

    raise GyroBoostError(EXIT_NOT_RECOGNISED,
                         'Existing patch looks wrong; nothing changed.')


def find_scale_storage(code, code_rva, patch_offset):
    """Find 4 unused bytes after the gyro code to store our scale value in."""
    search_area = code[patch_offset:patch_offset + PADDING_SEARCH_RANGE]
    padding_pattern = re.escape(PADDING_BYTE) + b'{%d,}' % MIN_PADDING_LENGTH

    for gap in re.finditer(padding_pattern, search_area):
        gap_start = code_rva + patch_offset + gap.start()
        gap_end = code_rva + patch_offset + gap.end()
        # Round up to a multiple of 4, so the value can be updated in one step.
        scale_rva = (gap_start + 3) // 4 * 4
        if scale_rva + 4 <= gap_end:
            return scale_rva

    raise GyroBoostError(EXIT_NOT_RECOGNISED,
                         'No free space near the gyro code; nothing changed.')


def find_gyro_code(code, code_rva, read_rva):
    """Find the gyro conversion in the program code and return a GyroCode."""
    matches = [match for match in GYRO_PATTERN.finditer(code)
               if is_gyro_conversion(match, code_rva, read_rva)]

    # With anything other than exactly one match, patching would be a guess.
    if len(matches) != 1:
        raise GyroBoostError(
            EXIT_NOT_RECOGNISED,
            f'Gyro code not recognised ({len(matches)} matches). '
            'The game was probably updated; nothing changed.')

    match = matches[0]
    patch_offset = match.start('yaw_scaling')
    if match['yaw_scaling'] != ORIGINAL_CODE:
        return read_existing_patch(code, code_rva, patch_offset)

    scale_rva = find_scale_storage(code, code_rva, patch_offset)
    return GyroCode(code_rva + patch_offset, scale_rva, multiplier=None)


# --- Working with the running game -------------------------------------------

def find_game():
    """Return (process ID, address where DS2.exe is loaded)."""
    games = []
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            # The game's crash reporter (crs-handler.exe) also loads DS2.exe,
            # so check the process name and not just the loaded file.
            with open(f'/proc/{pid}/comm') as name_file:
                if name_file.read().strip() != GAME_NAME:
                    continue
            with open(f'/proc/{pid}/maps') as maps_file:
                load_address = find_load_address(maps_file)
        except OSError:
            continue    # the process ended, or belongs to another user
        if load_address is not None:
            games.append((int(pid), load_address))

    if not games:
        raise GyroBoostError(EXIT_NOT_RUNNING, 'Game is not running.')
    if len(games) > 1:
        raise GyroBoostError(EXIT_ERROR, f'More than one game process: {games}')
    return games[0]


def find_load_address(maps_file):
    """Find where DS2.exe starts in a process's list of memory mappings."""
    for line in maps_file:
        # Fields: address range, permissions, file offset, device, inode, path
        fields = line.rstrip('\n').split(None, 5)
        if len(fields) < 6:
            continue
        address_range, file_offset, path = fields[0], fields[2], fields[5]
        if path.endswith('/' + GAME_NAME) and int(file_offset, 16) == 0:
            return int(address_range.split('-')[0], 16)
    return None


class GameMemory:
    """Reads and writes the running game's memory, using RVAs as addresses."""

    def __init__(self, pid, load_address, writable):
        self.load_address = load_address
        try:
            # Linux exposes another process's memory as a file.
            self.file = open(f'/proc/{pid}/mem', 'r+b' if writable else 'rb', buffering=0)
        except PermissionError:
            raise GyroBoostError(EXIT_NO_PERMISSION,
                                 'No permission to access the game; try again with sudo.')

    def __enter__(self):
        return self

    def __exit__(self, *exception_details):
        self.file.close()

    def read(self, rva, size):
        self.file.seek(self.load_address + rva)
        data = b''
        while len(data) < size:    # large reads can arrive in several parts
            part = self.file.read(size - len(data))
            if not part:
                raise GyroBoostError(EXIT_ERROR, 'Could not read game memory.')
            data += part
        return data

    def write(self, rva, data):
        self.file.seek(self.load_address + rva)
        self.file.write(data)
        if self.read(rva, len(data)) != data:
            raise GyroBoostError(EXIT_ERROR, 'Write did not stick.')


class PausedProcess:
    """Pauses a process inside a 'with' block, and always resumes it after."""

    def __init__(self, pid):
        self.pid = pid

    def __enter__(self):
        os.kill(self.pid, signal.SIGSTOP)
        for _ in range(100):    # wait up to 1 second
            if self.is_paused():
                return self
            time.sleep(0.01)
        os.kill(self.pid, signal.SIGCONT)
        raise GyroBoostError(EXIT_ERROR, 'Could not pause the game; nothing changed.')

    def __exit__(self, *exception_details):
        os.kill(self.pid, signal.SIGCONT)

    def is_paused(self):
        try:
            with open(f'/proc/{self.pid}/stat') as stat_file:
                # The state letter comes right after the name in parentheses.
                state = stat_file.read().rsplit(')', 1)[1].split()[0]
        except OSError:
            return False
        return state == 'T'


# --- Commands ----------------------------------------------------------------

def open_game(writable):
    """Find the game and its gyro code. Returns (pid, memory, gyro code)."""
    pid, load_address = find_game()
    memory = GameMemory(pid, load_address, writable)
    code_section = find_code_section(read_sections(memory.read))
    code = memory.read(code_section.rva, code_section.memory_size)
    return pid, memory, find_gyro_code(code, code_section.rva, memory.read)


def show_status():
    pid, memory, gyro = open_game(writable=False)
    with memory:
        if gyro.multiplier is None:
            return f'pid {pid}: not patched'
        return f'pid {pid}: horizontal gyro x{gyro.multiplier:g}'


def apply_multiplier(multiplier):
    pid, memory, gyro = open_game(writable=True)
    with memory, PausedProcess(pid):
        # Store the scale value first, so it is ready before any code uses it.
        memory.write(gyro.scale_rva, struct.pack('<f', NORMAL_SCALE * multiplier))
        if gyro.multiplier is None:
            patch_end = gyro.patch_rva + len(ORIGINAL_CODE)
            distance = struct.pack('<i', gyro.scale_rva - patch_end)
            memory.write(gyro.patch_rva, PATCH_OPCODE + distance)
    return f'pid {pid}: horizontal gyro x{multiplier:g} (code at RVA {gyro.patch_rva:#x})'


def restore_original():
    pid, memory, gyro = open_game(writable=True)
    with memory:
        if gyro.multiplier is None:
            return f'pid {pid}: already original'
        with PausedProcess(pid):
            memory.write(gyro.patch_rva, ORIGINAL_CODE)
            memory.write(gyro.scale_rva, PADDING_BYTE * 4)
    return f'pid {pid}: original code restored'


def check_file(path):
    """Look for the gyro code in a DS2.exe on disk, without running the game."""
    with open(path, 'rb') as exe_file:
        file_data = exe_file.read()

    sections = read_sections(lambda offset, size: file_data[offset:offset + size])

    def read_rva(rva, size):
        # Sections sit at different places in the file than in memory.
        for section in sections:
            if section.rva <= rva and rva + size <= section.rva + section.file_size:
                start = section.file_offset + rva - section.rva
                return file_data[start:start + size]
        raise GyroBoostError(EXIT_NOT_RECOGNISED, 'Constant lies outside the file.')

    code_section = find_code_section(sections)
    code_end = code_section.file_offset + code_section.file_size
    code = file_data[code_section.file_offset:code_end]
    gyro = find_gyro_code(code, code_section.rva, read_rva)
    return f'compatible: gyro code at RVA {gyro.patch_rva:#x}, storage at {gyro.scale_rva:#x}'


def parse_multiplier(text):
    try:
        multiplier = float(text)
    except ValueError:
        raise GyroBoostError(EXIT_ERROR, __doc__)
    if not MIN_MULTIPLIER <= multiplier <= MAX_MULTIPLIER:
        raise GyroBoostError(
            EXIT_ERROR, f'Multiplier must be between {MIN_MULTIPLIER} and {MAX_MULTIPLIER}.')
    return multiplier


def run_command(arguments):
    """Run the command given by the user and return the message to print."""
    if len(arguments) == 2 and arguments[0] == '--check':
        return check_file(arguments[1])
    if len(arguments) != 1:
        raise GyroBoostError(EXIT_ERROR, __doc__)

    command = arguments[0]
    if command == 'status':
        return show_status()
    if command == 'off':
        return restore_original()
    return apply_multiplier(parse_multiplier(command))


def main():
    try:
        print(run_command(sys.argv[1:]))
    except GyroBoostError as error:
        print(error, file=sys.stderr)
        sys.exit(error.exit_code)
    except OSError as error:
        print(f'Error: {error}', file=sys.stderr)
        sys.exit(EXIT_ERROR)


if __name__ == '__main__':
    main()
