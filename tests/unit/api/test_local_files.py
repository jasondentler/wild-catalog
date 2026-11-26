import hashlib
import os
import secrets
from pathlib import Path

import pytest

from wild_catalog.api.local_files import (
    LocalFileRoot,
    LocalFileUnavailableError,
    sampled_sha256,
    supported,
)

pytestmark = pytest.mark.skipif(not supported(), reason="Safe descriptor opens unavailable")


@pytest.fixture
def root(tmp_path: Path) -> tuple[Path, LocalFileRoot]:
    path = tmp_path / "photos"
    path.mkdir()
    return path, LocalFileRoot(path, max_bytes=64)


def test_read_does_not_modify_source(root):
    path, resolver = root
    folder = path / "nested"
    folder.mkdir()
    photo = folder / "photo.arw"
    photo.write_bytes(b"raw pixels")
    before = photo.stat()
    assert resolver.read(resolver.snapshot("nested/photo.arw")) == b"raw pixels"
    assert photo.stat().st_mtime_ns == before.st_mtime_ns
    assert list(folder.iterdir()) == [photo]


@pytest.mark.parametrize("name", [
    "", "/photo", "../outside", "x/../photo", "x//photo", "./photo",
    "C:/photo", "x\\photo", "x\x00photo",
])
def test_rejects_non_relative_paths(root, name):
    _, resolver = root
    with pytest.raises(LocalFileUnavailableError):
        resolver.snapshot(name)


def test_rejects_symlinks_and_special_files(root, tmp_path):
    path, resolver = root
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "photo").write_bytes(b"outside")
    (path / "linked").symlink_to(outside, target_is_directory=True)
    (path / "photo").symlink_to(outside / "photo")
    os.mkfifo(path / "fifo")
    for name in ("linked/photo", "photo", "fifo", "missing", "linked"):
        with pytest.raises(LocalFileUnavailableError):
            resolver.snapshot(name)


def test_rejects_size_limits(root):
    path, resolver = root
    for name, data in (("empty", b""), ("large", b"x" * 65)):
        (path / name).write_bytes(data)
        with pytest.raises(LocalFileUnavailableError):
            resolver.snapshot(name)


def test_rejects_changed_or_replaced_file(root):
    path, resolver = root
    photo = path / "photo"
    photo.write_bytes(b"first")
    reference = resolver.snapshot("photo")
    photo.write_bytes(b"second")
    with pytest.raises(LocalFileUnavailableError):
        resolver.read(reference)
    reference = resolver.snapshot("photo")
    replacement = path / "replacement"
    replacement.write_bytes(b"second")
    replacement.replace(photo)
    with pytest.raises(LocalFileUnavailableError):
        resolver.read(reference)


def test_rejects_replaced_root(root):
    path, resolver = root
    (path / "photo").write_bytes(b"first")
    reference = resolver.snapshot("photo")
    path.rename(path.with_name("old"))
    path.mkdir()
    (path / "photo").write_bytes(b"first")
    with pytest.raises(LocalFileUnavailableError):
        resolver.read(reference)


def test_challenge_requires_actual_shared_bytes(root):
    path, resolver = root
    nonce = secrets.token_bytes(32)
    challenge_id = secrets.token_hex(16)
    probe = path / f".wildcatalog-probe-{challenge_id}"
    with pytest.raises(LocalFileUnavailableError):
        resolver.challenge_digest(challenge_id)
    probe.write_bytes(nonce)
    assert resolver.challenge_digest(challenge_id) == hashlib.sha256(nonce).hexdigest()
    probe.unlink()
    with pytest.raises(LocalFileUnavailableError):
        resolver.challenge_digest(challenge_id)


def test_challenge_rejects_arbitrary_path_or_wrong_size(root):
    path, resolver = root
    challenge_id = "a" * 32
    (path / f".wildcatalog-probe-{challenge_id}").write_bytes(b"not a nonce")
    for value in ("../secret", "A" * 32, challenge_id):
        with pytest.raises(LocalFileUnavailableError):
            resolver.challenge_digest(value)


def test_sample_digest_matches_client_samples(tmp_path):
    data = bytes(range(256)) * 1025
    photo = tmp_path / "photo.arw"
    photo.write_bytes(data)
    resolver = LocalFileRoot(tmp_path, max_bytes=len(data))
    size = len(data)
    offsets = [0, (size - 65536) // 2, size - 65536]
    expected = hashlib.sha256(b"".join(data[i:i + 65536] for i in offsets)).hexdigest()
    assert sampled_sha256(data) == expected
    reference = resolver.snapshot(photo.name)
    assert resolver.sample_digest(reference) == expected
    photo.write_bytes(data[:-1] + b"X")
    with pytest.raises(LocalFileUnavailableError):
        resolver.sample_digest(reference)
