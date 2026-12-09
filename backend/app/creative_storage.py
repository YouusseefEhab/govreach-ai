"""Private immutable local media storage for the synthetic creative workspace."""

from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from typing import Protocol
from uuid import UUID


MAX_BYTES = 10 * 1024 * 1024
# Both PNG and MP4 catalog objects retain this opaque legacy suffix. The catalog supplies the MIME type.
BLOB_SUFFIX = ".png"
REPO = Path(__file__).resolve().parents[2]


class StorageError(Exception):
    pass


class AssetStore(Protocol):
    def put(self, key: UUID, data: bytes) -> tuple[str, int]: ...
    def read(self, key: UUID, digest: str, size: int) -> bytes: ...
    def delete(self, key: UUID) -> None: ...


def _plain(info) -> bool:
    return not stat.S_ISLNK(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


class LocalAssetStore:
    def __init__(self, root: Path):
        if not root.is_absolute() or root.anchor.startswith("\\\\") or ".." in root.parts:
            raise StorageError
        try:
            for parent in (*reversed(root.parents), root):
                if not _plain(parent.lstat()) or not parent.is_dir():
                    raise StorageError
            if root.resolve().is_relative_to(REPO) or root == Path(root.anchor):
                raise StorageError
            if os.name != "nt" and root.stat().st_mode & 0o077:
                raise StorageError
        except (OSError, ValueError):
            raise StorageError from None
        self.root = root

    def _path(self, key: UUID, suffix: str) -> Path:
        # Object IDs are allocated by the server. Recheck path ancestry at every use.
        if not isinstance(key, UUID):
            raise StorageError
        LocalAssetStore(self.root)
        return self.root / (key.hex + suffix)

    def put(self, key: UUID, data: bytes) -> tuple[str, int]:
        if not 0 < len(data) <= MAX_BYTES:
            raise StorageError
        staged, canonical = self._path(key, ".stage"), self._path(key, BLOB_SUFFIX)
        try:
            fd = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            # An atomic same-volume link publishes complete bytes and cannot overwrite a key.
            os.link(staged, canonical)
            staged.unlink()
            if os.name != "nt":
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        except OSError:
            raise StorageError from None
        return sha256(data).hexdigest(), len(data)

    def read(self, key: UUID, digest: str, size: int) -> bytes:
        if not 0 < size <= MAX_BYTES:
            raise StorageError
        path = self._path(key, BLOB_SUFFIX)
        try:
            before = path.lstat()
            if not _plain(before) or not stat.S_ISREG(before.st_mode) or before.st_size != size:
                raise StorageError
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "rb") as handle:
                if not os.path.samestat(before, os.fstat(handle.fileno())):
                    raise StorageError
                data = handle.read(size + 1)
        except OSError:
            raise StorageError from None
        if len(data) != size or sha256(data).hexdigest() != digest:
            raise StorageError
        return data

    def delete(self, key: UUID) -> None:
        try:
            for suffix in (".stage", BLOB_SUFFIX):
                path = self._path(key, suffix)
                try:
                    info = path.lstat()
                    if not _plain(info) or not stat.S_ISREG(info.st_mode):
                        raise StorageError
                    path.unlink()
                except FileNotFoundError:
                    pass
        except OSError:
            raise StorageError from None

    def inventory_keys(self) -> set[UUID]:
        """Run with the API and worker quiesced. Never treat unknown filenames as owned objects."""
        LocalAssetStore(self.root)
        keys = set()
        try:
            for path in self.root.iterdir():
                name = re.fullmatch(r"([a-f0-9]{32})\.(png|stage)", path.name)
                info = path.lstat()
                if not name or not _plain(info) or not stat.S_ISREG(info.st_mode) or len(keys) >= 1200:
                    raise StorageError
                keys.add(UUID(hex=name[1]))
        except OSError:
            raise StorageError from None
        return keys
