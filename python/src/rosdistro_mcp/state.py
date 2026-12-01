"""Application state, immutable snapshot lifecycle, and atomic hot-reload controller."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import tempfile
import threading
from typing import Any

from rosdistro_mcp.config import ServerConfig
from rosdistro_mcp.loader import CacheSourceLoader, utc_now_iso
from rosdistro_mcp.storage import SQLiteQueryStore, compile_sqlite_index
from rosdistro_mcp.validation import SchemaValidator

logger = logging.getLogger(__name__)


class AppState:
    """Manages active immutable SQLiteQueryStore snapshot and zero-downtime hot reloads."""

    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._store: SQLiteQueryStore | None = None
        self._retired_stores: list[SQLiteQueryStore] = []
        self._snapshot_generation: int = 0
        self._loaded_at: str | None = None
        self._last_refresh_status: str = "pending"
        self._last_refresh_error: str | None = None
        self._work_dir: tempfile.TemporaryDirectory[str] | None = None
        self._validator: SchemaValidator | None = None
        self._loader: CacheSourceLoader | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    def _ensure_work_dir(self) -> Path:
        if self._work_dir is None:
            self._work_dir = tempfile.TemporaryDirectory(prefix="rosdistro_mcp_")
        return Path(self._work_dir.name)

    def _ensure_loader(self) -> CacheSourceLoader:
        if self._validator is None:
            self._validator = SchemaValidator(self.config.schema_path)
        if self._loader is None:
            self._loader = CacheSourceLoader(self.config, self._validator)
        return self._loader

    def has_refresh_source(self) -> bool:
        return self.config.cache_dir is not None or self.config.effective_index_url is not None

    def load_initial(self) -> None:
        """Fail-fast initial load from --prebuilt-path or configured cache sources."""
        if self.config.prebuilt_path is not None and not self.config.prebuild:
            store = SQLiteQueryStore(self.config.prebuilt_path, owned_file=False)
            loaded_at = store.built_at or utc_now_iso()
            with self._lock:
                self._store = store
                self._snapshot_generation = 1
                self._loaded_at = loaded_at
                self._last_refresh_status = "ok"
                self._last_refresh_error = None
            logger.info(
                "Loaded prebuilt index %s (distros=%s)",
                store.db_path,
                store.distros,
            )
            return

        loader = self._ensure_loader()
        res = loader.load_all(force=True)
        work_dir = self._ensure_work_dir()
        db_path = work_dir / "index.1.db"
        compile_sqlite_index(res.distros, db_path, built_at=res.loaded_at)
        store = SQLiteQueryStore(db_path, owned_file=True)

        with self._lock:
            self._store = store
            self._snapshot_generation = 1
            self._loaded_at = res.loaded_at
            self._last_refresh_status = "ok"
            self._last_refresh_error = None
        logger.info(
            "Initial index ready (gen=1, distros=%s)",
            store.distros,
        )

    def refresh_once(self) -> bool:
        """Poll configured sources, build new snapshot off the hot path, and swap atomically.

        Returns True if a new snapshot was swapped in, False if unchanged or rejected on error.
        Never raises: errors are recorded in last_refresh_status / last_refresh_error while
        keeping the last known-good snapshot live.
        """
        if not self.has_refresh_source():
            return False
        try:
            loader = self._ensure_loader()
            # If we started from --prebuilt-path without prior loader state, force=False will
            # populate loader state on first poll and build if changed (or if distros differ).
            res = loader.load_all(force=False)
            if not res.changed:
                with self._lock:
                    self._last_refresh_status = "ok"
                    self._last_refresh_error = None
                return False

            with self._lock:
                next_gen = self._snapshot_generation + 1

            work_dir = self._ensure_work_dir()
            new_db_path = work_dir / f"index.{next_gen}.db"
            compile_sqlite_index(res.distros, new_db_path, built_at=res.loaded_at)
            new_store = SQLiteQueryStore(new_db_path, owned_file=True)

            old_store: SQLiteQueryStore | None = None
            to_close: list[SQLiteQueryStore] = []
            with self._lock:
                old_store = self._store
                self._store = new_store
                self._snapshot_generation = next_gen
                self._loaded_at = res.loaded_at
                self._last_refresh_status = "ok"
                self._last_refresh_error = None
                # Keep one previous generation retired briefly in case an in-flight query is finishing,
                # and close anything older immediately.
                if old_store is not None:
                    self._retired_stores.append(old_store)
                while len(self._retired_stores) > 1:
                    to_close.append(self._retired_stores.pop(0))

            for retired in to_close:
                retired.close()

            logger.info(
                "Hot-reloaded index snapshot (gen=%d, distros=%s)",
                next_gen,
                new_store.distros,
            )
            return True
        except Exception as exc:
            err_msg = str(exc) or repr(exc)
            logger.error("Background cache refresh rejected (serving last known-good snapshot): %s", err_msg)
            with self._lock:
                self._last_refresh_status = "error"
                self._last_refresh_error = err_msg
            return False

    def get_store(self) -> SQLiteQueryStore:
        with self._lock:
            store = self._store
        if store is None:
            raise RuntimeError("No index snapshot is loaded yet")
        return store

    def readyz_payload(self) -> tuple[int, dict[str, Any]]:
        with self._lock:
            ready = self._store is not None and self._snapshot_generation >= 1
            distros = list(self._store.distros) if self._store is not None else []
            payload = {
                "status": "ready" if ready else "not_ready",
                "distros": distros,
                "snapshot_generation": self._snapshot_generation,
                "loaded_at": self._loaded_at,
                "last_refresh_status": self._last_refresh_status,
                "last_refresh_error": self._last_refresh_error,
            }
            return (200 if ready else 503), payload

    async def start_background_refresh(self) -> None:
        if self.config.refresh_interval <= 0 or not self.has_refresh_source():
            return
        self._stop_event = asyncio.Event()
        self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def stop_background_refresh(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass
            self._refresh_task = None

    async def _refresh_loop(self) -> None:
        assert self._stop_event is not None
        interval = max(1, int(self.config.refresh_interval))
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=float(interval))
                break
            except asyncio.TimeoutError:
                pass
            await asyncio.to_thread(self.refresh_once)

    def close(self) -> None:
        with self._lock:
            stores = list(self._retired_stores)
            self._retired_stores.clear()
            if self._store is not None:
                stores.append(self._store)
                self._store = None
        for st in stores:
            st.close()
        if self._work_dir is not None:
            try:
                self._work_dir.cleanup()
            except OSError:
                pass
            self._work_dir = None
