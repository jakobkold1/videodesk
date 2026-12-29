"""Inbox scanning, Command 1 (upload/register video + Danish .md brief), and Command 2 (handle with scripts)."""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from typing import Any

from .media import analyze_audio_telemetry, extract_wav_16k, probe_media
from .paths import (
    atomic_write_json,
    atomic_write_text,
    episode_dir,
    episodes_dir,
    export_root,
    inbox_dir,
    normalize_text,
    read_json,
    slugify,
    user_policy_dir,
)
from .transcribe import build_diarization_turns, enrich_and_build_candidates, transcribe_episode

MEDIA_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".m4a", ".mp3", ".wav"}
TRANSCRIPT_EXTENSIONS = {".srt", ".vtt", ".json"}
EXAMPLE_BRIEF_NAMES = {"oensker_eksempel.md", "ønsker_eksempel.md", "example_brief.md"}


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_episode_context(
    title: str,
    guest: str,
    channel_goal: str,
    exclusions: str,
    notes: str,
    language: str,
) -> str:
    return (
        f"# Episode-brief — {title}\n\n"
        f"- **Gæst / deltagere:** {guest or 'Ikke angivet'}\n"
        f"- **Hovedkanal:** {channel_goal or 'YouTube Shorts / Reels (ét mål ad gangen)'}\n"
        f"- **Sprog:** {language}\n"
        f"- **Udeladelser (sponsorer / fortroligt):** {exclusions or 'Ingen angivet'}\n"
        f"- **Øremærkede noter:** {notes or 'Ingen særskilt ønskeliste vedhæftet.'}\n"
    )


def scan_inbox() -> dict[str, Any]:
    """Scan ~/Downloads/Video Desk/Indbakke/ and pair videos with user Danish .md earmark briefs."""
    root = inbox_dir()
    videos: list[Path] = []
    md_files: list[Path] = []
    transcripts: list[Path] = []

    for child in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if not child.is_file() or child.name.startswith("."):
            continue
        ext = child.suffix.lower()
        if ext in MEDIA_EXTENSIONS:
            videos.append(child)
        elif ext == ".md":
            md_files.append(child)
        elif ext in TRANSCRIPT_EXTENSIONS:
            transcripts.append(child)

    user_briefs = [p for p in md_files if normalize_text(p.name).casefold() not in EXAMPLE_BRIEF_NAMES]
    tracked_by_path = {ep.get("source_path"): ep.get("episode_id") for ep in list_episodes()}

    items: list[dict[str, Any]] = []
    for vid in videos:
        vid_stem_nfc = normalize_text(vid.stem).casefold()
        # Pair priority: 1) <video_stem>.md, 2) ønsker.md/brief.md, 3) single non-example .md in inbox
        matched_brief: Path | None = None
        for md in user_briefs:
            if normalize_text(md.stem).casefold() == vid_stem_nfc:
                matched_brief = md
                break
        if matched_brief is None:
            for md in user_briefs:
                if normalize_text(md.stem).casefold() in ("ønsker", "oensker", "brief", "noter", "instruktioner"):
                    matched_brief = md
                    break
        if matched_brief is None and len(user_briefs) == 1:
            matched_brief = user_briefs[0]

        matched_tr: Path | None = None
        for tr in transcripts:
            if normalize_text(tr.stem).casefold() == vid_stem_nfc:
                matched_tr = tr
                break
        if matched_tr is None and len(videos) == 1 and len(transcripts) == 1:
            matched_tr = transcripts[0]

        resolved_vid = str(vid.resolve())
        items.append(
            {
                "video_path": resolved_vid,
                "filename": normalize_text(vid.name),
                "size_mb": round(vid.stat().st_size / (1024 * 1024), 2),
                "matched_brief_md": str(matched_brief.resolve()) if matched_brief else None,
                "matched_brief_preview": (
                    normalize_text(matched_brief.read_text(encoding="utf-8-sig", errors="replace"))[:400]
                    if matched_brief
                    else None
                ),
                "matched_transcript": str(matched_tr.resolve()) if matched_tr else None,
                "already_uploaded_episode_id": tracked_by_path.get(resolved_vid),
            }
        )

    return {
        "inbox_dir": str(root),
        "video_count": len(items),
        "brief_md_files": [str(p.resolve()) for p in user_briefs],
        "items": items,
    }


def upload_video(
    video_path: str | Path,
    *,
    title: str | None = None,
    guest: str = "",
    channel_goal: str = "YouTube Shorts",
    exclusions: str = "",
    notes: str = "",
    language: str = "da",
    transcript_path: str | Path | None = None,
    context_file: str | Path | None = None,
    episode_id: str | None = None,
) -> dict[str, Any]:
    """Command 1: Register a local video + user Danish .md earmark brief (never copies raw video into git)."""
    src = Path(video_path).expanduser().resolve()
    media_info = probe_media(src)

    clean_stem = normalize_text(src.stem)
    inferred_title = (
        normalize_text(title.strip())
        if title and title.strip()
        else clean_stem.replace("_", " ").replace("-", " ").strip()
    )
    today = dt.date.today().isoformat()
    ep_slug = slugify(episode_id) if episode_id else slugify(f"{today}_{clean_stem}", max_len=64)

    ep_path = episode_dir(ep_slug)
    if ep_path.exists() and not episode_id:
        ep_slug = slugify(f"{today}_{clean_stem}_{media_info['fingerprint'][:6]}", max_len=64)
        ep_path = episode_dir(ep_slug)
    ep_path.mkdir(parents=True, exist_ok=True)
    user_policy_dir()

    user_brief_src: str | None = None
    if context_file:
        ctx_src = Path(context_file).expanduser().resolve()
        if not ctx_src.is_file():
            raise FileNotFoundError(f"Brugerens .md-ønskeliste blev ikke fundet: {ctx_src}")
        context_md = normalize_text(ctx_src.read_text(encoding="utf-8-sig", errors="replace"))
        user_brief_src = str(ctx_src)
    else:
        context_md = _default_episode_context(inferred_title, guest, channel_goal, exclusions, notes, language)
    atomic_write_text(ep_path / "episode_context.md", context_md)

    saved_transcript_src: str | None = None
    if transcript_path:
        t_src = Path(transcript_path).expanduser().resolve()
        if not t_src.is_file():
            raise FileNotFoundError(f"Transskriptionsfil ikke fundet: {t_src}")
        dest = ep_path / f"imported_transcript{t_src.suffix.lower()}"
        shutil.copyfile(t_src, dest)
        saved_transcript_src = str(dest)

    episode_record: dict[str, Any] = {
        "schema_version": 1,
        "episode_id": ep_slug,
        "title": inferred_title,
        "guest": normalize_text(guest),
        "channel_goal": normalize_text(channel_goal),
        "language": language,
        "status": "uploaded",
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
        "source_path": str(src),
        "fingerprint": media_info["fingerprint"],
        "duration_sec": media_info["duration_sec"],
        "user_brief_path": user_brief_src,
        "imported_transcript": saved_transcript_src,
        "artifacts": {
            "media_info": str(ep_path / "media_info.json"),
            "episode_context": str(ep_path / "episode_context.md"),
        },
        "last_export_dir": None,
    }
    atomic_write_json(ep_path / "media_info.json", media_info)
    atomic_write_json(ep_path / "episode.json", episode_record)
    return episode_record


def _build_handoff_prompt(episode: dict[str, Any], candidates: dict[str, Any], transcript: dict[str, Any]) -> str:
    ep_id = episode["episode_id"]
    return (
        f"# Agent Handoff — Video Desk (`{ep_id}`)\n\n"
        f"Du klipper **{episode['title']}** (`{episode['duration_sec']}s`, sprog: `{episode.get('language', 'da')}`) via `videodesk` MCP.\n\n"
        "## Obligatorisk rækkefølge\n\n"
        f"1. Kald `videodesk_get_episode_context` med `{{\"episode_id\": \"{ep_id}\"}}` for at læse:\n"
        "   - Brugerens `.md`-ønskeliste (`episode_context_md`) — **højeste prioritet for øremærkninger og udeladelser!**\n"
        "   - `clip_policy.md` (dansk klippolitik), `energy_rubric.md` og `past_work.json`\n"
        f"   - `candidates.json` ({candidates.get('candidate_count', 0)} hotspots) & `transcript.json` ({transcript.get('segment_count', 0)} segmenter)\n"
        "2. Udarbejd `manifest.json` med præcise tidskoder fra transskriptionen (bevar danske `æ ø å` i titler og `hook_quote`; brug ASCII `ae`/`oe`/`aa` i `slug`).\n"
        f"3. Kald `videodesk_save_and_validate_manifest` med `{{\"episode_id\": \"{ep_id}\", \"manifest\": ...}}` indtil `valid: true`.\n"
        f"4. Kald `videodesk_render_clips` med `{{\"episode_id\": \"{ep_id}\"}}`.\n"
        f"   - Færdige klip lander i `{export_root()}/YYYY-MM-DD/{ep_id}/`.\n"
    )


def handle_episode(
    episode_id: str,
    *,
    transcript_path: str | Path | None = None,
    model_path: str | Path | None = None,
    language: str | None = None,
    window_sec: float = 10.0,
    skip_asr: bool = False,
) -> dict[str, Any]:
    """Command 2 ('Handle with Scripts'): deterministic telemetry, Danish ASR, turns, and candidates."""
    ep_path = episode_dir(episode_id)
    ep_json = ep_path / "episode.json"
    if not ep_json.is_file():
        raise FileNotFoundError(f"Ukendt episode_id {episode_id!r}. Kør 'upload' først.")

    episode = read_json(ep_json)
    media_info = read_json(ep_path / "media_info.json")
    src = Path(episode["source_path"])
    if not src.is_file():
        raise FileNotFoundError(f"Kilde-videoen findes ikke længere på {src}")

    effective_lang = (language or episode.get("language") or "da").strip()

    work_dir = ep_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    wav_path = work_dir / "audio_16k.wav"

    extract_wav_16k(src, wav_path)

    telemetry = analyze_audio_telemetry(
        wav_path,
        duration_sec=float(media_info["duration_sec"]),
        window_sec=window_sec,
    )

    effective_transcript = (
        Path(transcript_path).expanduser().resolve()
        if transcript_path
        else (Path(episode["imported_transcript"]) if episode.get("imported_transcript") else None)
    )
    transcript = transcribe_episode(
        wav_path=wav_path,
        work_dir=work_dir,
        transcript_path=effective_transcript,
        model_path=model_path,
        language=effective_lang,
        skip_asr=skip_asr,
    )

    diarization = build_diarization_turns(transcript.get("segments") or [])
    candidates = enrich_and_build_candidates(telemetry, transcript, diarization)

    atomic_write_json(ep_path / "energy_windows.json", telemetry)
    atomic_write_json(ep_path / "transcript.json", transcript)
    atomic_write_json(ep_path / "diarization.json", diarization)
    atomic_write_json(ep_path / "candidates.json", candidates)

    handoff = _build_handoff_prompt(episode, candidates, transcript)
    atomic_write_text(ep_path / "handoff_prompt.md", handoff)

    episode["status"] = "ready_for_agent"
    episode["language"] = effective_lang
    episode["updated_at"] = _utc_now()
    episode["asr_status"] = transcript.get("status")
    episode["asr_source"] = transcript.get("source")
    episode["candidate_count"] = candidates.get("candidate_count", 0)
    episode["artifacts"].update(
        {
            "wav_16k": str(wav_path),
            "energy_windows": str(ep_path / "energy_windows.json"),
            "transcript": str(ep_path / "transcript.json"),
            "diarization": str(ep_path / "diarization.json"),
            "candidates": str(ep_path / "candidates.json"),
            "handoff_prompt": str(ep_path / "handoff_prompt.md"),
        }
    )
    atomic_write_json(ep_json, episode)

    return {
        "episode": episode,
        "summary": {
            "language": effective_lang,
            "duration_sec": media_info["duration_sec"],
            "integrated_lufs": telemetry["integrated_lufs"],
            "overall_silence_ratio": telemetry["overall_silence_ratio"],
            "window_count": len(telemetry["windows"]),
            "asr_status": transcript["status"],
            "asr_source": transcript["source"],
            "asr_note": transcript.get("note"),
            "segment_count": transcript["segment_count"],
            "turn_count": diarization.get("turn_count", 0),
            "candidate_count": candidates["candidate_count"],
            "handoff_prompt": str(ep_path / "handoff_prompt.md"),
        },
    }


def list_episodes() -> list[dict[str, Any]]:
    root = episodes_dir()
    items: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        ep_json = child / "episode.json"
        if child.is_dir() and ep_json.is_file():
            items.append(read_json(ep_json))
    items.sort(key=lambda e: e.get("updated_at", ""), reverse=True)
    return items


def get_episode_status(episode_id: str) -> dict[str, Any]:
    ep_path = episode_dir(episode_id)
    ep_json = ep_path / "episode.json"
    if not ep_json.is_file():
        raise FileNotFoundError(f"Ukendt episode_id {episode_id!r}")
    data: dict[str, Any] = {"episode": read_json(ep_json)}
    if (ep_path / "manifest.json").is_file():
        data["manifest"] = read_json(ep_path / "manifest.json")
    if (ep_path / "last_qa_report.json").is_file():
        data["last_qa_report"] = read_json(ep_path / "last_qa_report.json")
    return data


def get_episode_context(
    episode_id: str,
    *,
    include_transcript: bool = True,
    include_energy_windows: bool = True,
    start_sec: float | None = None,
    end_sec: float | None = None,
    max_segments: int = 250,
) -> dict[str, Any]:
    """Assemble the complete structured editorial packet (Danish brief + policies + telemetry)."""
    ep_path = episode_dir(episode_id)
    ep_json = ep_path / "episode.json"
    if not ep_json.is_file():
        raise FileNotFoundError(f"Ukendt episode_id {episode_id!r}")

    pol_dir = user_policy_dir()
    episode = read_json(ep_json)
    media_info = read_json(ep_path / "media_info.json")
    episode_context_md = normalize_text((ep_path / "episode_context.md").read_text(encoding="utf-8-sig"))

    packet: dict[str, Any] = {
        "episode": episode,
        "media_info": media_info,
        "policy": {
            "clip_policy_md": normalize_text((pol_dir / "clip_policy.md").read_text(encoding="utf-8-sig")),
            "energy_rubric_md": normalize_text((pol_dir / "energy_rubric.md").read_text(encoding="utf-8-sig")),
            "past_work": read_json(pol_dir / "past_work.json"),
        },
        "episode_context_md": episode_context_md,
        "candidates": read_json(ep_path / "candidates.json") if (ep_path / "candidates.json").is_file() else None,
        "diarization_summary": None,
        "transcript": None,
        "energy_windows": None,
    }

    if (ep_path / "diarization.json").is_file():
        diar = read_json(ep_path / "diarization.json")
        packet["diarization_summary"] = {
            "mode": diar.get("mode"),
            "speaker_count": diar.get("speaker_count"),
            "turn_count": diar.get("turn_count"),
        }

    if include_transcript and (ep_path / "transcript.json").is_file():
        tr = read_json(ep_path / "transcript.json")
        segs = tr.get("segments") or []
        if start_sec is not None:
            segs = [s for s in segs if float(s["end_sec"]) >= start_sec]
        if end_sec is not None:
            segs = [s for s in segs if float(s["start_sec"]) <= end_sec]
        truncated = len(segs) > max_segments
        packet["transcript"] = {
            "status": tr.get("status"),
            "source": tr.get("source"),
            "language": tr.get("language"),
            "note": tr.get("note"),
            "total_segments": len(tr.get("segments") or []),
            "returned_segments": min(len(segs), max_segments),
            "truncated": truncated,
            "segments": [
                {
                    "id": s["id"],
                    "start_sec": s["start_sec"],
                    "end_sec": s["end_sec"],
                    "speaker": s.get("speaker"),
                    "text": s["text"],
                }
                for s in segs[:max_segments]
            ],
        }

    if include_energy_windows and (ep_path / "energy_windows.json").is_file():
        ew = read_json(ep_path / "energy_windows.json")
        wins = ew.get("windows") or []
        if start_sec is not None:
            wins = [w for w in wins if float(w["end_sec"]) >= start_sec]
        if end_sec is not None:
            wins = [w for w in wins if float(w["start_sec"]) <= end_sec]
        packet["energy_windows"] = {
            "integrated_lufs": ew.get("integrated_lufs"),
            "true_peak_db": ew.get("true_peak_db"),
            "overall_silence_ratio": ew.get("overall_silence_ratio"),
            "window_count": len(wins),
            "windows": wins,
        }

    return packet
