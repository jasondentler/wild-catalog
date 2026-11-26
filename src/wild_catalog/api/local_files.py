"""Read-only access to explicitly authorized shared roots.

This is a filesystem primitive, not HTTP authorization. Callers must authenticate
the peer and bind a successful challenge to the session and root.
"""

import hashlib
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from wild_catalog.conversion.preview import PreviewUnavailableError
from wild_catalog.conversion.sony_preview import extract_sony_preview


class LocalFileUnavailableError(Exception):
    """Local transport is unavailable; callers should fall back to upload."""

    def __init__(self) -> None:
        super().__init__("Local file unavailable.")


SAMPLE_BYTES = 64 * 1024


def sample_offsets(size: int) -> tuple[int, ...]:
    """Sample beginning, middle and end without hashing entire large RAW files."""
    return tuple(sorted({0, max(0, (size - SAMPLE_BYTES) // 2), max(0, size - SAMPLE_BYTES)}))


def sampled_sha256(data: bytes) -> str:
    digest = hashlib.sha256()
    for offset in sample_offsets(len(data)):
        digest.update(data[offset:offset + SAMPLE_BYTES])
    return digest.hexdigest()


def supported() -> bool:
    return (
        os.open in os.supports_dir_fd
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_NONBLOCK")
    )


@dataclass(frozen=True, slots=True)
class FileIdentity:
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int

    @classmethod
    def from_stat(cls, info: os.stat_result) -> "FileIdentity":
        return cls(
            info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
        )


@dataclass(frozen=True, slots=True)
class LocalFileReference:
    relative_path: str
    identity: FileIdentity


def _components(relative_path: str) -> list[str]:
    if not relative_path or "\\" in relative_path or "\x00" in relative_path:
        raise LocalFileUnavailableError()
    parts = relative_path.split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        raise LocalFileUnavailableError()
    return parts


class LocalFileRoot:
    def __init__(self, root: Path, *, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise ValueError("File limit must be positive.")
        if not supported():
            raise LocalFileUnavailableError()
        try:
            self._root = root.resolve(strict=True)
            info = self._root.stat()
            if not stat.S_ISDIR(info.st_mode):
                raise LocalFileUnavailableError()
        except (OSError, ValueError, RuntimeError):
            raise LocalFileUnavailableError() from None
        self._root_identity = (info.st_dev, info.st_ino)
        self._max_bytes = max_bytes

    @contextmanager
    def _open(self, relative_path: str) -> Iterator[BinaryIO]:
        parts = _components(relative_path)
        directories: list[int] = []
        fd = None
        try:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directories.append(os.open(self._root, flags))
            root_info = os.fstat(directories[0])
            if (root_info.st_dev, root_info.st_ino) != self._root_identity:
                raise LocalFileUnavailableError()
            for part in parts[:-1]:
                directories.append(os.open(part, flags, dir_fd=directories[-1]))
            fd = os.open(
                parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directories[-1],
            )
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= self._max_bytes:
                raise LocalFileUnavailableError()
            with os.fdopen(fd, "rb") as stream:
                fd = None
                yield stream
        except (OSError, ValueError):
            raise LocalFileUnavailableError() from None
        finally:
            if fd is not None:
                os.close(fd)
            for directory in reversed(directories):
                os.close(directory)

    def snapshot(self, relative_path: str) -> LocalFileReference:
        with self._open(relative_path) as stream:
            return LocalFileReference(
                relative_path, FileIdentity.from_stat(os.fstat(stream.fileno())),
            )

    def sample_digest(self, reference: LocalFileReference) -> str:
        """Compare bounded file samples across client and server mount namespaces."""
        with self._open(reference.relative_path) as stream:
            before = FileIdentity.from_stat(os.fstat(stream.fileno()))
            if before != reference.identity:
                raise LocalFileUnavailableError()
            digest = hashlib.sha256()
            for offset in sample_offsets(before.size):
                stream.seek(offset)
                sample = stream.read(min(SAMPLE_BYTES, before.size - offset))
                if len(sample) != min(SAMPLE_BYTES, before.size - offset):
                    raise LocalFileUnavailableError()
                digest.update(sample)
            if before != FileIdentity.from_stat(os.fstat(stream.fileno())):
                raise LocalFileUnavailableError()
            return digest.hexdigest()

    def read(self, reference: LocalFileReference) -> bytes:
        with self._open(reference.relative_path) as stream:
            before = FileIdentity.from_stat(os.fstat(stream.fileno()))
            if before != reference.identity:
                raise LocalFileUnavailableError()
            data = stream.read(before.size + 1)
            after = FileIdentity.from_stat(os.fstat(stream.fileno()))
            if len(data) != before.size or before != after:
                raise LocalFileUnavailableError()
            return data

    def read_sony_preview(self, reference: LocalFileReference) -> bytes:
        """Extract only the declared preview through the checked file descriptor."""
        with self._open(reference.relative_path) as stream:
            before = FileIdentity.from_stat(os.fstat(stream.fileno()))
            if before != reference.identity:
                raise LocalFileUnavailableError()
            try:
                data = extract_sony_preview(stream, before.size)
            except PreviewUnavailableError:
                raise LocalFileUnavailableError() from None
            if before != FileIdentity.from_stat(os.fstat(stream.fileno())):
                raise LocalFileUnavailableError()
            return data

    def challenge_digest(self, challenge_id: str) -> str:
        """Prove access to a 32-byte nonce in the configured root.

        The client creates .wildcatalog-probe-<32 lowercase hex characters>
        with unpredictable contents, compares the returned SHA-256, and removes
        the probe. Never accept a caller-chosen arbitrary challenge path.
        """
        if re.fullmatch(r"[0-9a-f]{32}", challenge_id) is None:
            raise LocalFileUnavailableError()
        reference = self.snapshot(f".wildcatalog-probe-{challenge_id}")
        if reference.identity.size != 32:
            raise LocalFileUnavailableError()
        return hashlib.sha256(self.read(reference)).hexdigest()
