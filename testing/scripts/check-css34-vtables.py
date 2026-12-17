#!/usr/bin/env python3
"""Check css34 SDKTools / SDKHooks gamedata vtable offsets against server_i486.so.

Usage: check-css34-vtables.py <server_i486.so> <gamedata dir> [--skip FILE]...
       check-css34-vtables.py <server_i486.so> --dump CLASS

Reads the CCSPlayer (and CWeaponCSBase) vtables straight from the v34 server
binary, which still ships symbols, and verifies every "linux" offset in
sdktools.games/game.cstrike.txt, sdkhooks.games/game.cstrike.txt and
core.games/engine.ep1.txt (DispatchKeyValue) whose
method is virtual on v34. Offsets for methods that are not virtual on v34
(e.g. GetMaxHealth) are reported as failures because SM would hook or call an
unrelated slot. sm-cstrike.games/game.cstrike.txt offsets that cstrike.ext reads
next to code are checked against the code: TTeamScoreOffset/CTTeamScoreOffset
must land on the disp32 of a "movsx r32, word [reg + disp32]" in
CCSGameRules::CheckWinLimit, and WeaponPrice must be the field that
CCSWeaponInfo::GetWeaponPrice returns. --skip FILE leaves out one gamedata file (relative to the
gamedata dir) for a frozen package built before that file had css34 offsets.
Pure python3 stdlib (no pyelftools) so it runs on CI hosts.
"""
import re
import struct
import subprocess
import sys

# gamedata key -> (vtable symbol, C++ method name)
CHECKS = {
    'sdktools.games/game.cstrike.txt': {
        'SetOwnerEntity': ('_ZTV9CCSPlayer', 'SetOwnerEntity'),
        'GiveNamedItem': ('_ZTV9CCSPlayer', 'GiveNamedItem'),
        'RemovePlayerItem': ('_ZTV9CCSPlayer', 'RemovePlayerItem'),
        'Weapon_GetSlot': ('_ZTV9CCSPlayer', 'Weapon_GetSlot'),
        'Ignite': ('_ZTV9CCSPlayer', 'Ignite'),
        'Extinguish': ('_ZTV9CCSPlayer', 'Extinguish'),
        'Teleport': ('_ZTV9CCSPlayer', 'Teleport'),
        'CommitSuicide': ('_ZTV9CCSPlayer', 'CommitSuicide'),
        'GetVelocity': ('_ZTV9CCSPlayer', 'GetVelocity'),
        'EyeAngles': ('_ZTV9CCSPlayer', 'EyeAngles'),
        'AcceptInput': ('_ZTV9CCSPlayer', 'AcceptInput'),
        'DispatchKeyValue': ('_ZTV9CCSPlayer', 'KeyValue(char const*, char const*)'),
        'DispatchKeyValueFloat': ('_ZTV9CCSPlayer', 'KeyValue(char const*, float)'),
        'DispatchKeyValueVector': ('_ZTV9CCSPlayer', 'KeyValue(char const*, Vector)'),
        'SetEntityModel': ('_ZTV9CCSPlayer', 'SetModel'),
        'WeaponEquip': ('_ZTV9CCSPlayer', 'Weapon_Equip'),
        'Activate': ('_ZTV9CCSPlayer', 'Activate'),
        'PlayerRunCmd': ('_ZTV9CCSPlayer', 'PlayerRunCommand'),
        'GiveAmmo': ('_ZTV9CCSPlayer', 'GiveAmmo'),
        'GetAttachment': ('_ZTV9CCSPlayer', 'GetAttachment(int, matrix3x4_t&)'),
    },
    # Core reads its own copy for AllocPooledString (SetEntPropString, #192).
    'core.games/engine.ep1.txt': {
        'DispatchKeyValue': ('_ZTV9CCSPlayer', 'KeyValue(char const*, char const*)'),
    },
    'sdkhooks.games/game.cstrike.txt': {
        'Blocked': ('_ZTV9CCSPlayer', 'Blocked'),
        'EndTouch': ('_ZTV9CCSPlayer', 'EndTouch'),
        'FireBullets': ('_ZTV9CCSPlayer', 'FireBullets'),
        'GetMaxHealth': ('_ZTV9CCSPlayer', 'GetMaxHealth'),
        'GroundEntChanged': ('_ZTV9CCSPlayer', 'NetworkStateChanged_m_hGroundEntity'),
        'OnTakeDamage': ('_ZTV9CCSPlayer', 'OnTakeDamage'),
        'OnTakeDamage_Alive': ('_ZTV9CCSPlayer', 'OnTakeDamage_Alive'),
        'PreThink': ('_ZTV9CCSPlayer', 'PreThink'),
        'PostThink': ('_ZTV9CCSPlayer', 'PostThink'),
        'Reload': ('_ZTV13CWeaponCSBase', 'Reload'),
        'SetTransmit': ('_ZTV9CCSPlayer', 'SetTransmit'),
        'ShouldCollide': ('_ZTV9CCSPlayer', 'ShouldCollide'),
        'Spawn': ('_ZTV9CCSPlayer', 'Spawn'),
        'StartTouch': ('_ZTV9CCSPlayer', 'StartTouch'),
        'Think': ('_ZTV9CCSPlayer', 'Think'),
        'Touch': ('_ZTV9CCSPlayer', 'Touch'),
        'TraceAttack': ('_ZTV9CCSPlayer', 'TraceAttack'),
        'Use': ('_ZTV9CCSPlayer', 'Use'),
        'VPhysicsUpdate': ('_ZTV9CCSPlayer', 'VPhysicsUpdate'),
        'Weapon_CanSwitchTo': ('_ZTV9CCSPlayer', 'Weapon_CanSwitchTo'),
        'Weapon_CanUse': ('_ZTV9CCSPlayer', 'Weapon_CanUse'),
        'Weapon_Drop': ('_ZTV9CCSPlayer', 'Weapon_Drop'),
        'Weapon_Equip': ('_ZTV9CCSPlayer', 'Weapon_Equip'),
        'Weapon_Switch': ('_ZTV9CCSPlayer', 'Weapon_Switch'),
    },
}


class Elf32:
    def __init__(self, path):
        self.data = open(path, 'rb').read()
        d = self.data
        if d[:4] != b'\x7fELF' or d[4] != 1:
            raise SystemExit('{0}: not a 32-bit ELF'.format(path))
        (self.shoff,) = struct.unpack_from('<I', d, 0x20)
        self.shentsize, self.shnum, self.shstrndx = struct.unpack_from('<HHH', d, 0x2E)
        (phoff,) = struct.unpack_from('<I', d, 0x1C)
        phentsize, phnum = struct.unpack_from('<HH', d, 0x2A)
        self.sections = [self._sh(i) for i in range(self.shnum)]
        self.loads = []
        for i in range(phnum):
            p_type, p_offset, p_vaddr, _, p_filesz = struct.unpack_from('<IIIII', d, phoff + i * phentsize)
            if p_type == 1:
                self.loads.append((p_vaddr, p_offset, p_filesz))

    def _sh(self, i):
        f = struct.unpack_from('<IIIIIIIIII', self.data, self.shoff + i * self.shentsize)
        return dict(name=f[0], type=f[1], addr=f[3], offset=f[4], size=f[5], link=f[6], entsize=f[9])

    def strz(self, off):
        end = self.data.index(b'\0', off)
        return self.data[off:end].decode('latin-1')

    def symbols(self, sec):
        strtab = self.sections[sec['link']]['offset']
        out = []
        for i in range(sec['size'] // 16):
            name, value, size, info, _, _ = struct.unpack_from('<IIIBBH', self.data, sec['offset'] + i * 16)
            out.append((self.strz(strtab + name) if name else '', value, size, info & 0xF))
        return out

    def read(self, va, n):
        for vaddr, off, filesz in self.loads:
            if vaddr <= va and va + n <= vaddr + filesz:
                return self.data[off + va - vaddr: off + va - vaddr + n]
        raise ValueError('address {0:#x} not in a PT_LOAD segment'.format(va))


def load_vtables(path, wanted):
    elf = Elf32(path)
    syms, funcs, symtabs = {}, {}, {}
    for idx, sec in enumerate(elf.sections):
        if sec['type'] in (2, 11):  # SYMTAB, DYNSYM
            table = elf.symbols(sec)
            symtabs[idx] = table
            for name, value, size, typ in table:
                if name:
                    syms.setdefault(name, (value, size))
                    if typ == 2 and value:
                        funcs.setdefault(value, name)
    relocs = {}
    for sec in elf.sections:
        if sec['type'] == 9:  # REL
            table = symtabs.get(sec['link'], [])
            for i in range(sec['size'] // 8):
                r_off, r_info = struct.unpack_from('<II', elf.data, sec['offset'] + i * 8)
                symidx = r_info >> 8
                if symidx and symidx < len(table):
                    relocs[r_off] = table[symidx][0]
    mangled = {}
    for vt in wanted:
        if vt not in syms:
            raise SystemExit('{0}: vtable symbol {1} not found'.format(path, vt))
        addr, size = syms[vt]
        raw = elf.read(addr, size)
        entries = []
        for i in range(size // 4):
            (val,) = struct.unpack_from('<I', raw, i * 4)
            entries.append(relocs.get(addr + i * 4) or funcs.get(val, ''))
        mangled[vt] = entries[2:]  # skip offset-to-top + typeinfo
    flat = [n for v in mangled.values() for n in v]
    # Python 3.4 (Debian 8 / Ubuntu 14.04) has no subprocess.run.
    proc = subprocess.Popen(
        ['c++filt'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    demangled, _err = proc.communicate('\n'.join(flat))
    demangled = demangled.split('\n')
    out, pos = {}, 0
    for vt, entries in mangled.items():
        out[vt] = demangled[pos:pos + len(entries)]
        pos += len(entries)
    return out


CSTRIKE = 'sm-cstrike.games/game.cstrike.txt'
# gamedata offset -> (function symbol, kind)
CODE_CHECKS = {
    'CTTeamScoreOffset': ('_ZN12CCSGameRules13CheckWinLimitEv', 'movsx-operand'),
    'TTeamScoreOffset': ('_ZN12CCSGameRules13CheckWinLimitEv', 'movsx-operand'),
    'WeaponPrice': ('_ZN13CCSWeaponInfo14GetWeaponPriceEv', 'getter-field'),
}


def getter_field(code):
    """disp32 of the first "mov r32, [reg + disp32]" (8B, ModRM mod=10) before ret."""
    for i in range(len(code) - 5):
        if code[i] == 0xC3:
            break
        if code[i] == 0x8B and code[i + 1] >> 6 == 2 and code[i + 1] & 7 != 4:
            return struct.unpack_from('<i', code, i + 2)[0]
    return None


def check_code_offsets(server_so, gamedata):
    """Returns the number of failures."""
    elf = Elf32(server_so)
    syms = {}
    for sec in elf.sections:
        if sec['type'] in (2, 11):
            for name, value, size, typ in elf.symbols(sec):
                if name and value and typ == 2:
                    syms.setdefault(name, (value, size))
    offsets = gamedata_offsets('{0}/{1}'.format(gamedata, CSTRIKE))
    failures = 0
    for key, (sym, kind) in CODE_CHECKS.items():
        if key not in offsets or sym not in syms:
            print('FAIL: {0} {1}: no "linux" offset or no {2} in server_i486.so'.format(CSTRIKE, key, sym))
            failures += 1
            continue
        addr, size = syms[sym]
        code = elf.read(addr, max(size, 16))
        got = offsets[key]
        if kind == 'movsx-operand':
            ok = 3 <= got <= len(code) - 4 and code[got - 3:got - 1] == b'\x0f\xbf' and code[got - 1] >> 6 == 2
            if ok:
                field = struct.unpack_from('<i', code, got)[0]
                print('OK: {0} {1} linux={2} (movsx disp32, field {3:#x})'.format(CSTRIKE, key, got, field))
            else:
                print('FAIL: {0} {1} linux={2}: {3}+{2} is not the disp32 of a movsx r32, word [reg+disp32]'.format(
                    CSTRIKE, key, got, sym))
                failures += 1
        else:
            field = getter_field(code)
            if field == got:
                print('OK: {0} {1} linux={2} ({3} returns field {2:#x})'.format(CSTRIKE, key, got, sym))
            else:
                print('FAIL: {0} {1} linux={2}: {3} returns field {4} ({5})'.format(
                    CSTRIKE, key, got, sym, field, code[:16].hex(' ')))
                failures += 1
    return failures


# Keys that must stay absent (not virtual on v34); a present one is checked
# and fails like any wrong offset.
ABSENT_OK = {'GetMaxHealth'}


def block_after(text, start):
    """The text between the brace that follows `start` and its match."""
    open_at = text.index('{', start)
    depth = 0
    for i in range(open_at, len(text)):
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0:
                return text[open_at + 1:i]
    raise ValueError('unbalanced braces after offset {0}'.format(start))


def gamedata_offsets(path):
    """Every "linux" offset in every "Offsets" block (any indentation).

    Returns {key: linux offset}; raises on a key given two different values.
    """
    text = open(path, encoding='latin-1').read()
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    text = re.sub(r'//[^\n]*', '', text)
    offsets = {}
    for match in re.finditer(r'"Offsets"\s*(?=\{)', text):
        block = block_after(text, match.end())
        for key, body in re.findall(r'"(\w+)"\s*\{([^{}]*)\}', block):
            kv = dict(re.findall(r'"([^"]+)"\s*"([^"]*)"', body))
            if not kv.get('linux', '').isdigit():
                continue
            value = int(kv['linux'])
            if offsets.get(key, value) != value:
                raise SystemExit('{0}: {1} has linux offsets {2} and {3}'.format(
                    path, key, offsets[key], value))
            offsets[key] = value
    return offsets


def main():
    args = sys.argv[1:]
    if len(args) >= 3 and args[1] == '--dump':
        vt = args[2]
        for i, n in enumerate(load_vtables(args[0], [vt])[vt]):
            print(i, n)
        return 0
    skip = set()
    while len(args) > 2 and args[-2] == '--skip':
        if args[-1] not in CHECKS and args[-1] != CSTRIKE:
            print('unknown gamedata file for --skip: ' + args[-1], file=sys.stderr)
            return 2
        skip.add(args[-1])
        args = args[:-2]
    if len(args) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    server_so, gamedata = args
    vtables = load_vtables(server_so, {vt for f in CHECKS.values() for vt, _ in f.values()})
    failures = 0
    checked = 0
    expected = 0
    for rel, checks in CHECKS.items():
        if rel in skip:
            print('SKIP: {0} (--skip)'.format(rel))
            continue
        offsets = gamedata_offsets('{0}/{1}'.format(gamedata, rel))
        for key, (vt, method) in checks.items():
            if key not in offsets:
                if key in ABSENT_OK:
                    print('OK: {0} {1} absent (not virtual on v34)'.format(rel, key))
                    continue
                # A reindent or rename must not turn into "nothing checked".
                print('FAIL: {0} {1}: no "linux" offset found'.format(rel, key))
                failures += 1
                expected += 1
                continue
            expected += 1
            checked += 1
            pat = re.compile(r'::' + re.escape(method) + ('' if '(' in method else r'\('))
            slots = [i for i, n in enumerate(vtables[vt]) if pat.search(n)]
            got = offsets[key]
            if got in slots:
                print('OK: {0} {1} linux={2}'.format(rel, key, got))
            elif not slots:
                if got < len(vtables[vt]):
                    slot = vtables[vt][got]
                else:
                    slot = 'out of range'
                print('FAIL: {0} {1} linux={2}: {3} is not virtual on v34 (slot {2} is {4})'.format(
                    rel, key, got, method, slot))
                failures += 1
            else:
                print('FAIL: {0} {1} linux={2}, v34 vtable slot is {3} ({4})'.format(
                    rel, key, got, slots, vtables[vt][slots[0]]))
                failures += 1
    if CSTRIKE in skip:
        print('SKIP: {0} (--skip)'.format(CSTRIKE))
    else:
        failures += check_code_offsets(server_so, gamedata)
    if checked == 0 or checked != expected:
        print('FAIL: checked {0} of {1} expected offsets'.format(checked, expected))
        failures += 1
    if failures:
        print('css34 vtable check FAILED ({0})'.format(failures))
        return 1
    print('css34 vtable check PASSED ({0} offsets)'.format(checked))
    return 0


if __name__ == '__main__':
    sys.exit(main())
