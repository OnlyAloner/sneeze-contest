"""Сертификат «НАЧХАЛ» — бумага первого места.

Рисунок пиксельный и собирается кодом, без картинок на диске: так его можно
выдать с любым именем и настоящими цифрами рекорда. Холст 320×336 точек, на
выдаче увеличивается в 5 раз «по-пиксельному» (NEAREST), поэтому края остаются
резкими, а файл — лёгким.

Шрифт — unifont: он растровый и на кириллице выглядит как надо, без сглаживания
(`fontmode = "1"`). Крупные надписи не берутся большим кеглем, а рисуются в
слой и увеличиваются целыми пикселями — иначе шрифт сглаживается сам и
пиксельность пропадает.

Основа рисунка — пиксельный сертификат из ~/certs/sneeze_cert.py: он был
нарисован под тот же конкурс в соседней сессии, здесь ему добавлены имя,
замеры и заголовок «НАЧХАЛ».
"""
from __future__ import annotations

import io
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

W, H, S = 320, 336, 5
BG    = (244, 228, 188)
BG2   = (236, 215, 168)
INK   = (48, 34, 22)
BROWN = (122, 84, 46)
GOLD  = (214, 160, 48)
RED   = (176, 52, 44)
BLUE  = (86, 148, 196)
WHITE = (255, 250, 236)
SKIN  = (240, 190, 148)
SKIN2 = (206, 150, 112)

FONT = ImageFont.truetype("/usr/share/fonts/opentype/unifont/unifont.otf", 16)


def render(name: str, score: int, punch_db: float, ts: int) -> bytes:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.fontmode = "1"                      # без сглаживания

    def text(x, y, s, fill=INK, scale=1, center=None):
        """Надпись целыми пикселями: рисуем в слой и растим его, а не кегль."""
        width = int(d.textlength(s, font=FONT))
        layer = Image.new("RGBA", (width + 2, 20), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        ld.fontmode = "1"
        ld.text((0, 0), s, font=FONT, fill=fill + (255,))
        if scale > 1:
            layer = layer.resize((layer.width * scale, layer.height * scale), Image.NEAREST)
        px = (center - layer.width // 2) if center is not None else x
        img.paste(layer, (px, y), layer)
        return layer.width

    def fit(y, s, fill, center, room=W - 44):
        """Длинное имя рисуем мельче, а не вылезаем за рамку."""
        scale = 2 if int(d.textlength(s, font=FONT)) * 2 <= room else 1
        text(0, y if scale == 2 else y + 8, s, fill, scale, center=center)

    def box(x0, y0, x1, y1, c):
        d.rectangle([x0, y0, x1, y1], fill=c)

    # --- бумага в крапинку
    for y in range(0, H, 4):
        for x in range((y // 4 % 2) * 4, W, 8):
            img.putpixel((x, y), BG2)

    # --- рамки и уголки-ромбики
    d.rectangle([2, 2, W - 3, H - 3], outline=INK)
    d.rectangle([5, 5, W - 6, H - 6], outline=GOLD)
    d.rectangle([6, 6, W - 7, H - 7], outline=GOLD)
    d.rectangle([9, 9, W - 10, H - 10], outline=INK)
    for cx, cy in [(9, 9), (W - 10, 9), (9, H - 10), (W - 10, H - 10)]:
        for dy in range(-3, 4):
            for dx in range(-3, 4):
                if abs(dx) + abs(dy) <= 3:
                    img.putpixel((cx + dx, cy + dy), GOLD if abs(dx) + abs(dy) == 3 else RED)

    # --- шапка
    text(0, 18, "✦ ОФИЦИАЛЬНЫЙ ✦", BROWN, 1, center=W // 2)
    text(0, 32, "СЕРТИФИКАТ", INK, 2, center=W // 2)

    # --- звание в золотой ленте
    box(40, 70, W - 41, 104, (250, 238, 202))
    d.rectangle([40, 70, W - 41, 104], outline=GOLD)
    d.rectangle([42, 72, W - 43, 102], outline=INK)
    text(0, 73, "«НАЧХАЛ»", RED, 2, center=W // 2)

    # --- имя
    text(0, 114, "настоящим удостоверяется, что", BROWN, 1, center=W // 2)
    fit(132, name.upper(), RED, W // 2)
    box(50, 168, W - 51, 169, INK)
    text(0, 176, "издал САМЫЙ ГРОМКИЙ ЧИХ", BROWN, 1, center=W // 2)
    text(0, 190, "за всю историю наблюдений", BROWN, 1, center=W // 2)

    # --- сцена: голова в профиль и чих (единица рисунка = 2 точки)
    ox, oy = 26, 210
    def u(x0, y0, x1, y1, c):
        box(ox + x0 * 2, oy + y0 * 2, ox + x1 * 2 - 1, oy + y1 * 2 - 1, c)

    u(0, 18, 19, 23, BLUE)             # плечи
    u(2, 18, 17, 19, (60, 110, 150))   # воротник
    u(6, 13, 13, 19, SKIN2)            # шея
    u(2, 2, 16, 15, SKIN)              # голова
    u(1, 5, 2, 12, SKIN)               # затылок
    u(15, 7, 18, 11, SKIN)             # нос
    u(17, 9, 19, 11, SKIN2)
    u(12, 11, 17, 16, INK)             # разинутый рот
    u(13, 12, 16, 15, RED)
    u(13, 14, 15, 15, (226, 132, 112))
    u(11, 15, 16, 17, SKIN)            # подбородок
    u(2, 0, 15, 3, INK)                # волосы
    u(1, 2, 2, 7, INK)
    u(4, -1, 12, 1, INK)
    u(4, 10, 7, 12, (226, 132, 112))   # щека
    u(8, 3, 12, 4, INK)                # бровь
    for i in range(4):                 # зажмуренный глаз
        u(9 + i, 5 + i, 10 + i, 6 + i, INK)
        u(12 - i, 5 + i, 13 - i, 6 + i, INK)

    for dx, dy, r in [(20, 12, 2), (24, 8, 2), (26, 16, 1), (30, 11, 3), (33, 5, 2),
                      (36, 18, 2), (39, 9, 2), (43, 14, 2), (45, 4, 1), (49, 11, 2),
                      (52, 17, 1), (55, 7, 2)]:
        u(dx, dy, dx + r, dy + r, BLUE)
    for y0, x0, ln in [(7, 21, 14), (11, 26, 20), (15, 22, 12), (10, 48, 10)]:
        u(x0, y0, x0 + ln, y0 + 1, (150, 190, 220))
    text(ox + 106, oy + 40, "АПЧХИ!", RED, 1)

    # --- табличка с замером
    bx0, by0, bx1, by1 = W - 128, 208, W - 26, 264
    box(bx0 + 3, by0 + 3, bx1 + 3, by1 + 3, (208, 188, 150))
    box(bx0, by0, bx1, by1, WHITE)
    d.rectangle([bx0, by0, bx1, by1], outline=INK)
    d.rectangle([bx0 + 2, by0 + 2, bx1 - 2, by1 - 2], outline=GOLD)
    middle = (bx0 + bx1) // 2
    text(0, by0 + 6, "ЗАМЕРЕНО", BROWN, 1, center=middle)
    text(0, by0 + 20, f"{punch_db:.0f} дБ", RED, 1, center=middle)
    text(0, by0 + 36, f"балл {score}", INK, 1, center=middle)

    # --- сургучная печать
    sx, sy, R = W - 70, H - 46, 24
    for y in range(-R - 3, R + 4):
        for x in range(-R - 3, R + 4):
            dist = x * x + y * y
            if dist <= R * R:
                img.putpixel((sx + x, sy + y), RED if dist > (R - 3) ** 2 else (196, 84, 74))
            elif dist <= (R + 3) ** 2 and (x * 7 + y * 5) % 4 == 0:
                img.putpixel((sx + x, sy + y), (150, 42, 36))
    text(0, sy - 23, "ГОД", WHITE, 1, center=sx)
    text(0, sy - 9, "ЧИХА", WHITE, 1, center=sx)
    text(0, sy + 5, str(datetime.fromtimestamp(ts).year), WHITE, 1, center=sx)

    # --- дата и подпись
    day = datetime.fromtimestamp(ts).strftime("%d.%m.%Y")
    text(26, H - 66, f"Ташкент, {day}", INK, 1)
    box(26, H - 42, 176, H - 41, INK)
    text(26, H - 38, "главный чихометрист", BROWN, 1)

    out = io.BytesIO()
    img.resize((W * S, H * S), Image.NEAREST).save(out, "PNG", optimize=True)
    return out.getvalue()


if __name__ == "__main__":
    import sys, time
    name = sys.argv[1] if len(sys.argv) > 1 else "Михаил Попов"
    open("/tmp/cert.png", "wb").write(render(name, 92, 47.2, int(time.time())))
    print("/tmp/cert.png")
