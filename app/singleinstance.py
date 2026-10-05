"""Stop a second copy of the app running against the same database.

Two instances are harmless when reading lifetime counters - both write the same
total, and writing it twice changes nothing. In power-integration mode they are
not harmless: each one works out the energy since the last stored reading and
adds it, so running two counts the same energy twice and the bill drifts upwards
with nothing on screen looking wrong.

The lock is an exclusive lock on a file, taken by the operating system rather
than by a PID written into it, so it is released even if the app is killed or
the machine loses power - no stale lock to clear by hand.
"""
import os

if os.name == "nt":
    import msvcrt
else:
    import fcntl


# Windows locks a byte range, and reading any range that overlaps it is denied -
# including by a buffered read of a small file, which pulls the whole block. The
# process id written at the start of the file is therefore only readable once the
# lock has been released, which is enough to say afterwards which copy held it.
LOCK_OFFSET = 1024


class AlreadyRunning(Exception):
    """Another copy holds the lock."""


class SingleInstance:
    def __init__(self, path):
        self.path = path
        self._handle = None

    def acquire(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        handle = open(self.path, "a+")
        try:
            if os.name == "nt":
                handle.seek(LOCK_OFFSET)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise AlreadyRunning(
                "Another copy of the dashboard is already running. Open "
                "http://localhost:5000/ instead of starting a second one.")
        handle.seek(0)
        handle.write("%-16s" % os.getpid())
        handle.flush()
        self._handle = handle
        return self

    def release(self):
        """Give up the lock.

        Closing the handle would release it on its own - which is why the app
        never leaves a stale lock behind, however it dies - but the unlock is
        explicit so the intent is not hidden inside a close().
        """
        if self._handle is None:
            return
        try:
            if os.name == "nt":
                self._handle.seek(LOCK_OFFSET)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._handle.close()
            self._handle = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False
