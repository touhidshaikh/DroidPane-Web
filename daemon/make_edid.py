#!/usr/bin/env python3
"""Write a valid 128-byte EDID (EDID 1.4, one preferred mode) to stdout or a file.

Used by setup-virtual-output.sh to make an unplugged connector look like a real
monitor to the kernel/X, so it shows up in the desktop's display settings.

    make_edid.py [WIDTH HEIGHT [REFRESH]] [-o FILE]
"""
import sys


def make_edid(w=1920, h=1080, hz=60):
    hblank, hfront, hsync = 160, 48, 32          # reduced blanking
    vblank, vfront, vsync = 31, 3, 6
    clock10k = round((w + hblank) * (h + vblank) * hz / 10000)
    assert w <= 4095 and h <= 4095 and clock10k <= 0xFFFF

    e = bytearray(128)
    e[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    mfg = [ord(c) - 64 for c in "LXG"]                       # fictional vendor id
    e[8] = (mfg[0] << 2) | (mfg[1] >> 3)
    e[9] = ((mfg[1] & 7) << 5) | mfg[2]
    e[10:12] = (0x01, 0x00)                                  # product code
    e[12:16] = (1, 0, 0, 0)                                  # serial
    e[16], e[17] = 1, 35                                     # week 1, year 2025
    e[18], e[19] = 1, 4                                      # EDID 1.4
    e[20] = 0xA5                                             # digital, 8 bpc, DisplayPort
    e[21], e[22] = 53, 30                                    # size in cm
    e[23] = 120                                              # gamma 2.2
    e[24] = 0x0A                                             # sRGB, preferred timing
    e[25:35] = bytes([0xEE, 0x91, 0xA3, 0x54, 0x4C, 0x99, 0x26, 0x0F, 0x50, 0x54])
    e[35:38] = (0x21, 0x08, 0x00)                            # 640x480, 800x600, 1024x768 @60
    std = [(1920, 1080, 0xC0), (1280, 720, 0xC0), (1920, 1200, 0x00)]
    for i in range(8):
        if i < len(std):
            sw, _, b2 = std[i]
            e[38 + 2 * i], e[39 + 2 * i] = sw // 8 - 31, b2 | (60 - 60)
        else:
            e[38 + 2 * i], e[39 + 2 * i] = 0x01, 0x01

    # descriptor 1: preferred detailed timing
    d = bytearray(18)
    d[0], d[1] = clock10k & 0xFF, clock10k >> 8
    d[2], d[3] = w & 0xFF, hblank & 0xFF
    d[4] = ((w >> 8) << 4) | (hblank >> 8)
    d[5], d[6] = h & 0xFF, vblank & 0xFF
    d[7] = ((h >> 8) << 4) | (vblank >> 8)
    d[8], d[9] = hfront & 0xFF, hsync & 0xFF
    d[10] = ((vfront & 0xF) << 4) | (vsync & 0xF)
    d[11] = ((hfront >> 8) << 6) | ((hsync >> 8) << 4) | ((vfront >> 4) << 2) | (vsync >> 4)
    mm_w, mm_h = round(w * 25.4 / 96), round(h * 25.4 / 96)
    d[12], d[13] = mm_w & 0xFF, mm_h & 0xFF
    d[14] = ((mm_w >> 8) << 4) | (mm_h >> 8)
    d[17] = 0x1A                                             # digital separate sync, -hsync +vsync
    e[54:72] = d

    # descriptor 2: range limits; 3: name; 4: dummy
    e[72:90] = bytes([0, 0, 0, 0xFD, 0, 30, 144, 30, 200, 66, 0x01, 0x0A] + [0x20] * 6)
    e[90:108] = bytes([0, 0, 0, 0xFC, 0]) + b"DroidPane\n   "
    e[108:126] = bytes([0, 0, 0, 0x10, 0] + [0] * 13)
    e[126] = 0
    e[127] = (-sum(e[:127])) & 0xFF
    return bytes(e)


if __name__ == "__main__":
    args = sys.argv[1:]
    out = None
    if "-o" in args:
        i = args.index("-o")
        out = args[i + 1]
        del args[i:i + 2]
    nums = [int(a) for a in args]
    data = make_edid(*nums) if nums else make_edid()
    if out:
        open(out, "wb").write(data)
    else:
        sys.stdout.buffer.write(data)
