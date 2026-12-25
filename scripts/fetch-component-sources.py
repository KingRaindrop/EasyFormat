"""Download or verify the unmodified component source archives for this release."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "desktop_ui/release.json").read_text(encoding="utf-8"))["version"]
if not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", VERSION):
    raise ValueError("Invalid EasyFormat release version")
DEST = ROOT / "releases" / f"third-party-sources-{VERSION}"
QT = "https://download.qt.io/archive/qt/6.11/6.11.1/submodules/"
PYSIDE = "https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.1-src/"
MUPDF = "https://mupdf.com/downloads/archive/"


@dataclass(frozen=True)
class Archive:
    components: tuple[str, ...]
    version: str
    url: str
    size: int
    sha256: str
    checksum_url: str

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[1]


def qt(name: str, size: int, digest: str) -> Archive:
    url = QT + f"{name}-everywhere-src-6.11.1.zip"
    return Archive((name,), "6.11.1", url, size, digest, url + ".sha256")


def pypi(name: str, version: str, size: int, digest: str, folder: str) -> Archive:
    filename = f"{name.lower().replace('-', '_')}-{version}.tar.gz"
    return Archive((name,), version, f"https://files.pythonhosted.org/packages/{folder}/{filename}",
                   size, digest, f"https://pypi.org/pypi/{name}/{version}/json")


# Pins are from the linked upstream checksum files or the PyPI sdist metadata.
# Review any change to these values independently of the files being downloaded.
PYSIDE_URL = PYSIDE + "pyside-setup-everywhere-src-6.11.1.tar.xz"
CPYTHON_URL = "https://www.python.org/ftp/python/3.13.11/Python-3.13.11.tar.xz"
INITIAL_ARCHIVES = (
    qt("qtbase", 78584718, "3529cc37297a5a7aae4486843b9fd41c30df1d79a770f85e240b537dcc327ca5"),
    qt("qtsvg", 3033964, "767730188d4610a89bf8da502f87acf1c8881a3ac54f1e0eb167ab1e08b03a75"),
    qt("qtimageformats", 3004081, "37fba768f2780580dfae535ad6654cb9dc0bf2272e71b9b9781988de9ed0dac0"),
    qt("qttranslations", 3373683, "eef43700ffd079f5893e435aca1330c8bdbf2a94ae45013e3fc63870df53d3b0"),
    Archive(("PySide6", "shiboken6"), "6.11.1", PYSIDE_URL, 17963432,
            "6ffd9835bb0dd2c56f061d62f1616bb1707cfc0202b80e3165d6be087f3965e2", PYSIDE_URL + ".sha256"),
    pypi("PyMuPDF", "1.27.2.3", 85759618, "7a92faa25129e8bbec5e50eeb9214f187665428c31b05c4ef6e36c58c0b1c6d2",
         "22/32/708bedc9dde7b328d45abbc076091769d44f2f24ad151ad92d56a6ec142b"),
    Archive(("MuPDF",), "1.27.2", MUPDF + "mupdf-1.27.2-source.tar.gz", 66968384,
            "553867b135303dc4c25ab67c5f234d8e900a0e36e66e8484d99adc05fe1e8737", MUPDF + "SHA256SUMS"),
)
ARCHIVES = INITIAL_ARCHIVES + (
    pypi("pydantic", "2.9.0", 768298, "c7a8a9fdf7d100afa49647eae340e2d23efa382466a8d177efcd1381e9be5598",
         "f6/8f/3b9f7a38caa3fa0bcb3cea7ee9958e89a9a6efc0e6f51fd6096f24cac140"),
    pypi("pydantic-core", "2.23.2", 401901, "95d6bf449a1ac81de562d65d180af5d8c19672793c81877a2eda8fde5d08f2fd",
         "5f/03/54e4961dfaed4804fea0ad73e94d337f4ef88a635e73990d6e150b469594"),
    pypi("annotated-types", "0.7.0", 16081, "aff07c09a53a08bc8cfccb9c85b05f1aa9a2a6f23728d790723543408344ce89",
         "ee/67/531ea369ba64dcff5ec9c3402f9f51bf748cec26dde048a2f973a4eea7f5"),
    pypi("typing-extensions", "4.15.0", 109391, "0cea48d173cc12fa28ecabc3b837ea3cf6f38c6d1136f85cbaaf598984861466",
         "72/94/1a15dd82efb362ac84269196e94cf00f187f7ed21c242792a923cdb1c61f"),
    pypi("Pillow", "12.2.0", 46987819, "a830b1a40919539d07806aa58e1b114df53ddd43213d9c8b75847eee6c0182b5",
         "8c/21/c2bcdd5906101a30244eaffc1b6e6ce71a31bd0742a01eb89e660ebfac2d"),
    pypi("lxml", "6.1.1", 4197430, "ba96ae44888e0185281e937633a743ea90d5a196c6000f82565ebb0580012d40",
         "05/3b/aab6728cae887456f409b4d75e8a01856e4f04bd510de38052a47768b680"),
    pypi("python-docx", "1.2.0", 5723256, "7bc9d7b7d8a69c9c02ca09216118c86552704edc23bac179283f2e38f86220ce",
         "a9/f7/eddfe33871520adab45aaa1a71f0402a2252050c14c7e3009446c8f4701c"),
    pypi("openpyxl", "3.1.5", 186464, "cf0e3cf56142039133628b5acffe8ef0c12bc902d2aadd3e0fe5878dc08d1050",
         "3d/f9/88d94a75de065ea32619465d2f77b29a0469500e99012523b91cc4141cd1"),
    pypi("et-xmlfile", "2.0.0", 17234, "dab3f4764309081ce75662649be815c4c9081e88f0837825f90fd28317d4da54",
         "d3/38/af70d7ab1ae9d4da450eeec1fa3918940a5fafb9055e934af8d6eb0c2313"),
    pypi("tzdata", "2026.2", 198254, "9173fde7d80d9018e02a662e168e5a2d04f87c41ea174b139fbef642eda62d10",
         "ba/19/1b9b0e29f30c6d35cb345486df41110984ea67ae69dddbc0e8a100999493"),
    pypi("PyInstaller", "6.20.0", 4048728, "95c5c7e03d5d61e9dfb8ef259c699cf492bb1041beb6dbe83696608cec07347a",
         "46/60/d03d52e6690d4e9caf333dcd14550cde634ce6c118b3bc8fa3112c3186fd"),
    Archive(("CPython",), "3.13.11", CPYTHON_URL, 22704352,
            "16ede7bb7cdbfa895d11b0642fa0e523f291e6487194d53cf6d3b338c3a17ea2", CPYTHON_URL + ".spdx.json"),
)


class HttpsOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("Refusing a non-HTTPS redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def verify(item: Archive, path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != item.size:
        raise ValueError(f"Missing file or wrong size: {item.filename}")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != item.sha256:
        raise ValueError(f"Wrong SHA-256: {item.filename}")
    return dict(components=list(item.components), version=item.version, filename=item.filename,
                bytes=item.size, sha256=actual, source_url=item.url, checksum_url=item.checksum_url,
                verification="matched_pinned_upstream_sha256")


def download(item: Archive, path: Path, url: str) -> dict:
    stream = tempfile.NamedTemporaryFile(dir=DEST, suffix=".part", delete=False)
    temp = Path(stream.name)
    try:
        with stream as out, build_opener(HttpsOnly()).open(url, timeout=60) as response:
            if response.status != 200:
                raise ValueError(f"Unexpected status {response.status}")
            while block := response.read(1024 * 1024):
                if out.tell() + len(block) > item.size:
                    raise ValueError(f"Oversized response for {item.filename}")
                out.write(block)
        record = verify(item, temp)
        temp.rename(path)
        return record
    finally:
        temp.unlink(missing_ok=True)


def fetch(item: Archive) -> dict:
    path = DEST / item.filename
    if path.exists() or path.is_symlink():
        return verify(item, path)  # Leave any existing file untouched on failure.
    fallback = item.url.replace("https://download.qt.io/", "https://qt.mirror.constant.com/")
    fallback = fallback.replace(MUPDF, "https://casper.mupdf.com/downloads/archive/")
    for url in (item.url, fallback):
        try:
            record = download(item, path, url)
            print(f"Verified {item.filename}", flush=True)
            return record
        except (OSError, HTTPException, ValueError) as exc:
            error = exc
    raise RuntimeError(f"Could not verify {item.filename}") from error


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true", help="Recheck all local files and manifest offline")
    options = parser.parse_args()
    if DEST.resolve() != DEST:
        raise ValueError("Refusing an output path containing a symlink or junction")
    manifest = DEST / "manifest.json"
    if manifest.is_symlink():
        raise ValueError("Refusing a linked manifest")
    if options.verify_only:
        rows = [verify(item, DEST / item.filename) for item in ARCHIVES]
    else:
        DEST.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows = list(pool.map(fetch, ARCHIVES))
    expected = {"release": VERSION, "archives": rows}
    current = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else None
    if current != expected:
        # Only upgrade the exact original seven-entry manifest. Publish the
        # replacement after every new and prior archive has passed verification.
        previous = {"release": VERSION, "archives": rows[:len(INITIAL_ARCHIVES)]}
        if options.verify_only or (manifest.exists() and current != previous):
            raise ValueError("Manifest does not match the verified archives")
        stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             dir=DEST, suffix=".part", delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                json.dump(expected, stream, indent=2)
                stream.write("\n")
            temp.replace(manifest)
        finally:
            temp.unlink(missing_ok=True)
    print(f"Verified {len(rows)} archives, {sum(item.size for item in ARCHIVES)} bytes")


if __name__ == "__main__":
    main()
