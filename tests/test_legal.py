"""Termos de uso, aviso de privacidade e consentimento no primeiro uso."""

from __future__ import annotations

from pathlib import Path

from hlsdl import exporter
from hlsdl.bridge import Bridge
from hlsdl.legal import LEGAL_DOCUMENTS, LEGAL_VERSION
from hlsdl.model import DownloadModel
from hlsdl.queue import QueueManager

ROOT = Path(__file__).resolve().parents[1]


def _ui() -> Path:
    return ROOT / "hlsdl" / "ui"


def test_legal_documents_exist_and_are_exported():
    for name in LEGAL_DOCUMENTS:
        path = ROOT / name
        assert path.is_file(), name
        text = path.read_text(encoding="utf-8")
        assert "HLS Downloader Pro" in text
        assert f"Versão {LEGAL_VERSION}" in text
    assert set(LEGAL_DOCUMENTS).issubset(exporter.DOC_FILES)
    assert set(LEGAL_DOCUMENTS).issubset(exporter.SOURCE_FILES)
    terms = (ROOT / "TERMS_OF_USE.md").read_text(encoding="utf-8")
    assert "DRM" in terms and "GPL" in terms
    privacy = (ROOT / "PRIVACY.md").read_text(encoding="utf-8")
    assert "telemetria" in privacy.lower()
    assert "Referer" in privacy and "cookies" in privacy.lower()


def test_bridge_persists_legal_acceptance(qapp, tmp_path, fake_deps):
    settings = str(tmp_path / "s.ini")
    bridge = Bridge(
        QueueManager(DownloadModel([]), outdir="out"),
        "out",
        settings_path=settings,
        deps=fake_deps,
    )
    assert bridge.legalAccepted is False
    assert bridge.legalVersion == LEGAL_VERSION
    changes: list[bool] = []
    bridge.legalChanged.connect(lambda: changes.append(True))
    bridge.acceptLegalTerms()
    assert bridge.legalAccepted is True
    assert changes == [True]
    # Idempotente: não reemite sinal.
    bridge.acceptLegalTerms()
    assert changes == [True]

    restored = Bridge(
        QueueManager(DownloadModel([]), outdir="out"),
        "out",
        settings_path=settings,
        deps=fake_deps,
    )
    assert restored.legalAccepted is True


def test_bridge_legal_acceptance_invalidates_on_new_version(qapp, tmp_path, fake_deps, monkeypatch):
    from hlsdl.bridge_parts import settings as settings_mixin

    settings = str(tmp_path / "s.ini")
    bridge = Bridge(
        QueueManager(DownloadModel([]), outdir="out"),
        "out",
        settings_path=settings,
        deps=fake_deps,
    )
    bridge.acceptLegalTerms()
    assert bridge.legalAccepted is True
    monkeypatch.setattr(settings_mixin, "LEGAL_VERSION", "2.0")
    assert bridge.legalAccepted is False


def test_legal_dialog_uses_standard_surface_and_blocks_escape_on_first_run():
    legal = (_ui() / "dialogs" / "LegalDialog.qml").read_text(encoding="utf-8")
    assert "AppDialogSurface" in legal
    assert "standardButtons: Dialog.NoButton" in legal
    assert "footer: DialogButtonBox" not in legal
    assert "showCloseButton: !dialog.firstRun" in legal
    assert "Popup.NoAutoClose" in legal
    assert "legalAcceptCheck" in legal
    assert "legalAcceptButton" in legal and "legalDeclineButton" in legal
    assert "enabled: acceptCheck.checked" in legal
    assert "bridge.acceptLegalTerms()" in legal
    assert "Qt.quit()" in legal
    assert 'iconPath("shield")' in legal
    for token in (
        "legal_title", "legal_subtitle", "legal_terms_title", "legal_terms_body",
        "legal_privacy_title", "legal_privacy_body", "legal_accept_check",
        "legal_accept_button", "legal_decline_button", "legal_close_button",
    ):
        assert f"dialog.strings.{token}" in legal, token


def test_main_opens_consent_on_first_run_and_about_reopens_it():
    main = (_ui() / "main.qml").read_text(encoding="utf-8")
    assert "LegalDialog {" in main
    assert 'objectName: "legalDialog"' in main
    assert "function openLegalDialog()" in main
    assert "legalDialog.firstRun = !bridge.legalAccepted" in main
    assert "root.openLegalDialog()" in main
    assert "bridge.legalAccepted" in main
    assert "afterLegalAccepted" in main
    about = (_ui() / "pages" / "AboutPage.qml").read_text(encoding="utf-8")
    assert 'objectName: "aboutLegalButton"' in about
    assert "strings.legal_about_button" in about
    assert "appRoot.openLegalDialog()" in about
    assert 'iconPath("shield")' in about


def test_ci_packages_include_legal_documents():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for start, end in (
        ("- name: Package release archive", "- name: Generate signed release manifest (Linux)"),
        ("- name: Build portable ZIP", "- name: Build installer (Inno Setup)"),
    ):
        block = workflow.split(start, 1)[1].split(end, 1)[0]
        for doc in LEGAL_DOCUMENTS:
            assert doc in block, f"{doc} ausente em {start}"


# ---------------------------------------------------------- runtime QML
def _pump(qapp, rounds: int = 30) -> None:
    import time

    for _ in range(rounds):
        qapp.processEvents()
        time.sleep(0.01)


def _eval(engine, root, expression: str):
    from PySide6.QtQml import QQmlExpression

    expr = QQmlExpression(engine.contextForObject(root), root, expression)
    result = expr.evaluate()
    if expr.hasError():
        raise AssertionError(expr.error().toString())
    return result[0] if isinstance(result, tuple) else result


def _teardown(qapp, engine, bridge, root) -> None:
    from PySide6.QtCore import QEvent

    root.close()
    _pump(qapp, 10)
    engine.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _pump(qapp, 10)
    bridge.shutdown()


def test_legal_dialog_runtime_requires_checkbox_and_persists_acceptance(
    qapp, tmp_path, fake_deps
):
    from PySide6.QtCore import QMetaObject, QObject, QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from hlsdl.config import qml_path

    manager = QueueManager(DownloadModel([]), outdir=str(tmp_path / "out"))
    bridge = Bridge(
        manager,
        str(tmp_path / "out"),
        settings_path=str(tmp_path / "settings.ini"),
        state_path=str(tmp_path / "queue.json"),
        deps=fake_deps,
        defer_detection=True,
    )
    bridge.setLanguage("pt")
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("downloadModel", manager.model)
    engine.rootContext().setContextProperty("compressionModel", bridge.compression.model)
    engine.rootContext().setContextProperty("bridge", bridge)
    engine.load(QUrl.fromLocalFile(qml_path()))
    assert engine.rootObjects()
    root = engine.rootObjects()[0]
    root.show()
    _pump(qapp, 30)

    dialog = root.findChild(QObject, "legalDialog")
    assert dialog is not None
    assert dialog.property("opened") is True
    assert dialog.property("firstRun") is True
    button = root.findChild(QObject, "legalAcceptButton")
    check = root.findChild(QObject, "legalAcceptCheck")
    assert button is not None and check is not None
    assert button.property("enabled") is False
    check.setProperty("checked", True)
    _pump(qapp, 5)
    assert button.property("enabled") is True
    assert QMetaObject.invokeMethod(button, "click")
    _pump(qapp, 60)
    assert bridge.legalAccepted is True
    assert dialog.property("opened") is False

    # Reaberto pela aba Sobre: somente leitura.
    _eval(engine, root, "root.openLegalDialog()")
    _pump(qapp, 50)
    assert dialog.property("opened") is True
    assert dialog.property("firstRun") is False
    dialog.close()
    _pump(qapp, 10)
    _teardown(qapp, engine, bridge, root)
