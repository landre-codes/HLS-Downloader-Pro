"""Testes do pipeline de download/extração de dependências (sem rede)."""

from __future__ import annotations

import hashlib
import io
import os
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path

import pytest

from hlsdl import config, deps


def _make_zip(path, members):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)


def _make_tar_xz(path, members):
    with tarfile.open(path, "w:xz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def test_extract_from_zip(tmp_path):
    archive = tmp_path / "ffmpeg.zip"
    _make_zip(archive, {
        "ffmpeg-7.0-essentials_build/bin/ffmpeg.exe": b"FF",
        "ffmpeg-7.0-essentials_build/bin/ffprobe.exe": b"FP",
        "ffmpeg-7.0-essentials_build/README.txt": b"x",
    })
    target = tmp_path / "out"
    target.mkdir()
    found = deps.DependencyManager()._extract_members(
        str(archive), {"ffmpeg.exe", "ffprobe.exe"}, str(target)
    )
    assert found == {"ffmpeg.exe", "ffprobe.exe"}
    assert (target / "ffmpeg.exe").read_bytes() == b"FF"


def test_extract_from_tar_xz(tmp_path):
    archive = tmp_path / "ffmpeg.tar.xz"
    _make_tar_xz(archive, {
        "ffmpeg-6.1-static/ffmpeg": b"F",
        "ffmpeg-6.1-static/ffprobe": b"P",
    })
    target = tmp_path / "out"
    target.mkdir()
    found = deps.DependencyManager()._extract_members(
        str(archive), {"ffmpeg", "ffprobe"}, str(target)
    )
    assert found == {"ffmpeg", "ffprobe"}
    assert (target / "ffmpeg").read_bytes() == b"F"


def test_install_ytdlp_from_file_url(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setattr(config, "tools_dir", lambda: str(tools))
    monkeypatch.setattr(config, "ensure_tools_on_path", lambda: None)

    if os.name == "nt":
        asset = "yt-dlp.exe"
    elif sys.platform == "darwin":
        asset = "yt-dlp_macos"
    else:
        asset = "yt-dlp"
    payload = tmp_path / asset
    payload.write_bytes(b"binary-payload")
    digest = hashlib.sha256(b"binary-payload").hexdigest()
    (tmp_path / deps.YTDLP_CHECKSUMS).write_text(
        f"{digest}  {asset}\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        deps, "YTDLP_CHANNELS",
        {**deps.YTDLP_CHANNELS, "stable": tmp_path.as_uri() + "/"},
    )

    manager = deps.DependencyManager()
    output = []
    manager.installOutput.connect(output.append)

    assert manager._install_ytdlp() is True
    target = tools / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
    assert target.exists() and target.read_bytes() == b"binary-payload"
    assert any("yt-dlp instalado" in line for line in output)
    assert any("checksum SHA256 verificado" in line for line in output)


def test_dependency_output_uses_selected_language():
    from hlsdl.i18n import tr

    manager = deps.DependencyManager()
    manager.set_translator(lambda key, **kw: tr("en", key, **kw))
    assert manager._tr(
        "dep_log_downloading", url="https://example.com/file"
    ) == "Downloading https://example.com/file"
    assert manager._tr("dep_log_cancelled") == "cancelled"
    assert "checksum" in manager._tr(
        "dep_log_verifying", algorithm="SHA256", asset="yt-dlp.exe"
    )


def test_checksum_errors_use_the_injected_language():
    from hlsdl.i18n import tr

    translator = lambda key, **kw: tr("en", key, **kw)  # noqa: E731
    with pytest.raises(ValueError, match="checksum missing"):
        deps.parse_checksum("", "yt-dlp.exe", translator)
    with pytest.raises(ValueError, match="ambiguous checksum"):
        deps.parse_checksum(
            f"{'a' * 64}\n{'b' * 64}\n", None, translator
        )


def test_parse_checksum_uses_exact_asset():
    text = (
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  yt-dlp\n"
        "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb  yt-dlp.exe\n"
    )
    expected = "b" * 64
    assert deps.parse_checksum(text, "yt-dlp.exe") == expected
    assert deps.parse_checksum(text, "yt-dlp") == "a" * 64


def test_parse_checksum_accepts_bare_hash_and_md5sum_star():
    assert deps.parse_checksum("c" * 64 + "\n") == "c" * 64
    assert deps.parse_checksum(
        "d" * 32 + " *ffmpeg-release-amd64-static.tar.xz\n",
        "ffmpeg-release-amd64-static.tar.xz",
    ) == "d" * 32


def test_parse_checksum_missing_or_ambiguous_raises():
    with pytest.raises(ValueError):
        deps.parse_checksum("", "yt-dlp.exe")
    with pytest.raises(ValueError):
        deps.parse_checksum("nada aqui\n", "yt-dlp.exe")
    with pytest.raises(ValueError):
        deps.parse_checksum(f"{'a' * 64}\n{'b' * 64}\n")


def test_verify_checksum_rejects_corruption(tmp_path):
    archive = tmp_path / "ffmpeg.zip"
    archive.write_bytes(b"conteudo")
    digest = hashlib.sha256(b"outro conteudo").hexdigest()
    with pytest.raises(ValueError):
        deps.verify_checksum(str(archive), digest)


def test_install_ytdlp_requires_checksum_sidecar(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setattr(config, "tools_dir", lambda: str(tools))
    monkeypatch.setattr(config, "ensure_tools_on_path", lambda: None)

    if os.name == "nt":
        asset = "yt-dlp.exe"
    elif sys.platform == "darwin":
        asset = "yt-dlp_macos"
    else:
        asset = "yt-dlp"
    (tmp_path / asset).write_bytes(b"binary-payload")
    monkeypatch.setattr(
        deps, "YTDLP_CHANNELS",
        {**deps.YTDLP_CHANNELS, "stable": tmp_path.as_uri() + "/"},
    )

    manager = deps.DependencyManager()
    with pytest.raises(OSError):
        manager._install_ytdlp()
    target = tools / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
    assert not target.exists()
    assert not (tools / (target.name + ".download")).exists()


def test_install_ytdlp_removes_binary_when_checksum_mismatches(
    tmp_path, monkeypatch
):
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setattr(config, "tools_dir", lambda: str(tools))
    monkeypatch.setattr(config, "ensure_tools_on_path", lambda: None)

    if os.name == "nt":
        asset = "yt-dlp.exe"
    elif sys.platform == "darwin":
        asset = "yt-dlp_macos"
    else:
        asset = "yt-dlp"
    (tmp_path / asset).write_bytes(b"binary-payload")
    (tmp_path / deps.YTDLP_CHECKSUMS).write_text(
        f"{'0' * 64}  {asset}\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        deps, "YTDLP_CHANNELS",
        {**deps.YTDLP_CHANNELS, "stable": tmp_path.as_uri() + "/"},
    )

    manager = deps.DependencyManager()
    with pytest.raises(RuntimeError):
        manager._install_ytdlp()
    target = tools / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
    assert not target.exists()
    assert not (tools / (target.name + ".download")).exists()


def test_strategy_frozen_prefers_download(monkeypatch):
    monkeypatch.setattr(config, "is_frozen", lambda: True)
    monkeypatch.setattr(config, "tools_dir", lambda: "/tmp/tools")
    spec = next(s for s in deps.SPECS if s.key == "ytdlp")
    assert deps._strategy(spec) == "download"


def test_strategy_source_pip_tools(monkeypatch):
    monkeypatch.setattr(config, "is_frozen", lambda: True)
    spec = next(s for s in deps.SPECS if s.key == "requests")
    assert deps._strategy(spec) == "bundled"


def test_detect_ytdlp_counts_python_module(monkeypatch):
    # Em desenvolvimento o yt-dlp pode existir só como módulo (sem binário).
    monkeypatch.setattr(deps, "_binary_path", lambda spec: "")
    monkeypatch.setattr(deps, "_module_found", lambda name: name == "yt_dlp")
    spec = next(s for s in deps.SPECS if s.key == "ytdlp")
    status = deps.DependencyManager().detect(spec)
    assert status.found is True


def _mac_download_fixture(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    payload = b"mac-ffmpeg"
    monkeypatch.setattr(deps.sys, "platform", "darwin")
    monkeypatch.setattr(deps.os, "name", "posix")
    monkeypatch.setattr(config, "tools_dir", lambda: str(tools))
    monkeypatch.setattr(config, "ensure_tools_on_path", lambda: None)
    monkeypatch.setattr(
        deps.DependencyManager,
        "_mac_ffmpeg_zip",
        staticmethod(lambda name: {"url": f"https://example/{name}.zip", "size": len(payload)}),
    )
    monkeypatch.setattr(
        deps.DependencyManager,
        "_download",
        lambda self, url, dest: Path(dest).write_bytes(payload),
    )
    monkeypatch.setattr(
        deps.DependencyManager,
        "_extract_members",
        lambda self, archive, wanted, target: set(wanted),
    )
    monkeypatch.setattr(
        deps, "_binary_version", lambda spec, path: "9.9"
    )
    return tools, payload


def test_macos_static_ffmpeg_requires_pin_or_explicit_consent(tmp_path, monkeypatch):
    _tools, _payload = _mac_download_fixture(tmp_path, monkeypatch)
    monkeypatch.delenv("HLSDL_ALLOW_UNVERIFIED_FFMPEG", raising=False)
    manager = deps.DependencyManager()
    with pytest.raises(RuntimeError, match="SHA-256"):
        manager._install_ffmpeg_download()


def test_macos_unverified_ffmpeg_opt_in_reports_fingerprint(tmp_path, monkeypatch):
    _tools, payload = _mac_download_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("HLSDL_ALLOW_UNVERIFIED_FFMPEG", "1")
    manager = deps.DependencyManager()
    output: list[str] = []
    manager.installOutput.connect(output.append)
    assert manager._install_ffmpeg_download() is True
    expected = hashlib.sha256(payload).hexdigest()
    assert any("AVISO" in line and expected in line for line in output)


def test_deps_shutdown_joins_install_thread(qapp):
    manager = deps.DependencyManager()
    started = threading.Event()

    def worker():
        started.set()
        while not manager._cancel:
            time.sleep(0.01)

    thread = threading.Thread(target=worker, daemon=True)
    manager._thread = thread
    thread.start()
    assert started.wait(1)
    manager.shutdown(timeout=2)
    assert not thread.is_alive()

def test_ffmpeg_static_download_recommends_package_manager():
    from hlsdl.i18n import LANGUAGES, tr

    for lang in LANGUAGES:
        message = tr(lang, "dep_log_prefer_package_manager")
        assert "apt/dnf/brew" in message, (lang, message)


def _spec(key):
    return next(s for s in deps.SPECS if s.key == key)


def test_strategy_optional_engines(monkeypatch):
    monkeypatch.setattr(config, "is_frozen", lambda: False)
    monkeypatch.setattr(deps, "_pip_available", lambda: True)
    assert deps._strategy(_spec("gallery-dl")) == "pip"
    assert deps._strategy(_spec("you-get")) == "pip"
    assert deps._strategy(_spec("svtplay-dl")) == "pip"
    monkeypatch.setattr(config, "is_frozen", lambda: True)
    assert deps._strategy(_spec("gallery-dl")) == "none"

    monkeypatch.setattr(deps, "_getsauce_platform_key", lambda: ("windows", "amd64"))
    assert deps._strategy(_spec("getsauce")) == "download"
    monkeypatch.setattr(deps, "_getsauce_platform_key", lambda: ("beos", "mips"))
    assert deps._strategy(_spec("getsauce")) == "none"

    monkeypatch.setattr(
        deps, "_package_commands_for",
        lambda spec: [["pkg", "install", spec.key]],
    )
    assert deps._strategy(_spec("aria2c")) == "package"
    assert deps._strategy(_spec("wget")) == "package"
    monkeypatch.setattr(deps, "_package_commands_for", lambda spec: [])
    assert deps._strategy(_spec("aria2c")) == "none"


def test_command_for_cli_tools_and_nightly(monkeypatch):
    monkeypatch.setattr(deps, "_pip_available", lambda: True)
    manager = deps.DependencyManager()
    manager.variant = "nightly"
    ytdlp = manager._command_for(_spec("ytdlp"))
    assert ytdlp[-2:] == ["--pre", "yt-dlp"]
    assert manager._command_for(_spec("gallery-dl")) == [
        sys.executable, "-m", "pip", "install", "--upgrade", "gallery-dl",
    ]
    monkeypatch.setattr(
        deps, "_package_commands_for",
        lambda spec: [["pkg", "install", spec.key]],
    )
    assert manager._command_for(_spec("wget")) == ["pkg", "install", "wget"]


def test_job_for_getsauce_uses_release_download(monkeypatch):
    monkeypatch.setattr(deps, "_getsauce_platform_key", lambda: ("linux", "amd64"))
    manager = deps.DependencyManager()
    job = manager._job_for(_spec("getsauce"))
    assert job == manager._install_getsauce


def test_install_getsauce_from_file_url(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setattr(config, "tools_dir", lambda: str(tools))
    monkeypatch.setattr(config, "ensure_tools_on_path", lambda: None)
    monkeypatch.setattr(deps, "_getsauce_platform_key", lambda: ("windows", "amd64"))

    exe_name = "get-sauce.exe" if os.name == "nt" else "get-sauce"
    asset_name = "get-sauce_1.0.0_Windows_x86_64.zip"
    payload = b"getsauce-binary"
    archive = tmp_path / asset_name
    _make_zip(archive, {"get-sauce": payload, "README.md": b"doc"})
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksums = tmp_path / "checksums.txt"
    checksums.write_text(f"{digest}  {asset_name}\n", encoding="utf-8")
    monkeypatch.setattr(
        deps.DependencyManager,
        "_fetch_json",
        lambda self, url, timeout=30: {
            "assets": [
                {"name": asset_name, "browser_download_url": archive.as_uri()},
                {"name": "checksums.txt", "browser_download_url": checksums.as_uri()},
            ]
        },
    )

    manager = deps.DependencyManager()
    output: list[str] = []
    manager.installOutput.connect(output.append)
    assert manager._install_getsauce() is True
    target = tools / exe_name
    assert target.exists() and target.read_bytes() == payload
    assert any("get-sauce" in line for line in output)


def test_install_getsauce_rejects_bad_checksum(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setattr(config, "tools_dir", lambda: str(tools))
    monkeypatch.setattr(config, "ensure_tools_on_path", lambda: None)
    monkeypatch.setattr(deps, "_getsauce_platform_key", lambda: ("windows", "amd64"))

    exe_name = "get-sauce.exe" if os.name == "nt" else "get-sauce"
    asset_name = "get-sauce_1.0.0_Windows_x86_64.zip"
    archive = tmp_path / asset_name
    _make_zip(archive, {"get-sauce": b"payload"})
    checksums = tmp_path / "checksums.txt"
    checksums.write_text(f"{'0' * 64}  {asset_name}\n", encoding="utf-8")
    monkeypatch.setattr(
        deps.DependencyManager,
        "_fetch_json",
        lambda self, url, timeout=30: {
            "assets": [
                {"name": asset_name, "browser_download_url": archive.as_uri()},
                {"name": "checksums.txt", "browser_download_url": checksums.as_uri()},
            ]
        },
    )
    manager = deps.DependencyManager()
    with pytest.raises(RuntimeError):
        manager._install_getsauce()
    assert not (tools / exe_name).exists()


def test_install_getsauce_without_asset_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(deps, "_getsauce_platform_key", lambda: ("windows", "amd64"))
    monkeypatch.setattr(
        deps.DependencyManager,
        "_fetch_json",
        lambda self, url, timeout=30: {"assets": []},
    )
    manager = deps.DependencyManager()
    with pytest.raises(RuntimeError, match="get-sauce"):
        manager._install_getsauce()


def test_extract_members_ignores_traversal_and_unwanted(tmp_path):
    archive = tmp_path / "pkg.zip"
    _make_zip(archive, {
        "../../evil/get-sauce.exe": b"OK",
        "nested/dir/README.txt": b"no",
    })
    target = tmp_path / "out"
    found = deps.DependencyManager()._extract_members(
        str(archive), {"get-sauce.exe"}, str(target)
    )
    assert found == {"get-sauce.exe"}
    assert (target / "get-sauce.exe").read_bytes() == b"OK"
    assert not (tmp_path.parent / "evil").exists()


def test_set_variant_does_not_recheck_synchronously(qapp, monkeypatch):
    manager = deps.DependencyManager()

    def forbidden():
        raise AssertionError("trocar o canal não pode rodar check_all síncrono")

    monkeypatch.setattr(manager, "check_all", forbidden)
    manager.set_variant("nightly")
    assert manager.variant == "nightly"
    manager.set_variant("invalido")
    assert manager.variant == "nightly"
    assert manager._ytdlp_base_url() == deps.YTDLP_CHANNELS["nightly"]


def test_binary_version_caches_by_file_identity(tmp_path, monkeypatch):
    tool = tmp_path / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    tool.write_bytes(b"v1")
    calls: list[list[str]] = []

    class _Out:
        stdout = "ffmpeg version 7.1.2 Copyright (c) 2000-2026\n"
        stderr = ""

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return _Out()

    monkeypatch.setattr(deps.subprocess, "run", fake_run)
    deps._BINARY_VERSION_CACHE.clear()
    spec = _spec("ffmpeg")
    assert deps._binary_version(spec, str(tool)) == "7.1.2"
    assert deps._binary_version(spec, str(tool)) == "7.1.2"
    assert len(calls) == 1
    tool.write_bytes(b"v2-longer")
    os.utime(tool, ns=(1_000_000_000, 2_000_000_000))
    assert deps._binary_version(spec, str(tool)) == "7.1.2"
    assert len(calls) == 2


def test_refresh_runs_check_all_outside_gui_thread(qapp, monkeypatch):
    from tests.conftest import process_until

    manager = deps.DependencyManager()
    items = [{"key": "ytdlp", "name": "yt-dlp", "found": True, "required": True}]
    seen_threads: list[int] = []

    def fake_detect_all():
        seen_threads.append(threading.get_ident())
        return items

    monkeypatch.setattr(manager, "_detect_all", fake_detect_all)
    checked: list = []
    manager.checked.connect(checked.append)
    assert manager.refresh() is True
    assert process_until(qapp, lambda: bool(checked), timeout=5)
    assert seen_threads and seen_threads[0] != threading.get_ident()
    assert checked == [items]
    manager.shutdown(timeout=2)

def test_strategy_browser_fallback_tools(monkeypatch):
    monkeypatch.setattr(config, "is_frozen", lambda: False)
    monkeypatch.setattr(deps, "_pip_available", lambda: True)
    assert deps._strategy(_spec("playwright")) == "pip"
    monkeypatch.setattr(config, "is_frozen", lambda: True)
    assert deps._strategy(_spec("playwright")) == "bundled"

    monkeypatch.setattr(deps, "node_executable", lambda: "")
    monkeypatch.setattr(deps, "npm_cli_argv", lambda: None)
    assert deps._strategy(_spec("puppeteer")) == "none"
    monkeypatch.setattr(deps, "node_executable", lambda: "/usr/bin/node")
    assert deps._strategy(_spec("puppeteer")) == "none"
    monkeypatch.setattr(deps, "npm_cli_argv", lambda: ["/usr/bin/node", "/npm-cli.js"])
    assert deps._strategy(_spec("puppeteer")) == "npm"


def test_detect_puppeteer_uses_node_and_package(monkeypatch):
    monkeypatch.setattr(deps, "node_executable", lambda: "")
    monkeypatch.setattr(
        deps, "puppeteer_resolve", lambda: ("/pkg/package.json", "26.3.0")
    )
    manager = deps.DependencyManager()
    assert manager.detect(_spec("puppeteer")).found is False
    monkeypatch.setattr(deps, "node_executable", lambda: "/usr/bin/node")
    status = manager.detect(_spec("puppeteer"))
    assert status.found is True
    assert status.version == "26.3.0"
    assert status.path.endswith("package.json")


def test_install_puppeteer_uses_local_npm_prefix(qapp, monkeypatch, tmp_path):
    manager = deps.DependencyManager()
    monkeypatch.setattr(deps, "node_executable", lambda: "/usr/bin/node")
    monkeypatch.setattr(deps, "npm_cli_argv", lambda: ["/usr/bin/node", "/npm-cli.js"])
    monkeypatch.setattr(deps, "puppeteer_install_dir", lambda: str(tmp_path / "node"))
    calls: list[list[str]] = []
    monkeypatch.setattr(
        manager, "_run_install", lambda cmd: calls.append(list(cmd)) or True
    )
    output: list[str] = []
    manager.installOutput.connect(output.append)
    assert manager._install_puppeteer() is True
    cmd = calls[0]
    assert cmd[:2] == ["/usr/bin/node", "/npm-cli.js"]
    assert cmd[2:4] == ["install", "--prefix"]
    assert cmd[4] == str(tmp_path / "node")
    assert "puppeteer-core" in cmd
    assert any("puppeteer-core" in line for line in output)
    assert manager._job_for(_spec("puppeteer")) is not None


def test_install_puppeteer_without_npm_fails(qapp, monkeypatch):
    manager = deps.DependencyManager()
    monkeypatch.setattr(deps, "npm_cli_argv", lambda: None)
    output: list[str] = []
    manager.installOutput.connect(output.append)
    assert manager._install_puppeteer() is False
    assert any("npm" in line for line in output)
