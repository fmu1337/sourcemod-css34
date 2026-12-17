#!/usr/bin/env python3
"""TEMP diagnostics: dump v34 server.dll code around GetWeaponInfo candidates."""
import importlib.util
import struct
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    'sigs', Path(__file__).resolve().with_name('check-css34-windows-sigs.py'))
sigs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sigs)


def dump(img, va, n, label):
    rva = va - img.base
    data = img.image[rva:rva + n]
    print('DUMP {0} 0x{1:08X}'.format(label, va))
    for i in range(0, len(data), 32):
        print('  +{0:03X} {1}'.format(i, data[i:i + 32].hex(' ').upper()))
    return data


def calls(img, va, n):
    rva = va - img.base
    out = []
    for i in range(rva, rva + n):
        if img.image[i] == 0xE8:
            t = i + 5 + struct.unpack_from('<i', img.image, i + 1)[0]
            if 0 <= t < img.size:
                out.append((img.base + i, img.base + t))
    return out


def callers(img, va):
    target = va - img.base
    n = 0
    for i in range(len(img.image) - 5):
        if img.image[i] == 0xE8 and i + 5 + struct.unpack_from('<i', img.image, i + 1)[0] == target:
            n += 1
    return n


def call_sites(img, va):
    target = va - img.base
    out = []
    for i in range(len(img.image) - 5):
        if img.image[i] == 0xE8 and i + 5 + struct.unpack_from('<i', img.image, i + 1)[0] == target:
            out.append(img.base + i)
    return out


def main():
    img = sigs.Image(sys.argv[1])
    for label, va in (('WeaponIDToAlias', 0x22307200), ('LookupWeaponInfoSlot', 0x222B5E30),
                      ('GetTranslatedWeaponAlias', 0x22307110)):
        for site in call_sites(img, va):
            print('SITE {0} called at 0x{1:08X}'.format(label, site))
            dump(img, site - 64, 160, 'around')


if __name__ == '__main__':
    main()
