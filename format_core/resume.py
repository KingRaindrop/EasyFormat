"""Crash-safe video parts. No cache-supplied path is ever passed to FFmpeg."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import struct
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, replace
from fractions import Fraction
from pathlib import Path
from typing import BinaryIO

from .model import CoreError, MediaInfo, OutputSpec, SourceStamp, Tools

# The on-disk name is the commit record. A crash between two separate
# "publish part" and "update manifest" operations cannot lose a completed part.
_PART = re.compile(r"([a-f0-9]{24})-([a-f0-9]{24})-(\d{1,16})-(\d{1,16})-(\d{1,20})-([a-f0-9]{64})\.mp4", re.ASCII)
_APPEND = re.compile(r"([a-f0-9]{24})-([a-f0-9]{24})-([a-f0-9]{16})\.efmp4")
_LOCK = re.compile(r"[a-f0-9]{64}\.lock")
_OWNER = b"EasyFormat resume v1 "
_BLOCK = 1024 * 1024
_PARTS_DIR = re.compile(r"parts-[a-z0-9_]{8}")
_WORK_FILE = re.compile(r"part-[0-9]{1,5}\.mp4|join\.ffconcat|\.ef-copy-[a-z0-9_]{8}")
_OUTPUT_FILE = re.compile(r"output-[012]\.(mp4|mkv|mov|webm)")


def _append_marker(token: str, attempt: str, nonce: str, binding: bytes = b"", *, sealed=False) -> bytes:
    # Keep the v1 box length and slot offsets. Only v2 binds the original
    # identity, and the sealed variant must never be opened for appending.
    version = (b"EFSEAL02" if sealed else b"EFJOIN02") if binding else b"EFJOIN01"
    return struct.pack(">I4s8s24s24s16s24s", 104, b"free", version,
                       token.encode("ascii"), attempt.encode("ascii"), nonce.encode("ascii"), binding)


def _exclusive(path: Path) -> BinaryIO:
    """Open an existing file without following the leaf or sharing the handle."""
    import _winapi
    import msvcrt

    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                                0, 0, _winapi.OPEN_EXISTING, 0x00200000, 0)  # OPEN_REPARSE_POINT
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_RDWR | os.O_NOINHERIT)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(fd, "r+b", buffering=0)


def _check(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CoreError("CANCELLED", "任务已取消。")


def _plain(path: Path, *, folder: bool = False) -> os.stat_result:
    info = path.lstat()
    if ((getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            or not (stat.S_ISDIR if folder else stat.S_ISREG)(info.st_mode)):
        raise OSError("断点位置含链接或异常文件。")
    return info


def _id(value: tuple) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _tool(name: str) -> tuple:
    path = Path(shutil.which(name) or name).resolve()
    try:
        info = path.stat()
    except FileNotFoundError:
        return (os.path.normcase(path),)
    return (os.path.normcase(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _key(media: MediaInfo, spec: OutputSpec, tools: Tools) -> str:
    source = media.source
    info = _plain(source)
    digest = hashlib.sha256()
    # At most 192 KiB per open, even on multi-hour inputs.
    chunk = 64 * 1024
    size = info.st_size
    with source.open("rb") as f:
        if size <= 3 * chunk:
            digest.update(f.read(3 * chunk))
        else:
            for pos in (0, (size - chunk) // 2, size - chunk):
                f.seek(pos)
                digest.update(f.read(chunk))
        after = os.fstat(f.fileno())
    stamp = SourceStamp(size, info.st_mtime_ns)
    if (not os.path.samestat(info, after) or stamp != SourceStamp(after.st_size, after.st_mtime_ns)
            or (media.stamp is not None and media.stamp != stamp)):
        raise CoreError("SOURCE_CHANGED", "源文件已变化，请重新确认转换计划。")
    stable = replace(spec, tracks=tuple(replace(t, video_threads=None, video_segments=None)
                                        if t.video_cpu_auto else t for t in spec.tracks))
    return _id((1, os.path.normcase(source.resolve()), asdict(stamp), digest.hexdigest(), asdict(stable),
                _tool(tools.ffmpeg), _tool(tools.ffprobe)))


def _sha256(path: Path, cancel: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(_BLOCK):
            _check(cancel)
            digest.update(block)
    return digest.hexdigest()


def _install(src: Path, dst: Path, scratch: Path) -> None:
    """Never truncate an existing path. The normal same-volume path is O(1)."""
    try:
        os.link(src, dst)
        return
    except FileExistsError:
        raise
    except OSError:
        pass  # FAT/exFAT and volumes with hard links disabled.
    # In either direction scratch is the per-run parts directory. A partial
    # copy is never a candidate and can be reclaimed with a crashed workspace.
    fd, temp = tempfile.mkstemp(dir=scratch, prefix=".ef-copy-")
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            shutil.copyfileobj(inp, out, _BLOCK)
            out.flush()
            os.fsync(out.fileno())
        if os.path.lexists(dst):
            raise FileExistsError(dst)
        os.rename(temp, dst)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp)


def _acquire(path: Path, *, create: bool = True) -> tuple[BinaryIO, str]:
    # Publish the complete ownership marker before taking an OS lifetime lock.
    # On process death the lock is released, while the namespace stays valid.
    if create and not os.path.lexists(path):
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".ef-owner-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(_OWNER + secrets.token_hex(12).encode("ascii"))
                f.flush()
                os.fsync(f.fileno())
            with suppress(FileExistsError):
                if os.name == "nt":
                    os.rename(temp, path)  # Windows rename refuses to replace.
                else:
                    os.link(temp, path)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temp)
    info = _plain(path)
    if info.st_nlink != 1:
        raise OSError("断点锁文件无效。")
    handle = path.open("r+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise CoreError("RESUME_BUSY", "此转换的断点正由另一任务使用。") from exc
        if not os.path.samestat(os.fstat(handle.fileno()), _plain(path)):
            raise OSError("断点锁已变化。")
        marker = handle.read(128)
        if not marker.startswith(_OWNER) or not re.fullmatch(b"[a-f0-9]{24}", marker[len(_OWNER):]):
            raise OSError("断点文件不属于 EasyFormat。")
        # Bind the nonce to the plan; a copied lock cannot claim another
        # plan's data even if someone duplicated a valid ownership marker.
        return handle, _id((path.name, marker.decode("ascii")))[:24]
    except BaseException:
        handle.close()
        raise


_Tracker = Callable[[Path, str, bool], None]
_tracker: _Tracker | None = None


def set_resume_tracker(tracker: _Tracker | None) -> None:
    """Optional desktop hook. The core and CLI never choose a user data location."""
    global _tracker
    _tracker = tracker


class _OwnedFiles:
    """Files identified by one existing, exclusively locked plan marker."""

    def __init__(self, marker: Path):
        self._root = marker.parent
        self._marker = marker
        self._handle: BinaryIO | None = None

    def _lock(self, *, create: bool) -> None:
        self._identity = _plain(self._root, folder=True)
        self._handle, self._token = _acquire(self._marker, create=create)

    def _retire(self) -> None:
        self._guard()
        marker = os.fstat(self._handle.fileno())
        if os.name == "nt":
            # Windows prevents deleting the marker while its handle is open.
            self._handle.close()
        if not os.path.samestat(marker, _plain(self._marker)):
            raise OSError("断点锁已变化。")
        self._marker.unlink()
        with suppress(OSError):
            self._root.rmdir()  # Never remove a directory containing other data.

    def _remove(self, path: Path) -> None:
        with suppress(OSError):
            self._guard()
            _plain(path)
            path.unlink()

    def _guard(self) -> None:
        if (self._handle is None or not os.path.samestat(self._identity, _plain(self._root, folder=True))
                or not os.path.samestat(os.fstat(self._handle.fileno()), _plain(self._marker))):
            raise OSError("断点目录已变化。")

    def _records(self, *, strict: bool = False) -> Iterator[tuple[Path, re.Match]]:
        self._guard()
        with os.scandir(self._root) as entries:
            for item in entries:
                if item.name.startswith(self._token) and (match := _PART.fullmatch(item.name)):
                    path = self._root / item.name
                    try:
                        _plain(path)
                    except OSError:
                        if strict:
                            raise
                        continue
                    yield path, match

    def _binding(self, path: Path, info: os.stat_result) -> bytes:
        """Bind a local checkpoint to its original file, directory, lock and path."""
        if os.name != "nt" or path.anchor.startswith("\\\\"):
            return b""
        import ctypes

        # Mapped shares, volume aliases, junctions and unstable file IDs stay on v1.
        if (not path.is_absolute() or path.resolve(strict=True) != path or
                ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3):  # DRIVE_FIXED
            return b""
        identities = []
        for obj in (self._identity, os.fstat(self._handle.fileno()), info):
            created = getattr(obj, "st_birthtime_ns", 0)
            if not (obj.st_dev and obj.st_ino and created):
                return b""
            identities.append((obj.st_dev, obj.st_ino, created))
        return bytes.fromhex(_id((os.path.normcase(path), self._token, *identities)))[:24]

    def _owns_append(self, path: Path, attempt: str | None = None) -> bool:
        match = _APPEND.fullmatch(path.name)
        if (path.parent != self._root or not match or match[1] != self._token
                or (attempt is not None and match[2] != attempt)):
            return False
        self._guard()
        info = _plain(path)
        # Recognition for reading and cleanup does not authorize writing.
        with path.open("rb", buffering=0) as file:
            if not os.path.samestat(info, os.fstat(file.fileno())):
                return False
            head = file.read(8)
            if len(head) != 8 or head[4:] != b"ftyp":
                return False
            size = int.from_bytes(head[:4], "big")
            if not 16 <= size <= 256 or size % 4:
                return False
            file.seek(size)
            header = file.read(104)
            if header != _append_marker(*match.groups()):
                binding = self._binding(path, info)
                if not binding or header not in (_append_marker(*match.groups(), binding),
                                                _append_marker(*match.groups(), binding, sealed=True)):
                    return False
        self._guard()
        return os.path.samestat(info, _plain(path))

    def _appends(self, attempt: str | None = None, *, strict: bool = False) -> Iterator[Path]:
        self._guard()
        with os.scandir(self._root) as entries:
            for item in entries:
                if item.name.startswith(self._token) and item.name.endswith(".efmp4"):
                    path = self._root / item.name
                    try:
                        if self._owns_append(path, attempt):
                            yield path
                    except OSError:
                        if strict:
                            raise

    def _clear_appends(self, attempt: str | None = None) -> None:
        for path in self._appends(attempt):
            with suppress(OSError):
                path.unlink()  # Remove just this directory entry, including on NTFS.

    def _workdirs(self) -> Iterator[Path]:
        self._guard()
        with os.scandir(self._root) as entries:
            for item in entries:
                if re.fullmatch(rf"\.stage-{self._token}-[a-f0-9]{{16}}", item.name):
                    yield self._root / item.name

    def _clean_stage(self, stage: Path) -> None:
        # Avoid rmtree: even a directory we own may contain a user file or
        # reparse point after an interrupted run. Never follow either.
        with suppress(OSError):
            self._guard()
            _plain(stage, folder=True)
            for p in stage.iterdir():
                if _OUTPUT_FILE.fullmatch(p.name):
                    self._remove(p)
                elif _PARTS_DIR.fullmatch(p.name):
                    with suppress(OSError):
                        _plain(p, folder=True)
                        for child in p.iterdir():
                            if _WORK_FILE.fullmatch(child.name):
                                self._remove(child)
                        p.rmdir()
            stage.rmdir()


def cleanup_resume_cache(directory: Path, name: str | None = None, token: str | None = None) -> bool:
    """Clean only verified plans in a previously validated local output directory.

    Legacy recovery records cover an output directory. New index entries also
    pin a particular marker and nonce, so other jobs in that directory survive.
    """
    root = directory / ".easyformat-resume"
    if (name is None) != (token is None) or (name is not None and not _LOCK.fullmatch(name)):
        return False
    try:
        _plain(root, folder=True)
        markers = [root / name] if name else [p for p in root.iterdir() if _LOCK.fullmatch(p.name)]
    except FileNotFoundError:
        return True
    except OSError:
        return False
    ok = True
    for marker in markers:
        owner = _OwnedFiles(marker)
        try:
            try:
                owner._lock(create=False)
            except FileNotFoundError:
                continue
            if token is not None and owner._token != token:
                return False
            for stage in owner._workdirs():
                owner._clean_stage(stage)
            for part, match in owner._records(strict=True):
                if (int(match[3]) < int(match[4]) and _plain(part).st_size == int(match[5]) > 0
                        and _sha256(part) == match[6]):
                    owner._remove(part)
            owner._clear_appends()
            if any(owner._records(strict=True)) or any(owner._appends(strict=True)) or any(owner._workdirs()):
                ok = False
            else:
                owner._retire()
        except (CoreError, OSError):
            ok = False
        finally:
            if owner._handle is not None:
                owner._handle.close()
    return ok


class ResumeStore(_OwnedFiles):
    """One owner per reviewed output. Only the dispatch thread uses this class."""

    def __init__(self, directory: Path, media: MediaInfo, spec: OutputSpec, tools: Tools,
                 cancel: threading.Event | None):
        _check(cancel)
        super().__init__(directory / ".easyformat-resume" / (_key(media, spec, tools) + ".lock"))
        self._tracker = _tracker
        self._cancel = cancel
        self._parts: dict[tuple[int, int], tuple[Path, int, str]] = {}
        self._attempt = ""
        self._frames = 0

    def __enter__(self) -> ResumeStore:
        _check(self._cancel)
        _plain(self._root.parent, folder=True)
        self._root.mkdir(mode=0o700, exist_ok=True)
        self._lock(create=True)
        if self._tracker is not None:
            with suppress(OSError):
                self._tracker(self._marker, self._token, True)
        with suppress(OSError):
            for stage in self._workdirs():
                self._clean_stage(stage)
        return self

    @contextmanager
    def stage(self) -> Iterator[Path]:
        """Keep uncommitted outputs on the same volume, in a private workspace."""
        self._guard()
        folder = self._root / f".stage-{self._token}-{secrets.token_hex(8)}"
        folder.mkdir(mode=0o700)
        try:
            yield folder
        finally:
            self._clean_stage(folder)

    def select(self, spec: OutputSpec, frames: int, fps: Fraction, variant: str = "") -> None:
        _check(self._cancel)
        self._frames = frames
        self._attempt = _id((tuple(t.video_bitrate_kbps for t in spec.tracks),
                             frames, fps.numerator, fps.denominator, variant))[:24]
        self._parts.clear()
        for path, match in self._records():
            _, attempt, first, end, size, digest = match.groups()
            if attempt == self._attempt and 0 <= int(first) < int(end) <= frames and int(size):
                self._parts[int(first), int(end)] = path, int(size), digest

    def append_paths(self) -> tuple[Path, ...]:
        """Return only owned, read-only recovery candidates for this attempt."""
        _check(self._cancel)
        return tuple(self._appends(self._attempt))

    def new_append(self, ftyp: bytes) -> tuple[Path, BinaryIO]:
        """Create a fresh unbuffered file with its own ownership marker."""
        _check(self._cancel)
        self._guard()
        if (not self._attempt or not isinstance(ftyp, bytes) or not 16 <= len(ftyp) <= 256
                or len(ftyp) % 4 or ftyp[:8] != struct.pack(">I4s", len(ftyp), b"ftyp")):
            raise ValueError("Invalid MP4 header or missing attempt")
        nonce = secrets.token_hex(8)
        path = self._root / f"{self._token}-{self._attempt}-{nonce}.efmp4"
        file = path.open("x+b", buffering=0)
        try:
            info = self.guard_append(path, file)
            header = ftyp + _append_marker(self._token, self._attempt, nonce, self._binding(path, info))
            if file.write(header) != len(header):
                raise OSError("断点文件头写入失败。")
            return path, file
        except BaseException:
            file.close()
            raise

    def guard_append(self, path: Path, file: BinaryIO) -> os.stat_result:
        self._guard()
        match = _APPEND.fullmatch(path.name)
        info = os.fstat(file.fileno())
        if (path.parent != self._root or not match or match.group(1, 2) != (self._token, self._attempt)
                or info.st_nlink != 1 or not os.path.samestat(info, _plain(path))):
            raise OSError("断点文件已变化。")
        return info

    def reopen_append(self, path: Path, ftyp: bytes) -> BinaryIO | None:
        """Only the original, unsealed, single-link Windows file may be extended."""
        if os.name != "nt":
            return None
        _check(self._cancel)
        file = None
        try:
            before = _plain(path)
            if before.st_nlink != 1 or not self._owns_append(path, self._attempt):
                return None
            file = _exclusive(path)
            info = self.guard_append(path, file)
            binding = self._binding(path, info)
            if (binding and os.path.samestat(before, info) and
                    file.read(len(ftyp) + 104) == ftyp + _append_marker(*path.stem.split("-"), binding)):
                result, file = file, None
                return result
        except OSError:
            pass
        finally:
            if file is not None:
                file.close()
        return None

    def seal_append(self, path: Path, file: BinaryIO, ftyp: bytes) -> None:
        """Seal before staging. Even an interrupted publication may leave just one link."""
        info = self.guard_append(path, file)
        file.seek(len(ftyp))
        header = file.read(104)
        fields = path.stem.split("-")
        if header == _append_marker(*fields):
            return  # Legacy and non-Windows caches are copy-only.
        binding = self._binding(path, info)
        if not binding or header != _append_marker(*fields, binding):
            raise OSError("断点文件已变化。")
        file.seek(len(ftyp) + 8)
        if file.write(b"EFSEAL02") != 8:
            raise OSError("断点文件头写入失败。")

    def drop_append(self, path: Path) -> None:
        """Best-effort removal scoped to this plan and attempt."""
        with suppress(OSError):
            if self._owns_append(path, self._attempt):
                path.unlink()

    def ranges(self) -> list[tuple[int, int]]:
        return sorted(self._parts)

    def save(self, first: int, end: int, path: Path) -> None:
        self._guard()
        if not (0 <= first < end <= self._frames):
            raise ValueError("无效的分段范围。")
        _plain(path.parent, folder=True)
        info = _plain(path)
        size = info.st_size
        if not size:
            raise OSError("无法保存空分段。")
        digest = _sha256(path)
        name = f"{self._token}-{self._attempt}-{first}-{end}-{size}-{digest}.mp4"
        target = self._root / name
        old = self._parts.get((first, end))
        if old and old[0] == target:
            # Recommitting an identical segment is idempotent, including on
            # volumes where the first save needed a copy instead of a link.
            if os.path.samestat(_plain(target), info) or _sha256(target) == digest:
                return
            self._remove(target)
        _install(path, target, path.parent)
        self._parts[first, end] = target, size, digest
        if old and old[0] != target:
            self._remove(old[0])

    def restore(self, first: int, end: int, path: Path) -> bool:
        _check(self._cancel)
        self._guard()
        part = self._parts.get((first, end))
        if not part:
            return False
        saved, size, digest = part
        try:
            valid = _plain(saved).st_size == size and _sha256(saved, self._cancel) == digest
        except OSError:
            valid = False
        if not valid:
            self._parts.pop((first, end))
            self._remove(saved)
            return False
        _plain(path.parent, folder=True)
        _install(saved, path, path.parent)
        return True

    def discard_attempt(self) -> None:
        self._clear_appends(self._attempt)
        for path, match in self._records():
            if match[2] == self._attempt:
                self._remove(path)
        self._parts.clear()

    def finish(self) -> None:
        # Cleanup is best effort: never turn an already published output into
        # an error. Leave all other plans and unrelated files untouched.
        with suppress(OSError):
            self._clear_appends()
            for path, _ in self._records():
                self._remove(path)
        self._parts.clear()

    def __exit__(self, *args) -> None:
        if self._handle is None:
            return
        try:
            with suppress(OSError):
                # An orphan FFmpeg can still own a Windows handle when the
                # next process first opens this plan. Retry before retirement.
                for stage in self._workdirs():
                    self._clean_stage(stage)
                if not any(self._records()) and not any(self._appends(strict=True)) and not any(self._workdirs()):
                    self._retire()
                    if self._tracker is not None:
                        self._tracker(self._marker, self._token, False)
        finally:
            self._handle.close()
            self._handle = None
