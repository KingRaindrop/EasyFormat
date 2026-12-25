"""Verify the packaged Windows icon without launching the executable."""
import argparse
from pathlib import Path
import struct

import pefile

ICO = Path(__file__).resolve().parents[1] / "desktop_ui/assets/easyformat.ico"
REQUIRED = {16, 24, 32, 48, 64, 128, 256}


def images(data, resources=None):
    # ICO entries end with a file offset. RT_GROUP_ICON replaces it with an
    # RT_ICON resource ID. The preceding 12 bytes describe the same image.
    reserved, kind, count = struct.unpack_from("<HHH", data)
    if reserved or kind != 1 or not count:
        raise ValueError("Invalid icon directory")
    entry = struct.Struct("<12sI" if resources is None else "<12sH")
    result = []
    for i in range(count):
        header, ref = entry.unpack_from(data, 6 + i * entry.size)
        width, height, length = struct.unpack("<BB6xI", header)
        payload = data[ref:ref + length] if resources is None else resources.get(ref, b"")
        if not length or len(payload) != length:
            raise ValueError(f"Missing or truncated image at icon entry {i}")
        result.append((width or 256, height or 256, header, payload))
    return sorted(result)


def verify(exe):
    with pefile.PE(str(exe), fast_load=True) as pe:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        icons, groups = {}, []
        if not hasattr(pe, "DIRECTORY_ENTRY_RESOURCE"):
            raise ValueError("No executable resources")
        for kind in pe.DIRECTORY_ENTRY_RESOURCE.entries:
            if kind.id not in (3, 14):  # RT_ICON and RT_GROUP_ICON
                continue
            for item in kind.directory.entries:
                for language in item.directory.entries:
                    resource = language.data.struct
                    data = pe.get_data(resource.OffsetToData, resource.Size)
                    if kind.id == 3:
                        icons.setdefault(language.id, {})[item.id] = data
                    else:
                        groups.append((language.id, data))
    if not groups:
        raise ValueError("No packaged icon group")
    for language, group in groups:
        actual = images(group, icons.get(language, {}))
        sizes = {w for w, h, _, _ in actual if w == h}
        if REQUIRED - sizes:
            raise ValueError(f"Missing packaged icon sizes {sorted(REQUIRED - sizes)}")
        if actual != images(ICO.read_bytes()):
            raise ValueError(f"Embedded icon differs from {ICO.name}")
    print(f"{exe.name} matches {ICO.name} at {sorted(sizes)} px")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    try:
        verify(parser.parse_args().exe)
    except (OSError, ValueError, struct.error, pefile.PEFormatError) as exc:
        raise SystemExit(f"Icon check failed: {exc}") from None
