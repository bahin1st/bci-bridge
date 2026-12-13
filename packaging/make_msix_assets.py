"""Create the icon files for the MSIX package, in every size Windows looks for.

    python packaging/make_msix_assets.py

Writes msix-build/Assets/. Windows picks the file that fits the screen exactly (scale-100 = 100% display scaling,
scale-200 = 200%, targetsize-32 = exactly 32 px), so it never has to stretch an icon. Sizes of 32 px and smaller use
the simplified drawing (thicker lines), which stays readable when tiny.
"""

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FULL = Image.open(ROOT / "branding" / "icon-1024.png").convert("RGBA")
SMALL = Image.open(ROOT / "branding" / "icon-small-1024.png").convert("RGBA")
OUT = ROOT / "msix-build" / "Assets"

SCALES = (100, 125, 150, 200, 400)
LOGOS = {"Square44x44Logo": 44, "Square150x150Logo": 150, "StoreLogo": 50}   # size at 100% scaling
TARGET_SIZES = (16, 24, 32, 48, 256)                                        # taskbar, Start list, search


def icon(size: int) -> Image.Image:
    return (SMALL if size <= 32 else FULL).resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.png"):
        old.unlink()
    for name, base in LOGOS.items():
        for scale in SCALES:
            icon(round(base * scale / 100)).save(OUT / f"{name}.scale-{scale}.png")
    for size in TARGET_SIZES:
        icon(size).save(OUT / f"Square44x44Logo.targetsize-{size}.png")
        icon(size).save(OUT / f"Square44x44Logo.targetsize-{size}_altform-unplated.png")   # without a coloured plate
    print(f"{len(list(OUT.glob('*.png')))} icon files in {OUT}")


if __name__ == "__main__":
    main()
