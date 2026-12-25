"""Compile the EasyFormat SVG into Windows icon frames and a transparent PNG."""
from pathlib import Path
import struct

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "desktop_ui/assets/easyformat.svg"
ICON = SOURCE.with_suffix(".ico")
SIZES = (16, 20, 24, 28, 32, 36, 40, 48, 60, 64, 80, 96, 128, 256)


def render(svg, size):
    # Render each frame from geometry so the fold and arrowheads stay distinct.
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        svg.render(painter, QRectF(0, 0, size, size))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buf, "PNG"):
        raise RuntimeError(f"PNG export failed for {size} px")
    return bytes(buf.data())


def build():
    svg = QSvgRenderer(str(SOURCE))
    if not svg.isValid():
        raise ValueError(f"Unable to read {SOURCE}")
    # PNG-compressed ICO entries with 32-bit alpha. ICO uses 0 for 256 px.
    frames = [render(svg, n) for n in SIZES]
    entries = bytearray(struct.pack("<HHH", 0, 1, len(frames)))
    offset = 6 + 16 * len(frames)
    for n, frame in zip(SIZES, frames):
        entries.extend(struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(frame), offset))
        offset += len(frame)
    ICON.parent.mkdir(parents=True, exist_ok=True)
    ICON.write_bytes(entries + b"".join(frames))
    ICON.with_suffix(".png").write_bytes(render(svg, 1024))
    print(f"Exported {len(frames)} ICO frames and a 1024 px PNG in {ICON.parent}")


if __name__ == "__main__":
    build()
