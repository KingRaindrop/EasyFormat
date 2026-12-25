"""Curated pairs of day/night accent colors. Stable keys are stored in QSettings."""
from typing import NamedTuple


class Accent(NamedTuple):
    name: str
    day: str
    night: str
    ink: str
    companion: str  # A second hue for the small audio badge in the illustration.


DEFAULT_ACCENT = "gold"
ACCENT_KEY = "appearance/accent"
ACCENTS = {
    "gold":    Accent("暖阳金", "#f5ca49", "#f6cb55", "#714e00", "#97e6c5"),
    "apricot": Accent("杏子橙", "#ffab64", "#ffbb82", "#863f08", "#9adae5"),
    "coral":   Accent("珊瑚红", "#ff8177", "#ff9d93", "#913331", "#8cddd2"),
    "rose":    Accent("蔷薇粉", "#f48db1", "#ffa6c5", "#903257", "#bdc3ff"),
    "berry":   Accent("莓果紫", "#dc8ad3", "#efa6e7", "#832e76", "#ffcb87"),
    "violet":  Accent("薰衣草", "#b69afb", "#c7afff", "#634099", "#ffbcab"),
    "iris":    Accent("鸢尾蓝", "#8f9afa", "#adb6ff", "#404f9d", "#ffbb9b"),
    "blue":    Accent("晴空蓝", "#6daaff", "#95c1ff", "#215493", "#8fe2cb"),
    "glacier": Accent("冰川蓝", "#54c6eb", "#7dd8f8", "#005c78", "#ffbd84"),
    "teal":    Accent("孔雀青", "#33c6bd", "#6bd8ce", "#005f5b", "#ffbe84"),
    "mint":    Accent("薄荷绿", "#60d69e", "#84e2b6", "#126341", "#b1c3ff"),
    "lime":    Accent("青柠绿", "#b4d962", "#c3e879", "#485f12", "#91d6de"),
    "sage":    Accent("鼠尾草", "#9aba98", "#b1d2ad", "#375e3e", "#ffcf9c"),
    "slate":   Accent("雾蓝灰", "#8dabc4", "#a9c6de", "#39566e", "#f7bc97"),
    "mauve":   Accent("藕荷紫", "#be9dbb", "#d7b8d3", "#704369", "#a4dbd0"),
    "mocha":   Accent("摩卡棕", "#c69779", "#e3b399", "#774329", "#a3d9d8"),
}


def normalize_accent(value: object) -> str:
    return value if isinstance(value, str) and value in ACCENTS else DEFAULT_ACCENT


def mix(a: str, b: str, fraction: float) -> str:
    """Blend two opaque sRGB colors. Used only when creating a theme."""
    def channel(i):
        return round(int(a[i:i+2], 16) * (1 - fraction) + int(b[i:i+2], 16) * fraction)

    return "#" + "".join(f"{channel(i):02x}" for i in (1, 3, 5))
