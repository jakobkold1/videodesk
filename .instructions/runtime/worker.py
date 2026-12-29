"""Hidden Claude CLI worker + MCP orchestrator with structured JSONL progress events for Video Desk.app."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from .cutter import render_clips
from .gdrive import download_drive_file, is_drive_link
from .ingest import get_episode_status, handle_episode, upload_video
from .paths import INSTRUCTIONS_ROOT, atomic_write_json, atomic_write_text, episode_dir, normalize_text, state_root

CLAUDE_SEARCH_PATHS = (
    Path.home() / ".local" / "bin" / "claude",
    Path.home() / ".claude" / "local" / "claude",
    Path("/opt/homebrew/bin/claude"),
    Path("/usr/local/bin/claude"),
)


def find_claude_binary() -> str | None:
    for cand in CLAUDE_SEARCH_PATHS:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("claude")


def _claude_env() -> dict[str, str]:
    env = dict(os.environ)
    extra = [str(Path.home() / ".local" / "bin"), str(Path.home() / ".claude" / "local"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    existing = env.get("PATH", "")
    env["PATH"] = ":".join(extra + ([existing] if existing else []))
    return env


def claude_status() -> dict[str, Any]:
    """Check whether Claude Code CLI is installed and authenticated (Pro/Max OAuth or API key)."""
    claude_bin = find_claude_binary()
    if not claude_bin:
        return {
            "installed": False,
            "authenticated": False,
            "binary": None,
            "account": None,
            "note": "Claude CLI er ikke installeret endnu. Klik 'Forbind Claude' for 1-kliks opsætning.",
        }

    # Check auth status cleanly without hanging on interactive prompts
    authenticated = False
    account: str | None = None
    try:
        proc = subprocess.run(
            [claude_bin, "auth", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            env=_claude_env(),
            check=False,
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode == 0 and raw:
            try:
                parsed = json.loads(raw)
                authenticated = bool(parsed.get("loggedIn") or parsed.get("authenticated") or parsed.get("email"))
                account = parsed.get("email") or parsed.get("subscriptionType") or parsed.get("authMethod")
            except json.JSONDecodeError:
                low = raw.lower()
                authenticated = ("logged in" in low or "authenticated" in low) and "not logged in" not in low
                account = raw.splitlines()[0][:80] if authenticated else None
        else:
            # Fallback check: Anthropic API key env or Claude credentials file
            if os.environ.get("ANTHROPIC_API_KEY"):
                authenticated = True
                account = "API Key"
    except Exception:
        pass

    return {
        "installed": True,
        "authenticated": authenticated,
        "binary": claude_bin,
        "account": account,
        "note": (
            f"Claude CLI klar ({account or 'logget ind'})"
            if authenticated
            else "Claude CLI er installeret — klik 'Log ind med Claude' for at åbne browser-login."
        ),
    }


def install_claude_cli() -> dict[str, Any]:
    """Install official Anthropic native Claude Code CLI without opening Terminal."""
    existing = find_claude_binary()
    if existing:
        return {"installed": True, "binary": existing, "already_installed": True}

    proc = subprocess.run(
        ["/bin/bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash"],
        capture_output=True,
        text=True,
        timeout=300,
        env=_claude_env(),
        check=False,
    )
    found = find_claude_binary()
    if proc.returncode != 0 or not found:
        raise RuntimeError(f"Installation af Claude CLI fejlede: {(proc.stderr or proc.stdout)[-600:]}")
    return {"installed": True, "binary": found, "already_installed": False}


def login_claude_cli() -> dict[str, Any]:
    """Trigger Claude Code CLI browser OAuth login (uses Claude Pro/Max subscription)."""
    claude_bin = find_claude_binary()
    if not claude_bin:
        install_claude_cli()
        claude_bin = find_claude_binary()
    if not claude_bin:
        raise RuntimeError("Kunne ikke finde Claude CLI efter installation.")

    proc = subprocess.run(
        [claude_bin, "auth", "login"],
        capture_output=True,
        text=True,
        timeout=240,
        env=_claude_env(),
        check=False,
    )
    st = claude_status()
    if not st["authenticated"] and proc.returncode != 0:
        raise RuntimeError(f"Claude-login blev ikke fuldført: {(proc.stderr or proc.stdout)[-400:]}")
    return st


def _mcp_config_for_runtime() -> Path:
    """Write a clean runtime mcp.json pointing to bundled Python + read-only .instructions/mcp_server.py."""
    bundled_py = INSTRUCTIONS_ROOT / "python" / "bin" / "python3.12"
    python_exec = str(bundled_py) if bundled_py.is_file() and os.access(bundled_py, os.X_OK) else sys.executable
    mcp_script = str((INSTRUCTIONS_ROOT / "mcp_server.py").resolve())

    mcp_env: dict[str, str] = {"PATH": "/usr/bin:/bin"}
    for key in ("VIDEODESK_STATE_DIR", "VIDEODESK_EXPORT_DIR", "VIDEODESK_INBOX_DIR", "VIDEODESK_WHISPER_MODEL"):
        if os.environ.get(key):
            mcp_env[key] = os.environ[key]

    cfg = {
        "mcpServers": {
            "videodesk": {
                "command": python_exec,
                "args": ["-I", mcp_script],
                "env": mcp_env,
            }
        }
    }
    cfg_path = state_root() / "claude_mcp_config.json"
    atomic_write_json(cfg_path, cfg, mode=0o600)
    return cfg_path


def _build_worker_prompt(episode_id: str) -> str:
    return (
        f"Du er Video Desk-klipperen for episode `{episode_id}`.\n"
        "Episoden er allerede analyseret med lyd-telemetri og dansk transskription.\n"
        "Udfør PRÆCIS disse 3 MCP-trin i rækkefølge uden at spørge brugeren undervejs:\n"
        f"1. Kald `mcp__videodesk__videodesk_get_episode_context` med `{{\"episode_id\": \"{episode_id}\"}}`. "
        "Læs brugerens danske ønsker (`episode_context_md`) med højeste prioritet samt `clip_policy.md`, `energy_rubric.md`, `past_work.json`, `candidates.json` og `transcript.json`.\n"
        f"2. Udarbejd et skarpt `manifest.json` (danske titler & nøjagtige `hook_quote` med æ/ø/å, ASCII `slug` med ae/oe/aa, plus `rejected_candidates`) og kald `mcp__videodesk__videodesk_save_and_validate_manifest` for `{episode_id}`. Ret eventuelle fejl indtil `valid: true`.\n"
        f"3. Kald `mcp__videodesk__videodesk_render_clips` med `{{\"episode_id\": \"{episode_id}\"}}` så alle klip gemmes i `~/Downloads/Video Desk/YYYY-MM-DD/{episode_id}/`.\n"
        "Redigér aldrig filer i `.instructions/`. Afslut med et kort dansk overblik over de færdige klip."
    )


def _friendly_tool_message(tool_name: str) -> str:
    low = tool_name.lower()
    if "get_episode_context" in low:
        return "Claude læser dine ønsker, klippolitik og dansk transskription…"
    if "save_and_validate_manifest" in low:
        return "Claude validerer tidskoder og danske hook-citater…"
    if "render_clips" in low:
        return "Klipper og lydnormaliserer videoer (EBU R128 + QA-tjek)…"
    if "handle_episode" in low:
        return "Analyserer lyd og sprog…"
    return f"Claude arbejder ({tool_name.split('__')[-1]})…"


def run_job(
    *,
    video_input: str,
    wishes_text: str = "",
    wishes_source: str = "",
    language: str = "da",
    export_date: str | None = None,
    emit: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Full end-to-end 2-button workflow with structured progress events for the Mac app loading screen."""

    def send(phase: str, message: str, progress: float, **extra: Any) -> None:
        if emit:
            emit({"event": "progress", "phase": phase, "message": message, "progress": round(progress, 3), **extra})

    # 1. Resolve source video (Google Drive link or local file)
    video_input_clean = video_input.strip()
    if not video_input_clean:
        raise ValueError("Indsæt et Google Drive-link eller vælg en videofil først.")

    if is_drive_link(video_input_clean):
        send("download", "Henter video fra Google Drive…", 0.05)

        def on_dl(done_bytes: int, total_bytes: int | None, fname: str) -> None:
            mb = done_bytes / (1024 * 1024)
            if total_bytes and total_bytes > 0:
                pct = min(1.0, done_bytes / total_bytes)
                tot_mb = total_bytes / (1024 * 1024)
                send("download", f"Henter {fname} ({mb:.1f} / {tot_mb:.1f} MB)…", 0.05 + 0.25 * pct)
            else:
                send("download", f"Henter {fname} ({mb:.1f} MB)…", 0.15)

        dl = download_drive_file(video_input_clean, progress_cb=on_dl)
        local_video = Path(dl["local_path"])
        inferred_title = Path(dl["name"]).stem
    else:
        local_video = Path(video_input_clean).expanduser().resolve()
        if not local_video.is_file():
            raise FileNotFoundError(f"Videofilen blev ikke fundet: {local_video}")
        inferred_title = normalize_text(local_video.stem)

    # 2. Resolve optional wishes (.md file, Google Doc link, or typed Danish notes)
    context_file: Path | None = None
    wishes_src_clean = wishes_source.strip()
    if wishes_src_clean:
        if is_drive_link(wishes_src_clean):
            send("brief", "Henter dine ønsker fra Google Drive…", 0.32)
            brief_dl = download_drive_file(wishes_src_clean)
            context_file = Path(brief_dl["local_path"])
        else:
            p = Path(wishes_src_clean).expanduser().resolve()
            if p.is_file():
                context_file = p

    # 3. Register episode + run deterministic signal extraction & Danish Whisper ASR
    send("analyze", "Registrerer video og klargør lydspor…", 0.35)
    ep = upload_video(
        local_video,
        title=inferred_title,
        notes=normalize_text(wishes_text.strip()),
        language=language,
        context_file=context_file,
    )
    ep_id = ep["episode_id"]

    # If user typed wishes in addition to attaching a file, append them cleanly to episode_context.md
    if context_file is not None and wishes_text.strip():
        ctx_path = episode_dir(ep_id) / "episode_context.md"
        existing_md = ctx_path.read_text(encoding="utf-8-sig").rstrip()
        atomic_write_text(ctx_path, existing_md + "\n\n## Ekstra noter fra appen\n\n" + normalize_text(wishes_text.strip()) + "\n")

    send("transcribe", "Analyserer lydstyrke og transskriberer på dansk (lokal Whisper)…", 0.45)
    handled = handle_episode(ep_id, language=language)
    send(
        "transcribe_done",
        f"Transskription klar ({handled['summary']['segment_count']} segmenter, {handled['summary']['candidate_count']} kandidater).",
        0.62,
    )

    # 4. Run hidden Claude Code CLI worker with bundled MCP server
    claude_bin = find_claude_binary()
    if not claude_bin:
        raise RuntimeError("Claude CLI er ikke installeret. Klik 'Forbind Claude' øverst i appen først.")

    mcp_cfg = _mcp_config_for_runtime()
    prompt = _build_worker_prompt(ep_id)

    send("claude", "Starter Claude-worker med Video Desk MCP…", 0.66)
    cmd = [
        claude_bin,
        "-p",
        prompt,
        "--mcp-config",
        str(mcp_cfg),
        "--strict-mcp-config",
        "--allowedTools",
        "mcp__videodesk__*",
        "--output-format",
        "stream-json",
        "--verbose",
    ]

    claude_summary = ""
    step_progress = 0.68
    with subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_claude_env(),
    ) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue

            evt_type = evt.get("type")
            if evt_type == "assistant":
                msg = evt.get("message") or {}
                for block in msg.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tname = str(block.get("name") or "")
                        step_progress = min(0.92, step_progress + 0.06)
                        send("claude", _friendly_tool_message(tname), step_progress)
            elif evt_type == "result":
                if evt.get("result"):
                    claude_summary = normalize_text(str(evt["result"]))

        stderr_text = proc.stderr.read()
        ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"Claude-workeren stoppede med fejl ({ret}): {(stderr_text or claude_summary)[-500:]}")

    # 5. Safety net: if Claude validated manifest.json but didn't call render_clips yet, render now
    ep_status = get_episode_status(ep_id)
    report = ep_status.get("last_qa_report")
    if not report:
        if ep_status.get("manifest"):
            send("render", "Færdiggør klipning og QA-tjek…", 0.94)
            report = render_clips(ep_id, export_date=export_date)
        else:
            raise RuntimeError(
                "Claude afsluttede uden at oprette et gyldigt manifest.json. "
                f"Svar fra Claude: {claude_summary[:300]}"
            )

    send("done", "Dine klip er klar!", 1.0)
    return {
        "ok": True,
        "episode_id": ep_id,
        "export_dir": report["export_dir"],
        "clip_count": report["clip_count"],
        "all_qa_passed": report["all_qa_passed"],
        "clips": [
            {"index": c["index"], "title": c["title"], "slug": c["slug"], "qa_passed": c["qa"]["passed"]}
            for c in report.get("clips") or []
        ],
        "claude_summary": claude_summary,
    }
