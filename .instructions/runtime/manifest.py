"""Strict manifest.json schema validator with Unicode/Danish æøå hook-quote alignment and SRT slicing."""

from __future__ import annotations

import re
from typing import Any

from .paths import atomic_write_json, episode_dir, normalize_text, read_json, validate_safe_slug

# Unicode-aware word tokenizer: preserves Danish æ, ø, å and all accented characters!
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)

DEFAULT_MIN_DURATION_SEC = 12.0
DEFAULT_MAX_DURATION_SEC = 120.0
DEFAULT_PRE_ROLL_SEC = 0.35
DEFAULT_POST_ROLL_SEC = 0.50
DEFAULT_MIN_CONFIDENCE = 0.50


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(normalize_text(text).casefold())


def transcript_slice_text(segments: list[dict[str, Any]], start_sec: float, end_sec: float, margin_sec: float = 1.5) -> str:
    lo = max(0.0, start_sec - margin_sec)
    hi = end_sec + margin_sec
    return " ".join(
        normalize_text(str(s.get("text", "")).strip())
        for s in segments
        if float(s.get("end_sec", 0.0)) >= lo and float(s.get("start_sec", 0.0)) <= hi
    )


def hook_matches_transcript(
    hook_quote: str,
    segments: list[dict[str, Any]],
    start_sec: float,
    end_sec: float,
) -> tuple[bool, float, str]:
    """Verify the requested hook_quote appears in the transcript slice (Danish æ/ø/å safe)."""
    if not segments:
        return True, 1.0, "Ingen transskription tilgængelig; sprang hook-tjek over."
    slice_text = transcript_slice_text(segments, start_sec, end_sec)
    hook_tokens = _tokenize(hook_quote)
    slice_tokens = set(_tokenize(slice_text))
    if not hook_tokens:
        return False, 0.0, "hook_quote indeholder ingen søgbare ord."
    hits = sum(1 for tok in hook_tokens if tok in slice_tokens)
    ratio = round(hits / len(hook_tokens), 3)
    matched = ratio >= 0.55
    detail = (
        f"Hook-ordoverlap {ratio:.0%} ({hits}/{len(hook_tokens)} ord fundet i udsnit)."
        if matched
        else f"Timestamp drift suspected: kun {ratio:.0%} ({hits}/{len(hook_tokens)}) af ordene i hook_quote findes i [{start_sec:.2f}s, {end_sec:.2f}s]."
    )
    return matched, ratio, detail


def compute_padded_window(
    start_sec: float,
    end_sec: float,
    media_duration_sec: float,
    pre_roll_sec: float = DEFAULT_PRE_ROLL_SEC,
    post_roll_sec: float = DEFAULT_POST_ROLL_SEC,
) -> tuple[float, float]:
    """Deterministic integer-millisecond padded window clamped inside [0, media_duration_sec]."""
    start_ms = int(round(start_sec * 1000))
    end_ms = int(round(end_sec * 1000))
    media_ms = int(round(media_duration_sec * 1000))
    pre_ms = max(0, int(round(pre_roll_sec * 1000)))
    post_ms = max(0, int(round(post_roll_sec * 1000)))
    p_start = start_ms - pre_ms if start_ms > pre_ms else 0
    p_end = end_ms + post_ms if (end_ms + post_ms) <= media_ms else media_ms
    return round(p_start / 1000.0, 3), round(p_end / 1000.0, 3)


def validate_manifest(
    manifest: dict[str, Any],
    *,
    media_duration_sec: float,
    transcript_segments: list[dict[str, Any]] | None = None,
    min_duration_sec: float = DEFAULT_MIN_DURATION_SEC,
    max_duration_sec: float = DEFAULT_MAX_DURATION_SEC,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> dict[str, Any]:
    """Validate an agent-proposed clip manifest strictly before any video mutation."""
    errors: list[str] = []
    warnings: list[str] = []
    normalized_clips: list[dict[str, Any]] = []

    if not isinstance(manifest, dict):
        return {"valid": False, "errors": ["manifest must be a JSON object"], "warnings": [], "normalized_manifest": None}

    clips = manifest.get("clips")
    if not isinstance(clips, list) or not clips:
        errors.append("manifest.clips must be a non-empty list")
        clips = []

    allow_overlap = bool(manifest.get("allow_overlap", False))
    effective_min = float(manifest.get("min_duration_sec", min_duration_sec))
    effective_max = float(manifest.get("max_duration_sec", max_duration_sec))
    if effective_min <= 0 or effective_max < effective_min:
        errors.append(f"invalid duration policy bounds: min={effective_min}, max={effective_max}")

    seen_slugs: set[str] = set()
    segments = transcript_segments or []

    for idx, raw in enumerate(clips):
        prefix = f"clips[{idx}]"
        if not isinstance(raw, dict):
            errors.append(f"{prefix}: clip entry must be an object")
            continue

        slug_raw = raw.get("slug")
        try:
            slug = validate_safe_slug(str(slug_raw or ""))
        except ValueError as exc:
            errors.append(f"{prefix}.slug: {exc}")
            slug = f"invalid-{idx + 1}"
        if slug in seen_slugs:
            errors.append(f"{prefix}.slug: duplicate slug {slug!r}")
        seen_slugs.add(slug)

        title = normalize_text(str(raw.get("title") or "").strip())
        if not title:
            errors.append(f"{prefix}.title: must be a non-empty string")

        try:
            start_sec = round(float(raw["start_sec"]), 3)
            end_sec = round(float(raw["end_sec"]), 3)
        except (KeyError, TypeError, ValueError):
            errors.append(f"{prefix}: start_sec and end_sec must be numbers")
            continue

        dur = round(end_sec - start_sec, 3)
        if start_sec < 0:
            errors.append(f"{prefix}.start_sec: cannot be negative ({start_sec})")
        if end_sec > media_duration_sec + 0.05:
            errors.append(f"{prefix}.end_sec: {end_sec}s exceeds media duration {media_duration_sec:.3f}s")
        if end_sec <= start_sec:
            errors.append(f"{prefix}: end_sec ({end_sec}) must be greater than start_sec ({start_sec})")
        elif dur < effective_min or dur > effective_max:
            errors.append(f"{prefix}: duration {dur:.2f}s outside allowed range [{effective_min:.1f}s, {effective_max:.1f}s]")

        hook_quote = normalize_text(str(raw.get("hook_quote") or "").strip())
        if not hook_quote:
            errors.append(f"{prefix}.hook_quote: required non-empty quote proving exact entry point")

        energy_rationale = normalize_text(str(raw.get("energy_rationale") or "").strip())
        if not energy_rationale:
            errors.append(f"{prefix}.energy_rationale: required explanation tying editorial pick to audio/cadence signals")

        speaker_turns = raw.get("speaker_turns")
        if not isinstance(speaker_turns, int) or isinstance(speaker_turns, bool) or speaker_turns < 0:
            errors.append(f"{prefix}.speaker_turns: must be a non-negative integer")
            speaker_turns = 0

        try:
            confidence = float(raw["confidence"])
            if not (0.0 <= confidence <= 1.0):
                raise ValueError("out of [0, 1]")
        except (KeyError, TypeError, ValueError):
            errors.append(f"{prefix}.confidence: must be a number between 0.0 and 1.0")
            confidence = 0.0
        else:
            if confidence < min_confidence:
                errors.append(f"{prefix}.confidence: {confidence:.2f} is below minimum confidence floor {min_confidence:.2f}")

        overlap_flags = raw.get("overlap_flags")
        if not isinstance(overlap_flags, list) or not all(isinstance(f, str) for f in overlap_flags):
            errors.append(f"{prefix}.overlap_flags: must be a list of strings (can be empty [])")
            overlap_flags = []

        pre_roll = float(raw.get("pre_roll_sec", DEFAULT_PRE_ROLL_SEC))
        post_roll = float(raw.get("post_roll_sec", DEFAULT_POST_ROLL_SEC))
        if not (0.0 <= pre_roll <= 2.0) or not (0.0 <= post_roll <= 2.0):
            errors.append(f"{prefix}: pre_roll_sec and post_roll_sec must each be in [0.0, 2.0]")

        hook_ok, hook_ratio, hook_detail = hook_matches_transcript(hook_quote, segments, start_sec, end_sec)
        if not hook_ok:
            errors.append(f"{prefix}.hook_quote: {hook_detail}")

        clamped_end = min(end_sec, media_duration_sec)
        padded_start, padded_end = compute_padded_window(
            max(0.0, start_sec),
            max(0.0, clamped_end),
            media_duration_sec,
            pre_roll_sec=max(0.0, min(2.0, pre_roll)),
            post_roll_sec=max(0.0, min(2.0, post_roll)),
        )

        normalized_clips.append(
            {
                "index": idx + 1,
                "slug": slug,
                "title": title,
                "idea": normalize_text(str(raw.get("idea") or title).strip()),
                "start_sec": start_sec,
                "end_sec": clamped_end,
                "duration_sec": round(clamped_end - start_sec, 3),
                "pre_roll_sec": round(pre_roll, 3),
                "post_roll_sec": round(post_roll, 3),
                "padded_start_sec": padded_start,
                "padded_end_sec": padded_end,
                "padded_duration_sec": round(padded_end - padded_start, 3),
                "hook_quote": hook_quote,
                "hook_match_ratio": hook_ratio,
                "energy_rationale": energy_rationale,
                "speaker_turns": speaker_turns,
                "confidence": round(confidence, 3),
                "overlap_flags": [normalize_text(f) for f in overlap_flags],
                "channel_goal": normalize_text(str(raw.get("channel_goal") or "").strip()),
                "editor_notes": normalize_text(str(raw.get("editor_notes") or "").strip()),
            }
        )

    if not allow_overlap:
        for i in range(len(normalized_clips)):
            a = normalized_clips[i]
            a_s, a_e = int(round(a["start_sec"] * 1000)), int(round(a["end_sec"] * 1000))
            for j in range(i + 1, len(normalized_clips)):
                b = normalized_clips[j]
                b_s, b_e = int(round(b["start_sec"] * 1000)), int(round(b["end_sec"] * 1000))
                if a_s < b_e and b_s < a_e:
                    errors.append(
                        f"overlap detected between {a['slug']!r} [{a['start_sec']}s–{a['end_sec']}s] "
                        f"and {b['slug']!r} [{b['start_sec']}s–{b['end_sec']}s] "
                        "(tighten boundaries or set allow_overlap: true)"
                    )

    rejected = manifest.get("rejected_candidates")
    if rejected is None:
        warnings.append("rejected_candidates udeladt; log fravalgte høj-energi-øjeblikke for at forbedre clip_policy.md.")
        rejected = []
    elif not isinstance(rejected, list):
        errors.append("rejected_candidates must be a list when provided")
        rejected = []

    valid = len(errors) == 0
    normalized_manifest = (
        {
            "schema_version": 1,
            "episode_id": manifest.get("episode_id"),
            "channel_goal": normalize_text(str(manifest.get("channel_goal") or "").strip()),
            "allow_overlap": allow_overlap,
            "min_duration_sec": effective_min,
            "max_duration_sec": effective_max,
            "clips": normalized_clips,
            "rejected_candidates": rejected,
        }
        if valid
        else None
    )
    return {
        "valid": valid,
        "clip_count": len(normalized_clips),
        "errors": errors,
        "warnings": warnings,
        "normalized_manifest": normalized_manifest,
    }


def save_and_validate_manifest(episode_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
    """Validate manifest against episode media & transcript, saving it only when valid."""
    ep_path = episode_dir(episode_id)
    ep_json = ep_path / "episode.json"
    if not ep_json.is_file():
        raise FileNotFoundError(f"Ukendt episode_id {episode_id!r}")

    media_info = read_json(ep_path / "media_info.json")
    segments: list[dict[str, Any]] = []
    if (ep_path / "transcript.json").is_file():
        segments = read_json(ep_path / "transcript.json").get("segments") or []

    payload = dict(manifest) if isinstance(manifest, dict) else manifest
    if isinstance(payload, dict):
        payload.setdefault("episode_id", episode_id)

    result = validate_manifest(
        payload,
        media_duration_sec=float(media_info["duration_sec"]),
        transcript_segments=segments,
    )
    if result["valid"] and result["normalized_manifest"] is not None:
        manifest_path = ep_path / "manifest.json"
        atomic_write_json(manifest_path, result["normalized_manifest"])
        episode = read_json(ep_json)
        episode["status"] = "manifest_validated"
        episode["artifacts"]["manifest"] = str(manifest_path)
        atomic_write_json(ep_json, episode)
        result["saved_to"] = str(manifest_path)
    return result


def _fmt_srt_ts(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000)))
    hours = ms_total // 3_600_000
    ms_total %= 3_600_000
    minutes = ms_total // 60_000
    ms_total %= 60_000
    seconds = ms_total // 1000
    ms = ms_total % 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def slice_transcript_to_srt(segments: list[dict[str, Any]], cut_start_sec: float, cut_end_sec: float) -> str:
    """Create a clip-local re-zeroed SRT subtitle string preserving Danish æ/ø/å."""
    lines: list[str] = []
    idx = 1
    clip_dur = max(0.0, cut_end_sec - cut_start_sec)
    for seg in segments:
        s = float(seg.get("start_sec", 0.0))
        e = float(seg.get("end_sec", 0.0))
        if e <= cut_start_sec or s >= cut_end_sec:
            continue
        rel_s = max(0.0, s - cut_start_sec)
        rel_e = min(clip_dur, e - cut_start_sec)
        if rel_e <= rel_s + 0.02:
            continue
        text = normalize_text(str(seg.get("text", "")).strip())
        if not text:
            continue
        speaker = normalize_text(str(seg.get("speaker") or "").strip())
        caption = f"[{speaker}] {text}" if speaker and speaker != "SPEAKER_00" else text
        lines.append(f"{idx}\n{_fmt_srt_ts(rel_s)} --> {_fmt_srt_ts(rel_e)}\n{caption}\n")
        idx += 1
    return "\n".join(lines).rstrip() + ("\n" if lines else "")
