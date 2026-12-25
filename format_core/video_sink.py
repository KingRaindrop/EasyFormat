"""Bounded output for non-seekable MP4 fragments.

FFmpeg writes to an anonymous pipe. Only the consumer writes the media file,
so a full block can be hashed and committed in one file operation. Neither
the pipe nor the thread survives the child. No whole segment is buffered.
"""
from __future__ import annotations

import hashlib
import os
import struct
import threading
from contextlib import ExitStack, contextmanager
from typing import BinaryIO

from .model import CoreError

_BLOCK = 512 * 1024


def _pipe():
    if os.name != "nt":
        return os.pipe()
    import _winapi
    import msvcrt

    read, write = _winapi.CreatePipe(None, _BLOCK)
    try:
        rfd = msvcrt.open_osfhandle(read, os.O_BINARY | os.O_RDONLY | os.O_NOINHERIT)
    except BaseException:
        _winapi.CloseHandle(read)
        _winapi.CloseHandle(write)
        raise
    try:
        wfd = msvcrt.open_osfhandle(write, os.O_BINARY | os.O_WRONLY | os.O_NOINHERIT)
    except BaseException:
        os.close(rfd)
        _winapi.CloseHandle(write)
        raise
    return rfd, wfd


def _drain(reader: BinaryIO, file: BinaryIO, checksum):
    buffer = memoryview(bytearray(_BLOCK))
    while size := reader.readinto(buffer):
        data = buffer[:size]
        if file.write(data) != size:
            raise OSError("Short write to video checkpoint")
        checksum.update(data)


@contextmanager
def fragment_sink(file: BinaryIO, first: int, end: int):
    checksum = hashlib.sha256(struct.pack(">II", first, end))
    errors = []
    with ExitStack() as stack:
        rfd, wfd = _pipe()
        reader = stack.enter_context(os.fdopen(rfd, "rb", buffering=_BLOCK))
        writer = stack.enter_context(os.fdopen(wfd, "wb", buffering=0))

        def copy():
            try:
                _drain(reader, file, checksum)
            except BaseException as exc:
                # Unblock a producer waiting for pipe space, even on ENOSPC.
                errors.append(exc)
                reader.close()

        worker = threading.Thread(target=copy, name="video-write")
        worker.start()
        try:
            yield writer, checksum
        finally:
            writer.close()
            worker.join()
            if errors:
                raise CoreError("IO_FAILED", "无法读取、写入或发布文件。", detail=str(errors[0])) from errors[0]
