"""Opt-in verification of shared roots for a batch session."""

import json
import re
import secrets
from pathlib import Path

from wild_catalog.api.local_files import LocalFileRoot, LocalFileUnavailableError, supported
from wild_catalog.core.settings import Settings


def authorized_roots(settings: Settings, token: str | None) -> dict[str, Path]:
    """Return configured aliases only to a client with the separate transport key."""
    expected = settings.local_transport_token
    if (
        not supported()
        or len(expected) < 32
        or token is None
        or not secrets.compare_digest(expected.encode(), token.encode())
    ):
        return {}
    try:
        config = json.loads(settings.local_roots_json)
    except (ValueError, TypeError):
        return {}
    if not isinstance(config, dict) or len(config) > 32:
        return {}
    roots = {}
    for alias, path in config.items():
        if (
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", alias) is None
            or not isinstance(path, str)
            or not Path(path).is_absolute()
        ):
            return {}
        roots[alias] = Path(path)
    return roots


def verify_root(
    settings: Settings, token: str | None, root_id: str, challenge_id: str,
) -> tuple[LocalFileRoot, str]:
    path = authorized_roots(settings, token).get(root_id)
    if path is None:
        raise LocalFileUnavailableError()
    root = LocalFileRoot(path, max_bytes=settings.max_upload_bytes)
    return root, root.challenge_digest(challenge_id)
