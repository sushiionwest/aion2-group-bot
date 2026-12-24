"""High-speed in-process SQLite connection wrapper and bounded LRU cache.

Replaces per-query `aiosqlite` worker-thread hopping (3 thread round-trips per
SELECT) with direct C-extension `sqlite3` calls in WAL mode (`synchronous =
NORMAL`, `wal_autocheckpoint = 0`). Normal commits append directly to the OS
page cache in ~15 us without per-transaction fsync; WAL checkpoints run
asynchronously via `asyncio.to_thread` on a separate connection so the Discord
event loop never stalls on disk flushes.

Exposes the exact async interface (`execute`, `executemany`, `executescript`,
`execute_fetchall`, `commit`, `rollback`, `close`) expected by callers and
tests. Any direct write performed through `db.conn` (e.g. in tests) triggers
`on_external_write` so in-memory caches stay 100% consistent.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Generic, TypeVar

log = logging.getLogger(__name__)

K = TypeVar("K")
V = TypeVar("V")

# Run a background PASSIVE WAL checkpoint after this many commits, this many
# seconds under sustained load, or after this many idle seconds following writes
# (so backups and abrupt VM preemptions never find stale hours-old WAL frames).
_CHECKPOINT_COMMITS = 500
_CHECKPOINT_INTERVAL_S = 60.0
_IDLE_CHECKPOINT_DELAY_S = 5.0

_READ_VERBS = frozenset({"SELECT", "PRAGMA", "EXPLAIN", "WITH"})


def _is_write_sql(sql: str) -> bool:
    stripped = sql.lstrip()
    if not stripped:
        return False
    # Skip leading SQL line comments if any.
    while stripped.startswith("--"):
        nl = stripped.find("\n")
        if nl == -1:
            return False
        stripped = stripped[nl + 1 :].lstrip()
    verb = stripped.split(None, 1)[0].upper()
    return verb not in _READ_VERBS


class LRUCache(Generic[K, V]):
    """Tiny bounded LRU cache with O(1) lookup, insertion, and eviction."""

    __slots__ = ("_data", "_maxsize")

    def __init__(self, maxsize: int):
        self._data: OrderedDict[K, V] = OrderedDict()
        self._maxsize = maxsize

    def get(self, key: K, default: Any = None) -> Any:
        try:
            value = self._data[key]
        except KeyError:
            return default
        self._data.move_to_end(key)
        return value

    def __contains__(self, key: K) -> bool:
        return key in self._data

    def __setitem__(self, key: K, value: V) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        if len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def pop(self, key: K, default: Any = None) -> Any:
        return self._data.pop(key, default)

    def clear(self) -> None:
        self._data.clear()

    def values(self):
        return self._data.values()

    def __len__(self) -> int:
        return len(self._data)


class FastCursor:
    """Async-compatible cursor wrapper supporting both `await` and `async with`."""

    __slots__ = ("_cur",)

    def __init__(self, cur: sqlite3.Cursor):
        self._cur = cur

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    @property
    def lastrowid(self) -> int | None:
        return self._cur.lastrowid

    async def fetchone(self):
        return self._cur.fetchone()

    async def fetchall(self):
        return self._cur.fetchall()

    async def close(self) -> None:
        self._cur.close()

    def __await__(self):
        async def _resolve() -> FastCursor:
            return self

        return _resolve().__await__()

    async def __aenter__(self) -> FastCursor:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        self._cur.close()
        return False


def _checkpoint_file(path: str, mode: str = "PASSIVE") -> None:
    """Runs a WAL checkpoint on an isolated connection in a worker thread."""
    try:
        conn = sqlite3.connect(path, timeout=5.0)
        try:
            conn.execute(f"PRAGMA wal_checkpoint({mode})")
        finally:
            conn.close()
    except sqlite3.Error:
        log.debug("Background WAL checkpoint (%s) skipped for %s", mode, path)


class FastConnection:
    """Drop-in async-compatible wrapper over an in-process `sqlite3.Connection`."""

    def __init__(
        self,
        path: str,
        *,
        on_external_write: Callable[[], None] | None = None,
    ):
        self.path = path
        self._is_memory = (
            not path or path == ":memory:" or path.startswith("file::memory:")
        )
        self._on_external_write = on_external_write
        self._raw = sqlite3.connect(path, timeout=5.0)
        self._raw.row_factory = sqlite3.Row
        self._wal_enabled = False
        self._commits_since_checkpoint = 0
        self._last_checkpoint = time.monotonic()
        self._checkpoint_task: asyncio.Task | None = None
        self._idle_checkpoint_handle: asyncio.TimerHandle | None = None
        self._configure_pragmas()

    def _configure_pragmas(self) -> None:
        self._raw.execute("PRAGMA temp_store = MEMORY")
        self._raw.execute("PRAGMA cache_size = -32000")  # ~32 MB page cache
        self._raw.execute("PRAGMA busy_timeout = 5000")
        if self._is_memory:
            return
        wanted_mode = os.getenv("DB_JOURNAL_MODE", "WAL").strip().upper()
        if wanted_mode == "WAL":
            try:
                row = self._raw.execute("PRAGMA journal_mode = WAL").fetchone()
                active = str(row[0]).lower() if row else ""
                if active == "wal":
                    self._wal_enabled = True
                    self._raw.execute("PRAGMA synchronous = NORMAL")
                    try:
                        self._raw.execute("PRAGMA mmap_size = 268435456")  # 256 MB
                    except sqlite3.OperationalError:
                        log.warning(
                            "SQLite mmap_size unsupported on this filesystem; "
                            "continuing without mmap"
                        )
                    # Disable synchronous autocheckpoint so commits never stall
                    # the loop; checkpoints run off-thread via `_maybe_checkpoint`.
                    self._raw.execute("PRAGMA wal_autocheckpoint = 0")
                    return
            except sqlite3.OperationalError as exc:
                log.warning(
                    "SQLite WAL mode unavailable on %s (%s); falling back to DELETE "
                    "journal mode (safe for GCS FUSE / NFS).",
                    self.path,
                    exc,
                )
        # Fallback or explicit non-WAL mode (e.g. GCS FUSE / Filestore / NFS):
        # avoid WAL shared-memory locks and mmap to prevent disk I/O errors.
        self._wal_enabled = False
        fallback_mode = (
            wanted_mode
            if wanted_mode in ("DELETE", "TRUNCATE", "PERSIST")
            else "DELETE"
        )
        try:
            self._raw.execute(f"PRAGMA journal_mode = {fallback_mode}")
        except sqlite3.OperationalError:
            pass
        self._raw.execute("PRAGMA synchronous = NORMAL")
        try:
            self._raw.execute("PRAGMA mmap_size = 0")
        except sqlite3.OperationalError:
            pass

    @property
    def row_factory(self):
        return self._raw.row_factory

    @row_factory.setter
    def row_factory(self, factory) -> None:
        self._raw.row_factory = factory

    # ----- Internal direct sync primitives (used by Database itself) -----

    def sync_execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        return self._raw.execute(sql, params)

    def sync_executemany(self, sql: str, seq) -> sqlite3.Cursor:
        return self._raw.executemany(sql, seq)

    def sync_executescript(self, script: str) -> sqlite3.Cursor:
        return self._raw.executescript(script)

    def sync_commit(self) -> None:
        self._raw.commit()
        self._note_commit()

    def sync_rollback(self) -> None:
        self._raw.rollback()

    def _note_commit(self) -> None:
        if self._is_memory or not self._wal_enabled:
            return
        self._commits_since_checkpoint += 1
        now = time.monotonic()
        if (
            self._commits_since_checkpoint >= _CHECKPOINT_COMMITS
            or (now - self._last_checkpoint) >= _CHECKPOINT_INTERVAL_S
        ):
            self._cancel_idle_checkpoint()
            self._commits_since_checkpoint = 0
            self._last_checkpoint = now
            self._schedule_checkpoint()
        else:
            self._arm_idle_checkpoint()

    def _cancel_idle_checkpoint(self) -> None:
        if self._idle_checkpoint_handle is not None:
            self._idle_checkpoint_handle.cancel()
            self._idle_checkpoint_handle = None

    def _arm_idle_checkpoint(self) -> None:
        """Flushes WAL into the main DB file shortly after a burst goes quiet."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._cancel_idle_checkpoint()

        def _fire() -> None:
            self._idle_checkpoint_handle = None
            if self._commits_since_checkpoint > 0:
                self._commits_since_checkpoint = 0
                self._last_checkpoint = time.monotonic()
                self._schedule_checkpoint()

        self._idle_checkpoint_handle = loop.call_later(_IDLE_CHECKPOINT_DELAY_S, _fire)

    def _schedule_checkpoint(self) -> None:
        if not self._wal_enabled:
            return
        if self._checkpoint_task is not None and not self._checkpoint_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._checkpoint_task = loop.create_task(
            asyncio.to_thread(_checkpoint_file, self.path, "PASSIVE")
        )

    # ----- Async compatibility API (also used by raw SQL callers / tests) -----

    def execute(self, sql: str, parameters: tuple = ()) -> FastCursor:
        cur = self._raw.execute(sql, parameters)
        if self._on_external_write is not None and _is_write_sql(sql):
            self._on_external_write()
        return FastCursor(cur)

    def executemany(self, sql: str, parameters) -> FastCursor:
        cur = self._raw.executemany(sql, parameters)
        if self._on_external_write is not None and _is_write_sql(sql):
            self._on_external_write()
        return FastCursor(cur)

    async def executescript(self, script: str) -> FastCursor:
        cur = self._raw.executescript(script)
        if self._on_external_write is not None:
            self._on_external_write()
        return FastCursor(cur)

    async def execute_fetchall(self, sql: str, parameters: tuple = ()) -> list:
        cur = self._raw.execute(sql, parameters)
        try:
            return cur.fetchall()
        finally:
            cur.close()

    async def commit(self) -> None:
        self._raw.commit()
        self._note_commit()

    async def rollback(self) -> None:
        self._raw.rollback()

    async def close(self) -> None:
        self._cancel_idle_checkpoint()
        if self._checkpoint_task is not None and not self._checkpoint_task.done():
            try:
                await self._checkpoint_task
            except Exception:
                pass
        try:
            self._raw.execute("PRAGMA optimize")
            if not self._is_memory and self._wal_enabled:
                self._raw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        self._raw.close()
