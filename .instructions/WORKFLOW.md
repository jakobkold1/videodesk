# Video Desk — Step-by-Step Execution Workflow (MCP)

Follow this exact sequence every time a user asks to clip a video. Never improvise raw `ffmpeg` or shell commands.

## Step 0 — Check Inbox & Tools

1. Call `videodesk_doctor` if you need to verify bundled binaries/model status (all binaries live in `.instructions/bin/` and models in `.instructions/models/`).
2. Call `videodesk_scan_inbox` to inspect `~/Downloads/Video Desk/Indbakke/`.
   - It automatically lists raw video/audio files and pairs them with any user-authored `.md` brief (e.g. `ønsker.md`, `brief.md`, or `<video_name>.md`) and optional sidecar `.srt`/`.vtt`/`.json` transcripts.
   - Ignore `OENSKER_EKSEMPEL.md` unless it is the only `.md` file and the user explicitly edited it.

## Step 1 — Register Video + User `.md` Brief

Call `videodesk_upload_video` with:
- `video_path`: path from `videodesk_scan_inbox`
- `context_file`: path to the user's `.md` earmark brief (if found in `Indbakke/`)
- `transcript_path`: optional `.srt`/`.vtt`/`.json` if present
- `language`: `"da"` (default for Danish videos; use `"auto"` for mixed-language recordings)

## Step 2 — Signal Extraction ("Handle with Scripts")

Call `videodesk_handle_episode` with `{"episode_id": "...", "language": "da"}`.
This deterministically produces:
- `energy_windows.json`: EBU R128 loudness (`lufs_mean`, `lufs_peak`, `lufs_delta_db`) and `silence_ratio`
- `transcript.json`: timestamped Danish/multilingual speech segments via bundled `whisper-cli`
- `diarization.json`: speaker or pause-gap turn boundaries
- `candidates.json`: pre-filtered high-signal candidate spans snapped to speech boundaries

## Step 3 — Editorial Planning (Respect User Earmarks + Policy)

Call `videodesk_get_episode_context` with `{"episode_id": "..."}` (for long recordings, slice with `start_sec` / `end_sec` after inspecting `candidates.json`).
Read:
- `episode_context_md`: **the user's `.md` brief — highest priority for earmarks & exclusions!**
- `policy.clip_policy_md`: taste, cold-open hook spec, Danish filler rules, duration bounds
- `policy.energy_rubric_md`: how to read LUFS, silence, and turn cadence without falling for mic bumps
- `policy.past_work`: previously shipped clips & rejected patterns

Draft `manifest.json` with:
- `clips`: each item MUST contain:
  - `slug`: ASCII kebab-case (`ae`/`oe`/`aa`, no slashes or spaces, e.g. `"prissaetning-paa-en-tirsdag"`)
  - `title`: crisp Danish title (keep `æ`, `ø`, `å`)
  - `idea`: 1–2 sentences explaining the editorial arc and why it satisfies the user's brief
  - `start_sec`, `end_sec`: exact numbers anchored to `transcript.json`
  - `hook_quote`: verbatim opening quote from `transcript.json` (verified automatically for timestamp drift!)
  - `energy_rationale`: concrete tie to `energy_windows.json` / turn cadence
  - `speaker_turns`: integer >= 0
  - `confidence`: float `0.50–1.00`
  - `overlap_flags`: list of strings (e.g. `["latter", "hurtig_dialog"]` or `[]`)
- `rejected_candidates`: list of skipped high-energy moments with `{start_sec, end_sec, reason}` so the rubric improves over time.

## Step 4 — Validate & Render to `~/Downloads/Video Desk/YYYY-MM-DD/`

1. Call `videodesk_save_and_validate_manifest`. If `valid: false`, tighten timestamps/quotes/bounds and retry until `valid: true`.
2. Call `videodesk_render_clips` with `{"episode_id": "..."}`.
   - Cuts frame-accurately (`libx264` + `aac`, never `-c copy`) with `-0.35s` / `+0.50s` clamped padding.
   - Normalizes audio to `-16 LUFS` (`loudnorm`) + `afade` micro-fades.
   - Runs automated QA gate (duration drift, file size, silence ratio, true-peak clipping, Danish hook alignment).
   - Packages `clip.mp4`, `README.md`, `transcript.srt` (UTF-8 with BOM for Premiere/Resolve Danish `æ ø å` support), and `manifest.json` into `~/Downloads/Video Desk/YYYY-MM-DD/<episode-id>/`.

## Step 5 — Report & Feedback Loop

- Tell the user (in Danish) where the finished clips landed, summarize each clip + its hook quote, and note any QA warnings or rejected candidates.
- When the user later tells you which clips worked or felt flat, call `videodesk_record_feedback` so future episodes start smarter.
