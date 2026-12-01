"""Independent default-off Finova writer admission and bounded process drain."""
from contextlib import contextmanager
import os
import stat
import threading

from .errors import ApiError

ARMED_BYTES = b'FINOVA_V1_WRITES_ON\n'


class SignalFlags:
    off = False
    stop = False


def write_off():
    return ApiError('METHOD_NOT_ALLOWED', '記帳暫停；請保留原紀錄，稍後用同一識別鍵重試')


class WriteGate:
    def __init__(self, marker, owner_uid, flags):
        self.marker, self.owner_uid, self.flags = marker, owner_uid, flags
        self._cond = threading.Condition()
        self._active = 0
        self._identity = self._marker_identity()

    def _marker_identity(self):
        try:
            if self.marker.parent.resolve(strict=True) != self.marker.parent:
                return None
            parent = self.marker.parent.lstat()
            if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != self.owner_uid
                    or parent.st_mode & 0o022):
                return None
            fd = os.open(self.marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            try:
                f = os.fstat(fd)
                if (not stat.S_ISREG(f.st_mode) or f.st_uid != self.owner_uid or f.st_nlink != 1
                        or stat.S_IMODE(f.st_mode) not in (0o444, 0o644) or f.st_size != len(ARMED_BYTES)
                        or os.read(fd, len(ARMED_BYTES) + 1) != ARMED_BYTES):
                    return None
                return f.st_dev, f.st_ino, f.st_ctime_ns, f.st_mtime_ns
            finally:
                os.close(fd)
        except OSError:
            return None

    def _enabled_locked(self):
        if (self._identity is None or self.flags.off or self.flags.stop
                or self._marker_identity() != self._identity):
            self._identity = None   # removal, replacement or invalid data is sticky until restart
        return self._identity is not None

    def enabled(self):
        with self._cond:
            return self._enabled_locked()

    def check(self):
        if not self.enabled():
            raise write_off()

    @contextmanager
    def admit(self):
        with self._cond:
            if not self._enabled_locked():
                raise write_off()
            self._active += 1
        try:
            yield self.check
        finally:
            with self._cond:
                self._active -= 1
                self._cond.notify_all()

    def disarm_and_drain(self):
        with self._cond:
            self._identity = None
            self._cond.wait_for(lambda: self._active == 0)
