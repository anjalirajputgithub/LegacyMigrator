"""File-backed local snapshots and one retained result per repository."""

import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from threading import Lock
from time import time
from types import MappingProxyType
from uuid import uuid4

from app.repository.ingestion import RepositoryInputError, Snapshot, digest_files, safe_path
from app.repository.models import Analysis, Report

operation_lock = Lock()
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "data" / "repositories"
RETENTION_S = 24 * 60 * 60
MAX_REPOSITORIES = 12
ARTIFACT_NAMES = {"patch": "migration.patch", "archive": "candidate.zip", "json": "report.json", "markdown": "report.md", "characterization": "original-observations.json"}


class WorkspaceMissing(LookupError):
    pass


def root():
    return Path(os.environ.get("REPOSITORY_DATA_DIR") or DEFAULT_DIR)


def workspace(identifier):
    if not re.fullmatch("[a-f0-9]{32}", identifier):
        raise WorkspaceMissing("Repository snapshot was not found.")
    directory = root() / identifier
    if (directory.is_symlink() or not directory.is_dir() or
            time() - directory.stat().st_mtime > RETENTION_S):
        raise WorkspaceMissing("Repository snapshot was not found or has expired.")
    return directory


def _prune(base):
    now = time()
    retained = []
    for item in base.iterdir():
        if not re.fullmatch("[a-f0-9]{32}", item.name) or item.is_symlink() or not item.is_dir():
            continue
        if now - item.stat().st_mtime > RETENTION_S:
            shutil.rmtree(item)
        else:
            retained.append(item)
    if len(retained) >= MAX_REPOSITORIES:
        raise RepositoryInputError("Local repository store is full. It retains at most 12 snapshots for 24 hours.")


def write_tree(directory: Path, files):
    directory.mkdir(parents=True, exist_ok=True)
    for path, content in files.items():
        output = directory / safe_path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)


def save_snapshot(snapshot, analysis: Analysis):
    base = root()
    base.mkdir(parents=True, exist_ok=True)
    _prune(base)
    with TemporaryDirectory(prefix=".snapshot-", dir=base) as temp:
        content = Path(temp) / "snapshot"
        write_tree(content / "original", snapshot.files)
        (content / "analysis.json").write_text(analysis.model_dump_json(), encoding="utf-8")
        content.rename(base / analysis.repository_id)


def load_snapshot(identifier):
    return load_snapshot_at(workspace(identifier))


def load_snapshot_at(directory):
    analysis = Analysis.model_validate_json((directory / "analysis.json").read_bytes())
    files = {}
    for item in analysis.files:
        path = directory / "original" / safe_path(item.path)
        if path.is_symlink() or not path.is_file():
            raise RepositoryInputError("Stored repository snapshot no longer matches its analysis.")
        files[item.path] = path.read_bytes()
    digest = digest_files(files)
    if digest != analysis.source_sha256:
        raise RepositoryInputError("Stored repository snapshot has changed.")
    return Snapshot(MappingProxyType(files), digest, analysis.excluded), analysis


def new_id():
    return uuid4().hex


def publish(identifier, artifacts):
    directory = workspace(identifier)
    with TemporaryDirectory(prefix=".result-", dir=directory) as temp:
        path = Path(temp)
        stage = path / "result"
        stage.mkdir()
        for kind, data in artifacts.items():
            (stage / ARTIFACT_NAMES[kind]).write_bytes(data)
        old = directory / "result"
        backup = path / "previous"
        if old.exists():
            old.rename(backup)
        try:
            stage.rename(old)
        except OSError:
            if backup.exists():
                backup.rename(old)
            raise
    os.utime(directory, None)


def load_report(identifier):
    directory = workspace(identifier) / "result"
    if not directory.is_dir():
        raise WorkspaceMissing("Migration report is not available.")
    return Report.model_validate_json((directory / "report.json").read_bytes())


def artifact(identifier, artifact_id):
    if not re.fullmatch("[a-f0-9]{32}", artifact_id):
        raise WorkspaceMissing("Artifact was not found.")
    report = load_report(identifier)
    for kind, value in report.artifacts.items():
        if value == artifact_id:
            name = ARTIFACT_NAMES[kind]
            return name, (workspace(identifier) / "result" / name).read_bytes()
    raise WorkspaceMissing("Artifact was not found.")
