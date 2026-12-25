"""Rasterize the project's vector artwork for Inno Setup at build time."""
from pathlib import Path
import sys

from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def artwork(directory: Path):
    directory.mkdir(exist_ok=True)
    app = QGuiApplication([])
    icon = QSvgRenderer(str(Path(__file__).resolve().parents[2] / "desktop_ui/assets/easyformat.svg"))
    media = QSvgRenderer(QByteArray(b"""
    <svg xmlns="http://www.w3.org/2000/svg" width="220" height="120" viewBox="0 0 220 120">
      <path fill="#fff4d0" d="M22 53C24 12 64 14 93 18C143 27 158-7 189 12C221 32 217 83 173 97C127 113 96 87 63 102C30 116 3 87 22 53Z"/>
      <g transform="rotate(-13 66 54)">
        <rect x="26" y="22" width="86" height="64" rx="16" fill="#ffe28b"/>
        <circle cx="48" cy="41" r="7" fill="#fff8e3"/>
        <path d="M38 68L55 51Q58 48 62 52L70 60L82 46Q85 43 89 47L102 63V76H38Z" fill="#b9781a"/>
      </g>
      <g transform="rotate(9 132 55)">
        <rect x="81" y="19" width="100" height="71" rx="20" fill="#f5ca49"/>
        <rect x="91" y="29" width="80" height="51" rx="12" fill="#343b3f"/>
        <path fill="#ffe280" d="M122 44Q122 39 127 42L145 52Q150 55 145 58L127 68Q122 71 122 66Z"/>
      </g>
      <rect x="118" y="74" width="83" height="36" rx="18" fill="#99e7c6"/>
      <path d="M136 90V94M144 86V98M152 82V102M160 88V96M168 84V100M176 87V97M184 90V94" fill="none" stroke="#155443" stroke-linecap="round" stroke-width="4"/>
      <path fill="#efb817" d="M15 7Q16 18 27 19Q16 20 15 31Q14 20 3 19Q14 18 15 7ZM195 35Q196 44 205 45Q196 46 195 55Q194 46 185 45Q194 44 195 35ZM80 90Q81 98 89 99Q81 100 80 108Q79 100 71 99Q79 98 80 90Z"/>
    </svg>"""))
    assert icon.isValid() and media.isValid()

    def render(name, width, height, draw, background="#ffffff"):
        img = QImage(3 * width, 3 * height, QImage.Format.Format_ARGB32)
        img.fill(QColor(background))
        with QPainter(img) as painter:
            painter.scale(3, 3)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            draw(painter, QRectF(0, 0, width, height))
        if not img.save(str(directory / (name + ".png"))):
            raise OSError(name)

    render("logo", 56, 56, icon.render, "transparent")
    render("media", 220, 120, media.render, "transparent")

    def sidebar(painter, rect):
        icon.render(painter, QRectF(55, 42, 70, 70))
        media.render(painter, QRectF(4, 193, 172, 94))
    render("sidebar", 180, 360, sidebar, "#fff6d9")

    app.quit()


if __name__ == "__main__":
    artwork(Path(sys.argv[1]))
