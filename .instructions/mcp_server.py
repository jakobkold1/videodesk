#!/usr/bin/env python3
"""Zero-dependency stdio MCP server (JSON-RPC 2.0) for Video Desk (Danish-first, read-only .instructions)."""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

# Support running directly from `.instructions/mcp_server.py` under `python3 -I`
_INST_DIR = Path(__file__).resolve().parent
if str(_INST_DIR) not in sys.path:
    sys.path.insert(0, str(_INST_DIR))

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

SERVER_INFO = {"name": "videodesk", "version": "0.2.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "videodesk_scan_inbox",
        "description": "Scan ~/Downloads/Video Desk/Indbakke/ for dropped video files and pair them with the user's Danish .md earmark brief (ønsker.md / brief.md / <video>.md) and optional transcript.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "videodesk_doctor",
        "description": "Verify bundled zero-Homebrew binaries (ffmpeg, ffprobe, whisper-cli), Danish multilingual Whisper model, and folder paths.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "videodesk_list_episodes",
        "description": "List all tracked Video Desk episodes, their pipeline status, duration, and export folder.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "videodesk_upload_video",
        "description": "Command 1: Register a local video file and attach the user's Danish .md earmark brief (context_file).",
        "inputSchema": {
            "type": "object",
            "required": ["video_path"],
            "properties": {
                "video_path": {"type": "string", "description": "Absolute path to the local video/audio file."},
                "context_file": {"type": "string", "description": "Path to user's Danish .md earmark brief (from videodesk_scan_inbox)."},
                "title": {"type": "string", "description": "Human-readable episode title (Danish æ/ø/å supported)."},
                "guest": {"type": "string", "description": "Guest name(s) or bio summary."},
                "channel_goal": {"type": "string", "description": "Single channel goal (e.g. YouTube Shorts, Reels, LinkedIn)."},
                "exclusions": {"type": "string", "description": "Sponsor reads, embargoes, or off-limits sections."},
                "notes": {"type": "string", "description": "Editorial stakes or episode notes."},
                "language": {"type": "string", "default": "da", "description": "Spoken language ('da' default for Danish, or 'auto'/'en')."},
                "transcript_path": {"type": "string", "description": "Optional sidecar .srt, .vtt, or .json transcript path."},
                "episode_id": {"type": "string", "description": "Optional custom safe slug for the episode."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "videodesk_handle_episode",
        "description": "Command 2 ('Handle with Scripts'): Run deterministic WAV extraction, EBU R128 loudness & silence telemetry, bundled Danish whisper-cli ASR (or sidecar transcript), turn segmentation, and candidate pre-filtering.",
        "inputSchema": {
            "type": "object",
            "required": ["episode_id"],
            "properties": {
                "episode_id": {"type": "string", "description": "Tracked episode ID from upload or list_episodes."},
                "transcript_path": {"type": "string", "description": "Optional .srt/.vtt/.json transcript override."},
                "model_path": {"type": "string", "description": "Optional multilingual whisper.cpp GGML .bin model path."},
                "language": {"type": "string", "default": "da", "description": "ASR language code ('da' default for Danish, or 'auto'/'en')."},
                "window_sec": {"type": "number", "description": "Telemetry window size in seconds (default 10.0)."},
                "skip_asr": {"type": "boolean", "description": "Skip local ASR if you only need loudness/silence telemetry."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "videodesk_get_episode_context",
        "description": "Read the full editorial context packet: user's Danish .md brief (episode_context_md), clip_policy.md, energy_rubric.md, past_work.json, candidates.json, and transcript/energy windows.",
        "inputSchema": {
            "type": "object",
            "required": ["episode_id"],
            "properties": {
                "episode_id": {"type": "string"},
                "include_transcript": {"type": "boolean", "default": True},
                "include_energy_windows": {"type": "boolean", "default": True},
                "start_sec": {"type": "number", "description": "Optional filter start time in seconds."},
                "end_sec": {"type": "number", "description": "Optional filter end time in seconds."},
                "max_segments": {"type": "integer", "default": 250, "description": "Max transcript segments returned per call."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "videodesk_save_and_validate_manifest",
        "description": "Strictly validate a proposed manifest.json (schema, duration bounds, overlaps, ASCII slugs, Danish æ/ø/å hook_quote transcript alignment) before touching video.",
        "inputSchema": {
            "type": "object",
            "required": ["episode_id", "manifest"],
            "properties": {
                "episode_id": {"type": "string"},
                "manifest": {
                    "type": "object",
                    "description": "Clip manifest with clips[] (slug, title, start_sec, end_sec, hook_quote, energy_rationale, speaker_turns, confidence, overlap_flags) and rejected_candidates[].",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "videodesk_render_clips",
        "description": "Run the deterministic bundled ffmpeg cutter + EBU R128 loudnorm + micro-fades + automated QA gate, packaging clip.mp4, Danish README.md, UTF-8-BOM transcript.srt, and manifest.json into ~/Downloads/Video Desk/YYYY-MM-DD/<episode_id>/.",
        "inputSchema": {
            "type": "object",
            "required": ["episode_id"],
            "properties": {
                "episode_id": {"type": "string"},
                "export_date": {"type": "string", "description": "Optional YYYY-MM-DD export folder date (defaults to today)."},
                "normalize_audio": {"type": "boolean", "default": True},
                "contact_sheet": {"type": "boolean", "default": False, "description": "Also render a 2x2 preview contact_sheet.jpg per clip."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "videodesk_get_episode_status",
        "description": "Inspect an episode's current status, validated manifest, and latest QA report.",
        "inputSchema": {
            "type": "object",
            "required": ["episode_id"],
            "properties": {"episode_id": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "videodesk_record_feedback",
        "description": "Record human review feedback (winner or reject) into persistent ~/Library/Application Support/VideoDesk/policy/ (never modifies read-only .instructions/).",
        "inputSchema": {
            "type": "object",
            "required": ["episode_id", "clip_slug", "verdict", "note"],
            "properties": {
                "episode_id": {"type": "string"},
                "clip_slug": {"type": "string"},
                "verdict": {"type": "string", "enum": ["winner", "reject"]},
                "note": {"type": "string", "description": "1–2 concise lines (Danish or English) on why it worked or felt flat."},
                "topic": {"type": "string"},
                "guest": {"type": "string"},
                "append_policy_example": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
]


def _call_tool(name: str, args: dict[str, Any]) -> Any:
    if name == "videodesk_scan_inbox":
        return scan_inbox()
    if name == "videodesk_doctor":
        return doctor()
    if name == "videodesk_list_episodes":
        return {"episodes": list_episodes()}
    if name == "videodesk_upload_video":
        return upload_video(
            args["video_path"],
            title=args.get("title"),
            guest=args.get("guest", ""),
            channel_goal=args.get("channel_goal", "YouTube Shorts"),
            exclusions=args.get("exclusions", ""),
            notes=args.get("notes", ""),
            language=args.get("language", "da"),
            transcript_path=args.get("transcript_path"),
            context_file=args.get("context_file"),
            episode_id=args.get("episode_id"),
        )
    if name == "videodesk_handle_episode":
        return handle_episode(
            args["episode_id"],
            transcript_path=args.get("transcript_path"),
            model_path=args.get("model_path"),
            language=args.get("language"),
            window_sec=float(args.get("window_sec", 10.0)),
            skip_asr=bool(args.get("skip_asr", False)),
        )
    if name == "videodesk_get_episode_context":
        return get_episode_context(
            args["episode_id"],
            include_transcript=bool(args.get("include_transcript", True)),
            include_energy_windows=bool(args.get("include_energy_windows", True)),
            start_sec=args.get("start_sec"),
            end_sec=args.get("end_sec"),
            max_segments=int(args.get("max_segments", 250)),
        )
    if name == "videodesk_save_and_validate_manifest":
        return save_and_validate_manifest(args["episode_id"], args["manifest"])
    if name == "videodesk_render_clips":
        return render_clips(
            args["episode_id"],
            export_date=args.get("export_date"),
            normalize_audio=bool(args.get("normalize_audio", True)),
            contact_sheet=bool(args.get("contact_sheet", False)),
        )
    if name == "videodesk_get_episode_status":
        return get_episode_status(args["episode_id"])
    if name == "videodesk_record_feedback":
        return record_feedback(
            episode_id=args["episode_id"],
            clip_slug=args["clip_slug"],
            verdict=args["verdict"],
            note=args["note"],
            topic=args.get("topic", ""),
            guest=args.get("guest", ""),
            append_policy_example=bool(args.get("append_policy_example", False)),
        )
    raise ValueError(f"Unknown tool: {name!r}")


def dispatch_request(req: dict[str, Any]) -> dict[str, Any] | None:
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized" or (isinstance(method, str) and method.startswith("notifications/")):
        return None

    if method == "initialize":
        client_version = params.get("protocolVersion") if isinstance(params, dict) else None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_version or PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = params.get("name") if isinstance(params, dict) else None
        tool_args = params.get("arguments") if isinstance(params, dict) else {}
        if not isinstance(tool_args, dict):
            tool_args = {}
        try:
            payload = _call_tool(str(tool_name), tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            err_body = {"error": str(exc), "type": type(exc).__name__}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_body, indent=2, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        try:
            resp = dispatch_request(req)
        except Exception as exc:
            sys.stderr.write(traceback.format_exc())
            resp = {
                "jsonrpc": "2.0",
                "id": req.get("id") if isinstance(req, dict) else None,
                "error": {"code": -32603, "message": str(exc)},
            }

        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
