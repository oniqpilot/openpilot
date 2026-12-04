#!/usr/bin/env python3
"""Render the device's Pixel Horizon images from an approved ONIQPILOT brand kit.

  python make.py <brand-kit-directory>

The source is final/mark-dark.svg. The upright monochrome copy supports state tinting
on the device and external HUD. The small copy shares the approved pixel geometry.
Requires rsvg-convert. Existing functional lead-car and TPMS artwork is retained.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(brand: Path) -> None:
  source = (brand / "final/mark-dark.svg").read_text()
  for name, size in (("symbol", 512), ("symbol-mono", 256), ("symbol-small", 64)):
    svg = HERE / f"{name}.svg"
    svg.write_text(source.replace("#3B82F6", "#FFFFFF").replace("#EEF2F7", "#FFFFFF") if name == "symbol-mono" else source)
    subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size), str(svg), "-o", str(HERE / f"{name}.png")], check=True)


if __name__ == "__main__":
  main(Path(sys.argv[1]))
