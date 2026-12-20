"""Exportação de pacotes (fonte/portátil) e hashes."""

from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

import pytest

from hlsdl import __version__, exporter
from hlsdl.exporter import export, sha256, version


def test_version_matches_package():
    assert version() == __version__


def test_sha256(tmp_path):
    target = tmp_path / "arquivo.bin"
    target.write_bytes(b"hls-downloader-pro")
    assert sha256(target) == hashlib.sha256(b"hls-downloader-pro").hexdigest()


def test_export_source_zip_and_checksums(tmp_path):
    artifacts = export(dist_dir=tmp_path, include_portable=False)
    source = artifacts["source"]
    assert source.is_file()
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
    assert "hlsdl/app.py" in names
    assert "main.py" in names
    assert "requirements.txt" in names
    # A source release must also include the inputs needed to install and
    # reproduce the distributed application, not only its Python modules.
    rebuild_inputs = {
        "constraints.txt",
        "install.sh",
        "install-desktop.sh",
        "icon.svg",
        "pyproject.toml",
        "installer/HLS-Downloader-Pro.iss",
        ".github/workflows/ci.yml",
        "scripts/gen_version_info.py",
        "scripts/gen_sbom.py",
        "THIRD_PARTY_NOTICES.md",
        "TERMS_OF_USE.md",
        "PRIVACY.md",
        "LICENSE",
        "LICENSES/Apache-2.0.txt",
        "LICENSES/edge-MIT.txt",
        "LICENSES/LGPL-3.0.txt",
    }
    assert rebuild_inputs.issubset(names), sorted(rebuild_inputs.difference(names))
    assert not any("__pycache__" in name for name in names)
    checksums = tmp_path / "SHA256SUMS.txt"
    assert checksums.is_file()
    assert source.name in checksums.read_text(encoding="utf-8")


def test_portable_contains_runtime_and_licenses_only(tmp_path, monkeypatch):
    build = tmp_path / "build"
    runtime = build / "_internal"
    runtime.mkdir(parents=True)
    exe = build / "HLS-Downloader-Pro.exe"
    exe.write_bytes(b"app")
    (runtime / "runtime.dll").write_bytes(b"library")
    (build / "queue.json").write_text("[]")
    checked = []
    monkeypatch.setattr(exporter, "_check_product_version", checked.append)
    portable = exporter.export_portable(tmp_path, build)
    assert checked == [exe]
    with zipfile.ZipFile(portable) as archive:
        assert set(name for name in archive.namelist() if not name.endswith("/")) == {
            exe.name, "_internal/runtime.dll", "portable.flag", "LEIA-ME.txt",
            *exporter.DOC_FILES, "LICENSES/Apache-2.0.txt",
            "LICENSES/edge-MIT.txt", "LICENSES/LGPL-3.0.txt",
        }


@pytest.mark.skipif(sys.platform != "win32", reason="recurso PE do Windows")
def test_windows_version_mismatch_is_rejected():
    pytest.importorskip("pefile")
    with pytest.raises(ValueError, match="Refaça o build"):
        exporter._check_product_version(Path(sys.executable))
