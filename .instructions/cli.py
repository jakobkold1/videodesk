#!/usr/bin/env python3
"""Video Desk CLI (Danish-first, zero external Python dependencies)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_INST_DIR = Path(__file__).resolve().parent
if str(_INST_DIR) not in sys.path:
    sys.path.insert(0, str(_INST_DIR))

from mcp_server import serve_stdio
from runtime.cutter import render_clips
from runtime.feedback import record_feedback
from runtime.ingest import (
    get_episode_context,
    get_episode_status,
    handle_episode,
    list_episodes,
    scan_inbox,
    upload_video,
)
from runtime.manifest import save_and_validate_manifest
from runtime.media import doctor


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="videodesk",
        description="Video Desk (Danish-first): deterministic signal extraction + MCP editorial clipping.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("inbox", help="Scan ~/Downloads/Video Desk/Indbakke/ for videos + Danish .md briefs.")

    up = sub.add_parser("upload", help="Command 1: Register a local video and attach a Danish .md brief.")
    up.add_argument("video", help="Path to local video or audio file.")
    up.add_argument("--title", help="Episode title (defaults to filename).")
    up.add_argument("--guest", default="", help="Guest name/bio.")
    up.add_argument("--goal", default="YouTube Shorts", help="Primary channel goal (single rubric).")
    up.add_argument("--exclusions", default="", help="Sponsor/embargo exclusions.")
    up.add_argument("--notes", default="", help="Editorial stakes/context notes.")
    up.add_argument("--language", default="da", help="Spoken language (default: da).")
    up.add_argument("--transcript", help="Optional sidecar transcript (.srt, .vtt, or .json).")
    up.add_argument("--context", help="Optional user Danish .md earmark brief file.")
    up.add_argument("--id", dest="episode_id", help="Optional custom episode_id slug.")
    up.add_argument("--json", action="store_true", help="Output raw JSON.")

    hd = sub.add_parser("handle", help="Command 2 ('Handle with Scripts'): extract telemetry, Danish ASR, candidates, and handoff.")
    hd.add_argument("episode_id", help="Tracked episode ID from 'upload'.")
    hd.add_argument("--transcript", help="Optional sidecar transcript (.srt, .vtt, or .json).")
    hd.add_argument("--model", help="Optional multilingual whisper.cpp GGML .bin model path.")
    hd.add_argument("--language", default=None, help="Whisper language code (defaults to episode language, 'da').")
    hd.add_argument("--window-sec", type=float, default=10.0, help="Loudness/cadence window size in seconds.")
    hd.add_argument("--skip-asr", action="store_true", help="Skip local ASR and extract audio telemetry only.")
    hd.add_argument("--json", action="store_true", help="Output raw JSON.")

    ep = sub.add_parser("episodes", help="List all tracked episodes and their status.")
    ep.add_argument("--json", action="store_true")

    st = sub.add_parser("status", help="Show status, manifest, and QA report for one episode.")
    st.add_argument("episode_id")

    ctx = sub.add_parser("context", help="Print the full editorial context packet JSON for an episode.")
    ctx.add_argument("episode_id")
    ctx.add_argument("--start-sec", type=float)
    ctx.add_argument("--end-sec", type=float)
    ctx.add_argument("--max-segments", type=int, default=250)

    val = sub.add_parser("validate", help="Validate and save a manifest.json for an episode.")
    val.add_argument("episode_id")
    val.add_argument("manifest_path", help="Path to manifest.json file.")

    ren = sub.add_parser("render", help="Run the deterministic cutter + QA gate into ~/Downloads/Video Desk/YYYY-MM-DD/.")
    ren.add_argument("episode_id")
    ren.add_argument("--date", dest="export_date", help="Override YYYY-MM-DD export date folder.")
    ren.add_argument("--no-normalize", action="store_true", help="Disable EBU R128 loudness normalization.")
    ren.add_argument("--contact-sheet", action="store_true", help="Render 2x2 contact_sheet.jpg preview per clip.")

    fb = sub.add_parser("feedback", help="Record winner/reject review lesson into local past_work.json.")
    fb.add_argument("episode_id")
    fb.add_argument("clip_slug")
    fb.add_argument("--verdict", required=True, choices=["winner", "reject"])
    fb.add_argument("--note", required=True, help="1–2 lines explaining why it worked or felt flat.")
    fb.add_argument("--topic", default="")
    fb.add_argument("--guest", default="")
    fb.add_argument("--append-policy", action="store_true", help="Also append a line to user clip_policy.md.")

    sub.add_parser("mcp", help="Run the zero-dependency Video Desk stdio MCP server.")
    sub.add_parser("doctor", help="Check bundled ffmpeg, ffprobe, whisper-cli, Danish GGML model, and folders.")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "mcp":
        return serve_stdio()

    if args.command == "doctor":
        info = doctor()
        _print_json(info)
        return 0 if info["ok"] else 1

    if args.command == "inbox":
        _print_json(scan_inbox())
        return 0

    if args.command == "upload":
        rec = upload_video(
            args.video,
            title=args.title,
            guest=args.guest,
            channel_goal=args.goal,
            exclusions=args.exclusions,
            notes=args.notes,
            language=args.language,
            transcript_path=args.transcript,
            context_file=args.context,
            episode_id=args.episode_id,
        )
        if args.json:
            _print_json(rec)
        else:
            print(f"Registreret episode: {rec['episode_id']}")
            print(f"  Titel:  {rec['title']} ({rec['duration_sec']}s, sprog: {rec['language']})")
            print(f"  Fil:    {rec['source_path']}")
            print(f"  Brief:  {rec['artifacts']['episode_context']}")
        return 0

    if args.command == "handle":
        res = handle_episode(
            args.episode_id,
            transcript_path=args.transcript,
            model_path=args.model,
            language=args.language,
            window_sec=args.window_sec,
            skip_asr=args.skip_asr,
        )
        if args.json:
            _print_json(res)
        else:
            s = res["summary"]
            print(f"Behandlet med scripts: {res['episode']['episode_id']} (sprog: {s['language']})")
            print(f"  Lydstyrke:  {s['integrated_lufs']} LUFS | Stilhed: {s['overall_silence_ratio']:.0%}")
            print(f"  ASR:        {s['asr_status']} ({s['asr_source']}) — {s['segment_count']} segmenter, {s['turn_count']} skift")
            if s.get("asr_note"):
                print(f"  Bemærkning: {s['asr_note']}")
            print(f"  Kandidater: {s['candidate_count']} hotspots forfiltreret")
        return 0

    if args.command == "episodes":
        eps = list_episodes()
        if args.json:
            _print_json(eps)
        elif not eps:
            print("Ingen episoder endnu.")
        else:
            for e in eps:
                export_str = f" -> {e['last_export_dir']}" if e.get("last_export_dir") else ""
                print(f"{e['episode_id']}  [{e['status']}]  {e['duration_sec']}s  {e['title']}{export_str}")
        return 0

    if args.command == "status":
        _print_json(get_episode_status(args.episode_id))
        return 0

    if args.command == "context":
        _print_json(
            get_episode_context(
                args.episode_id,
                start_sec=args.start_sec,
                end_sec=args.end_sec,
                max_segments=args.max_segments,
            )
        )
        return 0

    if args.command == "validate":
        manifest_obj = json.loads(Path(args.manifest_path).expanduser().read_text(encoding="utf-8-sig"))
        res = save_and_validate_manifest(args.episode_id, manifest_obj)
        _print_json(res)
        return 0 if res["valid"] else 2

    if args.command == "render":
        report = render_clips(
            args.episode_id,
            export_date=args.export_date,
            normalize_audio=not args.no_normalize,
            contact_sheet=args.contact_sheet,
        )
        _print_json(report)
        return 0 if report["all_qa_passed"] else 2

    if args.command == "feedback":
        res = record_feedback(
            episode_id=args.episode_id,
            clip_slug=args.clip_slug,
            verdict=args.verdict,
            note=args.note,
            topic=args.topic,
            guest=args.guest,
            append_policy_example=args.append_policy,
        )
        _print_json(res)
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
