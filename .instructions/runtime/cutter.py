"""Deterministic frame-accurate ffmpeg cutter, audio hygiene pass, QA gate, and Danish-safe export packager."""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from typing import Any

from .manifest import hook_matches_transcript, slice_transcript_to_srt, validate_manifest
from .media import find_binary, probe_clip_audio_qa, probe_media, run_cmd
from .paths import atomic_write_json, atomic_write_text, dated_export_dir, ensure_within, episode_dir, read_json

TARGET_LUFS = -16.0
TARGET_TP_DB = -1.5
TARGET_LRA = 11.0
FADE_IN_SEC = 0.03
FADE_OUT_SEC = 0.05


def _build_clip_readme(
    episode: dict[str, Any],
    clip: dict[str, Any],
    qa: dict[str, Any],
    episode_context_md: str,
) -> str:
    flags = ", ".join(clip.get("overlap_flags") or []) or "ingen"
    qa_status = "GODKENDT" if qa["passed"] else "ADVARSEL"
    qa_issues = "\n".join(f"- {issue}" for issue in qa["issues"]) if qa["issues"] else "- Ingen"
    return (
        f"# {clip['index']:02d} — {clip['title']}\n\n"
        f"- **Episode:** {episode['title']} (`{episode['episode_id']}`)\n"
        f"- **Gæst / deltagere:** {episode.get('guest') or 'Ikke angivet'}\n"
        f"- **Kanalmål:** {clip.get('channel_goal') or episode.get('channel_goal') or 'Ikke angivet'}\n"
        f"- **Tidsvindue i råfil:** `{clip['start_sec']:.3f}s` → `{clip['end_sec']:.3f}s` "
        f"(med pre/post-roll `{clip['padded_start_sec']:.3f}s` → `{clip['padded_end_sec']:.3f}s`, "
        f"`{clip['padded_duration_sec']:.2f}s`)\n"
        f"- **Tillid:** `{clip['confidence']:.2f}` | **Replikskift:** `{clip['speaker_turns']}` | **Markeringer:** `{flags}`\n\n"
        f"## Redaktionel idé\n\n{clip['idea']}\n\n"
        f"## Hook-citat\n\n> {clip['hook_quote']}\n\n"
        f"## Energi- og kadencebegrundelse\n\n{clip['energy_rationale']}\n\n"
        + (f"## Klippenoter\n\n{clip['editor_notes']}\n\n" if clip.get("editor_notes") else "")
        + f"## Automatisk QA-tjek: {qa_status}\n\n"
        f"- **Klippets varighed:** `{qa['actual_duration_sec']:.3f}s` (mål `{qa['expected_duration_sec']:.3f}s`, afvigelse `{qa['duration_drift_ms']}ms`)\n"
        f"- **Filstørrelse:** `{qa['file_size_bytes']:,}` bytes\n"
        f"- **Lydstyrke / True Peak:** `{qa['integrated_lufs']} LUFS` / `{qa['true_peak_db']} dBFS`\n"
        f"- **Stilhedsandel:** `{qa['silence_pct']}%`\n"
        f"- **Hook-match mod transskription:** `{qa['hook_match_ratio']:.0%}` ({'ok' if qa['hook_matched'] else 'AFVIGELSE'})\n"
        f"- **Bemærkninger:**\n{qa_issues}\n\n"
        f"## Brugerens ønskeliste / episode-brief\n\n{episode_context_md.strip()}\n"
    )


def _render_single_clip(
    ffmpeg: str,
    source_path: Path,
    out_mp4: Path,
    start_sec: float,
    duration_sec: float,
    *,
    has_video: bool,
    has_audio: bool,
    normalize_audio: bool = True,
) -> None:
    """Frame-accurate re-encode (never -c copy) with EBU R128 loudnorm + micro-fades."""
    fade_out_start = max(0.0, round(duration_sec - FADE_OUT_SEC, 3))
    cmd: list[str] = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-ss",
        f"{start_sec:.3f}",
        "-i",
        str(source_path),
        "-t",
        f"{duration_sec:.3f}",
    ]

    if has_video:
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
        ]
    else:
        cmd += ["-vn"]

    if has_audio:
        af_parts: list[str] = []
        if normalize_audio:
            af_parts.append(f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP_DB}:LRA={TARGET_LRA}")
        if duration_sec > (FADE_IN_SEC + FADE_OUT_SEC + 0.1):
            af_parts.append(f"afade=t=in:st=0:d={FADE_IN_SEC}")
            af_parts.append(f"afade=t=out:st={fade_out_start:.3f}:d={FADE_OUT_SEC}")
        if af_parts:
            cmd += ["-af", ",".join(af_parts)]
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        cmd += ["-an"]

    cmd += ["-movflags", "+faststart", str(out_mp4)]
    proc = run_cmd(cmd, timeout=1800)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg klipning fejlede ({proc.returncode}): {proc.stderr[-800:]}")


def _render_contact_sheet(ffmpeg: str, clip_mp4: Path, out_jpg: Path, duration_sec: float) -> bool:
    interval = max(0.5, duration_sec / 4.0)
    proc = run_cmd(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(clip_mp4),
            "-vf",
            f"fps=1/{interval:.3f},scale=320:-1,tile=2x2",
            "-frames:v",
            "1",
            str(out_jpg),
        ],
        timeout=120,
    )
    return proc.returncode == 0 and out_jpg.is_file()


def _run_qa_gate(
    clip_mp4: Path,
    clip: dict[str, Any],
    transcript_segments: list[dict[str, Any]],
    has_audio: bool,
) -> dict[str, Any]:
    issues: list[str] = []
    if not clip_mp4.is_file():
        return {
            "passed": False,
            "issues": ["klipfil mangler efter rendering"],
            "file_size_bytes": 0,
            "expected_duration_sec": clip["padded_duration_sec"],
            "actual_duration_sec": 0.0,
            "duration_drift_ms": int(round(clip["padded_duration_sec"] * 1000)),
            "integrated_lufs": -70.0,
            "true_peak_db": 0.0,
            "silence_pct": 100,
            "hook_matched": False,
            "hook_match_ratio": 0.0,
        }

    size_bytes = clip_mp4.stat().st_size
    if size_bytes <= 1024:
        issues.append(f"fil for lille ({size_bytes} bytes)")

    probed = probe_media(clip_mp4)
    actual_dur = float(probed["duration_sec"])
    expected_dur = float(clip["padded_duration_sec"])
    drift_ms = abs(int(round((actual_dur - expected_dur) * 1000)))
    if drift_ms > 750:
        issues.append(f"varighedsafvigelse {drift_ms}ms over 750ms grænse (forventet {expected_dur:.2f}s, fik {actual_dur:.2f}s)")

    if has_audio:
        audio_qa = probe_clip_audio_qa(clip_mp4, actual_dur)
        silence_pct = int(audio_qa["silence_pct"])
        peak_db_tenths = int(audio_qa["peak_db_tenths"])
        integrated_lufs = float(audio_qa["integrated_lufs"])
        true_peak_db = float(audio_qa["true_peak_db"])
        if silence_pct > 65:
            issues.append(f"klippet er overvejende tavst ({silence_pct}% > 65%)")
        if peak_db_tenths > -1:
            issues.append(f"lyd-clipping opdaget (true peak {true_peak_db:.2f} dBFS > -0.1 dBFS)")
    else:
        silence_pct = 0
        integrated_lufs = -70.0
        true_peak_db = -1.0

    hook_matched, hook_ratio, hook_detail = hook_matches_transcript(
        clip["hook_quote"],
        transcript_segments,
        float(clip["start_sec"]),
        float(clip["end_sec"]),
    )
    if not hook_matched:
        issues.append(hook_detail)

    return {
        "passed": len(issues) == 0,
        "issues": issues,
        "file_size_bytes": size_bytes,
        "expected_duration_sec": expected_dur,
        "actual_duration_sec": actual_dur,
        "duration_drift_ms": drift_ms,
        "integrated_lufs": integrated_lufs,
        "true_peak_db": true_peak_db,
        "silence_pct": silence_pct,
        "hook_matched": hook_matched,
        "hook_match_ratio": hook_ratio,
    }


def render_clips(
    episode_id: str,
    *,
    export_date: str | None = None,
    normalize_audio: bool = True,
    contact_sheet: bool = False,
) -> dict[str, Any]:
    """Render validated clips into ~/Downloads/Video Desk/YYYY-MM-DD/<episode_id>/."""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg blev ikke fundet i .instructions/bin/.")

    ep_path = episode_dir(episode_id)
    ep_json = ep_path / "episode.json"
    manifest_json = ep_path / "manifest.json"
    if not ep_json.is_file():
        raise FileNotFoundError(f"Ukendt episode_id {episode_id!r}")
    if not manifest_json.is_file():
        raise FileNotFoundError(f"Ingen valideret manifest.json fundet for {episode_id!r}. Validér manifestet først.")

    episode = read_json(ep_json)
    media_info = read_json(ep_path / "media_info.json")
    manifest = read_json(manifest_json)
    transcript_segments: list[dict[str, Any]] = []
    if (ep_path / "transcript.json").is_file():
        transcript_segments = read_json(ep_path / "transcript.json").get("segments") or []
    episode_context_md = (ep_path / "episode_context.md").read_text(encoding="utf-8-sig")

    source_path = Path(episode["source_path"])
    if not source_path.is_file():
        raise FileNotFoundError(f"Kildefilen mangler på {source_path}")

    check = validate_manifest(
        manifest,
        media_duration_sec=float(media_info["duration_sec"]),
        transcript_segments=transcript_segments,
    )
    if not check["valid"] or check["normalized_manifest"] is None:
        raise ValueError("Manifest fejlede validering før klipning: " + "; ".join(check["errors"]))
    norm_manifest = check["normalized_manifest"]

    out_dir = dated_export_dir(episode["episode_id"], export_date=export_date)
    out_dir.mkdir(parents=True, exist_ok=True)

    has_video = bool(media_info.get("has_video", True))
    has_audio = bool(media_info.get("has_audio", True))

    clip_results: list[dict[str, Any]] = []
    all_passed = True

    for clip in norm_manifest["clips"]:
        folder_name = f"{clip['index']:02d}_{clip['slug']}"
        clip_dir = ensure_within(out_dir, out_dir / folder_name)
        if clip_dir.exists():
            shutil.rmtree(clip_dir)
        clip_dir.mkdir(parents=True, exist_ok=True)

        clip_mp4 = clip_dir / ("clip.mp4" if has_video else "clip.m4a")
        _render_single_clip(
            ffmpeg,
            source_path,
            clip_mp4,
            start_sec=float(clip["padded_start_sec"]),
            duration_sec=float(clip["padded_duration_sec"]),
            has_video=has_video,
            has_audio=has_audio,
            normalize_audio=normalize_audio,
        )

        qa = _run_qa_gate(clip_mp4, clip, transcript_segments, has_audio=has_audio)
        if not qa["passed"]:
            all_passed = False

        srt_text = slice_transcript_to_srt(
            transcript_segments,
            cut_start_sec=float(clip["padded_start_sec"]),
            cut_end_sec=float(clip["padded_end_sec"]),
        )
        srt_path = clip_dir / "transcript.srt"
        # UTF-8 with BOM ensures Premiere Pro & DaVinci Resolve display Danish æ/ø/å cleanly
        atomic_write_text(srt_path, srt_text, utf8_bom=True)

        readme_text = _build_clip_readme(episode, clip, qa, episode_context_md)
        readme_path = clip_dir / "README.md"
        atomic_write_text(readme_path, readme_text)

        sheet_path: str | None = None
        if contact_sheet and has_video:
            jpg = clip_dir / "contact_sheet.jpg"
            if _render_contact_sheet(ffmpeg, clip_mp4, jpg, float(qa["actual_duration_sec"] or clip["padded_duration_sec"])):
                sheet_path = str(jpg)

        clip_results.append(
            {
                "index": clip["index"],
                "slug": clip["slug"],
                "title": clip["title"],
                "folder": str(clip_dir),
                "clip_file": str(clip_mp4),
                "readme_file": str(readme_path),
                "transcript_srt": str(srt_path),
                "contact_sheet": sheet_path,
                "qa": qa,
            }
        )

    report = {
        "episode_id": episode["episode_id"],
        "rendered_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "export_dir": str(out_dir),
        "all_qa_passed": all_passed,
        "clip_count": len(clip_results),
        "clips": clip_results,
    }

    export_manifest = dict(norm_manifest)
    export_manifest["qa_report"] = report
    atomic_write_json(out_dir / "manifest.json", export_manifest)
    atomic_write_json(ep_path / "last_qa_report.json", report)

    episode["status"] = "rendered" if all_passed else "rendered_with_qa_warnings"
    episode["updated_at"] = report["rendered_at"]
    episode["last_export_dir"] = str(out_dir)
    atomic_write_json(ep_json, episode)
    return report
