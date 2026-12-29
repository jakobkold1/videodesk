"""Deterministic media probing, bundled binary discovery, WAV extraction, and loudness/silence telemetry."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .paths import (
    BUNDLED_BIN_DIR,
    BUNDLED_LIB_DIR,
    BUNDLED_MODELS_DIR,
    INSTRUCTIONS_ROOT,
    export_root,
    inbox_dir,
    models_dir,
    state_root,
)

EXTRA_BIN_DIRS = (
    BUNDLED_BIN_DIR,
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
    Path("/usr/bin"),
    Path("/bin"),
)

_EBUR_LINE_RE = re.compile(
    r"t:\s*(?P<t>-?\d+(?:\.\d+)?)\s+TARGET:.*?M:\s*(?P<m>-?\d+(?:\.\d+)?|inf|-inf).*?"
    r"S:\s*(?P<s>-?\d+(?:\.\d+)?|inf|-inf).*?I:\s*(?P<i>-?\d+(?:\.\d+)?|inf|-inf)"
)
_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*(-?\d+(?:\.\d+)?)")
_INTEGRATED_SUMMARY_RE = re.compile(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", re.MULTILINE)
_TRUE_PEAK_SUMMARY_RE = re.compile(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", re.MULTILINE)

MULTILINGUAL_MODELS = (
    "ggml-large-v3-turbo-q5_0.bin",
    "ggml-large-v3-turbo.bin",
    "ggml-large-v3.bin",
    "ggml-medium.bin",
    "ggml-small.bin",
    "ggml-base.bin",
    "ggml-tiny.bin",
)
ENGLISH_ONLY_MODELS = (
    "ggml-medium.en.bin",
    "ggml-small.en.bin",
    "ggml-base.en.bin",
    "ggml-tiny.en.bin",
)


def is_english_only_model(path: Path) -> bool:
    return path.name.lower().endswith(".en.bin")


def find_binary(name: str) -> str | None:
    """Prefer bundled .instructions/bin/ first (zero Homebrew needed), then PATH/Homebrew."""
    bundled = BUNDLED_BIN_DIR / name
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    found = shutil.which(name)
    if found:
        return found
    for directory in EXTRA_BIN_DIRS[1:]:
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def find_whisper_model(explicit_path: str | Path | None = None, *, language: str = "da") -> Path | None:
    """Locate a local GGML model, preferring bundled multilingual models for Danish ('da')."""
    want_multilingual = language.strip().lower() not in ("en", "english")

    if explicit_path:
        p = Path(explicit_path).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Specified whisper model not found: {p}")
        if want_multilingual and is_english_only_model(p):
            raise ValueError(
                f"Model {p.name!r} er kun engelsk (.en.bin) og kan ikke transskribere dansk ({language!r}). "
                "Brug en flersproget model som ggml-large-v3-turbo-q5_0.bin eller ggml-small.bin."
            )
        return p

    env_model = os.environ.get("VIDEODESK_WHISPER_MODEL", "").strip()
    if env_model:
        p = Path(env_model).expanduser().resolve()
        if p.is_file() and not (want_multilingual and is_english_only_model(p)):
            return p

    search_dirs = [
        BUNDLED_MODELS_DIR,
        models_dir(),
        Path.home() / ".cache" / "whisper",
        Path.home() / ".local" / "share" / "whisper",
        Path("/opt/homebrew/share/whisper-cpp"),
    ]
    preferred = MULTILINGUAL_MODELS if want_multilingual else (MULTILINGUAL_MODELS + ENGLISH_ONLY_MODELS)
    for d in search_dirs:
        if not d.is_dir():
            continue
        for fname in preferred:
            cand = d / fname
            if cand.is_file():
                return cand
        for cand in sorted(d.glob("ggml-*.bin")):
            if cand.is_file() and not (want_multilingual and is_english_only_model(cand)):
                return cand
    return None


def doctor() -> dict[str, Any]:
    """Return environment readiness including Danish ASR & bundled zero-Homebrew status."""
    ffmpeg = find_binary("ffmpeg")
    ffprobe = find_binary("ffprobe")
    whisper_cli = find_binary("whisper-cli")
    danish_model = find_whisper_model(language="da")
    bundled_binaries = bool(
        (BUNDLED_BIN_DIR / "ffmpeg").is_file()
        and (BUNDLED_BIN_DIR / "ffprobe").is_file()
        and (BUNDLED_BIN_DIR / "whisper-cli").is_file()
    )
    return {
        "ok": bool(ffmpeg and ffprobe),
        "danish_asr_ready": bool(whisper_cli and danish_model),
        "bundled_zero_homebrew": bool(bundled_binaries and danish_model),
        "binaries": {
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
            "whisper_cli": whisper_cli,
        },
        "whisper_model_danish": str(danish_model) if danish_model else None,
        "instructions_dir": str(INSTRUCTIONS_ROOT),
        "inbox_dir": str(inbox_dir()),
        "state_dir": str(state_root()),
        "export_dir": str(export_root()),
        "note": (
            "Alle værktøjer og dansk sprogmodel er klar lokalt (ingen Homebrew eller Terminal nødvendig)."
            if (ffmpeg and ffprobe and whisper_cli and danish_model)
            else "Mangler lokal dansk model (.bin) eller binære filer — hent den samlede VideoDesk-macOS-arm64.zip fra GitHub Releases."
        ),
    }


def _subprocess_env(executable: str) -> dict[str, str]:
    env = dict(os.environ)
    if BUNDLED_LIB_DIR.is_dir() and str(Path(executable).resolve()).startswith(str(BUNDLED_BIN_DIR.resolve())):
        # Ensure bundled GGML backend plugins are discovered beside bundled libs
        env["GGML_BACKEND_SEARCH_PATH"] = str(BUNDLED_LIB_DIR.resolve())
    return env


def run_cmd(args: list[str], timeout: int = 3600) -> subprocess.CompletedProcess[str]:
    """Run a fixed executable + argument array (never shell=True)."""
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=_subprocess_env(args[0]),
    )


def fast_fingerprint(path: Path) -> str:
    """Fast SHA-256 fingerprint over file size + first 64KB + last 64KB."""
    size = path.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode("ascii"))
    chunk = 65536
    with path.open("rb") as fh:
        h.update(fh.read(chunk))
        if size > chunk:
            fh.seek(max(0, size - chunk))
            h.update(fh.read(chunk))
    return h.hexdigest()[:16]


def _parse_fps(raw: str | None) -> float | None:
    if not raw or raw in ("0/0", "N/A"):
        return None
    if "/" in raw:
        num, den = raw.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 3) if d != 0 else None
        except ValueError:
            return None
    try:
        return round(float(raw), 3)
    except ValueError:
        return None


def probe_media(video_path: Path) -> dict[str, Any]:
    """Extract deterministic metadata via bundled or local ffprobe."""
    ffprobe = find_binary("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe blev ikke fundet i .instructions/bin/. Hent VideoDesk-macOS-arm64.zip fra GitHub Releases.")
    resolved = video_path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Videofil ikke fundet: {resolved}")

    proc = run_cmd(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(resolved),
        ],
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe fejlede ({proc.returncode}): {proc.stderr.strip()}")

    raw = json.loads(proc.stdout)
    fmt = raw.get("format", {})
    streams = raw.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration_sec = float(fmt.get("duration") or (v_stream or {}).get("duration") or (a_stream or {}).get("duration") or 0.0)
    if duration_sec <= 0:
        raise RuntimeError(f"Kunne ikke aflæse gyldig varighed for {resolved}")

    return {
        "source_path": str(resolved),
        "filename": resolved.name,
        "file_size_bytes": resolved.stat().st_size,
        "fingerprint": fast_fingerprint(resolved),
        "duration_sec": round(duration_sec, 3),
        "duration_ms": int(round(duration_sec * 1000)),
        "format_name": fmt.get("format_name"),
        "bit_rate": int(fmt["bit_rate"]) if str(fmt.get("bit_rate", "")).isdigit() else None,
        "has_video": v_stream is not None,
        "has_audio": a_stream is not None,
        "video": (
            {
                "codec": v_stream.get("codec_name"),
                "width": int(v_stream.get("width") or 0),
                "height": int(v_stream.get("height") or 0),
                "fps": _parse_fps(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate")),
            }
            if v_stream
            else None
        ),
        "audio": (
            {
                "codec": a_stream.get("codec_name"),
                "sample_rate": int(a_stream.get("sample_rate") or 0),
                "channels": int(a_stream.get("channels") or 0),
            }
            if a_stream
            else None
        ),
    }


def extract_wav_16k(video_path: Path, out_wav: Path) -> Path:
    """Extract deterministic 16kHz mono PCM WAV for ASR and loudness telemetry."""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg blev ikke fundet i .instructions/bin/.")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    proc = run_cmd(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        timeout=1800,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg WAV-udtræk fejlede: {proc.stderr.strip()}")
    return out_wav


def _safe_float(token: str, default: float = -70.0) -> float:
    try:
        val = float(token)
        return val if math.isfinite(val) else default
    except ValueError:
        return default


def _overlap_duration(a_start: float, a_end: float, intervals: list[tuple[float, float]]) -> float:
    total = 0.0
    for s, e in intervals:
        lo = max(a_start, s)
        hi = min(a_end, e)
        if hi > lo:
            total += hi - lo
    return total


def analyze_audio_telemetry(
    media_path: Path,
    duration_sec: float,
    window_sec: float = 10.0,
    silence_db: float = -35.0,
    min_silence_sec: float = 0.6,
) -> dict[str, Any]:
    """Run ffmpeg ebur128 + silencedetect and aggregate deterministic energy windows."""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg blev ikke fundet i .instructions/bin/.")

    af = f"ebur128=peak=true,silencedetect=noise={silence_db}dB:d={min_silence_sec}"
    proc = run_cmd(
        [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            str(media_path),
            "-vn",
            "-af",
            af,
            "-f",
            "null",
            "-",
        ],
        timeout=1800,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg lydanalyse fejlede ({proc.returncode}): {proc.stderr[-800:]}")

    stderr = proc.stderr
    samples: list[tuple[float, float]] = []
    for match in _EBUR_LINE_RE.finditer(stderr):
        t = _safe_float(match.group("t"), -1.0)
        m = _safe_float(match.group("m"), -70.0)
        if t >= 0.0:
            samples.append((t, max(-70.0, m)))

    silences: list[tuple[float, float]] = []
    open_start: float | None = None
    for line in stderr.splitlines():
        ms = _SILENCE_START_RE.search(line)
        if ms:
            open_start = max(0.0, _safe_float(ms.group(1), 0.0))
            continue
        me = _SILENCE_END_RE.search(line)
        if me:
            end_t = min(duration_sec, _safe_float(me.group(1), duration_sec))
            dur = _safe_float(me.group(2), 0.0)
            start_t = open_start if open_start is not None else max(0.0, end_t - dur)
            if end_t > start_t:
                silences.append((round(start_t, 3), round(end_t, 3)))
            open_start = None
    if open_start is not None and duration_sec > open_start:
        silences.append((round(open_start, 3), round(duration_sec, 3)))

    i_matches = _INTEGRATED_SUMMARY_RE.findall(stderr)
    integrated_lufs = _safe_float(i_matches[-1], -24.0) if i_matches else (
        round(sum(m for _, m in samples) / len(samples), 2) if samples else -24.0
    )
    peak_matches = _TRUE_PEAK_SUMMARY_RE.findall(stderr)
    true_peak_db = _safe_float(peak_matches[-1], -1.0) if peak_matches else -1.0

    windows: list[dict[str, Any]] = []
    step = max(2.0, float(window_sec))
    cursor = 0.0
    idx = 0
    while cursor < duration_sec - 0.05:
        w_end = min(duration_sec, cursor + step)
        w_dur = max(0.001, w_end - cursor)
        w_samples = [m for t, m in samples if cursor <= t < w_end]
        lufs_mean = round(sum(w_samples) / len(w_samples), 2) if w_samples else round(integrated_lufs, 2)
        lufs_peak = round(max(w_samples), 2) if w_samples else lufs_mean
        sil_dur = _overlap_duration(cursor, w_end, silences)
        silence_ratio = round(min(1.0, max(0.0, sil_dur / w_dur)), 3)
        lufs_delta = round(lufs_mean - integrated_lufs, 2)
        windows.append(
            {
                "window_id": idx,
                "start_sec": round(cursor, 3),
                "end_sec": round(w_end, 3),
                "duration_sec": round(w_dur, 3),
                "lufs_mean": lufs_mean,
                "lufs_peak": lufs_peak,
                "lufs_delta_db": lufs_delta,
                "silence_ratio": silence_ratio,
                "speech_ratio": round(1.0 - silence_ratio, 3),
            }
        )
        cursor = w_end
        idx += 1

    total_silence_sec = round(sum(e - s for s, e in silences), 3)
    return {
        "window_sec": step,
        "silence_threshold_db": silence_db,
        "integrated_lufs": round(integrated_lufs, 2),
        "true_peak_db": round(true_peak_db, 2),
        "total_silence_sec": total_silence_sec,
        "overall_silence_ratio": round(min(1.0, total_silence_sec / max(0.001, duration_sec)), 3),
        "silence_intervals": [{"start_sec": s, "end_sec": e} for s, e in silences],
        "windows": windows,
    }


def probe_clip_audio_qa(clip_path: Path, duration_sec: float) -> dict[str, Any]:
    """Quick silence + peak check on a rendered clip for the automated QA gate."""
    telemetry = analyze_audio_telemetry(
        clip_path,
        duration_sec=duration_sec,
        window_sec=max(duration_sec, 5.0),
        silence_db=-40.0,
        min_silence_sec=0.5,
    )
    return {
        "integrated_lufs": telemetry["integrated_lufs"],
        "true_peak_db": telemetry["true_peak_db"],
        "peak_db_tenths": int(round(telemetry["true_peak_db"] * 10)),
        "silence_ratio": telemetry["overall_silence_ratio"],
        "silence_pct": int(round(telemetry["overall_silence_ratio"] * 100)),
    }
