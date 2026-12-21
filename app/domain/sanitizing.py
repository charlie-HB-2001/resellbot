"""Limpieza de textos antes de guardarlos o escribirlos en un log.

Elimina credenciales, correos, números largos (tarjetas, teléfonos, IBAN) y los
parámetros de las URL. Es una red de seguridad: los mensajes tampoco deben
incluir esos datos al crearse.
"""

from __future__ import annotations

import re

MAX_LENGTH = 500
REDACTED = "[oculto]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Token de Telegram, suelto o dentro de una URL
    (re.compile(r"\b(?:bot)?\d{3,}:[A-Za-z0-9_-]{8,}"), REDACTED),
    # usuario:clave@ y parámetros de una URL
    (re.compile(r"(?<=://)[^/\s@]+@"), f"{REDACTED}@"),
    (re.compile(r"(https?://[^\s?#]+)[?#]\S+"), rf"\1?{REDACTED}"),
    (
        re.compile(
            r"(?i)\b(token|api[_-]?key|secret|password|contraseña|authorization|bearer)"
            r"(\s*[=:]\s*|\s+)(bearer\s+)?[^\s,;]+"
        ),
        rf"\1 {REDACTED}",
    ),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), REDACTED),
    (re.compile(r"\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]{4}){3,}\w*"), REDACTED),
    (re.compile(r"(?<![\w-])\+?\d(?:[ -]?\d){8,}(?![\w-])"), REDACTED),
)


def sanitize(text: object, secrets: tuple[str, ...] = ()) -> str:
    """Texto en una línea, sin datos sensibles y con longitud limitada."""
    clean = " ".join(str(text).split())
    for secret in secrets:
        if secret:
            clean = clean.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        clean = pattern.sub(replacement, clean)
    return clean if len(clean) <= MAX_LENGTH else clean[: MAX_LENGTH - 1] + "…"
