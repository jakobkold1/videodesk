"""Path confinement, Danish-safe slugification, read-only .instructions guard, and atomic file helpers."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

INSTRUCTIONS_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_DIR = INSTRUCTIONS_ROOT / "policy"
BUNDLED_BIN_DIR = INSTRUCTIONS_ROOT / "bin"
BUNDLED_LIB_DIR = INSTRUCTIONS_ROOT / "lib"
BUNDLED_MODELS_DIR = INSTRUCTIONS_ROOT / "models"

_DANISH_TRANSLIT = str.maketrans(
    {
        "æ": "ae",
        "ø": "oe",
        "å": "aa",
        "Æ": "ae",
        "Ø": "oe",
        "Å": "aa",
        "é": "e",
        "è": "e",
        "ê": "e",
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
    }
)
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def normalize_text(text: str) -> str:
    """Normalize macOS NFD decomposed Danish characters (e.g. a + ring) into canonical NFC."""
    return unicodedata.normalize("NFC", text)


def state_root() -> Path:
    """Persistent writable state directory outside read-only .instructions/."""
    override = os.environ.get("VIDEODESK_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / "Library" / "Application Support" / "VideoDesk").resolve()


def export_root() -> Path:
    """Root folder for Video Desk outputs: ~/Downloads/Video Desk by default."""
    override = os.environ.get("VIDEODESK_EXPORT_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / "Downloads" / "Video Desk").resolve()


def inbox_dir() -> Path:
    """Visible drop folder where non-technical users drop raw videos + Danish .md briefs."""
    override = os.environ.get("VIDEODESK_INBOX_DIR", "").strip()
    if override:
        d = Path(override).expanduser().resolve()
    else:
        d = (export_root() / "Indbakke").resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def episodes_dir() -> Path:
    d = state_root() / "episodes"
    d.mkdir(parents=True, exist_ok=True)
    return d


def models_dir() -> Path:
    d = state_root() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def refuse_instructions_write(target: Path) -> None:
    """Hard guard: runtime and MCP tools must NEVER modify files inside .instructions/."""
    inst_resolved = INSTRUCTIONS_ROOT.resolve()
    target_resolved = target.expanduser().resolve()
    try:
        target_resolved.relative_to(inst_resolved)
    except ValueError:
        return
    raise PermissionError(f"Refused write inside read-only .instructions directory: {target_resolved}")


def user_policy_dir() -> Path:
    """Writable per-user editorial memory seeded once from read-only .instructions/policy/."""
    d = state_root() / "policy"
    d.mkdir(parents=True, exist_ok=True)
    for name in ("clip_policy.md", "energy_rubric.md", "past_work.json"):
        target = d / name
        source = DEFAULT_POLICY_DIR / name
        if not target.exists() and source.is_file():
            shutil.copyfile(source, target)
    return d


def validate_safe_slug(slug: str) -> str:
    """Single-segment safe directory slug: non-empty, <= 80 chars, no slashes or traversal."""
    if not isinstance(slug, str) or not slug:
        raise ValueError("slug must be a non-empty string")
    if len(slug) > 80:
        raise ValueError(f"slug too long ({len(slug)} > 80): {slug!r}")
    if any(ch in slug for ch in ("\t", "\n", "\r", "/", "\\")):
        raise ValueError(f"slug contains forbidden path/control characters: {slug!r}")
    if slug != slug.strip():
        raise ValueError(f"slug must not have leading/trailing whitespace: {slug!r}")
    if slug in (".", "..") or slug.startswith(".") or ".." in slug:
        raise ValueError(f"slug contains forbidden dot/traversal segment: {slug!r}")
    return slug


def slugify(text: str, fallback: str = "klip", max_len: int = 64) -> str:
    """Transliterate Danish æ/ø/å cleanly (ae/oe/aa) into editor-safe ASCII directory slugs."""
    nfc = normalize_text(text).strip().translate(_DANISH_TRANSLIT).lower()
    cleaned = nfc.replace(" ", "-")
    cleaned = _SLUG_RE.sub("-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
    if not cleaned:
        cleaned = fallback
    cleaned = cleaned[:max_len].strip("-_") or fallback
    return validate_safe_slug(cleaned)


def ensure_within(root: Path, candidate: Path) -> Path:
    """Verify candidate resolves strictly inside root (blocks traversal & symlink escape)."""
    root_resolved = root.resolve()
    cand_resolved = candidate.resolve()
    try:
        cand_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"path {cand_resolved} escapes root {root_resolved}") from exc
    return cand_resolved


def episode_dir(episode_id: str) -> Path:
    safe_id = validate_safe_slug(episode_id)
    root = episodes_dir()
    path = root / safe_id
    ensure_within(root, path)
    return path


def dated_export_dir(episode_slug: str, export_date: str | None = None) -> Path:
    """Return ~/Downloads/Video Desk/YYYY-MM-DD/<episode_slug> safely confined."""
    date_str = export_date or dt.date.today().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
        raise ValueError(f"export_date must be YYYY-MM-DD, got {date_str!r}")
    safe_slug = validate_safe_slug(episode_slug)
    root = export_root()
    root.mkdir(parents=True, exist_ok=True)
    target = root / date_str / safe_slug
    resolved = ensure_within(root, target)
    refuse_instructions_write(resolved)
    return resolved


def atomic_write_text(path: Path, content: str, mode: int | None = None, *, utf8_bom: bool = False) -> None:
    refuse_instructions_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    encoding = "utf-8-sig" if utf8_bom else "utf-8"
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(normalize_text(content))
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: Any, mode: int | None = None) -> None:
    rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    atomic_write_text(path, rendered, mode=mode)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))
