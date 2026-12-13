"""Blob cache: files on tmpfs keyed by SHA-256, least-recently-used evicted past the cap.

Shared by all worker processes through the filesystem; atime is unreliable on
tmpfs/noatime, so recency is the mtime, bumped on every get. In-flight uploads
(.tmp-*) live in the same directory so they count against the tmpfs capacity; each is
created at its declared size (sparse) under an flock, so concurrent uploads in any worker
see each other's reservations. Page/sheet scratch dirs (pages-*, sheet-*) in `scratch`
count too, and ones older than STALE_SCRATCH_S (killed workers) are swept.
"""
import fcntl
import os
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

_HEX = re.compile(r"[0-9a-f]{64}")
STALE_TMP_S = 3600  # a .tmp-* untouched this long belongs to a killed worker
STALE_SCRATCH_S = 600  # pages-*/sheet-* outlive any request deadline by far


class Busy(Exception):
    """Not enough tmpfs room even after evicting everything evictable."""


class Cache:
    def __init__(self, root: Path, cap_bytes: int, tmpfs_bytes: int | None = None, stale_s: float = STALE_TMP_S,
                 scratch: Path | None = None):
        self.root, self.cap, self.stale_s = root, cap_bytes, stale_s
        self.tmpfs = tmpfs_bytes if tmpfs_bytes is not None else cap_bytes
        self.scratch = scratch or root.parent  # /tmp in the container: the same tmpfs
        root.mkdir(parents=True, exist_ok=True)

    def path(self, sha: str) -> Path:
        if not _HEX.fullmatch(sha):  # never let a URL segment build a path
            raise KeyError(sha)
        return self.root / sha

    def tmp_path(self) -> Path:
        return self.root / f".tmp-{os.getpid()}-{os.urandom(6).hex()}"

    @contextmanager
    def _locked(self):
        fd = os.open(self.root, os.O_RDONLY)  # flock on the dir: check-then-reserve is atomic across workers
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def reserve(self, size: int) -> Path:
        """An in-flight upload file already holding `size` bytes of the budget (sparse: no memory used yet)."""
        with self._locked():
            self.make_room(size)
            tmp = self.tmp_path()
            with open(tmp, "wb") as f:
                f.truncate(size)
        return tmp

    def extend(self, tmp: Path, size: int) -> None:
        """Grow a reservation (an upload sending more than it declared)."""
        with self._locked():
            self.make_room(size - tmp.stat().st_size)
            os.truncate(tmp, size)

    def put(self, tmp: Path, sha: str) -> Path:
        dest = self.path(sha)
        os.replace(tmp, dest)
        self.make_room(0, keep=dest)
        return dest

    def get(self, sha: str) -> Path | None:
        try:
            p = self.path(sha)
            os.utime(p)
            return p
        except (KeyError, FileNotFoundError):
            return None

    def _scratch_bytes(self, now: float) -> int:
        total = 0
        for d in [*self.scratch.glob("pages-*"), *self.scratch.glob("sheet-*")]:
            try:
                if now - d.stat().st_mtime > STALE_SCRATCH_S:
                    shutil.rmtree(d, ignore_errors=True)
                    continue
                total += sum(f.lstat().st_size for f in d.iterdir())
            except OSError:  # removed by its request meanwhile
                continue
        return total

    def make_room(self, need: int, keep: Path | None = None) -> None:
        """Sweep stale temp files, then evict LRU blobs until `need` more bytes fit under both
        the cache cap and the tmpfs capacity. Raises Busy if they cannot."""
        now = time.time()
        blobs, inflight = [], self._scratch_bytes(now)
        for p in self.root.iterdir():
            try:
                st = p.stat()
            except FileNotFoundError:
                continue
            if p.name.startswith(".tmp-"):
                if now - st.st_mtime > self.stale_s:
                    p.unlink(missing_ok=True)
                else:
                    inflight += st.st_size
            elif p != keep:
                blobs.append((st.st_mtime, st.st_size, p))
        kept = keep.stat().st_size if keep and keep.exists() else 0
        total = sum(s for _, s, _ in blobs) + kept
        for _, size, p in sorted(blobs):
            if total + need <= self.cap and total + inflight + need <= self.tmpfs:
                return
            p.unlink(missing_ok=True)
            total -= size
        if total + need > self.cap or total + inflight + need > self.tmpfs:
            raise Busy
