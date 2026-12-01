"""Portable Vector2KRL project archives."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Tuple


PROJECT_EXTENSION = ".v2krl"
PROJECT_FORMAT = "vector2krl-project"
PROJECT_VERSION = 1
MANIFEST_NAME = "project.json"
_ARTWORK_MEMBER = re.compile(r"^artwork/source(?:\.[A-Za-z0-9]{1,12})?$")
_MAX_MANIFEST_BYTES = 8 * 1024 * 1024


def save_project(path: Path, source_path: Path,
                 manifest: Dict[str, Any]) -> Path:
    """Write a self-contained project atomically, embedding the source artwork."""
    path = Path(path)
    source_path = Path(source_path)
    if path.suffix.lower() != PROJECT_EXTENSION:
        path = path.with_suffix(PROJECT_EXTENSION)
    if not source_path.is_file():
        raise FileNotFoundError(f"Artwork file not found: {source_path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = source_path.suffix.lower()
    member = f"artwork/source{suffix}"
    document = dict(manifest)
    document.update({
        "format": PROJECT_FORMAT,
        "project_version": PROJECT_VERSION,
        "artwork": {
            "member": member,
            "filename": source_path.name,
        },
    })
    encoded = json.dumps(document, indent=2, ensure_ascii=False).encode("utf-8")
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
                prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
                delete=False) as temporary:
            temporary_path = Path(temporary.name)
        with zipfile.ZipFile(temporary_path, "w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as archive:
            archive.writestr(MANIFEST_NAME, encoded)
            archive.write(source_path, member)
        os.replace(temporary_path, path)
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise
    return path


def load_project(path: Path) -> Tuple[Dict[str, Any], Path, tempfile.TemporaryDirectory]:
    """Read a project and safely materialize its single artwork asset to temp."""
    path = Path(path)
    temporary_directory = None
    try:
        with zipfile.ZipFile(path, "r") as archive:
            try:
                manifest_info = archive.getinfo(MANIFEST_NAME)
            except KeyError as exc:
                raise ValueError("This file has no Vector2KRL project manifest.") from exc
            if manifest_info.file_size > _MAX_MANIFEST_BYTES:
                raise ValueError("The project manifest is unexpectedly large.")
            document = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
            if not isinstance(document, dict):
                raise ValueError("The project manifest must be a JSON object.")
            if document.get("format") != PROJECT_FORMAT:
                raise ValueError("This is not a Vector2KRL project file.")
            version = document.get("project_version")
            if version != PROJECT_VERSION:
                raise ValueError(f"Unsupported Vector2KRL project version: {version!r}")
            artwork = document.get("artwork")
            if not isinstance(artwork, dict):
                raise ValueError("The project does not describe an artwork file.")
            member = artwork.get("member")
            if not isinstance(member, str) or not _ARTWORK_MEMBER.fullmatch(member):
                raise ValueError("The project artwork entry is invalid.")
            member_path = PurePosixPath(member)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise ValueError("The project artwork path is invalid.")
            try:
                artwork_info = archive.getinfo(member)
            except KeyError as exc:
                raise ValueError("The artwork file is missing from the project.") from exc
            if artwork_info.is_dir():
                raise ValueError("The project artwork entry is not a file.")
            filename = artwork.get("filename")
            if not isinstance(filename, str) or Path(filename).name != filename:
                raise ValueError("The saved artwork filename is invalid.")

            temporary_directory = tempfile.TemporaryDirectory(prefix="vector2krl_project_")
            extracted_path = Path(temporary_directory.name) / filename
            with archive.open(artwork_info, "r") as source, extracted_path.open("wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
        return document, extracted_path, temporary_directory
    except Exception:
        if temporary_directory is not None:
            temporary_directory.cleanup()
        raise
