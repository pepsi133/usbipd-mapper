"""Uniform result envelope for ``--json`` output (non-negotiable 4).

Every command produces exactly one of these two shapes, whether it succeeds
or fails, and it is the only thing printed to stdout in ``--json`` mode.
"""

from __future__ import annotations

import json
from typing import Any


def ok(
    command: str,
    data: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Build a success envelope: ``{"ok": true, "command", "data", "warnings"}``."""
    return {
        "ok": True,
        "command": command,
        "data": data if data is not None else {},
        "warnings": warnings if warnings is not None else [],
    }


def err(
    command: str,
    code: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a failure envelope: ``{"ok": false, "command", "error": {...}}``."""
    return {
        "ok": False,
        "command": command,
        "error": {
            "code": code,
            "message": message,
            "detail": detail if detail is not None else {},
        },
    }


def dump(envelope: dict[str, Any]) -> str:
    """Serialize an envelope as a single compact JSON line for stdout."""
    return json.dumps(envelope, separators=(",", ":"))
