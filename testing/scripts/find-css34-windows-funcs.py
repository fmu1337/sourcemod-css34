#!/usr/bin/env python3
"""Locate v34 server.dll functions that have no Windows signature yet.

Usage: find-css34-windows-funcs.py <server.dll>

Diagnostic only (prints, never fails). For each string it finds the
"push offset string" references and dumps the code around them, and for
attachment names it tallies the call that follows the push (the callee is
CBaseAnimating::LookupAttachment when the string is its argument).
"""
import collections
import importlib.util
import struct
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    'sigs', Path(__file__).resolve().with_name('check-css34-windows-sigs.py'))
sigs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sigs)

PAD = (0xCC, 0x90)


def string_vas(img, text):
    needle = b'\0' + text.encode() + b'\0'
    out, start = [], 0
    while True:
        i = img.image.find(needle, start)
        if i < 0:
            return out
        out.append(img.base + i + 1)
        start = i + 1


def push_refs(img, va):
    needle = b'\x68' + struct.pack('<I', va)
    out, start = [], 0
    while True:
        i = img.image.find(needle, start)
        if i < 0:
            return out
        out.append(i)
        start = i + 1


def func_start(img, at):
    """Walk back to the byte after a run of >= 2 padding bytes."""
    i = at
    while i > 2 and at - i < 4096:
        if img.image[i - 1] in PAD and img.image[i - 2] in PAD and img.image[i] not in PAD:
            return i
        i -= 1
    return None


def hexdump(img, rva, n):
    data = img.image[rva:rva + n]
    return ''.join('\\x{0:02X}'.format(b) for b in data)


def main():
    img = sigs.Image(sys.argv[1])
    for text in ('weapon_%s',):
        for va in string_vas(img, text):
            for ref in push_refs(img, va):
                start = func_start(img, ref)
                print('STR {0!r} va=0x{1:08X} push at 0x{2:08X} func~0x{3:08X} (+{4})'.format(
                    text, va, img.base + ref, img.base + (start or 0), ref - (start or ref)))
                if start is not None:
                    print('  ' + hexdump(img, start, min(ref - start + 32, 160)))
    tally = collections.Counter()
    for text in ('eyes', 'forward', 'muzzle_flash', 'anim_attachment_RH', 'anim_attachment_LH',
                 'primary', 'mouth', 'chest', 'head'):
        for va in string_vas(img, text):
            for ref in push_refs(img, va):
                for j in range(ref + 5, ref + 20):
                    if img.image[j] == 0xE8:
                        target = j + 5 + struct.unpack_from('<i', img.image, j + 1)[0]
                        tally[target] += 1
                        break
    for target, n in tally.most_common(6):
        sig = img.image[target:target + 48]
        matches = len(img.find(sig[:24]))
        print('CALLEE 0x{0:08X} called {1}x after an attachment-name push; first 24 bytes match {2}x'.format(
            img.base + target, n, matches))
        print('  ' + hexdump(img, target, 64))
    return 0


if __name__ == '__main__':
    sys.exit(main())
