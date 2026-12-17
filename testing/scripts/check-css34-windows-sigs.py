#!/usr/bin/env python3
"""Check the css34 Windows byte signatures against the v34 server.dll / engine.dll.

Usage: check-css34-windows-sigs.py <srcds dir> <gamedata dir>

<srcds dir> is the Windows server root (bin/engine.dll, cstrike/bin/server.dll).
Every "windows" byte signature ("\\x.." with \\x2A wildcards) in the css34 gamedata
files below must match its library's loaded image exactly once; SourceMod takes
the first match, so the few signatures that were always ambiguous on v34 are
pinned to their known match count in MULTI (a new match fails). A signature must not
spell an absolute address inside the image either: server.dll and engine.dll
carry relocations, and a relocated image would no longer match (#201,
GetTranslatedWeaponAlias). Offsets in SIG_OPERANDS point into a signature's match:
the int32 there is read as a field offset, so the bytes before it must be the
expected instruction. Symbol signatures ("@...") are Linux-only and skipped.
Pure python3 stdlib.
"""
import re
import struct
import sys

FILES = [
    'sm-cstrike.games/game.cstrike.txt',
    'sdktools.games/game.cstrike.txt',
    'sdktools.games/engine.ep1.txt',
    'core.games/engine.ep1.txt',
]
LIBRARIES = {
    'server': 'cstrike/bin/server.dll',
    'engine': 'bin/engine.dll',
}
# Signatures that match more than once in the v34 binaries (SourceMod uses the
# first match, lowest address). The count is pinned so a new match is caught.
MULTI = {
    ('sdktools.games/engine.ep1.txt', 'CreateGameRulesObject'): 2,
    ('sdktools.games/engine.ep1.txt', 'EntityFactory'): 4,
    ('core.games/engine.ep1.txt', 'LevelShutdown'): 2,
}
# Offsets that cstrike.ext reads as *(int *)(signature match + offset): the
# operand of a "movsx r32, word [reg + disp32]" (0F BF, ModRM mod=10) in
# CCSGameRules::CheckWinLimit, the int16 team win counters.
SIG_OPERANDS = {
    ('sm-cstrike.games/game.cstrike.txt', 'CTTeamScoreOffset'): ('CheckWinLimit', b'\x0F\xBF'),
    ('sm-cstrike.games/game.cstrike.txt', 'TTeamScoreOffset'): ('CheckWinLimit', b'\x0F\xBF'),
}
# Offsets that must equal the disp32 of the "mov eax, [ecx + disp32]; ret"
# getter a signature matches (CCSWeaponInfo::GetWeaponPrice).
SIG_GETTERS = {
    ('sm-cstrike.games/game.cstrike.txt', 'WeaponPrice'): 'GetWeaponPrice',
}
TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|"((?:[^"\\]|\\.)*)"|([{}])', re.S)


def parse_kv(text):
    """Valve KeyValues -> nested lists of (key, value-or-children)."""
    stack = [[]]
    key = None
    for m in TOKEN.finditer(text):
        if m.group(0).startswith(('//', '/*')):
            continue
        if m.group(2) == '{':
            if key is None:
                raise ValueError('block without a key')
            child = []
            stack[-1].append((key, child))
            stack.append(child)
            key = None
        elif m.group(2) == '}':
            if len(stack) == 1:
                raise ValueError('unbalanced }')
            stack.pop()
        elif key is None:
            key = m.group(1)
        else:
            stack[-1].append((key, m.group(1)))
            key = None
    if len(stack) != 1 or key is not None:
        raise ValueError('unbalanced block or dangling key')
    return stack[0]


def signatures(tree):
    """Yield (name, library, windows signature) from every Signatures block."""
    for key, value in tree:
        if not isinstance(value, list):
            continue
        if key.lower() == 'signatures':
            for name, body in value:
                if not isinstance(body, list):
                    continue
                fields = {k.lower(): v for k, v in body if isinstance(v, str)}
                win = fields.get('windows', '')
                if win.startswith('\\x'):
                    yield name, fields.get('library', 'server'), win
        else:
            yield from signatures(value)


def windows_offsets(tree):
    """Yield (name, windows value) from every Offsets block."""
    for key, value in tree:
        if not isinstance(value, list):
            continue
        if key.lower() == 'offsets':
            for name, body in value:
                if isinstance(body, list):
                    fields = {k.lower(): v for k, v in body if isinstance(v, str)}
                    if 'windows' in fields:
                        yield name, fields['windows']
        else:
            yield from windows_offsets(value)


def sig_bytes(sig):
    raw = re.findall(r'\\x([0-9A-Fa-f]{2})', sig)
    if ''.join('\\x' + b for b in raw) != sig:
        raise ValueError('not a plain \\x.. byte signature: ' + sig)
    return bytes(int(b, 16) for b in raw)


class Image:
    def __init__(self, path):
        data = open(path, 'rb').read()
        pe = struct.unpack_from('<I', data, 0x3C)[0]
        if data[pe:pe + 4] != b'PE\0\0':
            raise ValueError(path + ' is not a PE image')
        count = struct.unpack_from('<H', data, pe + 6)[0]
        opt = struct.unpack_from('<H', data, pe + 20)[0]
        self.base = struct.unpack_from('<I', data, pe + 24 + 28)[0]
        self.size = struct.unpack_from('<I', data, pe + 24 + 56)[0]
        # Map the sections at their RVAs: SourceMod scans the whole loaded image
        # (MemoryUtils::FindPattern from the module base), not only .text, and
        # takes the first match.
        image = bytearray(self.size)
        for i in range(count):
            off = pe + 24 + opt + 40 * i
            vsize, va, rsize, rawptr = struct.unpack_from('<IIII', data, off + 8)
            chunk = data[rawptr:rawptr + min(rsize, vsize or rsize)]
            image[va:va + len(chunk)] = chunk
        self.image = bytes(image)

    def find(self, sig):
        pattern = re.compile(b''.join(b'.' if c == 0x2A else re.escape(bytes([c])) for c in sig), re.S)
        return [self.base + m.start() for m in pattern.finditer(self.image)]

    def absolute_addresses(self, sig):
        out = []
        for i in range(len(sig) - 3):
            word = sig[i:i + 4]
            if 0x2A in word:
                continue
            value = struct.unpack('<I', word)[0]
            if self.base <= value < self.base + self.size:
                out.append((i, value))
        return out


def main():
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    srcds, gamedata = sys.argv[1:]
    images = {}
    failures = 0
    checked = 0
    found = {}
    for rel in FILES:
        tree = parse_kv(open('{0}/{1}'.format(gamedata, rel), encoding='utf-8', errors='replace').read())
        offsets = dict(windows_offsets(tree))
        for name, library, sig in signatures(tree):
            if library not in LIBRARIES:
                print('FAIL: {0} {1}: unknown library {2}'.format(rel, name, library))
                failures += 1
                continue
            if library not in images:
                images[library] = Image('{0}/{1}'.format(srcds, LIBRARIES[library]))
            image = images[library]
            data = sig_bytes(sig)
            hits = image.find(data)
            absolute = image.absolute_addresses(data)
            checked += 1
            if absolute:
                print('FAIL: {0} {1}: absolute address {2} in the signature (use \\x2A)'.format(
                    rel, name, ', '.join('0x{0:08X} at byte {1}'.format(v, i) for i, v in absolute)))
                failures += 1
            want = MULTI.get((rel, name), 1)
            if hits:
                found[(rel, name)] = (image, hits[0])
            if hits and len(hits) == want:
                note = '' if want == 1 else ' (first of {0} known matches)'.format(want)
                print('OK: {0} {1} -> {2} 0x{3:08X}{4}'.format(rel, name, library, hits[0], note))
            else:
                print('FAIL: {0} {1}: {2} matches in {3}.dll (expected {4})'.format(
                    rel, name, len(hits), library, want))
                failures += 1
        for (orel, oname), (signame, opcode) in SIG_OPERANDS.items():
            if orel != rel or oname not in offsets:
                continue
            if (rel, signame) not in found:
                print('FAIL: {0} {1}: no {2} match to read it from'.format(rel, oname, signame))
                failures += 1
                continue
            image, addr = found[(rel, signame)]
            off = int(offsets[oname], 0)
            at = addr - image.base + off
            before = image.image[at - 3:at - 1]
            modrm = image.image[at - 1]
            disp = struct.unpack_from('<i', image.image, at)[0]
            if before == opcode and modrm >> 6 == 2:
                print('OK: {0} {1}={2}: {3}+{2} is the disp32 of {4} (field 0x{5:X})'.format(
                    rel, oname, off, signame, before.hex(' ').upper(), disp))
            else:
                print('FAIL: {0} {1}={2}: bytes before {3}+{2} are {4} {5:02X}, expected {6} mod=10'.format(
                    rel, oname, off, signame, before.hex(' ').upper(), modrm, opcode.hex(' ').upper()))
                failures += 1
        for (orel, oname), signame in SIG_GETTERS.items():
            if orel != rel or oname not in offsets:
                continue
            if (rel, signame) not in found:
                print('FAIL: {0} {1}: no {2} match to compare with'.format(rel, oname, signame))
                failures += 1
                continue
            image, addr = found[(rel, signame)]
            at = addr - image.base
            code = image.image[at:at + 7]
            off = int(offsets[oname], 0)
            if code[:2] == b'\x8B\x81' and code[6] == 0xC3 and struct.unpack_from('<i', code, 2)[0] == off:
                print('OK: {0} {1}={2}: {3} returns field {2:#x}'.format(rel, oname, off, signame))
            else:
                print('FAIL: {0} {1}={2}: {3} match is {4}, not mov eax, [ecx+{2:#x}]; ret'.format(
                    rel, oname, off, signame, code.hex(' ').upper()))
                failures += 1
    if checked == 0:
        print('FAIL: no Windows signatures found under ' + gamedata)
        failures += 1
    if failures:
        print('css34 Windows signature check FAILED ({0})'.format(failures))
        return 1
    print('css34 Windows signature check PASSED ({0} signatures)'.format(checked))
    return 0


if __name__ == '__main__':
    sys.exit(main())
