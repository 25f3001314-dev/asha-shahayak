"""SFTP behind an interface. No SSH library is a dependency: a real implementation (for a
state that approves SFTP delivery) plugs in by satisfying `SftpClient`. Tests use `InMemorySftp`.

`poll_new_files` is cursor based: files are taken in name order and only those after the
cursor are returned, so a file is not fetched twice. Its checksum is also recorded by the
sync engine, so a re-uploaded identical file is recognised even if the name changes."""

import fnmatch
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

MAX_FILE_BYTES = 10 * 1024 * 1024


class SftpError(Exception):
    """Transient SFTP problem (connection, listing). Safe to retry."""


class SftpRefused(Exception):
    """A file or path that must not be read. Not retried."""


@dataclass(frozen=True)
class RemoteFile:
    name: str
    size: int
    modified_at: datetime | None = None


class SftpClient(Protocol):
    def list_files(self, directory: str) -> list[RemoteFile]: ...

    def read_file(self, directory: str, name: str) -> bytes: ...


@dataclass
class InMemorySftp:
    """A fake server. `fail_listing` makes the next N listings raise SftpError."""

    files: dict[tuple[str, str], tuple[bytes, datetime | None]] = field(default_factory=dict)
    fail_listing: int = 0

    def put(self, directory: str, name: str, content: bytes, modified_at: datetime | None = None) -> None:
        self.files[(directory, name)] = (content, modified_at)

    def list_files(self, directory: str) -> list[RemoteFile]:
        if self.fail_listing > 0:
            self.fail_listing -= 1
            raise SftpError("connection reset")
        return [
            RemoteFile(name, len(content), modified)
            for (folder, name), (content, modified) in sorted(self.files.items())
            if folder == directory
        ]

    def read_file(self, directory: str, name: str) -> bytes:
        try:
            return self.files[(directory, name)][0]
        except KeyError:
            raise SftpError("no such file") from None


@dataclass(frozen=True)
class FetchedFile:
    name: str
    content: bytes

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


def _safe_name(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and name not in {".", ".."} and "\x00" not in name


def poll_new_files(
    client: SftpClient, directory: str, *, pattern: str = "*.csv", after: str | None = None, limit: int = 50
) -> list[FetchedFile]:
    """Files matching `pattern` whose name sorts after the cursor `after`, oldest name first."""
    listed = sorted(client.list_files(directory), key=lambda f: f.name)
    fetched: list[FetchedFile] = []
    for remote in listed:
        if not _safe_name(remote.name) or not fnmatch.fnmatch(remote.name, pattern):
            continue
        if after is not None and remote.name <= after:
            continue
        if remote.size > MAX_FILE_BYTES:
            raise SftpRefused(f"{remote.name} is larger than {MAX_FILE_BYTES} bytes")
        fetched.append(FetchedFile(remote.name, client.read_file(directory, remote.name)))
        if len(fetched) >= limit:
            break
    return fetched
