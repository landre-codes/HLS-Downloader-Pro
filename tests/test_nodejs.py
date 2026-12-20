"""Node.js/npm e puppeteer-core instalados na pasta de ferramentas do app."""

from __future__ import annotations

import json

from hlsdl import config
from hlsdl.services import nodejs


def test_puppeteer_resolve_reads_app_managed_package(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "tools_dir", lambda: str(tmp_path))
    pkg_dir = tmp_path / "node" / "node_modules" / "puppeteer-core"
    pkg_dir.mkdir(parents=True)
    pkg = pkg_dir / "package.json"
    pkg.write_text(json.dumps({"name": "puppeteer-core", "version": "26.3.0"}), encoding="utf-8")

    assert nodejs.puppeteer_install_dir() == str(tmp_path / "node")
    assert nodejs.puppeteer_node_modules() == str(tmp_path / "node" / "node_modules")
    assert nodejs.node_search_path()[0] == str(tmp_path / "node" / "node_modules")
    assert nodejs.puppeteer_resolve() == (str(pkg), "26.3.0")


def test_node_env_includes_app_node_modules(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "tools_dir", lambda: str(tmp_path))
    env = nodejs.node_env()
    parts = env["NODE_PATH"].split(nodejs.os.pathsep)
    assert str(tmp_path / "node" / "node_modules") in parts


def test_npm_cli_argv_locates_npm_cli_script(monkeypatch, tmp_path):
    node = tmp_path / "node.exe"
    node.write_bytes(b"")
    npm = tmp_path / "npm.cmd"
    npm.write_text("@echo off", encoding="utf-8")
    cli = tmp_path / "node_modules" / "npm" / "bin" / "npm-cli.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// npm cli", encoding="utf-8")

    monkeypatch.setattr(nodejs, "node_executable", lambda: str(node))
    monkeypatch.setattr(
        nodejs.shutil, "which",
        lambda name: str(npm) if name in ("npm", "npm.cmd") else None,
    )
    assert nodejs.npm_cli_argv() == [str(node), str(cli)]


def test_npm_cli_argv_requires_node_and_npm(monkeypatch, tmp_path):
    monkeypatch.setattr(nodejs, "node_executable", lambda: "")
    monkeypatch.setattr(nodejs.shutil, "which", lambda name: str(tmp_path / "npm"))
    assert nodejs.npm_cli_argv() is None

    node = tmp_path / "bin" / "node"
    node.parent.mkdir()
    node.write_bytes(b"")
    monkeypatch.setattr(nodejs, "node_executable", lambda: str(node))
    monkeypatch.setattr(nodejs.shutil, "which", lambda name: None)
    assert nodejs.npm_cli_argv() is None
