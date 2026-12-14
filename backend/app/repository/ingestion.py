"""Validate the entire input before creating any repository files."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import os
from pathlib import PurePosixPath
import re
import stat
from types import MappingProxyType
from typing import Mapping
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from app.diagnostics import safe_diagnostic
from app.repository.models import Excluded, SourceFile

MAX_ARCHIVE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 1_600_000
MAX_FILE_BYTES = 130_000
MAX_SOURCE_CHARS = 50_000
MAX_FILES = 120
MAX_COMPRESSION_RATIO = 150

_SKIP_DIRS = {".git", ".ssh", ".aws", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache",
              "dist", "build", "coverage", ".tox", ".mypy_cache", "artifacts", ".next", ".turbo"}
_SKIP_NAMES = {"id_rsa", "id_ed25519", ".npmrc", ".pypirc", ".netrc", "credentials", "credentials.json",
               "secrets.json", "secrets.yaml", "secrets.yml", ".git-credentials"}
_TEXT = {".py", ".js", ".cjs", ".mjs", ".json", ".toml", ".ini", ".cfg", ".txt", ".md", ".rst", ".yaml",
         ".yml", ".css", ".html", ".csv", ".svg", ".xml", ".lock", ".sql"}
_BINARY = {".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".gif": b"GIF8",
           ".ico": b"\x00\x00\x01\x00", ".webp": b"RIFF"}
_RESERVED = {"con", "nul", "aux", "prn", *("com" + str(i) for i in range(1, 10)),
             *("lpt" + str(i) for i in range(1, 10))}
_SECRET = re.compile(
    r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?:gsk_|sk_live_|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{12,}"
    r"|(?i:https?://[^/\s:@]+:[^/\s@]+@)"
    r"|(?im:\b(?:[A-Z0-9_]*API[_-]?KEY|[A-Z0-9_]*SECRET|[A-Z0-9_]*PASSWORD|[A-Z0-9_]*TOKEN)"
    r"\s*['\"]?\s*[:=]\s*['\"]?[^'\"\s}\]]{5,})"
)


class RepositoryInputError(ValueError):
    pass


@dataclass(frozen=True)
class Snapshot:
    files: Mapping[str, bytes]
    source_sha256: str
    excluded: tuple[Excluded, ...] = ()


def configured_limit(name: str, maximum: int) -> int:
    try:
        return max(1, min(maximum, int(os.environ.get("REPOSITORY_" + name, maximum))))
    except ValueError:
        return maximum


def safe_path(path: str) -> str:
    parts = path.split("/")
    if (len(path) > 240 or len(parts) > 16 or any(
        not re.fullmatch(r"[A-Za-z0-9_. @()+,-]{1,100}", part) or part in (".", "..")
        or part.endswith((".", " ")) or part.startswith(" ") or part.split(".")[0].lower() in _RESERVED
        for part in parts
    )):
        raise RepositoryInputError("A file path is not a supported portable repository-relative path.")
    return path


def contains_secret(text: str) -> bool:
    text = text.replace("\r\n", "\n")
    return bool(_SECRET.search(text)) or safe_diagnostic(text, len(text) + 64) != text


def _exclude(path: str) -> str | None:
    parts = path.lower().split("/")
    filename = parts[-1]
    extension = PurePosixPath(path).suffix.lower()
    if any(part in _SKIP_DIRS for part in parts):
        return "Excluded runtime, cache, or generated directory."
    if (filename.startswith(".env") or filename in _SKIP_NAMES or extension in {".pem", ".key", ".pfx", ".p12", ".db"}
            or "credential" in filename or "secret" in filename):
        return "Excluded potential credentials or local state."
    if extension not in _TEXT and extension not in _BINARY and filename not in {"license", "makefile", "dockerfile", ".gitignore"}:
        return "Unsupported asset type."
    return None


def digest_files(files: Mapping[str, bytes]) -> str:
    digest = sha256()
    for path, data in sorted(files.items()):
        name = path.encode("utf-8")
        digest.update(len(name).to_bytes(4, "big") + name)
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


class _Ingestion:
    def __init__(self):
        self.files = {}
        self.excluded = []
        self.names = {}
        self.entries = set()
        self.total = 0

    def register(self, path, directory=False):
        safe_path(path)
        folded = path.casefold()
        if folded in self.entries:
            raise RepositoryInputError("Duplicate or case-insensitive path collision.")
        self.entries.add(folded)
        if len(self.entries) > configured_limit("MAX_FILES", MAX_FILES):
            raise RepositoryInputError("Repository entry count exceeds the local limit.")
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            kind = directory or i < len(parts)
            previous = self.names.setdefault(prefix.casefold(), (prefix, kind))
            if previous != (prefix, kind):
                raise RepositoryInputError("Repository contains a directory/file or case-insensitive collision.")

    def account(self, size):
        self.total += size
        if size > configured_limit("MAX_FILE_BYTES", MAX_FILE_BYTES):
            raise RepositoryInputError("A file exceeds the local individual byte limit.")
        if self.total > configured_limit("MAX_TOTAL_BYTES", MAX_TOTAL_BYTES):
            raise RepositoryInputError("Repository exceeds the local uncompressed byte limit.")

    def omit(self, path, reason):
        self.excluded.append(Excluded(path="[redacted path]" if contains_secret(path) else path, reason=reason))

    def accept(self, path, content):
        reason = "Path resembles a credential." if contains_secret(path) else _exclude(path)
        ext = PurePosixPath(path).suffix.lower()
        if reason is None and ext in _BINARY:
            if not content.startswith(_BINARY[ext]):
                reason = "Unsupported binary asset encoding."
        elif reason is None:
            try:
                text = content.decode("utf-8")
            except UnicodeError:
                reason = "Unsupported file encoding. Source and text assets must be UTF-8."
            else:
                # Permit standard file line endings and reject binary controls.
                normalized = text.replace("\r\n", "\n")
                if contains_secret(normalized):
                    reason = "Content resembles a credential or contains unsupported control characters."
                elif ext in {".py", ".js", ".cjs", ".mjs"} and len(normalized) > MAX_SOURCE_CHARS:
                    raise RepositoryInputError("Source file exceeds the single-file character limit.")
        if reason:
            self.omit(path, reason)
        else:
            self.files[path] = content

    def finish(self):
        if not self.files:
            raise RepositoryInputError("No supported files remain after validation and exclusions.")
        return Snapshot(MappingProxyType(self.files), digest_files(self.files), tuple(self.excluded))


def ingest_files(files: list[SourceFile]) -> Snapshot:
    ingestor = _Ingestion()
    for item in files:
        ingestor.register(item.path)
        content = item.content.encode("utf-8")
        ingestor.account(len(content))
        ingestor.accept(item.path, content)
    return ingestor.finish()


def ingest_zip(raw: bytes) -> Snapshot:
    if len(raw) > configured_limit("MAX_ARCHIVE_BYTES", MAX_ARCHIVE_BYTES):
        raise RepositoryInputError("ZIP exceeds the local archive byte limit.")
    ingestor = _Ingestion()
    try:
        with ZipFile(BytesIO(raw)) as archive:
            for entry in archive.infolist():
                path = entry.filename[:-1] if entry.is_dir() else entry.filename
                if entry.orig_filename != entry.filename:
                    raise RepositoryInputError("ZIP contains an invalid entry name.")
                mode = stat.S_IFMT(entry.external_attr >> 16)
                expected = stat.S_IFDIR if entry.is_dir() else stat.S_IFREG
                if mode not in (0, expected) or entry.flag_bits & 1:
                    raise RepositoryInputError("ZIP contains a link, non-regular file, or encrypted entry.")
                if entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
                    raise RepositoryInputError("ZIP entry uses an unsupported compression method.")
                ingestor.register(path, entry.is_dir())
                ingestor.account(entry.file_size)
                if entry.file_size > max(1, entry.compress_size) * MAX_COMPRESSION_RATIO:
                    raise RepositoryInputError("ZIP entry exceeds the allowed compression ratio.")
                if entry.is_dir():
                    continue
                if reason := _exclude(path):
                    ingestor.omit(path, reason)
                    continue
                with archive.open(entry) as stream:
                    payload = stream.read(entry.file_size + 1)
                if len(payload) != entry.file_size:
                    raise RepositoryInputError("ZIP entry size is inconsistent.")
                ingestor.accept(path, payload)
    except (BadZipFile, NotImplementedError, OSError, RuntimeError) as error:
        raise RepositoryInputError("ZIP archive could not be decoded safely.") from error
    return ingestor.finish()
