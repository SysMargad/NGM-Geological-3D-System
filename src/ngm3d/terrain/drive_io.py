"""Read Drive rasters in byte ranges, in memory - no download of the whole file, no temp file.

GDAL reads a raster through rasterio's Python-opener interface: every read of the dataset turns
into ranged Drive requests (`connector.fetch_range`), cached in a bounded in-memory chunk cache
that is dropped after the run. A byte budget, a deadline and the cancellation flag stop runaway
reads (a large raster without overviews would otherwise be read almost entirely).

The container is read-only: GDAL cannot create, write or delete anything through it.
"""

from __future__ import annotations

import io
import time
from collections import OrderedDict
from pathlib import PurePosixPath
from typing import Callable

from ..models import SourceFile


class ReadLimit(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code  # READ_BUDGET_EXCEEDED | TIME_LIMIT | CANCELLED


class ReadBudget:
    def __init__(self, max_bytes: int, max_seconds: float, cancelled: Callable[[], bool] | None = None):
        self.max_bytes = int(max_bytes)
        self.deadline = time.monotonic() + float(max_seconds)
        self.cancelled = cancelled or (lambda: False)
        self.used = 0
        self.requests = 0

    def check(self, more: int = 0) -> None:
        if self.cancelled():
            raise ReadLimit("CANCELLED")
        if time.monotonic() > self.deadline:
            raise ReadLimit("TIME_LIMIT")
        if self.used + more > self.max_bytes:
            raise ReadLimit("READ_BUDGET_EXCEEDED")

    @property
    def remaining(self) -> int:
        return max(0, self.max_bytes - self.used)


class ChunkCache:
    """LRU of (file_id, chunk size, chunk index) -> bytes, bounded in bytes."""

    def __init__(self, max_bytes: int):
        self.max_bytes = int(max_bytes)
        self.data: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
        self.size = 0

    def get(self, key):
        v = self.data.get(key)
        if v is not None:
            self.data.move_to_end(key)
        return v

    def put(self, key, value: bytes) -> None:
        old = self.data.pop(key, None)
        if old is not None:
            self.size -= len(old)
        self.data[key] = value
        self.size += len(value)
        while self.size > self.max_bytes and len(self.data) > 1:
            _, v = self.data.popitem(last=False)
            self.size -= len(v)

    def clear(self) -> None:
        self.data.clear()
        self.size = 0


class RangeReader:
    """Random access to one Drive file through cached ranged requests."""

    def __init__(self, connector, sf: SourceFile, budget: ReadBudget, cache: ChunkCache,
                 chunk: int = 1 << 20, readahead: int = 8):
        self.connector, self.sf, self.budget, self.cache = connector, sf, budget, cache
        self.size = int(sf.size or 0)
        self.chunk = max(64 * 1024, int(chunk))
        self.readahead = max(1, int(readahead))
        self.streak = 1
        self.last_chunk = -2
        self.error: BaseException | None = None

    def _fetch(self, first: int, count: int) -> None:
        start = first * self.chunk
        end = min(self.size, (first + count) * self.chunk) - 1
        if end < start:
            return
        self.budget.check(end - start + 1)
        data = self.connector.fetch_range(self.sf, start, end)
        self.budget.used += len(data)
        self.budget.requests += 1
        for k in range(count):
            piece = data[k * self.chunk:(k + 1) * self.chunk]
            if piece:
                self.cache.put((self.sf.file_id, self.chunk, first + k), piece)

    def small_chunks(self, size: int = 64 * 1024):
        """v4.8: context in which this file is read in small ranges (row-sampled strips: one strip per
        request instead of a 1 MB chunk around it); chunks of each size are cached apart."""
        import contextlib

        @contextlib.contextmanager
        def _ctx():
            saved = (self.chunk, self.readahead, self.streak, self.last_chunk)
            self.chunk, self.readahead, self.streak, self.last_chunk = max(4096, int(size)), 1, 1, -2
            try:
                yield self
            finally:
                self.chunk, self.readahead, self.streak, self.last_chunk = saved
        return _ctx()

    def read(self, offset: int, n: int) -> bytes:
        if offset >= self.size or n <= 0:
            return b""
        n = min(n, self.size - offset)
        c0, c1 = offset // self.chunk, (offset + n - 1) // self.chunk
        last_index = (self.size - 1) // self.chunk
        parts = []
        c = c0
        while c <= c1:
            got = self.cache.get((self.sf.file_id, self.chunk, c))
            if got is None:
                # sequential access (strips, overview levels, consecutive tiles) reads ahead
                self.streak = min(self.streak * 2, self.readahead) if c == self.last_chunk + 1 else 1
                run = 1
                while c + run <= c1 and self.cache.get((self.sf.file_id, self.chunk, c + run)) is None:
                    run += 1
                run = min(max(run, self.streak), last_index - c + 1)
                self._fetch(c, run)
                self.last_chunk = c + run - 1
                got = self.cache.get((self.sf.file_id, self.chunk, c))
                if got is None:
                    raise ReadLimit("READ_BUDGET_EXCEEDED")  # cache smaller than one run
            parts.append(got)
            c += 1
        blob = b"".join(parts)
        lo = offset - c0 * self.chunk
        return blob[lo:lo + n]


class _RangeFile(io.RawIOBase):
    def __init__(self, reader: RangeReader):
        super().__init__()
        self.reader = reader
        self.pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def read(self, n: int = -1) -> bytes:
        size = self.reader.size
        if n is None or n < 0:
            n = size - self.pos
        try:
            data = self.reader.read(self.pos, n)
        except BaseException as exc:  # GDAL cannot receive Python exceptions: report through the reader
            self.reader.error = exc
            return b""
        self.pos += len(data)
        return data

    def readinto(self, b) -> int:
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            self.pos = int(offset)
        elif whence == 1:
            self.pos += int(offset)
        else:
            self.pos = self.reader.size + int(offset)
        self.pos = max(0, self.pos)
        return self.pos

    def tell(self) -> int:
        return self.pos


def _container_class():
    from rasterio.abc import FileContainer

    class DriveFolderContainer(FileContainer):
        """One Drive folder (a raster and its sidecars) seen by GDAL as a read-only directory."""

        def __init__(self, folder: str, files: list[SourceFile], reader_for: Callable[[SourceFile], RangeReader]):
            self.folder = folder
            self.by_name = {f.name.lower(): f for f in files}
            self.reader_for = reader_for

        def _lookup(self, path: str) -> SourceFile:
            sf = self.by_name.get(PurePosixPath(path).name.lower())
            if sf is None or PurePosixPath(path).parent.as_posix() not in (self.folder, "."):
                raise FileNotFoundError(path)
            return sf

        def open(self, path: str, mode: str = "rb", **kwds):
            if any(c in mode for c in "wa+x"):
                raise PermissionError("read-only source")
            return _RangeFile(self.reader_for(self._lookup(path)))

        def isfile(self, path: str) -> bool:
            try:
                self._lookup(path)
                return True
            except FileNotFoundError:
                return False

        def isdir(self, path: str) -> bool:
            return path.strip("/") == self.folder

        def ls(self, path: str) -> list[str]:
            if path.strip("/") != self.folder:
                raise FileNotFoundError(path)
            return [f"{self.folder}/{f.name}" for f in self.by_name.values()]

        def mtime(self, path: str) -> int:
            self._lookup(path)
            return 0

        def size(self, path: str) -> int:
            return int(self._lookup(path).size or 0)

        def rm(self, path: str) -> None:
            raise PermissionError("read-only source")

    return DriveFolderContainer


class DriveRasterIO:
    """Per-run access to the rasters of one source: shared budget, cache and readers."""

    FOLDER = "src"

    def __init__(self, connector, budget: ReadBudget, cache_mb: int = 48, chunk_kb: int = 1024,
                 readahead: int = 8):
        self.connector = connector
        self.budget = budget
        self.cache = ChunkCache(cache_mb * 1024 * 1024)
        self.chunk = chunk_kb * 1024
        self.readahead = readahead
        self.readers: dict[str, RangeReader] = {}
        self._cls = _container_class()

    def reader(self, sf: SourceFile) -> RangeReader:
        r = self.readers.get(sf.file_id)
        if r is None:
            r = self.readers[sf.file_id] = RangeReader(self.connector, sf, self.budget, self.cache,
                                                       self.chunk, self.readahead)
        return r

    def open(self, raster: SourceFile, sidecars: list[SourceFile]):
        """rasterio dataset for `raster` (use as a context manager)."""
        import rasterio

        container = self._cls(self.FOLDER, [raster, *sidecars], self.reader)
        return rasterio.open(f"{self.FOLDER}/{raster.name}", opener=container)

    def error_of(self, sf: SourceFile) -> BaseException | None:
        r = self.readers.get(sf.file_id)
        return r.error if r else None

    def close(self) -> None:
        self.cache.clear()
        self.readers.clear()


def gdal_env():
    """GDAL settings for remote, read-only, low-memory access."""
    import rasterio

    from .classify import tcfg

    cache_mb = int(float(tcfg().get("gdal_cache_mb", 64)))  # counted by build.memory_plan
    return rasterio.Env(GDAL_NUM_THREADS="1", GDAL_CACHEMAX=cache_mb * 1024 * 1024, GDAL_DISABLE_READDIR_ON_OPEN="FALSE",
                        GDAL_PAM_ENABLED="YES", GTIFF_REPORT_COMPD_CS="YES", CPL_VSIL_CURL_USE_HEAD="NO",
                        VSI_CACHE="FALSE", CHECK_DISK_FREE_SPACE="FALSE")
