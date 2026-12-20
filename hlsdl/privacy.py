"""Limpeza de dados locais (privacidade).

Cada função é idempotente e tolerante a arquivos ausentes; erros de remoção
(ex.: arquivo em uso) voltam em uma lista para o chamador avisar o usuário.
"""

from __future__ import annotations

import glob
import logging
import os
import shutil
from dataclasses import dataclass, field

from .integrity import cleanup_sidecars


@dataclass
class ClearResult:
    logs: int = 0
    thumbnails: bool = False
    catalog: bool = False
    queue: bool = False
    sidecars: int = 0
    recovery: bool = False
    errors: list[str] = field(default_factory=list)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _truncate_handler(handler: logging.Handler) -> bool:
    acquired = False
    try:
        acquire = getattr(handler, "acquire", None)
        if callable(acquire):
            acquire()
            acquired = True
    except Exception:
        acquired = False
    try:
        stream = getattr(handler, "stream", None)
        if stream is None:
            return False
        handler.flush()
        stream.seek(0)
        stream.truncate(0)
        stream.flush()
        return True
    except Exception:
        return False
    finally:
        if acquired:
            try:
                handler.release()
            except Exception:
                pass


def clear_log_files(
    paths: list[str], crash_paths: list[str] | None = None
) -> tuple[int, list[str]]:
    """Trunca os logs ativos e remove rotações/backups; retorna (limpos, erros)."""
    targets: list[str] = []
    seen: set[str] = set()
    for path in paths:
        if not path:
            continue
        key = _norm(path)
        if key in seen:
            continue
        seen.add(key)
        targets.append(path)
    errors: list[str] = []
    cleared = 0
    handlers_by_path: dict[str, logging.Handler] = {}
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.FileHandler):
            base = getattr(handler, "baseFilename", "")
            if base:
                handlers_by_path[_norm(base)] = handler
    for path in targets:
        existed = os.path.exists(path)
        handler = handlers_by_path.get(_norm(path))
        ok = False
        if handler is not None:
            ok = _truncate_handler(handler)
        elif existed:
            try:
                with open(path, "w", encoding="utf-8"):
                    pass
                ok = True
            except OSError as exc:
                errors.append(f"{os.path.basename(path)}: {exc}")
        if ok or (existed and handler is None):
            cleared += 1
        for backup in glob.glob(path + ".*"):
            try:
                os.remove(backup)
                cleared += 1
            except OSError as exc:
                errors.append(f"{os.path.basename(backup)}: {exc}")
    for crash in crash_paths or []:
        if not crash or not os.path.exists(crash):
            continue
        try:
            with open(crash, "r+b") as handle:
                handle.truncate(0)
            cleared += 1
        except OSError:
            try:
                os.remove(crash)
                cleared += 1
            except OSError:
                pass
    return cleared, errors


def clear_thumbnails(folder: str) -> tuple[bool, list[str]]:
    if not folder or not os.path.exists(folder):
        return True, []
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        return False, [f"{os.path.basename(folder)}: {exc}"]
    return True, []


def clear_catalog(path: str) -> tuple[bool, list[str]]:
    errors: list[str] = []
    removed = False
    if not path:
        return False, []
    for suffix in ("", "-wal", "-shm", "-journal"):
        target = path + suffix
        if not os.path.exists(target):
            continue
        try:
            os.remove(target)
            removed = True
        except OSError as exc:
            errors.append(f"{os.path.basename(target)}: {exc}")
    return removed, errors


def clear_sidecars(directory: str) -> int:
    return cleanup_sidecars(directory)


__all__ = [
    "ClearResult",
    "clear_catalog",
    "clear_log_files",
    "clear_sidecars",
    "clear_thumbnails",
]
