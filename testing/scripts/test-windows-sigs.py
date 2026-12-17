#!/usr/bin/env python3
"""check-css34-windows-sigs.py on a synthetic PE image and gamedata tree."""
from pathlib import Path
import importlib.util
import os
import struct
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name('check-css34-windows-sigs.py')
spec = importlib.util.spec_from_file_location('sigs', SCRIPT)
sigs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sigs)

BASE = 0x22000000


def pe(text):
    """A minimal PE32 with one .text section at RVA 0x1000."""
    opt_size = 224
    header = bytearray(0x200)
    header[0:2] = b'MZ'
    struct.pack_into('<I', header, 0x3C, 0x80)
    header[0x80:0x84] = b'PE\0\0'
    struct.pack_into('<HH', header, 0x84, 0x14C, 1)  # i386, 1 section
    struct.pack_into('<H', header, 0x84 + 16, opt_size)
    opt = 0x98
    struct.pack_into('<H', header, opt, 0x10B)
    struct.pack_into('<I', header, opt + 28, BASE)
    struct.pack_into('<I', header, opt + 56, 0x1000 + len(text))
    sec = opt + opt_size
    header[sec:sec + 8] = b'.text\0\0\0'
    struct.pack_into('<IIII', header, sec + 8, len(text), 0x1000, len(text), 0x200)
    return bytes(header) + text


def gamedata(entries, offsets=()):
    body = ''.join('"{0}" {{ "library" "{1}" "windows" "{2}" "linux" "@sym" }}\n'.format(*e) for e in entries)
    offs = ''.join('"{0}" {{ "windows" "{1}" "linux" "1" }}\n'.format(*o) for o in offsets)
    return ('/* comment */\n"Games" { "#default" { "Offsets" {\n' + offs + '} "Signatures" {\n'
            + body + '} } }\n')


def esc(data):
    return ''.join('\\x{0:02X}'.format(b) for b in data)


class WindowsSigs(unittest.TestCase):
    def run_check(self, text, entries, multi=None, offsets=()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'cstrike/bin').mkdir(parents=True)
            (root / 'bin').mkdir()
            (root / 'cstrike/bin/server.dll').write_bytes(pe(text))
            (root / 'bin/engine.dll').write_bytes(pe(b'\xCC' * 64))
            gd = root / 'gamedata'
            for rel in sigs.FILES:
                (gd / rel).parent.mkdir(parents=True, exist_ok=True)
                (gd / rel).write_text(gamedata(entries, offsets) if rel == sigs.FILES[0] else gamedata([]))
            env = dict(os.environ)
            return subprocess.run([sys.executable, str(SCRIPT), str(root), str(gd)],
                                  capture_output=True, text=True, env=env)

    def test_unique_wildcarded_signature_passes(self):
        text = b'\x90' * 16 + b'\xA1\x58\x12\x00\x22\x80\x38\x00\x53' + b'\xCC' * 16
        r = self.run_check(text, [('Fn', 'server', '\\xA1\\x2A\\x2A\\x2A\\x2A\\x80\\x38\\x00\\x53')])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('OK: sm-cstrike.games/game.cstrike.txt Fn -> server 0x22001010', r.stdout)

    def test_absolute_address_fails_even_when_it_matches(self):
        # mov eax, [0x22001010]: an address inside the image, spelled out
        text = b'\xA1\x10\x10\x00\x22\x80\x38\x00\x53' + b'\xCC' * 16
        r = self.run_check(text, [('Fn', 'server', esc(text[:9]))])
        self.assertEqual(r.returncode, 1)
        self.assertIn('absolute address 0x22001010 at byte 1', r.stdout)
        self.assertIn('OK: sm-cstrike.games/game.cstrike.txt Fn', r.stdout)

    def test_two_matches_fail(self):
        text = (b'\x55\x8B\xEC\x83\xEC' + b'\xCC' * 8) * 2
        r = self.run_check(text, [('Fn', 'server', '\\x55\\x8B\\xEC\\x83\\xEC')])
        self.assertEqual(r.returncode, 1)
        self.assertIn('2 matches in server.dll (expected 1)', r.stdout)

    def test_missing_signature_fails(self):
        r = self.run_check(b'\xCC' * 32, [('Fn', 'server', '\\x55\\x8B\\xEC')])
        self.assertEqual(r.returncode, 1)
        self.assertIn('0 matches', r.stdout)

    def test_no_signatures_is_a_failure(self):
        r = self.run_check(b'\xCC' * 32, [])
        self.assertEqual(r.returncode, 1)
        self.assertIn('no Windows signatures found', r.stdout)

    # CheckWinLimit-like head: mov eax,[abs]; ...; movsx ecx, word [esi+0x260]
    WIN = b'\xA1\x10\x20\x00\x00\x56\x8B\xF1\x0F\xBF\x8E\x60\x02\x00\x00\x0F\xBF\x86\x62\x02\x00\x00'

    def test_team_score_offset_on_movsx_operand_passes(self):
        r = self.run_check(self.WIN + b'\xCC' * 16, [('CheckWinLimit', 'server', esc(self.WIN[:8]))],
                           offsets=[('CTTeamScoreOffset', 11), ('TTeamScoreOffset', 18)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('CTTeamScoreOffset=11: CheckWinLimit+11 is the disp32 of 0F BF (field 0x260)', r.stdout)
        self.assertIn('TTeamScoreOffset=18', r.stdout)

    def test_team_score_offset_off_the_operand_fails(self):
        r = self.run_check(self.WIN + b'\xCC' * 16, [('CheckWinLimit', 'server', esc(self.WIN[:8]))],
                           offsets=[('CTTeamScoreOffset', 12)])
        self.assertEqual(r.returncode, 1)
        self.assertIn('FAIL: sm-cstrike.games/game.cstrike.txt CTTeamScoreOffset=12', r.stdout)

    def test_weapon_price_must_match_getter(self):
        text = b'\xCC' * 8 + b'\x8B\x81\x0C\x08\x00\x00\xC3' + b'\xCC' * 8
        entry = [('GetWeaponPrice', 'server', '\\x8B\\x81\\x0C\\x08\\x00\\x00\\xC3')]
        r = self.run_check(text, entry, offsets=[('WeaponPrice', 2060)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('WeaponPrice=2060: GetWeaponPrice returns field 0x80c', r.stdout)
        r = self.run_check(text, entry, offsets=[('WeaponPrice', 2308)])
        self.assertEqual(r.returncode, 1)
        self.assertIn('FAIL: sm-cstrike.games/game.cstrike.txt WeaponPrice=2308', r.stdout)

    def test_parser_skips_comments_and_symbols(self):
        tree = sigs.parse_kv('// x\n"Games" { /* "a" { */ "Signatures" { "F" { "windows" "@F" } '
                             '"G" { "library" "engine" "windows" "\\x90" } } }')
        self.assertEqual(list(sigs.signatures(tree)), [('G', 'engine', '\\x90')])


if __name__ == '__main__':
    unittest.main()
