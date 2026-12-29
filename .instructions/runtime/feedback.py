"""Step 5 Review Feedback Loop: persist winner/reject lessons outside read-only .instructions/."""

from __future__ import annotations

import datetime as dt
from typing import Any

from .paths import atomic_write_json, atomic_write_text, normalize_text, read_json, user_policy_dir


def record_feedback(
    *,
    episode_id: str,
    clip_slug: str,
    verdict: str,
    note: str,
    topic: str = "",
    guest: str = "",
    append_policy_example: bool = False,
) -> dict[str, Any]:
    """Append a human review decision to ~/Library/Application Support/VideoDesk/policy/past_work.json."""
    clean_verdict = verdict.strip().lower()
    if clean_verdict not in ("winner", "reject"):
        raise ValueError("verdict must be 'winner' or 'reject'")
    clean_note = normalize_text(note.strip())
    if not clean_note:
        raise ValueError("note must be a non-empty 1–2 line explanation")

    pol_dir = user_policy_dir()
    past_path = pol_dir / "past_work.json"
    past = read_json(past_path)

    entry = {
        "date": dt.date.today().isoformat(),
        "episode_id": episode_id,
        "clip_slug": clip_slug,
        "topic": normalize_text(topic.strip()) or clip_slug,
        "guest": normalize_text(guest.strip()),
        "note": clean_note,
    }
    if clean_verdict == "winner":
        past.setdefault("shipped_clips", []).append(entry)
    else:
        past.setdefault("rejected_patterns", []).append(entry)
    atomic_write_json(past_path, past)

    policy_updated = False
    if append_policy_example:
        policy_path = pol_dir / "clip_policy.md"
        existing = normalize_text(policy_path.read_text(encoding="utf-8-sig")).rstrip()
        tag = "Vinder" if clean_verdict == "winner" else "Fravalgt"
        addition = f"\n- **[{entry['date']} | {tag} | `{episode_id}/{clip_slug}`]:** {clean_note}\n"
        if "## Loggede erfaringer" not in existing:
            existing += "\n\n## Loggede erfaringer"
        atomic_write_text(policy_path, existing + addition)
        policy_updated = True

    return {
        "recorded": True,
        "verdict": clean_verdict,
        "entry": entry,
        "past_work_path": str(past_path),
        "policy_updated": policy_updated,
    }
