"""Catálogo de motores de download suportados pela interface.

A lista acompanha os motores oferecidos por gerenciadores como o
Media Downloader (``yt-dlp``, ``yt-dlp-nightly``, ``yt-dlp-aria2c``,
``yt-dlp-ffmpeg``, ``gallery-dl``, ``you-get``, ``getsauce``,
``svtplay-dl``, ``aria2c``, ``wget`` e ``custom``).

Cada motor é descrito por um tipo de fluxo:

* ``ytdlp``  — yt-dlp (com canal nightly ou downloader externo opcional);
* ``cli``    — ferramenta de linha de comando que baixa para uma pasta
  temporária e tem o maior arquivo resultante movido para a saída;
* ``direct`` — baixador HTTP direto (aria2c/wget), sem suporte a HLS;
* ``custom`` — comando definido pelo usuário com placeholders.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from . import config


@dataclass(frozen=True)
class EngineSpec:
    key: str
    kind: str  # "ytdlp" | "cli" | "direct" | "custom"
    tool: str = ""          # chave da dependência em ``deps.SPECS``
    bins: tuple[str, ...] = ()
    module: str = ""        # módulo Python (dev) para ferramentas pip
    description_key: str = ""


ENGINES: tuple[EngineSpec, ...] = (
    EngineSpec(
        "yt-dlp", "ytdlp", tool="ytdlp", bins=("yt-dlp",), module="yt_dlp",
        description_key="engine_desc_ytdlp",
    ),
    EngineSpec(
        "yt-dlp-nightly", "ytdlp", tool="ytdlp", bins=("yt-dlp",),
        module="yt_dlp", description_key="engine_desc_ytdlp_nightly",
    ),
    EngineSpec(
        "yt-dlp-aria2c", "ytdlp", tool="aria2c", bins=("aria2c",),
        description_key="engine_desc_ytdlp_aria2c",
    ),
    EngineSpec(
        "yt-dlp-ffmpeg", "ytdlp", tool="ffmpeg", bins=("ffmpeg",),
        description_key="engine_desc_ytdlp_ffmpeg",
    ),
    EngineSpec(
        "gallery-dl", "cli", tool="gallery-dl", bins=("gallery-dl",),
        module="gallery_dl", description_key="engine_desc_gallery_dl",
    ),
    EngineSpec(
        "you-get", "cli", tool="you-get", bins=("you-get",),
        module="you_get", description_key="engine_desc_you_get",
    ),
    EngineSpec(
        "getsauce", "cli", tool="getsauce", bins=("get-sauce", "getsauce"),
        description_key="engine_desc_getsauce",
    ),
    EngineSpec(
        "svtplay-dl", "cli", tool="svtplay-dl", bins=("svtplay-dl",),
        module="svtplay_dl", description_key="engine_desc_svtplay_dl",
    ),
    EngineSpec(
        "aria2c", "direct", tool="aria2c", bins=("aria2c",),
        description_key="engine_desc_aria2c",
    ),
    EngineSpec(
        "wget", "direct", tool="wget", bins=("wget",),
        description_key="engine_desc_wget",
    ),
    EngineSpec(
        "custom", "custom",
        description_key="engine_desc_custom",
    ),
)

ENGINE_KEYS: tuple[str, ...] = tuple(spec.key for spec in ENGINES)
DEFAULT_ENGINE = "yt-dlp"
_ENGINE_BY_KEY = {spec.key: spec for spec in ENGINES}


def get_engine(key: str | None) -> EngineSpec:
    """Devolve a especificação do motor; desconhecidos caem em yt-dlp."""
    return _ENGINE_BY_KEY.get(str(key or "").strip(), _ENGINE_BY_KEY[DEFAULT_ENGINE])


def find_tool_binary(bins: tuple[str, ...] | list[str]) -> str:
    """Localiza um executável no PATH, pastas conhecidas ou Scripts do Python.

    O último caso cobre ferramentas instaladas por pip no ambiente de
    desenvolvimento (``.venv/Scripts``), cuja pasta nem sempre está no PATH
    quando o processo é iniciado pelo executável do interpretador.
    """
    for name in bins:
        found = config.find_binary(name)
        if found:
            return found
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    dirs = [exe_dir]
    if os.name == "nt":
        dirs.insert(0, os.path.join(exe_dir, "Scripts"))
    for name in bins:
        for base in dirs:
            for exe in (name, name + ".exe"):
                candidate = os.path.join(base, exe)
                if os.path.isfile(candidate):
                    return candidate
    return ""


def tool_argv(spec: EngineSpec) -> list[str] | None:
    """Comando base para executar a ferramenta externa de um motor."""
    if not spec.tool:
        return None
    binary = find_tool_binary(spec.bins)
    if binary:
        return [binary]
    if spec.module and not config.is_frozen():
        try:
            import importlib.util

            if importlib.util.find_spec(spec.module) is not None:
                return [sys.executable, "-m", spec.module]
        except (ImportError, ValueError, ModuleNotFoundError):
            return None
    return None


__all__ = [
    "DEFAULT_ENGINE",
    "ENGINES",
    "ENGINE_KEYS",
    "EngineSpec",
    "find_tool_binary",
    "get_engine",
    "tool_argv",
]
