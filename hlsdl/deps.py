"""Gerenciador de dependências externas.

Detecta, instala e atualiza as ferramentas de que o app precisa, **sem exigir
conhecimento de Python** do usuário:

* ``yt-dlp`` — baixado da release oficial (binário autônomo) para uma pasta do
  usuário e colocado no PATH. Em ambiente de desenvolvimento, pode ser
  atualizado via pip.
* ``ffmpeg``/``ffprobe`` — instalado pelo gerenciador de pacotes do sistema
  quando disponível; caso contrário, baixado como build estático.
* ``requests`` e ``beautifulsoup4`` — opcionais em runtime; em build empacotado
  já vêm embutidos e, em ambiente de desenvolvimento, são dependências pip do
  projeto (podem ser atualizadas por aqui).
* ``PySide6`` — embutido no build empacotado.

A instalação **sempre exige confirmação do usuário** e roda em thread separada,
com a saída transmitida para a interface.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from . import config
from .engines import find_tool_binary
from .services.nodejs import (
    node_executable,
    npm_cli_argv,
    puppeteer_install_dir,
    puppeteer_resolve,
)
from .services.procutils import popen_kwargs, spawn_kwargs, terminate_tree, wait_or_kill

log = logging.getLogger("hlsdl")

USER_AGENT = "HLS-Downloader-Pro"

YTDLP_RELEASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
# Canais de release do yt-dlp (variantes oferecidas na interface).
YTDLP_CHANNELS = {
    "stable": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/",
    "nightly": "https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest/download/",
    "master": "https://github.com/yt-dlp/yt-dlp-master-builds/releases/latest/download/",
}
YTDLP_VARIANTS = tuple(YTDLP_CHANNELS)
FFMPEG_WIN_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_LINUX_TAR = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"
# O endpoint antigo /getrelease/... foi removido (410). A API de info
# devolve a URL atual do ZIP de release para ffmpeg/ffprobe.
FFMPEG_MAC_INFO = "https://evermeet.cx/ffmpeg/info/{name}/release"

# Sidecars publicados pelos fornecedores. O yt-dlp publica SHA-256 de todos
# os assets; o Gyan publica um SHA-256 único do ZIP e o johnvansickle publica
# apenas MD5 (o SHA-256 não existe para esse build Linux).
YTDLP_CHECKSUMS = "SHA2-256SUMS"
FFMPEG_WIN_SHA256 = FFMPEG_WIN_ZIP + ".sha256"
FFMPEG_LINUX_MD5 = FFMPEG_LINUX_TAR + ".md5"
# evermeet.cx publica assinatura GPG e tamanho, mas não um SHA-256 estável por
# nome. Pins explícitos podem ser adicionados aqui quando a release for
# verificada manualmente; sem pin, o download estático no macOS é considerado
# não autenticado e só roda com consentimento explícito.
FFMPEG_MAC_SHA256: dict[str, str] = {}
_FFMPEG_MAC_UNVERIFIED_ENV = "HLSDL_ALLOW_UNVERIFIED_FFMPEG"

# get-sauce (Go) publica binários por plataforma e um checksums.txt SHA-256.
GETSAUCE_RELEASES_API = (
    "https://api.github.com/repos/gan-of-culture/get-sauce/releases/latest"
)
GETSAUCE_ASSET_SUFFIXES = {
    ("windows", "amd64"): "Windows_x86_64.zip",
    ("windows", "arm64"): "Windows_arm64.zip",
    ("windows", "386"): "Windows_i386.zip",
    ("linux", "amd64"): "Linux_x86_64.tar.gz",
    ("linux", "arm64"): "Linux_arm64.tar.gz",
    ("linux", "386"): "Linux_i386.tar.gz",
    ("darwin", "amd64"): "Darwin_x86_64.tar.gz",
    ("darwin", "arm64"): "Darwin_arm64.tar.gz",
}

_HEX_DIGEST = re.compile(r"^[0-9a-fA-F]{32,128}$")
_HASH_CHUNK = 1024 * 1024


def _checksum_tr(
    translator: Callable[..., str] | None, key: str, **kw
) -> str:
    if translator is not None:
        return translator(key, **kw)
    from .i18n import tr

    return tr("pt", key, **kw)


def _hash_file(path: str, algorithm: str) -> str:
    """Calcula o digest hexadecimal de um arquivo em blocos."""
    digest = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_checksum(
    text: str,
    asset: str | None = None,
    translator: Callable[..., str] | None = None,
) -> str:
    """Extrai um digest de um sidecar de checksum.

    Aceita os formatos publicados pelos fornecedores:

    * ``<hash>  <arquivo>`` (yt-dlp, johnvansickle);
    * ``<hash> *<arquivo>`` (GNU md5sum);
    * ``SHA256 (<arquivo>) = <hash>`` (OpenSSL);
    * hash puro em uma linha (Gyan).

    ``asset`` restringe a busca ao nome exato do arquivo. Levanta
    :class:`ValueError` quando o digest está ausente, é ambíguo ou não tem
    tamanho compatível com o algoritmo.
    """
    hashes: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = [t for t in re.split(r"[\s()=*]+", line) if t]
        line_hashes = [t.lower() for t in tokens if _HEX_DIGEST.match(t)]
        if not line_hashes:
            continue
        if asset is not None and not any(
            t.lstrip("*").lower() == asset.lower() for t in tokens
        ):
            continue
        hashes.extend(line_hashes)

    unique = sorted(set(hashes))
    if not unique:
        if asset:
            raise ValueError(
                _checksum_tr(translator, "dep_log_checksum_missing", asset=asset)
            )
        raise ValueError(
            _checksum_tr(translator, "dep_log_checksum_missing_plain")
        )
    if len(unique) > 1:
        raise ValueError(
            _checksum_tr(translator, "dep_log_checksum_ambiguous")
        )
    return unique[0]


def verify_checksum(
    path: str,
    expected: str,
    algorithm: str = "sha256",
    translator: Callable[..., str] | None = None,
) -> bool:
    """Confere o digest de ``path``; levanta ``ValueError`` se não conferir."""
    expected = (expected or "").strip().lower()
    try:
        digest_size = hashlib.new(algorithm).digest_size
    except ValueError as exc:
        raise ValueError(
            _checksum_tr(
                translator, "dep_log_checksum_unknown_algorithm",
                algorithm=algorithm,
            )
        ) from exc
    if len(expected) != digest_size * 2 or not _HEX_DIGEST.match(expected):
        raise ValueError(
            _checksum_tr(
                translator, "dep_log_checksum_invalid",
                algorithm=algorithm.upper(),
            )
        )
    actual = _hash_file(path, algorithm)
    if not hmac.compare_digest(actual, expected):
        raise ValueError(
            _checksum_tr(
                translator,
                "dep_log_checksum_mismatch",
                algorithm=algorithm.upper(),
                expected=expected[:12],
                actual=actual[:12],
            )
        )
    return True


@dataclass
class ToolSpec:
    key: str
    name: str
    kind: str  # "ytdlp" | "binary" | "pip" | "cli" | "getsauce"
    module: str | None = None
    dist: str | None = None
    bins: tuple = ()
    required: bool = False
    description: str = ""


SPECS: list[ToolSpec] = [
    ToolSpec("ytdlp", "yt-dlp", "ytdlp", module="yt_dlp", dist="yt-dlp", bins=("yt-dlp",),
             required=True, description="Motor principal de download"),
    ToolSpec("ffmpeg", "ffmpeg", "binary", bins=("ffmpeg", "ffprobe"), required=True,
             description="Merge de vídeo+áudio, fallback HLS e miniaturas"),
    ToolSpec("aria2c", "aria2c", "binary", bins=("aria2c",), required=False,
             description="Downloader externo (yt-dlp-aria2c e motor aria2c)"),
    ToolSpec("wget", "wget", "binary", bins=("wget",), required=False,
             description="Downloader HTTP direto (motor wget)"),
    ToolSpec("gallery-dl", "gallery-dl", "cli", module="gallery_dl", dist="gallery-dl",
             bins=("gallery-dl",), required=False,
             description="Motor alternativo para galerias e mídia embutida"),
    ToolSpec("you-get", "you-get", "cli", module="you_get", dist="you-get",
             bins=("you-get",), required=False,
             description="Motor alternativo para sites de vídeo"),
    ToolSpec("getsauce", "get-sauce", "getsauce", bins=("get-sauce", "getsauce"),
             required=False, description="Motor alternativo para sites específicos"),
    ToolSpec("svtplay-dl", "svtplay-dl", "cli", module="svtplay_dl", dist="svtplay-dl",
             bins=("svtplay-dl",), required=False,
             description="Motor alternativo para emissoras e streaming"),
    ToolSpec("playwright", "playwright", "pip", module="playwright", dist="playwright",
             required=False,
             description="Fallback por navegador (Playwright; usa navegador do sistema)"),
    ToolSpec("puppeteer", "puppeteer-core", "puppeteer", required=False,
             description="Fallback por navegador via Node.js/Puppeteer (requer Node.js/npm)"),
    ToolSpec("requests", "requests", "pip", module="requests", dist="requests", required=False,
             description="Raspagem do HTML (fallback)"),
    ToolSpec("bs4", "beautifulsoup4", "pip", module="bs4", dist="beautifulsoup4", required=False,
             description="Parsing do HTML (fallback)"),
    ToolSpec("pyside6", "PySide6", "pip", module="PySide6", dist="PySide6", required=True,
             description="Interface gráfica (Qt 6)"),
]


@dataclass
class ToolStatus:
    key: str
    name: str
    kind: str
    description: str
    required: bool
    found: bool = False
    version: str = ""
    path: str = ""
    strategy: str = "none"      # download | package | pip | bundled | none
    installable: bool = False
    updateable: bool = False

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "kind": self.kind,
            "description": self.description,
            "required": self.required,
            "found": self.found,
            "version": self.version,
            "path": self.path,
            "strategy": self.strategy,
            "installable": self.installable,
            "updateable": self.updateable,
        }


# ---------------------------------------------------------------------------
# Detecção
# ---------------------------------------------------------------------------
def _module_found(name: str | None) -> bool:
    if not name:
        return False
    try:
        import importlib.util

        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


def _pip_available() -> bool:
    if config.is_frozen():
        return False
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "--version"],
            capture_output=True, timeout=20, **popen_kwargs(),
        )
        return True
    except Exception:
        return False


def _module_version(dist: str) -> str:
    try:
        from importlib.metadata import version

        return version(dist)
    except Exception:
        return ""


def _binary_path(spec: ToolSpec) -> str:
    for name in spec.bins:
        found = config.find_binary(name)
        if found:
            return found
    return ""


_BINARY_VERSION_CACHE: dict[tuple, str] = {}


def _binary_version(spec: ToolSpec, path: str) -> str:
    if not path:
        return ""
    cache_key = None
    try:
        stat = os.stat(path)
        cache_key = (spec.key, path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        cache_key = None
    if cache_key is not None and cache_key in _BINARY_VERSION_CACHE:
        return _BINARY_VERSION_CACHE[cache_key]
    version = ""
    try:
        if spec.key == "ffmpeg":
            out = subprocess.run(
                [path, "-version"], capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace", **popen_kwargs(),
            )
            lines = (out.stdout or "").splitlines()
            if lines:
                version = lines[0].replace("ffmpeg version ", "").split(" ")[0]
        elif spec.key == "getsauce":
            out = subprocess.run(
                [path, "-v"], capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace", **popen_kwargs(),
            )
            text = (out.stdout or "") + (out.stderr or "")
            for line in text.splitlines():
                cleaned = line.strip()
                if cleaned:
                    version = cleaned[:60]
                    break
        else:
            out = subprocess.run(
                [path, "--version"], capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace", **popen_kwargs(),
            )
            version = (out.stdout or "").splitlines()[0].strip()
    except Exception:
        return ""
    if cache_key is not None and version:
        _BINARY_VERSION_CACHE[cache_key] = version
    return version


def _ffmpeg_package_command() -> list[str] | None:
    """Comando do gerenciador de pacotes para instalar o ffmpeg (ou None)."""
    if os.name == "nt":
        if shutil.which("winget"):
            return ["winget", "install", "--id", "Gyan.FFmpeg", "-e", "--force",
                    "--accept-source-agreements", "--accept-package-agreements"]
        if shutil.which("choco"):
            return ["choco", "install", "ffmpeg", "-y"]
        if shutil.which("scoop"):
            return ["scoop", "install", "ffmpeg"]
        return None
    if sys.platform == "darwin":
        if shutil.which("brew"):
            return ["brew", "install", "ffmpeg"]
        return None
    prefix = ["pkexec"] if shutil.which("pkexec") else (["sudo"] if shutil.which("sudo") else [])
    if shutil.which("apt-get"):
        return prefix + ["apt-get", "install", "-y", "ffmpeg"]
    if shutil.which("dnf"):
        return prefix + ["dnf", "install", "-y", "ffmpeg"]
    if shutil.which("pacman"):
        return prefix + ["pacman", "-S", "--noconfirm", "ffmpeg"]
    return None


def _can_download_ffmpeg() -> bool:
    return os.name == "nt" or sys.platform in ("linux", "darwin")


def _getsauce_platform_key() -> tuple[str, str]:
    """Plataforma/arquitetura no vocabulário dos assets do get-sauce."""
    if os.name == "nt":
        system = "windows"
    elif sys.platform == "darwin":
        system = "darwin"
    else:
        system = "linux"
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64", "x64"):
        arch = "amd64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    elif machine in ("i386", "i686", "x86"):
        arch = "386"
    else:
        arch = machine
    return system, arch


def _package_commands_for(spec: ToolSpec) -> list[list[str]]:
    """Comandos candidatos do gerenciador de pacotes para ferramentas binárias."""
    key = spec.key
    if key == "ffmpeg":
        cmd = _ffmpeg_package_command()
        return [cmd] if cmd else []
    if key not in ("aria2c", "wget"):
        return []
    package = "aria2" if key == "aria2c" else "wget"
    commands: list[list[str]] = []
    if os.name == "nt":
        if shutil.which("winget"):
            winget_id = "aria2.aria2" if key == "aria2c" else "GNU.Wget"
            commands.append([
                "winget", "install", "--id", winget_id, "-e", "--force",
                "--accept-source-agreements", "--accept-package-agreements",
            ])
        if shutil.which("choco"):
            commands.append(["choco", "install", package, "-y"])
        if shutil.which("scoop"):
            commands.append(["scoop", "install", package])
        return commands
    if sys.platform == "darwin":
        if shutil.which("brew"):
            commands.append(["brew", "install", package])
        return commands
    prefix = ["pkexec"] if shutil.which("pkexec") else (
        ["sudo"] if shutil.which("sudo") else []
    )
    if shutil.which("apt-get"):
        commands.append(prefix + ["apt-get", "install", "-y", package])
    if shutil.which("dnf"):
        commands.append(prefix + ["dnf", "install", "-y", package])
    if shutil.which("pacman"):
        commands.append(prefix + ["pacman", "-S", "--noconfirm", package])
    return commands


def _strategy(spec: ToolSpec, variant: str = "stable") -> str:
    """Estratégia de instalação/atualização para uma ferramenta."""
    if spec.key == "ytdlp":
        # O canal "master" só existe como build do GitHub (não vai ao PyPI).
        if variant == "master":
            return "download"
        if not config.is_frozen() and _pip_available():
            return "pip"          # dev: mantém o pacote atualizado
        return "download"         # empacotado: binário autônomo
    if spec.key == "ffmpeg":
        if os.name == "nt":
            # Windows: prefere o build estático gerenciado pelo app. Evita o
            # falso "já instalado" do winget e o PATH que só atualiza após
            # reiniciar o programa.
            if _can_download_ffmpeg():
                return "download"
            return "package" if _ffmpeg_package_command() else "none"
        # Linux/macOS: o gerenciador de pacotes do sistema é o caminho natural.
        if _ffmpeg_package_command():
            return "package"
        return "download" if _can_download_ffmpeg() else "none"
    if spec.key == "getsauce":
        return "download" if _getsauce_platform_key() in GETSAUCE_ASSET_SUFFIXES else "none"
    if spec.key == "puppeteer":
        # puppeteer-core é JS puro (~5 MiB) instalado por usuário via npm;
        # requer Node.js/npm já presentes na máquina.
        if node_executable() and npm_cli_argv():
            return "npm"
        return "none"
    if spec.kind == "cli":
        # Ferramentas Python opcionais: instaláveis via pip em dev; em build
        # empacotado só são detectadas se o usuário já tiver o binário.
        if config.is_frozen():
            return "none"
        return "pip" if _pip_available() else "none"
    if spec.kind == "binary":
        # aria2c/wget: somente gerenciador de pacotes (sem download estático
        # sem checksum verificado).
        return "package" if _package_commands_for(spec) else "none"
    # outros pacotes pip (requests/bs4/pyside6)
    if config.is_frozen():
        return "bundled"
    return "pip" if _pip_available() else "none"


# ---------------------------------------------------------------------------
# Gerenciador
# ---------------------------------------------------------------------------
class DependencyManager(QObject):
    """Detecta e instala dependências, reportando por sinais Qt."""

    checked = Signal(list)
    installStarted = Signal(str)
    installOutput = Signal(str)
    installFinished = Signal(str, bool, str)  # key, ok, name

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._busy = False
        self._cancel = False
        self._proc = None
        self._thread: threading.Thread | None = None
        self._checking = False
        self._check_thread: threading.Thread | None = None
        self._closing = False
        self.variant = "stable"  # canal do yt-dlp: stable | nightly | master
        self._translator: Callable[..., str] | None = None

    def set_translator(self, translator: Callable[..., str]) -> None:
        """Define a tradução usada nas mensagens do terminal de dependências."""
        self._translator = translator

    def _tr(self, key: str, **kw) -> str:
        if self._translator is not None:
            return self._translator(key, **kw)
        from .i18n import tr

        return tr("pt", key, **kw)

    def set_variant(self, variant: str) -> None:
        """Troca o canal do yt-dlp sem re-detectar (não muda o que está instalado).

        Re-detectar aqui rodava ``--version`` de todas as ferramentas na
        thread da GUI e causava atraso perceptível ao trocar o canal.
        """
        if variant in YTDLP_VARIANTS and variant != self.variant:
            self.variant = variant

    def _ytdlp_base_url(self) -> str:
        return YTDLP_CHANNELS.get(self.variant, YTDLP_RELEASE)

    # ---------------------------------------------------------------- detecção
    def detect(self, spec: ToolSpec) -> ToolStatus:
        status = ToolStatus(
            key=spec.key, name=spec.name, kind=spec.kind,
            description=spec.description, required=spec.required,
        )
        if spec.kind == "pip":
            status.found = _module_found(spec.module or spec.dist)
            if status.found:
                status.version = _module_version(spec.dist or "")
        elif spec.kind == "ytdlp":
            # Disponível como binário autônomo OU como módulo Python (dev).
            binary = _binary_path(spec)
            module = _module_found(spec.module)
            status.found = bool(binary) or module
            if binary:
                status.path = binary
                status.version = _binary_version(spec, binary)
            elif module:
                status.version = _module_version(spec.dist or "")
        elif spec.key == "ffmpeg":
            # ffmpeg sozinho não basta para compressão/progresso: o ffprobe
            # é usado para validar saída e duração.
            ffmpeg = config.find_binary("ffmpeg")
            ffprobe = config.find_binary("ffprobe")
            status.found = bool(ffmpeg and ffprobe)
            status.path = ffmpeg or ffprobe or ""
            if ffmpeg:
                status.version = _binary_version(spec, ffmpeg)
        elif spec.kind == "cli":
            # Ferramenta Python opcional (gallery-dl, you-get, svtplay-dl):
            # pode estar instalada como script no ambiente Python ou no PATH.
            binary = find_tool_binary(spec.bins)
            module = _module_found(spec.module)
            status.found = bool(binary) or module
            if binary:
                status.path = binary
                status.version = _binary_version(spec, binary)
            elif module:
                status.version = _module_version(spec.dist or "")
        elif spec.kind == "getsauce":
            path = find_tool_binary(spec.bins)
            status.found = bool(path)
            status.path = path
            if path:
                status.version = _binary_version(spec, path)
        elif spec.kind == "puppeteer":
            node = node_executable()
            pkg, version = puppeteer_resolve()
            status.found = bool(node and pkg)
            status.path = pkg
            if status.found:
                status.version = version
        else:
            path = _binary_path(spec)
            status.found = bool(path)
            status.path = path
            if path:
                status.version = _binary_version(spec, path)
        strategy = _strategy(spec, self.variant)
        if spec.key == "pyside6" and not config.is_frozen():
            # Updating Qt/DLLs underneath the running GUI can corrupt the
            # process.  Treat the running toolkit as bundled; advanced users
            # can upgrade it with pip while the app is closed.
            status.strategy = "bundled"
            status.installable = False
            status.updateable = False
            return status
        status.strategy = strategy
        status.installable = strategy in ("download", "package", "pip", "npm")
        status.updateable = status.found and status.installable
        return status

    def _detect_all(self) -> list[dict]:
        return [self.detect(spec).to_dict() for spec in SPECS]

    def check_all(self) -> list[dict]:
        result = self._detect_all()
        self.checked.emit(result)
        return result

    def refresh(self) -> bool:
        """Re-executa ``check_all`` em segundo plano (sem travar a GUI)."""
        if self._checking or self._closing:
            return False
        self._checking = True
        self._check_thread = threading.Thread(
            target=self._run_check, name="hlsdl-deps-check", daemon=True
        )
        self._check_thread.start()
        return True

    def _run_check(self) -> None:
        try:
            result = self._detect_all()
            if not self._closing:
                self.checked.emit(result)
        except Exception:
            log.exception("falha ao re-detectar dependências")
        finally:
            self._checking = False
            self._check_thread = None

    def essentials_present(self) -> bool:
        return not self.missing_required()

    def missing_required(self) -> list[str]:
        return [s.name for s in SPECS if s.required and not self.detect(s).found]

    # -------------------------------------------------------------- instalação
    def _spec(self, key: str) -> ToolSpec | None:
        return next((s for s in SPECS if s.key == key), None)

    def install(self, key: str) -> bool:
        """Inicia a instalação/atualização de ``key``. Retorna False se ocupado."""
        if self._busy or self._cancel or self._closing:
            return False
        spec = self._spec(key)
        if spec is None:
            return False
        job = self._job_for(spec)
        if job is None:
            self.installFinished.emit(key, False, spec.name)
            return False
        self._busy = True
        self.installStarted.emit(key)
        self._thread = threading.Thread(
            target=self._run_job, args=(key, spec.name, job), daemon=True
        )
        self._thread.start()
        return True

    def _job_for(self, spec: ToolSpec):
        if spec.key == "pyside6" and not config.is_frozen():
            # Never replace the running Qt toolkit in-process.
            return None
        strategy = _strategy(spec, self.variant)
        if strategy == "npm":
            return self._install_puppeteer
        if strategy == "download":
            if spec.key == "ytdlp":
                return self._install_ytdlp
            if spec.key == "getsauce":
                return self._install_getsauce
            return self._install_ffmpeg
        if strategy == "pip":
            cmd = self._command_for(spec)
            if not cmd:
                return None
            return lambda: self._run_install(cmd)
        if strategy == "package":
            if spec.key == "ffmpeg":
                cmd = _ffmpeg_package_command()
                if not cmd:
                    return None
                return lambda: self._run_install(cmd)
            return lambda: self._install_package_chain(spec)
        return None

    def _command_for(self, spec: ToolSpec) -> list[str] | None:
        if spec.kind == "ytdlp":
            if not _pip_available():
                return None
            cmd = [sys.executable, "-m", "pip", "install", "--upgrade"]
            if self.variant == "nightly":
                cmd += ["--pre"]
            return cmd + ["yt-dlp"]
        if spec.kind in ("pip", "cli"):
            if not _pip_available():
                return None
            return [sys.executable, "-m", "pip", "install", "--upgrade", spec.dist or spec.name]
        if spec.key == "ffmpeg":
            return _ffmpeg_package_command()
        commands = _package_commands_for(spec)
        return commands[0] if commands else None

    def _install_package_chain(self, spec: ToolSpec) -> bool:
        """Tenta os gerenciadores de pacotes disponíveis em sequência."""
        for cmd in _package_commands_for(spec):
            if self._cancel:
                return False
            if self._run_install(cmd):
                return True
            if self._cancel:
                return False
            self.installOutput.emit(self._tr("dep_log_trying_next_package"))
        return False

    def _install_puppeteer(self) -> bool:
        """Instala ``puppeteer-core`` em ``<tools_dir>/node`` via npm local.

        Não requer administrador nem instalação global: o pacote fica na pasta
        de ferramentas do app e é encontrado pela sondagem via ``NODE_PATH``.
        Nenhum navegador é baixado (``puppeteer-core`` usa o navegador do SO).
        """
        argv = npm_cli_argv()
        if not argv:
            self.installOutput.emit(
                self._tr("dep_log_executable_missing", cmd="npm")
            )
            return False
        target = puppeteer_install_dir()
        os.makedirs(target, exist_ok=True)
        cmd = list(argv) + [
            "install", "--prefix", target, "--no-audit", "--no-fund",
            "--loglevel=error", "--save", "puppeteer-core",
        ]
        if not self._run_install(cmd):
            self.installOutput.emit(
                self._tr("dep_log_install_failed", name="puppeteer-core")
            )
            return False
        node_modules = os.path.join(target, "node_modules")
        self.installOutput.emit(
            self._tr("dep_log_installed", name="puppeteer-core", path=node_modules)
        )
        return True

    def _run_job(self, key: str, name: str, job) -> None:
        ok = False
        try:
            ok = bool(job())
        except Exception as exc:
            log.exception("falha instalando %s", name)
            self.installOutput.emit(self._tr("dep_log_error", err=exc))
        finally:
            self._busy = False
            if not self._closing:
                self.installFinished.emit(key, ok, name)
                self.check_all()
            self._thread = None

    def _run_install(self, cmd: list[str]) -> bool:
        log.info("instalando: %s", " ".join(cmd))
        self.installOutput.emit(f"$ {' '.join(cmd)}")
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                **spawn_kwargs(),
            )
            self._proc = proc
            assert proc.stdout is not None
            for line in proc.stdout:
                if self._cancel:
                    terminate_tree(proc)
                    break
                self.installOutput.emit(line.rstrip("\n"))
            rc = wait_or_kill(proc, timeout=10)
            if rc == 0:
                # A ferramenta pode ter sido instalada em pasta nova: reflete
                # no PATH e nas pastas conhecidas antes de re-detectar.
                config.ensure_tools_on_path()
            return rc == 0 and not self._cancel
        except FileNotFoundError:
            self.installOutput.emit(
                self._tr("dep_log_executable_missing", cmd=cmd[0])
            )
            return False
        finally:
            self._proc = None

    def cancel(self) -> None:
        """Encerra a instalação em andamento (chamado ao fechar o app)."""
        self._cancel = True
        terminate_tree(self._proc)

    def shutdown(self, timeout: float = 3.0) -> None:
        """Cancela e aguarda as threads auxiliares antes do teardown do Qt."""
        self._closing = True
        self.cancel()
        current = threading.current_thread()
        for attr in ("_thread", "_check_thread"):
            thread = getattr(self, attr)
            if thread is not None and thread.is_alive() and thread is not current:
                thread.join(timeout=max(0.0, timeout))
            setattr(self, attr, None)
        self._checking = False

    # -------------------------------------------------------------- download
    def _fetch_text(self, url: str, timeout: int = 30) -> str:
        """Baixa um sidecar de checksum (texto pequeno)."""
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def _verify_download(
        self,
        path: str,
        checksum_url: str,
        *,
        asset: str | None = None,
        algorithm: str = "sha256",
    ) -> None:
        """Verifica o arquivo baixado contra o sidecar oficial.

        A ausência do sidecar, um digest inválido ou uma divergência abortam a
        instalação. O chamador é responsável por remover o arquivo temporário.
        """
        self.installOutput.emit(
            self._tr(
                "dep_log_verifying",
                algorithm=algorithm.upper(),
                asset=os.path.basename(path),
            )
        )
        try:
            text = self._fetch_text(checksum_url)
            expected = parse_checksum(text, asset, self._tr)
            verify_checksum(path, expected, algorithm, self._tr)
        except ValueError as exc:
            raise RuntimeError(
                self._tr("dep_log_integrity_failed", err=exc)
            ) from exc
        self.installOutput.emit(
            self._tr("dep_log_checksum_ok", algorithm=algorithm.upper())
        )

    def _download(self, url: str, dest: str) -> None:
        self.installOutput.emit(self._tr("dep_log_downloading", url=url))
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as fh:
            total = resp.headers.get("Content-Length")
            total = int(total) if total else 0
            done = 0
            last_report = 0
            while True:
                if self._cancel:
                    raise RuntimeError(self._tr("dep_log_cancelled"))
                chunk = resp.read(262144)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if total and done - last_report >= 5 * 1024 * 1024:
                    last_report = done
                    self.installOutput.emit(f"... {done * 100 // total}%")

    def _make_executable(self, path: str) -> None:
        if os.name != "nt":
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def _install_ytdlp(self) -> bool:
        name = "yt-dlp.exe" if os.name == "nt" else "yt-dlp"
        if sys.platform == "darwin":
            asset = "yt-dlp_macos"
        elif os.name == "nt":
            asset = "yt-dlp.exe"
        else:
            asset = "yt-dlp"
        target = os.path.join(config.tools_dir(), name)
        tmp = target + ".download"
        base_url = self._ytdlp_base_url()
        try:
            self._download(base_url + asset, tmp)
            self._verify_download(
                tmp, base_url + YTDLP_CHECKSUMS, asset=asset, algorithm="sha256"
            )
            os.replace(tmp, target)
        except Exception:
            # Nunca deixe um binário não verificado no caminho definitivo nem
            # um .download parcial para uma próxima execução.
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        self._make_executable(target)
        ok = os.path.isfile(target) and os.path.getsize(target) > 0
        self.installOutput.emit(
            self._tr("dep_log_installed", name="yt-dlp", path=target)
            if ok
            else self._tr("dep_log_install_failed", name="yt-dlp")
        )
        if ok:
            config.ensure_tools_on_path()
        return ok

    def _fetch_json(self, url: str, timeout: int = 30) -> dict:
        """Baixa um JSON pequeno (ex.: metadados de release do GitHub)."""
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _install_getsauce(self) -> bool:
        """Baixa o get-sauce da release oficial e verifica o SHA-256."""
        suffix = GETSAUCE_ASSET_SUFFIXES.get(_getsauce_platform_key())
        if not suffix:
            raise RuntimeError(self._tr("dep_log_no_asset", name="get-sauce"))
        release = self._fetch_json(GETSAUCE_RELEASES_API)
        assets = release.get("assets") or []
        asset = next(
            (a for a in assets if str(a.get("name") or "").endswith(suffix)), None
        )
        checksums = next(
            (a for a in assets if str(a.get("name") or "") == "checksums.txt"), None
        )
        if not asset or not checksums:
            raise RuntimeError(self._tr("dep_log_no_asset", name="get-sauce"))
        asset_name = str(asset.get("name") or "")
        asset_url = str(asset.get("browser_download_url") or "")
        checksums_url = str(checksums.get("browser_download_url") or "")
        if not asset_url or not checksums_url:
            raise RuntimeError(self._tr("dep_log_url_missing", name="get-sauce"))
        target_dir = config.tools_dir()
        os.makedirs(target_dir, exist_ok=True)
        tmp_dir = tempfile.mkdtemp(prefix="hlsdl-getsauce-")
        exe_name = "get-sauce.exe" if os.name == "nt" else "get-sauce"
        try:
            archive = os.path.join(tmp_dir, asset_name)
            self._download(asset_url, archive)
            self._verify_download(
                archive, checksums_url, asset=asset_name, algorithm="sha256"
            )
            found = self._extract_members(
                archive, {exe_name, "get-sauce", "get-sauce.exe"}, target_dir
            )
            if exe_name not in found:
                alt = next(
                    (n for n in ("get-sauce.exe", "get-sauce") if n in found), ""
                )
                if alt:
                    os.replace(
                        os.path.join(target_dir, alt),
                        os.path.join(target_dir, exe_name),
                    )
                    found.add(exe_name)
            target = os.path.join(target_dir, exe_name)
            ok = exe_name in found and os.path.isfile(target) and os.path.getsize(target) > 0
            self.installOutput.emit(
                self._tr("dep_log_installed", name="get-sauce", path=target)
                if ok
                else self._tr("dep_log_install_failed", name="get-sauce")
            )
            if ok:
                config.ensure_tools_on_path()
            return ok
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _extract_members(self, archive: str, wanted: set, target_dir: str) -> set:
        found: set = set()
        os.makedirs(target_dir, exist_ok=True)

        def install_member(src, base: str) -> None:
            """Write to a unique temp file and atomically replace the target.

            Extracting directly over a running ``ffmpeg.exe`` can truncate a
            working binary if the copy or the process is interrupted.  The old
            binary stays intact until the new one is completely written.
            """
            out = os.path.join(target_dir, base)
            temp = f"{out}.download.{os.getpid()}.{time.time_ns()}"
            try:
                with open(temp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                self._make_executable(temp)
                os.replace(temp, out)
                found.add(base)
            finally:
                try:
                    if os.path.exists(temp):
                        os.remove(temp)
                except OSError:
                    pass

        def extract_tar(tf) -> None:
            for member in tf.getmembers():
                base = os.path.basename(member.name)
                if member.isfile() and base in wanted:
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src:
                        install_member(src, base)

        if archive.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    base = os.path.basename(info.filename)
                    if base in wanted:
                        with zf.open(info) as src:
                            install_member(src, base)
        elif archive.endswith((".tar.gz", ".tgz")):
            with tarfile.open(archive, "r:gz") as tf:
                extract_tar(tf)
        else:
            with tarfile.open(archive, "r:xz") as tf:
                extract_tar(tf)
        return found

    @staticmethod
    def _mac_ffmpeg_zip(name: str) -> dict:
        """Metadados do ZIP atual do evermeet.cx (URL e tamanho)."""
        req = urllib.request.Request(
            FFMPEG_MAC_INFO.format(name=name),
            headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("download") or {}).get("zip", {}) or {}

    @staticmethod
    def _mac_ffmpeg_url(name: str) -> str:
        """URL atual do ZIP de release no evermeet.cx (endpoint antigo: 410)."""
        url = str(DependencyManager._mac_ffmpeg_zip(name).get("url") or "")
        if not url:
            raise RuntimeError(f"URL de download ausente para {name}")
        return url

    def _install_ffmpeg(self) -> bool:
        """Tenta o download estático e, se falhar, o gerenciador de pacotes."""
        try:
            if self._install_ffmpeg_download():
                return True
            self.installOutput.emit(self._tr("dep_log_trying_package"))
        except Exception as exc:
            log.warning("download estático do ffmpeg falhou: %s", exc)
            self.installOutput.emit(
                self._tr("dep_log_static_failed", err=exc)
            )

        cmd = _ffmpeg_package_command()
        if not cmd:
            return False
        self.installOutput.emit(f"$ {' '.join(cmd)}")
        return self._run_install(cmd)

    def _install_ffmpeg_download(self) -> bool:
        if sys.platform in ("linux", "darwin"):
            self.installOutput.emit(
                self._tr("dep_log_prefer_package_manager")
            )
        target_dir = config.tools_dir()
        tmp_dir = tempfile.mkdtemp(prefix="hlsdl-ffmpeg-")
        try:
            if os.name == "nt":
                archive = os.path.join(tmp_dir, "ffmpeg.zip")
                self._download(FFMPEG_WIN_ZIP, archive)
                self._verify_download(
                    archive, FFMPEG_WIN_SHA256, algorithm="sha256"
                )
                found = self._extract_members(archive, {"ffmpeg.exe", "ffprobe.exe"}, target_dir)
                needed = "ffmpeg.exe"
            elif sys.platform == "darwin":
                found = set()
                for name in ("ffmpeg", "ffprobe"):
                    info = self._mac_ffmpeg_zip(name)
                    url = str(info.get("url") or "")
                    if not url:
                        raise RuntimeError(
                            self._tr("dep_log_url_missing", name=name)
                        )
                    archive = os.path.join(tmp_dir, f"{name}.zip")
                    self._download(url, archive)
                    # O evermeet não publica SHA-256 estável. Um pin explícito
                    # (FFMPEG_MAC_SHA256) autentica a release; sem pin, exigimos
                    # consentimento explícito e nunca tratamos tamanho como
                    # garantia de integridade.
                    expected_hash = FFMPEG_MAC_SHA256.get(name, "")
                    if expected_hash:
                        verify_checksum(
                            archive, expected_hash, "sha256", self._tr
                        )
                        self.installOutput.emit(
                            self._tr("dep_log_mac_pin", name=name)
                        )
                    else:
                        allow_unverified = os.environ.get(
                            _FFMPEG_MAC_UNVERIFIED_ENV, ""
                        ).strip().lower() in ("1", "true", "yes")
                        if not allow_unverified:
                            raise RuntimeError(
                                self._tr(
                                    "dep_log_mac_no_hash",
                                    env=_FFMPEG_MAC_UNVERIFIED_ENV,
                                )
                            )
                        digest = _hash_file(archive, "sha256")
                        self.installOutput.emit(
                            self._tr("dep_log_mac_warning", digest=digest)
                        )
                    expected_size = int(info.get("size") or 0)
                    if expected_size <= 0:
                        raise RuntimeError(
                            self._tr("dep_log_size_missing", name=name)
                        )
                    if os.path.getsize(archive) != expected_size:
                        raise RuntimeError(
                            self._tr("dep_log_size_mismatch", name=name)
                        )
                    found |= self._extract_members(archive, {name}, target_dir)
                needed = "ffmpeg"
            else:
                archive = os.path.join(tmp_dir, "ffmpeg.tar.xz")
                self._download(FFMPEG_LINUX_TAR, archive)
                self._verify_download(
                    archive, FFMPEG_LINUX_MD5, algorithm="md5"
                )
                # O fornecedor não publica SHA-256. Registramos o fingerprint
                # observado e deixamos claro o nível de garantia; o caminho
                # preferido em Linux é o gerenciador de pacotes do sistema.
                self.installOutput.emit(
                    self._tr(
                        "dep_log_linux_md5",
                        digest=_hash_file(archive, "sha256"),
                    )
                )
                found = self._extract_members(archive, {"ffmpeg", "ffprobe"}, target_dir)
                needed = "ffmpeg"
            ok = needed in found
            if ok:
                config.ensure_tools_on_path()
                spec = next(s for s in SPECS if s.key == "ffmpeg")
                version = _binary_version(spec, config.find_binary("ffmpeg") or "")
                self.installOutput.emit(
                    self._tr(
                        "dep_log_ffmpeg_ready",
                        version=version,
                        path=target_dir,
                    )
                    if version
                    else self._tr("dep_log_ffmpeg_ready_plain", path=target_dir)
                )
            else:
                self.installOutput.emit(self._tr("dep_log_extract_failed"))
            return ok
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    # -------------------------------------------------------------- atualização
    def update_all(self) -> None:
        """Atualiza em sequência todas as ferramentas atualizáveis."""
        def worker() -> None:
            for spec in SPECS:
                if self._cancel:
                    break
                status = self.detect(spec)
                if not status.found or not status.updateable:
                    continue
                job = self._job_for(spec)
                if job is None:
                    continue
                while self._busy and not self._cancel:
                    time.sleep(0.2)
                if self._cancel:
                    break
                self._busy = True
                self.installStarted.emit(spec.key)
                self._run_job(spec.key, spec.name, job)

        threading.Thread(target=worker, daemon=True).start()

    def install_missing_required(self) -> None:
        """Instala, em sequência, todas as ferramentas obrigatórias ausentes."""
        def worker() -> None:
            for spec in SPECS:
                if self._cancel:
                    break
                if not spec.required or self.detect(spec).found:
                    continue
                job = self._job_for(spec)
                if job is None:
                    continue
                while self._busy and not self._cancel:
                    time.sleep(0.2)
                if self._cancel:
                    break
                self._busy = True
                self.installStarted.emit(spec.key)
                self._run_job(spec.key, spec.name, job)

        threading.Thread(target=worker, daemon=True).start()
