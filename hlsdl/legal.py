"""Termos de uso e aviso de privacidade: versão e metadados do consentimento.

A versão fica persistida em ``settings.ini`` (``legal/accepted_version``).
Quando os documentos mudam de forma relevante, basta incrementar
``LEGAL_VERSION`` para que o diálogo de consentimento reapareça.
"""

from __future__ import annotations

LEGAL_VERSION = "1.1"
LEGAL_DATE = "2026-12-20"
LEGAL_DOCUMENTS = ("TERMS_OF_USE.md", "PRIVACY.md")

__all__ = ["LEGAL_DATE", "LEGAL_DOCUMENTS", "LEGAL_VERSION"]
