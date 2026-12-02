# -*- coding: utf-8 -*-
"""生成 LCD 用 ASCII 字模 (0x20-0x7E)，8x16 与 16x32 两种尺寸。
做法：按参考字号渲染 -> 取墨迹包围盒 -> 超框才等比缩小 -> 居中贴入单元格。
输出: Core/Src/font.c, Core/Inc/font.h。行优先，每行 bit7..bit0 左->右。
"""
import os
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_PATH = r"C:\Windows\Fonts\consola.ttf"
FIRST, LAST = 0x20, 0x7E


def render(ch, w, h, px):
    f = ImageFont.truetype(FONT_PATH, px)
    big = Image.new("L", (w * 3, h * 3), 0)
    d = ImageDraw.Draw(big)
    d.text((w, h), ch, fill=255, font=f)
    bbox = big.getbbox()
    cell = Image.new("L", (w, h), 0)
    if bbox is None:
        return cell
    ink = big.crop(bbox)
    iw, ih = ink.size
    if iw > w or ih > h:
        s = min(w / iw, h / ih)
        ink = ink.resize((max(1, int(iw * s)), max(1, int(ih * s))), Image.LANCZOS)
        iw, ih = ink.size
    cell.paste(ink, ((w - iw) // 2, (h - ih) // 2))
    return cell


def to_rows(img, w, h):
    rows = []
    for y in range(h):
        cur = cnt = 0
        for x in range(w):
            cur = (cur << 1) | (1 if img.getpixel((x, y)) >= 128 else 0)
            cnt += 1
            if cnt == 8:
                rows.append(cur)
                cur = cnt = 0
        if cnt:
            rows.append(cur << (8 - cnt))
    return rows


def emit(name, w, h, px, out):
    per_char = (w // 8) * h
    out.append("const uint8_t %s[%d][%d] = {" % (name, LAST - FIRST + 1, per_char))
    for code in range(FIRST, LAST + 1):
        rows = to_rows(render(chr(code), w, h, px), w, h)
        out.append('  {%s}, /* 0x%02X */' % (",".join("0x%02X" % v for v in rows), code))
    out.append("};")


def main():
    out = ["/* 自动生成：Consolas 字模，ASCII 0x20-0x7E，勿手改 */",
           '#include "font.h"', ""]
    emit("font8x16", 8, 16, 15, out)
    out.append("")
    emit("font16x32", 16, 32, 30, out)
    out.append("")
    with open(os.path.join(ROOT, "Core", "Src", "font.c"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out))

    hdr = """#ifndef FONT_H
#define FONT_H
#include <stdint.h>

#define FONT_FIRST 0x20
#define FONT_LAST  0x7E

extern const uint8_t font8x16[FONT_LAST - FONT_FIRST + 1][16];
extern const uint8_t font16x32[FONT_LAST - FONT_FIRST + 1][64];

#endif
"""
    with open(os.path.join(ROOT, "Core", "Inc", "font.h"), "w", encoding="utf-8", newline="\n") as f:
        f.write(hdr)

    for ch in "8M:":
        rows = to_rows(render(ch, 16, 32, 30), 16, 32)
        print("--- %s ---" % ch)
        for y in range(32):
            line = format(rows[y * 2], "08b") + format(rows[y * 2 + 1], "08b")
            print(line.replace("0", ".").replace("1", "#"))


if __name__ == "__main__":
    main()