"""Regenerate the synthetic Rocket-style screenshots used by tests/test_images.py.

These are drawn test images, NOT real Epic Gift screenshots. They imitate common layouts (a strip of
recent multipliers, a history table, chips with times) and include private-looking text
(username, balance) that the importer must ignore. Requires Pillow and the DejaVu fonts:

    python tests/fixtures/make_fixtures.py
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_R = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
BG, CHIP, TXT, DIM = (18, 14, 32), (60, 40, 110), (255, 255, 255), (190, 190, 205)


def f(size, bold=True):
    return ImageFont.truetype(FONT if bold else FONT_R, size)


def strip(d, values, y, x0=30, w=150, gap=16):
    x = x0
    for v in values:
        d.rounded_rectangle((x, y, x + w, y + 56), 14, fill=CHIP)
        d.text((x + w / 2, y + 28), v, font=f(28), fill=TXT, anchor="mm")
        x += w + gap


def clear_strip():
    img = Image.new("RGB", (1080, 1000), BG)
    d = ImageDraw.Draw(img)
    d.text((30, 30), "@ada_lovelace", font=f(26, False), fill=DIM)
    d.text((700, 30), "Balance: 152.30 TON", font=f(26, False), fill=DIM)
    strip(d, ["1.00x", "2.37x", "14.52x", "1.18x", "3.05x", "1.47x"], 110)
    d.text((540, 430), "2.84x", font=f(150), fill=TXT, anchor="mm")
    d.text((540, 560), "In flight", font=f(30, False), fill=DIM, anchor="mm")
    d.rounded_rectangle((60, 800, 1020, 900), 20, fill=(40, 120, 70))
    d.text((540, 850), "Bet 1.5 TON", font=f(36), fill=TXT, anchor="mm")
    img.save(HERE / "clear_strip.png")


def table_rows():
    img = Image.new("RGB", (1080, 640), BG)
    d = ImageDraw.Draw(img)
    d.text((40, 30), "Round", font=f(28), fill=DIM)
    d.text((330, 30), "Date", font=f(28), fill=DIM)
    d.text((620, 30), "Time", font=f(28), fill=DIM)
    d.text((880, 30), "Result", font=f(28), fill=DIM)
    rows = [("#184205", "04.12.2026", "18:32:45", "1.00x"), ("#184204", "04.12.2026", "18:32:05", "6.12x"),
            ("#184203", "04.12.2026", "18:31:25", "1.91x"), ("#184202", "04.12.2026", "18:30:45", "1.24x"),
            ("#184201", "04.12.2026", "18:30:05", "2.37x")]
    for i, (rid, date, tm, m) in enumerate(rows):
        y = 110 + i * 100
        d.text((40, y), rid, font=f(30, False), fill=TXT)
        d.text((330, y), date, font=f(30, False), fill=TXT)
        d.text((620, y), tm, font=f(30, False), fill=TXT)
        d.text((880, y), m, font=f(32), fill=TXT)
    img.save(HERE / "table_rows.png")


def overlap(name, values):
    img = Image.new("RGB", (1080, 260), BG)
    d = ImageDraw.Draw(img)
    d.text((30, 30), "History", font=f(28, False), fill=DIM)
    strip(d, values, 110)
    img.save(HERE / name)


def time_chips():
    img = Image.new("RGB", (1080, 320), BG)
    d = ImageDraw.Draw(img)
    for i, (v, t) in enumerate([("1.55x", "21:04"), ("4.20x", "21:05"), ("1.07x", "21:06"), ("2.99x", "21:07")]):
        x = 40 + i * 250
        d.rounded_rectangle((x, 80, x + 200, 220), 18, fill=CHIP)
        d.text((x + 100, 125), v, font=f(34), fill=TXT, anchor="mm")
        d.text((x + 100, 185), t, font=f(24, False), fill=DIM, anchor="mm")
    img.save(HERE / "time_chips.png")


if __name__ == "__main__":
    clear_strip()
    table_rows()
    overlap("overlap_a.png", ["1.20x", "3.40x", "1.00x", "5.67x", "2.10x", "1.33x"])
    overlap("overlap_b.png", ["5.67x", "2.10x", "1.33x", "8.91x", "1.02x", "4.44x"])
    time_chips()
    print("fixtures written to", HERE)
