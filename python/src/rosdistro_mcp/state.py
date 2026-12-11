# Copyright 2026 Intrinsic Innovation LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Application state, immutable snapshot lifecycle, and atomic hot-reload controller."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

from rosdistro_mcp.config import PREBUILT_FORMAT_VERSION, ServerConfig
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
        self._booted_from_data_dir_cache: bool = False
        self._data_dir_prebuilt_dir: Path | None = None

    def _ensure_work_dir(self) -> Path:
        if self._work_dir is None:
            self._work_dir = tempfile.TemporaryDirectory(prefix="rosdistro_mcp_")
        return Path(self._work_dir.name)

    def _ensure_validator(self) -> SchemaValidator:
        if self._validator is None:
            self._validator = SchemaValidator(self.config.schema_path)
        return self._validator

    def _ensure_loader(self) -> CacheSourceLoader:
        validator = self._ensure_validator()
        if self._loader is None:
            self._loader = CacheSourceLoader(self.config, validator)
        return self._loader

    def _resolve_data_dir_prebuilt(self) -> Path | None:
        if self.config.prebuilt_path is not None or self.config.data_dir is None:
            return None
        if self._data_dir_prebuilt_dir is None:
            validator = self._ensure_validator()
            fp = self.config.source_fingerprint(validator.schema_sha256)
            self._data_dir_prebuilt_dir = self.config.data_dir / "prebuilt" / fp
        return self._data_dir_prebuilt_dir

    def _try_load_data_dir_prebuilt(self, target_dir: Path) -> SQLiteQueryStore | None:
        manifest_path = target_dir / "manifest.json"
        db_path = target_dir / "index.db"
        if not manifest_path.is_file() or not db_path.is_file():
            return None
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            validator = self._ensure_validator()
            if (
                manifest.get("format_version") != PREBUILT_FORMAT_VERSION
                or manifest.get("schema_sha256") != validator.schema_sha256
            ):
                return None
            return SQLiteQueryStore(db_path, owned_file=False)
        except Exception as exc:
            logger.warning(
                "Discarding unreadable cached prebuilt snapshot at %s: %s",
                target_dir,
                exc,
            )
            return None

    def _persist_data_dir_prebuilt(
        self, target_dir: Path, distros: list[Any], loaded_at: str
    ) -> Path | None:
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            tmp_db = target_dir / f".index.{os.getpid()}.tmp.db"
            final_db = target_dir / "index.db"
            compile_sqlite_index(distros, tmp_db, built_at=loaded_at)
            os.replace(tmp_db, final_db)

            validator = self._ensure_validator()
            manifest = {
                "format_version": PREBUILT_FORMAT_VERSION,
                "schema_sha256": validator.schema_sha256,
                "loaded_at": loaded_at,
                "distros": [d.name for d in distros],
            }
            tmp_manifest = target_dir / f".manifest.{os.getpid()}.tmp.json"
            tmp_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            os.replace(tmp_manifest, target_dir / "manifest.json")
            return final_db
        except Exception as exc:
            logger.warning(
                "Failed to persist data-dir prebuilt snapshot at %s: %s",
                target_dir,
                exc,
            )
            return None

    def has_refresh_source(self) -> bool:
        return self.config.cache_dir is not None or self.config.effective_index_url is not None

    def load_initial(self) -> None:
        """Fail-fast initial load from --prebuilt-path, --data-dir cache, or configured cache sources."""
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

        data_prebuilt_dir = self._resolve_data_dir_prebuilt()
        if data_prebuilt_dir is not None:
            cached_store = self._try_load_data_dir_prebuilt(data_prebuilt_dir)
            if cached_store is not None:
                loaded_at = cached_store.built_at or utc_now_iso()
                with self._lock:
                    self._store = cached_store
                    self._snapshot_generation = 1
                    self._loaded_at = loaded_at
                    self._last_refresh_status = "ok"
                    self._last_refresh_error = None
                    self._booted_from_data_dir_cache = True
                logger.info(
                    "Booted from persistent data-dir prebuilt index %s (distros=%s)",
                    cached_store.db_path,
                    cached_store.distros,
                )
                return

        loader = self._ensure_loader()
        res = loader.load_all(force=True)
        work_dir = self._ensure_work_dir()
        db_path = work_dir / "index.1.db"
        compile_sqlite_index(res.distros, db_path, built_at=res.loaded_at)
        store = SQLiteQueryStore(db_path, owned_file=True)

        if data_prebuilt_dir is not None:
            self._persist_data_dir_prebuilt(data_prebuilt_dir, res.distros, res.loaded_at)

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
                if old_store is not None:
                    self._retired_stores.append(old_store)
                while len(self._retired_stores) > 1:
                    to_close.append(self._retired_stores.pop(0))

            for retired in to_close:
                retired.close()

            data_prebuilt_dir = self._resolve_data_dir_prebuilt()
            if data_prebuilt_dir is not None:
                self._persist_data_dir_prebuilt(data_prebuilt_dir, res.distros, res.loaded_at)

            logger.info(
                "Hot-reloaded index snapshot (gen=%d, distros=%s)",
                next_gen,
                new_store.distros,
            )
            return True
        except Exception as exc:
            err_msg = str(exc) or repr(exc)
            logger.error(
                "Background cache refresh rejected (serving last known-good snapshot): %s", err_msg
            )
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
        if self._booted_from_data_dir_cache:
            initial_delay = min(5, interval)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=float(initial_delay))
                return
            except asyncio.TimeoutError:
                pass
            await asyncio.to_thread(self.refresh_once)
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
