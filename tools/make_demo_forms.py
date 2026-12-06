"""Write hand-filled demo copies of the printed incentive form (demo_forms/base_page1.jpg).

Usage: python tools/make_demo_forms.py [ASHA-101] ["Sunita Devi"] [11/2026]
       python tools/make_demo_forms.py --monthly ASHA-106 "Sunita Devi"   (3 correct forms, 3 months)
The numbers are fictional test data. Each file shows a different way a real photo can go.
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent.parent / "demo_forms"
INK = (22, 36, 120)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Oblique.ttf"
SLOPE_DEG = 4.6  # the photo is taken at an angle; written text follows the printed lines
# Row centres of serials 1-9 (y at the rate column) on page 1; x offsets are columns on the form.
ROW_Y = {1: 295, 2: 322, 3: 349, 4: 376, 5: 403, 6: 430, 7: 457, 8: 484, 9: 512, 10: 540}
COL_QTY, COL_TOTAL = 1665, 1772


def put(im, x, y, text, size=19):
    font = ImageFont.truetype(FONT, size)
    w = int(font.getlength(text)) + 12
    layer = Image.new("RGBA", (w, size + 14), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((4, 2), text, font=font, fill=INK + (235,))
    layer = layer.rotate(-SLOPE_DEG, expand=True, resample=Image.BICUBIC)
    im.paste(layer, (int(x), int(y)), layer)


def row(im, serial, qty, total):
    y = ROW_Y[serial] + 0.08 * (COL_QTY - 1580) - 12
    if qty is not None:
        put(im, COL_QTY, y, str(qty))
    if total is not None:
        put(im, COL_TOTAL, y + 8, str(total))


def header(im, asha_id, name, month):
    if name:
        put(im, 705, 2, name, 18)
    if asha_id:
        put(im, 990, 8, asha_id, 18)
    if month:
        put(im, 1316, 40, month, 17)


def monthly(asha_id, name):
    """Three correct forms for three different months (a claim is one per month)."""
    sets = {
        "9": ("09/2026", [(1, 3, 600), (2, 2, 300), (4, 1, 300)]),
        "10": ("10/2026", [(1, 2, 400), (3, 2, 300), (5, 2, 600), (9, 1, 100)]),
        "11": ("11/2026", [(2, 4, 600), (6, 1, 300), (7, 2, 600)]),
    }
    for key, (month, rows) in sets.items():
        im = Image.open(HERE / "base_page1.jpg").convert("RGB")
        header(im, asha_id, name, month)
        for serial, qty, total in rows:
            row(im, serial, qty, total)
        out = HERE / f"{asha_id.lower().replace('-', '')}_{month.replace('/', '-')}.jpg"
        im.save(out, quality=88)
        print("wrote", out)


def main():
    if "--monthly" in sys.argv:
        args = [a for a in sys.argv[1:] if a != "--monthly"]
        return monthly(args[0] if args else "ASHA-106", args[1] if len(args) > 1 else "Sunita Devi")
    asha_id = sys.argv[1] if len(sys.argv) > 1 else "ASHA-101"
    name = sys.argv[2] if len(sys.argv) > 2 else "Sunita Devi"
    month = sys.argv[3] if len(sys.argv) > 3 else "11/2026"
    jobs = {
        "1_sahi_form": ("base_page1", lambda im: (header(im, asha_id, name, month),
                        row(im, 1, 2, 400), row(im, 2, 1, 150), row(im, 4, 3, 900))),
        "2_sankhya_khali": ("base_page1", lambda im: (header(im, asha_id, name, month),
                        row(im, 1, 2, 400), row(im, 3, None, 150))),
        "3_jod_galat": ("base_page1", lambda im: (header(im, asha_id, name, month),
                        row(im, 1, 2, 450), row(im, 5, 1, 300))),
        "4_dusra_panna_dar_nahi": ("base_page2", lambda im: header(im, asha_id, name, month)),
        "5_asha_id_khali": ("base_page1", lambda im: (header(im, None, name, month),
                        row(im, 2, 2, 300), row(im, 9, 3, 300))),
    }
    for out, (base, draw) in jobs.items():
        im = Image.open(HERE / f"{base}.jpg").convert("RGB")
        draw(im)
        if out.startswith("4_"):  # unsupported rows written on page 2 (the demo catalogue is page 1)
            pass
        im.save(HERE / f"{out}.jpg", quality=88)
        print("wrote", HERE / f"{out}.jpg")


if __name__ == "__main__":
    main()
