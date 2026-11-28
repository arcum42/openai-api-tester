"""Persistence for saved OpenAI-compatible sources.

Sources are stored as JSON in ``$XDG_CONFIG_HOME/openai-api-tester/sources.json``
(or ``~/.config/openai-api-tester/sources.json``). The file is written with
mode 0600 so your plaintext API keys are not world-readable. Prefer the
"env var" key mode, which never writes the key to disk.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "openai-api-tester"
SOURCES_FILE = CONFIG_DIR / "sources.json"

MAX_NAME_LEN = 120
ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HTTP_URL_RE = re.compile(r"^https?://[^\s/?#]+(/[^\s]*)?$", re.IGNORECASE)


class StorageError(Exception):
    """Raised when the saved-source file cannot be read or written."""


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class SavedSource:
    name: str = ""
    base_url: str = ""
    key_mode: str = "direct"  # "direct" | "env"
    key: str | None = None
    env_var: str | None = None
    notes: str = ""
    id: str = ""
    created_at: str = ""
    last_tested_at: str | None = None
    last_status: str | None = None  # "ok" | "error"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "base_url": self.base_url,
            "key_mode": self.key_mode,
            "key": self.key if self.key_mode == "direct" else None,
            "env_var": self.env_var if self.key_mode == "env" else None,
            "notes": self.notes,
            "created_at": self.created_at,
            "last_tested_at": self.last_tested_at,
            "last_status": self.last_status,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SavedSource":
        if not isinstance(data, dict):
            raise StorageError("source entries must be objects")
        mode = data.get("key_mode", "direct")
        if mode not in ("direct", "env"):
            raise StorageError(f"unknown key_mode {mode!r}")
        src = cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=str(data.get("name", "")).strip(),
            base_url=str(data.get("base_url", "")).strip(),
            key_mode=mode,
            key=data.get("key") if mode == "direct" else None,
            env_var=data.get("env_var") if mode == "env" else None,
            notes=str(data.get("notes", "")).strip(),
            created_at=str(data.get("created_at") or _now_iso()),
            last_tested_at=data.get("last_tested_at"),
            last_status=data.get("last_status"),
        )
        return src


def validate(source: SavedSource) -> list[str]:
    """Return a list of human-readable validation errors (empty == valid)."""
    errors = []
    if not source.name:
        errors.append("A name is required.")
    elif len(source.name) > MAX_NAME_LEN:
        errors.append(f"Name must be {MAX_NAME_LEN} characters or fewer.")
    if not source.base_url:
        errors.append("A base URL is required.")
    elif not HTTP_URL_RE.match(source.base_url):
        errors.append("URL must start with http:// or https:// and contain no spaces.")
    if source.key_mode == "direct":
        if not source.key:
            errors.append("A direct API key is required.")
    elif source.key_mode == "env":
        if not source.env_var:
            errors.append("An environment variable name is required.")
        elif not ENV_VAR_RE.match(source.env_var):
            errors.append("Environment variable must be a valid shell identifier.")
    else:
        errors.append(f"Unknown key mode {source.key_mode!r}.")
    return errors


def connect_validation(source: SavedSource) -> list[str]:
    """Validation that only applies right before a test (context-sensitive)."""
    errors = []
    if source.key_mode == "env" and source.env_var:
        if not os.environ.get(source.env_var):
            errors.append(f"Environment variable '{source.env_var}' is not set or empty.")
    return errors


def load_sources() -> list[SavedSource]:
    if not SOURCES_FILE.exists():
        return []
    try:
        with SOURCES_FILE.open("r") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise StorageError(f"Could not read {SOURCES_FILE}: {e}") from e
    if not isinstance(data, list):
        raise StorageError(f"{SOURCES_FILE} does not contain a list of sources.")
    sources = []
    errors = []
    for i, item in enumerate(data):
        try:
            src = SavedSource.from_dict(item)
            if not src.name and not src.base_url:
                errors.append(f"entry #{i + 1} looks empty and was skipped")
                continue
            sources.append(src)
        except (StorageError, TypeError, ValueError) as e:
            errors.append(f"entry #{i + 1}: {e}")
    if errors:
        raise StorageError("; ".join(errors))
    return sources


def load_sources_safe() -> tuple[list[SavedSource], list[str]]:
    try:
        return load_sources(), []
    except StorageError as e:
        return [], [str(e)]


def save_sources(sources: list[SavedSource]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    payload = [s.to_dict() for s in sources]
    tmp = SOURCES_FILE.with_suffix(".json.tmp")
    try:
        with tmp.open("w") as f:
            json.dump(payload, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SOURCES_FILE)
        os.chmod(SOURCES_FILE, 0o600)
    except OSError as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise StorageError(f"Could not write {SOURCES_FILE}: {e}") from e


def upsert(sources: list[SavedSource], source: SavedSource) -> list[SavedSource]:
    """Insert or replace a source by id (stable identity)."""
    result = [s for s in sources if s.id != source.id]
    result.append(source)
    result.sort(key=lambda s: s.name.lower())
    return result


def delete(sources: list[SavedSource], source_id: str) -> list[SavedSource]:
    return [s for s in sources if s.id != source_id]
