"""Automatically authorized same-user local file transport.

Only an authenticated batch on a loopback connection can obtain a rendezvous
directory. The directory is generated on the server's local OS, mode 0700,
and contains no uploaded images. An HTTP caller cannot authorize an arbitrary
source path: it must write a batch-bound ticket into that private directory.
"""

import hashlib
import json
import os
import re
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

from wild_catalog.api.local_files import (
    SAMPLE_BYTES,
    LocalFileRoot,
    LocalFileUnavailableError,
    sample_offsets,
    supported,
)

TICKET_PREFIX = "wildcatalog-local-v2-"
TICKET_DIR = Path("/tmp")
MAX_HEADER = 8192
MAX_TICKET = MAX_HEADER + 3 * 65536 + 1


def available(host: str | None) -> bool:
    return (
        host in {"127.0.0.1", "::1"}
        and os.getenv("WILD_CATALOG_FORCE_HTTP") != "1"
        and supported()
        and TICKET_DIR.is_dir()
    )


class LocalTickets:
    def __init__(self) -> None:
        self.directory = TemporaryDirectory(
            prefix=TICKET_PREFIX + secrets.token_hex(16) + "-", dir=TICKET_DIR,
        )
        try:
            path = Path(self.directory.name)
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise LocalFileUnavailableError()
            self.root = LocalFileRoot(path, max_bytes=MAX_TICKET)
        except Exception:
            self.directory.cleanup()
            raise

    @property
    def name(self) -> str:
        return Path(self.directory.name).name

    def consume(
        self, ticket_id: str, frame_id: str, representation_id: str,
    ) -> tuple[Path, int, str, bool]:
        if re.fullmatch(r"[0-9a-f]{32}", ticket_id) is None:
            raise LocalFileUnavailableError()
        name = ticket_id + ".ticket"
        ref = self.root.snapshot(name)
        try:
            content = self.root.read(ref)
            header, separator, samples = content.partition(b"\n")
            if not separator or len(header) > MAX_HEADER:
                raise LocalFileUnavailableError()
            data = json.loads(header)
            if not isinstance(data, dict) or set(data) != {
                "frame_id", "representation_id", "path", "byte_count", "embedded_preview",
            }:
                raise LocalFileUnavailableError()
            path = data["path"]
            size = data["byte_count"]
            embedded = data["embedded_preview"]
            if (
                data["frame_id"] != frame_id or data["representation_id"] != representation_id
                or not isinstance(path, str) or not path.startswith("/")
                or any(part in {"", ".", ".."} for part in path[1:].split("/"))
                or any(char in path for char in ("\\", "\x00", ":"))
                or type(size) is not int or size <= 0
                or type(embedded) is not bool
            ):
                raise LocalFileUnavailableError()
            expected = sum(min(SAMPLE_BYTES, size - offset) for offset in sample_offsets(size))
            if len(samples) != expected:
                raise LocalFileUnavailableError()
            return Path(path), size, hashlib.sha256(samples).hexdigest(), embedded
        except (ValueError, TypeError):
            raise LocalFileUnavailableError() from None
        finally:
            # The private directory is owned by this session. Tickets are one-use.
            (Path(self.directory.name) / name).unlink(missing_ok=True)

    def close(self) -> None:
        self.directory.cleanup()
