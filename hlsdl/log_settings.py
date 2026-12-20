"""Nível de log configurável em tempo de execução (controle de privacidade).

O nível escolhido em Configurações → Privacidade e dados é aplicado ao logger
raiz sem reiniciar o app. ``--verbose`` na linha de comando continua tendo
prioridade para diagnóstico.
"""

from __future__ import annotations

import logging

LOG_LEVELS = ("info", "debug", "warning")
DEFAULT_LOG_LEVEL = "info"
_LEVEL_VALUES = {
    "info": logging.INFO,
    "debug": logging.DEBUG,
    "warning": logging.WARNING,
}
_cli_verbose = False


def normalize_log_level(value: object) -> str:
    name = str(value or "").strip().lower()
    return name if name in _LEVEL_VALUES else DEFAULT_LOG_LEVEL


def log_level_value(value: object) -> int:
    return _LEVEL_VALUES[normalize_log_level(value)]


def set_cli_verbose(verbose: bool) -> None:
    global _cli_verbose
    _cli_verbose = bool(verbose)


def apply_log_level(level: object) -> str:
    """Ajusta o logger raiz; ``--verbose`` da CLI tem prioridade."""
    if _cli_verbose:
        logging.getLogger().setLevel(logging.DEBUG)
        return "debug"
    name = normalize_log_level(level)
    logging.getLogger().setLevel(_LEVEL_VALUES[name])
    return name


__all__ = [
    "DEFAULT_LOG_LEVEL",
    "LOG_LEVELS",
    "apply_log_level",
    "log_level_value",
    "normalize_log_level",
    "set_cli_verbose",
]
