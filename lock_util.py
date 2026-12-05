"""Thread-safe and process-safe file mutex for Windows COM Word operations."""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

if os.name == "nt":
    import msvcrt
else:
    import fcntl

_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _get_thread_lock(lock_path: str) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        if lock_path not in _THREAD_LOCKS:
            _THREAD_LOCKS[lock_path] = threading.Lock()
        return _THREAD_LOCKS[lock_path]


class FileMutex:
    """File-based mutex lock coordinating concurrent MS Word COM access."""

    def __init__(self, lock_file: str | Path = "scratch/word_com.lock", timeout: float = 120.0) -> None:
        self.lock_path = Path(lock_file).resolve()
        self.timeout = timeout
        self._thread_lock = _get_thread_lock(str(self.lock_path))
        self._fh = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout

        acquired_thread = self._thread_lock.acquire(timeout=self.timeout)
        if not acquired_thread:
            raise TimeoutError(f"Timed out waiting for thread lock on {self.lock_path}")

        try:
            self._fh = open(self.lock_path, "a+b")
            while True:
                try:
                    if os.name == "nt":
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for file mutex {self.lock_path}")
                    time.sleep(0.1)
        except Exception:
            if self._fh is not None:
                self._fh.close()
                self._fh = None
            self._thread_lock.release()
            raise

    def release(self) -> None:
        try:
            if self._fh is not None:
                try:
                    if os.name == "nt":
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
                finally:
                    self._fh.close()
                    self._fh = None
        finally:
            if self._thread_lock.locked():
                self._thread_lock.release()

    def __enter__(self) -> "FileMutex":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.release()


@contextmanager
def word_com_lock(lock_file: str | Path = "scratch/word_com.lock", timeout: float = 120.0) -> Iterator[None]:
    """Context manager acquiring the MS Word COM mutex lock."""
    mutex = FileMutex(lock_file=lock_file, timeout=timeout)
    with mutex:
        yield
