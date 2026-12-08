"""Local filesystem publication and cross-process coordination for this fork.

Locks coordinate this application's writers; publication still enforces the
no-overwrite rule atomically against writers that do not take our locks.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import tempfile
import time
from typing import Iterator


def publish_file(staged: Path, destination: Path, *, overwrite: bool) -> None:
    """Publish a complete same-volume file, never emulate no-replace by exists()."""
    if overwrite:
        os.replace(staged, destination)
    elif os.name == "nt":
        # Windows rename fails if the destination already exists.
        os.rename(staged, destination)
    else:
        # POSIX rename replaces. An exclusive hard-link is the no-replace
        # primitive; unsupported filesystems fail without an unsafe fallback.
        os.link(staged, destination)
        staged.unlink()


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        publish_file(staged, path, overwrite=True)
    finally:
        staged.unlink(missing_ok=True)


@contextmanager
def path_lock(path: Path, *, timeout: float = 5.0) -> Iterator[None]:
    """Bounded per-path writer lock shared by separate application instances."""
    key = hashlib.sha256(os.path.normcase(str(path.resolve())).encode("utf-8")).hexdigest()
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
        kernel.ReleaseMutex.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.CreateMutexW(None, False, "Local\\WeChatHistory.Path." + key)
        if not handle:
            raise OSError("Cannot establish writer coordination")
        acquired = False
        try:
            result = kernel.WaitForSingleObject(handle, max(0, min(int(timeout * 1000), 0xFFFFFFFE)))
            acquired = result in (0, 0x80)  # An abandoned mutex is now ours too.
            if not acquired:
                raise OSError("Writer coordination timed out")
            yield
        finally:
            if acquired:
                kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
    else:
        import fcntl

        directory = Path(tempfile.gettempdir()) / f"wechat-history-locks-{os.getuid()}"
        directory.mkdir(mode=0o700, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        descriptor = os.open(directory / key, flags, 0o600)
        acquired = False
        try:
            deadline = time.monotonic() + timeout
            while not acquired:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise OSError("Writer coordination timed out") from None
                    time.sleep(0.01)
            yield
        finally:
            # Lock files deliberately persist: unlinking one can split the
            # lock identity while a different process still holds its inode.
            if acquired:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
