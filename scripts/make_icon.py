"""Генератор иконки layoutfix: многомерный ICO со стрелками подмены раскладки.

Рисование чистое Python (суперсэмплинг 4x + даунсэмплинг), без библиотек
изображений: тёмная «клавиша» с двумя стрелками — вправо (синяя) и влево
(зелёная); смысл — переключение раскладки.
"""

from __future__ import annotations

import struct
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
SS = 4  # фактор суперсэмплинга: рисуем в 4x и усредняем блоки

# Цвета (RGB).
BG = (43, 58, 85)  # клавиша — тёмно-синяя
ARROW_R = (90, 169, 230)  # стрелка вправо — синяя
ARROW_L = (87, 199, 133)  # стрелка влево — зелёная
ARROW_GRAY = (144, 152, 164)  # вариант паузы — серые стрелки

# Геометрия «клавиши» (нормализованные координаты 0..1).
INSET = 0.05
RADIUS = 0.20

# Геометрия стрелок.
SHAFT_HALF = 0.055  # половина толщины стержня
HEAD_HALF = 0.14  # половина высоты наконечника у основания
YC_TOP = 0.375  # верхняя стрелка (вправо)
YC_BOTTOM = 0.665  # нижняя стрелка (влево)


def in_rounded_rect(u: float, v: float) -> bool:
    """Точка внутри скруглённого прямоугольника «клавиши» (SDF-тест)."""
    hx = 0.5 - INSET
    dx = abs(u - 0.5) - (hx - RADIUS)
    dy = abs(v - 0.5) - (hx - RADIUS)
    ox = dx if dx > 0 else 0.0
    oy = dy if dy > 0 else 0.0
    return ox * ox + oy * oy <= RADIUS * RADIUS


def arrow_right(u: float, v: float) -> bool:
    """Стрелка вправо: стержень x 0.20..0.60, наконечник до x=0.80."""
    if 0.20 <= u <= 0.60 and abs(v - YC_TOP) <= SHAFT_HALF:
        return True
    if 0.60 <= u <= 0.80:
        half = HEAD_HALF * (0.80 - u) / 0.20
        return abs(v - YC_TOP) <= half
    return False


def arrow_left(u: float, v: float) -> bool:
    """Стрелка влево: стержень x 0.40..0.80, наконечник от x=0.40 до x=0.20."""
    if 0.40 <= u <= 0.80 and abs(v - YC_BOTTOM) <= SHAFT_HALF:
        return True
    if 0.20 <= u <= 0.40:
        half = HEAD_HALF * (u - 0.20) / 0.20
        return abs(v - YC_BOTTOM) <= half
    return False


def sample(
    u: float, v: float, right: tuple[int, int, int], left: tuple[int, int, int]
) -> tuple[int, int, int] | None:
    """Цвет пикселя в нормализованных координатах или None (прозрачно)."""
    if not in_rounded_rect(u, v):
        return None
    if arrow_left(u, v):
        return left
    if arrow_right(u, v):
        return right
    return BG


def render(
    size: int,
    right: tuple[int, int, int] = ARROW_R,
    left: tuple[int, int, int] = ARROW_L,
) -> list[list[tuple[int, int, int, int]]]:
    """Рендер иконки size x size с суперсэмплингом; строки RGBA-пикселей."""
    n = size * SS
    hi: list[list[tuple[int, int, int] | None]] = [
        [sample((x + 0.5) / n, (y + 0.5) / n, right, left) for x in range(n)]
        for y in range(n)
    ]
    rows: list[list[tuple[int, int, int, int]]] = []
    for by in range(size):
        row: list[tuple[int, int, int, int]] = []
        for bx in range(size):
            r = g = b = a = 0
            for dy in range(SS):
                for dx in range(SS):
                    c = hi[by * SS + dy][bx * SS + dx]
                    if c is not None:
                        r += c[0]
                        g += c[1]
                        b += c[2]
                        a += 255
            cnt = SS * SS
            row.append((r // cnt, g // cnt, b // cnt, a // cnt))
        rows.append(row)
    return rows


def frame(rows: list[list[tuple[int, int, int, int]]]) -> bytes:
    """BMP-кадр для ICO: BITMAPINFOHEADER + XOR (BGRA, снизу вверх) + AND-маска."""
    h = len(rows)
    w = len(rows[0])
    header = struct.pack(
        "<IiiHHIIiiII",
        40,  # biSize
        w,
        h * 2,  # высота с учётом XOR + AND
        1,  # biPlanes
        32,  # biBitCount
        0,  # BI_RGB
        0,  # biSizeImage
        0,
        0,
        0,
        0,
    )
    xor = bytearray()
    for y in range(h - 1, -1, -1):  # снизу вверх
        for r, g, b, a in rows[y]:
            xor += struct.pack("<BBBB", b, g, r, a)
    mask_row = ((w + 31) // 32) * 4  # строка маски, кратная 32 битам
    and_mask = bytes(mask_row * h)
    return header + bytes(xor) + and_mask


def build_ico(
    path: Path,
    right: tuple[int, int, int] = ARROW_R,
    left: tuple[int, int, int] = ARROW_L,
) -> None:
    """Собирает ICO из кадров всех размеров и пишет файл."""
    frames = [(size, frame(render(size, right, left))) for size in SIZES]
    count = len(frames)
    offset = 6 + 16 * count  # ICONDIR + записи
    out = bytearray(struct.pack("<HHH", 0, 1, count))
    for size, data in frames:
        out += struct.pack(
            "<BBBBHHII",
            0 if size == 256 else size,  # ширина (0 == 256)
            0 if size == 256 else size,  # высота
            0,  # цветовой палитры нет
            0,  # reserved
            1,  # planes
            32,  # bitCount
            len(data),
            offset,
        )
        offset += len(data)
    out += b"".join(data for _, data in frames)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    print(f"{path}: {len(out)} байт, размеры {SIZES}")


if __name__ == "__main__":
    assets = Path(__file__).resolve().parent.parent / "layoutfix" / "assets"
    build_ico(assets / "icon.ico")
    build_ico(assets / "icon_paused.ico", ARROW_GRAY, ARROW_GRAY)
