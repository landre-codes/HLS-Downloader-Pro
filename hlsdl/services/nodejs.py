"""Node.js, npm e puppeteer-core para o fallback por navegador.

O Puppeteer é opcional: o app instala ``puppeteer-core`` em
``<tools_dir>/node/node_modules`` (sem exigir instalação global ou admin) e o
script de sondagem o encontra via ``NODE_PATH``. Pacotes globais já presentes
na máquina também são aceitos.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys

from .. import config
from .procutils import popen_kwargs

log = logging.getLogger("hlsdl")

_RESOLVE_JS = (
    "try{console.log(require.resolve('puppeteer-core/package.json'))}"
    "catch(e){process.exit(1)}"
)


def node_executable() -> str:
    """Caminho do ``node`` no PATH (string vazia se ausente)."""
    return shutil.which("node") or ""


def puppeteer_install_dir() -> str:
    """Pasta gerenciada pelo app para o pacote npm do Puppeteer."""
    return os.path.join(config.tools_dir(), "node")


def puppeteer_node_modules() -> str:
    return os.path.join(puppeteer_install_dir(), "node_modules")


def _global_node_modules() -> list[str]:
    paths: list[str] = []
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            paths.append(os.path.join(appdata, "npm", "node_modules"))
    elif sys.platform == "darwin":
        paths.extend((
            "/usr/local/lib/node_modules",
            "/opt/homebrew/lib/node_modules",
        ))
    else:
        paths.extend(("/usr/lib/node_modules", "/usr/local/lib/node_modules"))
    return paths


def node_search_path() -> list[str]:
    """Pastas de módulos Node procuradas pelo app (gerenciada + globais)."""
    paths = [puppeteer_node_modules(), *_global_node_modules()]
    return [path for path in paths if path]


def node_env() -> dict:
    """Ambiente do processo Node com ``NODE_PATH`` apontando para o pacote."""
    env = os.environ.copy()
    parts = node_search_path()
    existing = env.get("NODE_PATH", "")
    if existing:
        parts.append(existing)
    env["NODE_PATH"] = os.pathsep.join(parts)
    return env


def npm_cli_argv() -> list[str] | None:
    """Comando para executar o npm sem shell (``[node, npm-cli.js]``)."""
    node = node_executable()
    if not node:
        return None
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    candidates: list[str] = []
    if npm:
        real = os.path.realpath(npm)
        if real.lower().endswith((".js", ".cjs", ".mjs")):
            candidates.append(real)
        base = os.path.dirname(npm)
        for root in (base, os.path.dirname(base)):
            candidates.append(
                os.path.join(root, "node_modules", "npm", "bin", "npm-cli.js")
            )
            candidates.append(
                os.path.join(
                    root, "lib", "node_modules", "npm", "bin", "npm-cli.js"
                )
            )
    node_dir = os.path.dirname(node)
    candidates.extend((
        os.path.join(node_dir, "node_modules", "npm", "bin", "npm-cli.js"),
        os.path.join(
            node_dir, "..", "lib", "node_modules", "npm", "bin", "npm-cli.js"
        ),
    ))
    seen: set[str] = set()
    for cand in candidates:
        key = os.path.normcase(os.path.abspath(cand))
        if key in seen:
            continue
        seen.add(key)
        if os.path.isfile(cand):
            return [node, os.path.abspath(cand)]
    return None


def _read_version(pkg_path: str) -> str:
    try:
        with open(pkg_path, encoding="utf-8") as handle:
            data = json.load(handle)
        return str(data.get("version") or "")
    except Exception:
        return ""


def puppeteer_resolve() -> tuple[str, str]:
    """Retorna ``(package.json, versão)`` do ``puppeteer-core`` ou ``("", "")``."""
    for base in node_search_path():
        pkg = os.path.join(base, "puppeteer-core", "package.json")
        if os.path.isfile(pkg):
            return pkg, _read_version(pkg)
    node = node_executable()
    if not node:
        return "", ""
    try:
        result = subprocess.run(
            [node, "-e", _RESOLVE_JS],
            capture_output=True,
            text=True,
            timeout=8,
            encoding="utf-8",
            errors="replace",
            env=node_env(),
            **popen_kwargs(),
        )
    except Exception:
        return "", ""
    if result.returncode != 0:
        return "", ""
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    if not lines:
        return "", ""
    pkg = lines[0]
    if os.path.isfile(pkg):
        return pkg, _read_version(pkg)
    return "", ""
