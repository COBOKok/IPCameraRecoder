"""Генерация иконки приложения assets/icon.ico и assets/icon.png (Pillow)."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
SIZE = 1024  # рисуем крупно, потом уменьшаем с хорошим сглаживанием


def lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def make_icon() -> Image.Image:
    scale = SIZE / 256.0

    def s(v: float) -> float:
        return v * scale

    # Фон: скруглённый квадрат с вертикальным градиентом
    bg = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    grad = Image.new("RGBA", (SIZE, SIZE))
    gd = ImageDraw.Draw(grad)
    top = (37, 99, 235)
    bottom = (12, 20, 38)
    for y in range(SIZE):
        t = (y / (SIZE - 1)) ** 0.85
        color = lerp(top, bottom, t)
        gd.line([(0, y), (SIZE, y)], fill=color + (255,))
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).rounded_rectangle([s(8), s(8), s(248), s(248)], radius=s(54), fill=255)
    bg.paste(grad, (0, 0), mask)

    layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # Тень под камерой
    shadow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([s(46), s(84), s(204), s(190)], radius=s(26), fill=(0, 0, 0, 150))
    shadow = shadow.filter(ImageFilter.GaussianBlur(s(7)))
    bg.alpha_composite(shadow)

    # Корпус камеры
    d.rounded_rectangle([s(44), s(76), s(198), s(178)], radius=s(24), fill=(241, 245, 249, 255))
    # Выступ сверху
    d.rounded_rectangle([s(88), s(56), s(152), s(90)], radius=s(14), fill=(226, 232, 240, 255))
    # Объектив
    cx, cy = s(121), s(127)
    d.ellipse([cx - s(38), cy - s(38), cx + s(38), cy + s(38)], fill=(15, 23, 42, 255))
    d.ellipse([cx - s(28), cy - s(28), cx + s(28), cy + s(28)], fill=(14, 116, 144, 255))
    d.ellipse([cx - s(19), cy - s(19), cx + s(19), cy + s(19)], fill=(56, 189, 248, 255))
    d.ellipse([cx - s(12), cy - s(14), cx - s(1), cy - s(3)], fill=(224, 242, 254, 255))
    # Красная точка записи
    rx, ry = s(199), s(62)
    d.ellipse([rx - s(25), ry - s(25), rx + s(25), ry + s(25)], fill=(8, 15, 30, 255))
    d.ellipse([rx - s(18), ry - s(18), rx + s(18), ry + s(18)], fill=(239, 68, 68, 255))

    bg.alpha_composite(layer)
    return bg


def make_check() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.line([(12, 33), (26, 47), (53, 17)], fill=(255, 255, 255, 255), width=9, joint="curve")
    return img


def make_arrows() -> tuple[Image.Image, Image.Image]:
    """Треугольники для кнопок «вверх/вниз» числового поля (32x32, уменьшаются в QSS)."""
    up = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    ImageDraw.Draw(up).polygon([(16, 8), (27, 22), (5, 22)], fill=(203, 213, 225, 255))
    down = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    ImageDraw.Draw(down).polygon([(16, 24), (5, 10), (27, 10)], fill=(203, 213, 225, 255))
    return up, down


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    icon = make_icon()
    icon.save(ASSETS / "icon.png")
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    icon.save(ASSETS / "icon.ico", format="ICO", sizes=[(s, s) for s in sizes])
    make_check().save(ASSETS / "check.png")
    up, down = make_arrows()
    up.save(ASSETS / "arrow_up.png")
    down.save(ASSETS / "arrow_down.png")
    print("Saved icons to", ASSETS)


if __name__ == "__main__":
    main()
