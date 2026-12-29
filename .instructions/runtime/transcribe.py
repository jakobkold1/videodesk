"""Danish-first local transcription (bundled whisper-cli / sidecar SRT/VTT/JSON), turn segmentation, and candidate pre-filtering."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .media import find_binary, find_whisper_model, run_cmd
from .paths import BUNDLED_MODELS_DIR, models_dir, normalize_text

_SRT_TIME_RE = re.compile(
    r"(?P<sh>\d{1,2}):(?P<sm>\d{2}):(?P<ss>\d{2})[,.](?P<sms>\d{3})\s*-->\s*"
    r"(?P<eh>\d{1,2}):(?P<em>\d{2}):(?P<es>\d{2})[,.](?P<ems>\d{3})"
)
_VTT_SHORT_TIME_RE = re.compile(
    r"(?P<sm>\d{2}):(?P<ss>\d{2})\.(?P<sms>\d{3})\s*-->\s*"
    r"(?P<em>\d{2}):(?P<es>\d{2})\.(?P<ems>\d{3})"
)
# Unicode-aware speaker prefix (supports Danish names like "Søren:", "Vært:", "[Gæst]:")
_SPEAKER_PREFIX_RE = re.compile(r"^(?:\[([^\]]{1,32})\]|([^\W\d_][\w .'-]{0,24})):\s+(.*)$", re.UNICODE)


def _hms_to_sec(h: int, m: int, s: int, ms: int) -> float:
    return round(h * 3600 + m * 60 + s + ms / 1000.0, 3)


def _extract_speaker_and_text(raw_text: str) -> tuple[str | None, str]:
    clean = normalize_text(" ".join(line.strip() for line in raw_text.splitlines() if line.strip()))
    clean = re.sub(r"<[^>]+>", "", clean).strip()
    m = _SPEAKER_PREFIX_RE.match(clean)
    if m:
        speaker = (m.group(1) or m.group(2) or "").strip()
        text = m.group(3).strip()
        return speaker, text
    return None, clean


def parse_srt_or_vtt(path: Path) -> list[dict[str, Any]]:
    """Parse UTF-8 / UTF-8-BOM SRT or WebVTT sidecar transcripts preserving Danish æ/ø/å."""
    raw = normalize_text(path.read_text(encoding="utf-8-sig", errors="replace"))
    blocks = re.split(r"\r?\n\s*\r?\n", raw)
    segments: list[dict[str, Any]] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].upper().startswith("WEBVTT"):
            continue
        time_idx = None
        start_sec = 0.0
        end_sec = 0.0
        for idx, line in enumerate(lines[:2]):
            m = _SRT_TIME_RE.search(line)
            if m:
                start_sec = _hms_to_sec(int(m.group("sh")), int(m.group("sm")), int(m.group("ss")), int(m.group("sms")))
                end_sec = _hms_to_sec(int(m.group("eh")), int(m.group("em")), int(m.group("es")), int(m.group("ems")))
                time_idx = idx
                break
            m2 = _VTT_SHORT_TIME_RE.search(line)
            if m2:
                start_sec = _hms_to_sec(0, int(m2.group("sm")), int(m2.group("ss")), int(m2.group("sms")))
                end_sec = _hms_to_sec(0, int(m2.group("em")), int(m2.group("es")), int(m2.group("ems")))
                time_idx = idx
                break
        if time_idx is None:
            continue
        body = "\n".join(lines[time_idx + 1 :])
        speaker, text = _extract_speaker_and_text(body)
        if not text:
            continue
        segments.append(
            {
                "id": len(segments),
                "start_sec": start_sec,
                "end_sec": max(start_sec, end_sec),
                "speaker": speaker or "SPEAKER_00",
                "text": text,
                "words": [],
            }
        )
    return segments


def parse_whisper_json(path: Path) -> list[dict[str, Any]]:
    """Parse whisper.cpp -oj / -ojf JSON or Video Desk normalized transcript.json (Unicode NFC)."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, dict) and isinstance(data.get("segments"), list):
        out: list[dict[str, Any]] = []
        for idx, seg in enumerate(data["segments"]):
            text = normalize_text(str(seg.get("text", "")).strip())
            if not text:
                continue
            out.append(
                {
                    "id": idx,
                    "start_sec": round(float(seg.get("start_sec", seg.get("start", 0.0))), 3),
                    "end_sec": round(float(seg.get("end_sec", seg.get("end", 0.0))), 3),
                    "speaker": normalize_text(str(seg.get("speaker") or "SPEAKER_00")),
                    "text": text,
                    "words": seg.get("words") if isinstance(seg.get("words"), list) else [],
                }
            )
        return out

    transcription = data.get("transcription") if isinstance(data, dict) else None
    if not isinstance(transcription, list):
        raise ValueError(f"Understøtter ikke transcript JSON-strukturen i {path}")

    segments: list[dict[str, Any]] = []
    for item in transcription:
        text = normalize_text(str(item.get("text", "")).strip())
        if not text:
            continue
        offsets = item.get("offsets") or {}
        start_ms = float(offsets.get("from", 0.0))
        end_ms = float(offsets.get("to", start_ms))
        words: list[dict[str, Any]] = []
        for tok in item.get("tokens") or []:
            tok_text = normalize_text(str(tok.get("text", "")))
            if not tok_text or tok_text.startswith("[_"):
                continue
            t_off = tok.get("offsets") or {}
            words.append(
                {
                    "word": tok_text.strip(),
                    "start_sec": round(float(t_off.get("from", start_ms)) / 1000.0, 3),
                    "end_sec": round(float(t_off.get("to", end_ms)) / 1000.0, 3),
                }
            )
        speaker = "SPEAKER_01" if item.get("speaker") == "turn" else normalize_text(str(item.get("speaker") or "SPEAKER_00"))
        segments.append(
            {
                "id": len(segments),
                "start_sec": round(start_ms / 1000.0, 3),
                "end_sec": round(max(start_ms, end_ms) / 1000.0, 3),
                "speaker": speaker,
                "text": text,
                "words": words,
            }
        )
    return segments


def transcribe_episode(
    wav_path: Path,
    work_dir: Path,
    transcript_path: Path | None = None,
    model_path: str | Path | None = None,
    language: str = "da",
    skip_asr: bool = False,
) -> dict[str, Any]:
    """Produce normalized Danish/multilingual transcript.json via sidecar or bundled whisper-cli."""
    if transcript_path is not None:
        src = transcript_path.expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Transskriptionsfil ikke fundet: {src}")
        ext = src.suffix.lower()
        if ext in (".srt", ".vtt"):
            segments = parse_srt_or_vtt(src)
            source_kind = ext.lstrip(".")
        elif ext == ".json":
            segments = parse_whisper_json(src)
            source_kind = "json"
        else:
            raise ValueError(f"Ikke-understøttet filtype {ext!r}; brug .srt, .vtt eller .json")
        return {
            "status": "ok",
            "source": source_kind,
            "source_file": str(src),
            "language": language,
            "segment_count": len(segments),
            "word_count": sum(len(s["text"].split()) for s in segments),
            "segments": segments,
        }

    if skip_asr:
        return {
            "status": "skipped",
            "source": "none",
            "language": language,
            "note": "ASR sprunget over efter ønske; angiv evt. en .srt/.vtt/.json-fil eller kør uden skip_asr.",
            "segment_count": 0,
            "word_count": 0,
            "segments": [],
        }

    whisper_cli = find_binary("whisper-cli")
    model = find_whisper_model(model_path, language=language)
    if not whisper_cli or not model:
        missing_parts = []
        if not whisper_cli:
            missing_parts.append("whisper-cli i .instructions/bin/")
        if not model:
            missing_parts.append(
                f"en flersproget dansk GGML-model (fx ggml-large-v3-turbo-q5_0.bin) i {BUNDLED_MODELS_DIR} eller {models_dir()}"
            )
        return {
            "status": "model_missing",
            "source": "none",
            "language": language,
            "note": "Lokal dansk transskription kunne ikke køre fordi følgende mangler: "
            + "; ".join(missing_parts)
            + ". Hent den samlede VideoDesk-macOS-arm64.zip fra GitHub Releases.",
            "segment_count": 0,
            "word_count": 0,
            "segments": [],
        }

    out_prefix = work_dir / "whisper_raw"
    proc = run_cmd(
        [
            whisper_cli,
            "-m",
            str(model),
            "-f",
            str(wav_path),
            "-l",
            language,
            "-sow",
            "-ojf",
            "-of",
            str(out_prefix),
        ],
        timeout=7200,
    )
    raw_json = Path(f"{out_prefix}.json")
    if proc.returncode != 0 or not raw_json.is_file():
        raise RuntimeError(f"whisper-cli fejlede ({proc.returncode}): {proc.stderr[-800:]}")

    segments = parse_whisper_json(raw_json)
    return {
        "status": "ok",
        "source": "whisper-cli",
        "model": str(model),
        "language": language,
        "segment_count": len(segments),
        "word_count": sum(len(s["text"].split()) for s in segments),
        "segments": segments,
    }


def build_diarization_turns(segments: list[dict[str, Any]], pause_turn_gap_sec: float = 1.25) -> dict[str, Any]:
    """Build speaker/turn intervals using explicit labels if present, else pause-gap turn proxy."""
    if not segments:
        return {"mode": "none", "speaker_count": 0, "turn_count": 0, "turns": []}

    distinct_speakers = {s.get("speaker") or "SPEAKER_00" for s in segments}
    has_explicit_speakers = len(distinct_speakers) > 1

    turns: list[dict[str, Any]] = []
    cur_turn: dict[str, Any] | None = None
    inferred_idx = 0

    for seg in segments:
        start = float(seg["start_sec"])
        end = float(seg["end_sec"])
        text = str(seg["text"]).strip()
        if has_explicit_speakers:
            speaker = str(seg.get("speaker") or "SPEAKER_00")
            new_turn = cur_turn is None or cur_turn["speaker"] != speaker or (start - cur_turn["end_sec"]) > 3.0
        else:
            gap = (start - cur_turn["end_sec"]) if cur_turn is not None else 0.0
            new_turn = cur_turn is None or gap >= pause_turn_gap_sec
            if new_turn and cur_turn is not None:
                inferred_idx = 1 - inferred_idx
            speaker = f"TURN_{inferred_idx}"

        if new_turn:
            cur_turn = {
                "turn_id": len(turns),
                "speaker": speaker,
                "start_sec": round(start, 3),
                "end_sec": round(end, 3),
                "segment_ids": [seg["id"]],
                "word_count": len(text.split()),
            }
            turns.append(cur_turn)
        else:
            assert cur_turn is not None
            cur_turn["end_sec"] = round(max(cur_turn["end_sec"], end), 3)
            cur_turn["segment_ids"].append(seg["id"])
            cur_turn["word_count"] += len(text.split())

    return {
        "mode": "explicit_speakers" if has_explicit_speakers else "pause_gap_proxy",
        "speaker_count": len(distinct_speakers) if has_explicit_speakers else min(2, len(turns)),
        "turn_count": len(turns),
        "turns": turns,
    }


def enrich_and_build_candidates(
    telemetry: dict[str, Any],
    transcript: dict[str, Any],
    diarization: dict[str, Any],
    min_clip_sec: float = 15.0,
    max_clip_sec: float = 75.0,
    top_k: int = 12,
) -> dict[str, Any]:
    """Attach speech cadence to energy windows and pre-filter top candidate ranges."""
    segments = transcript.get("segments") or []
    turns = diarization.get("turns") or []
    windows = telemetry.get("windows") or []

    for w in windows:
        ws = float(w["start_sec"])
        we = float(w["end_sec"])
        w_dur = max(0.001, we - ws)
        overlapping_segs = [s for s in segments if float(s["end_sec"]) > ws and float(s["start_sec"]) < we]
        word_count = sum(len(str(s["text"]).split()) for s in overlapping_segs)
        turn_transitions = sum(1 for t in turns if ws < float(t["start_sec"]) < we)
        seg_rate_per_min = round((len(overlapping_segs) / w_dur) * 60.0, 1)
        words_per_sec = round(word_count / w_dur, 2)

        lufs_component = max(0.0, min(1.0, (float(w["lufs_delta_db"]) + 4.0) / 10.0))
        speech_component = max(0.0, min(1.0, float(w["speech_ratio"])))
        cadence_component = max(0.0, min(1.0, (turn_transitions * 0.25) + (seg_rate_per_min / 30.0)))
        if segments and word_count == 0:
            score = round(0.15 * lufs_component, 3)
        elif segments:
            score = round(0.45 * lufs_component + 0.30 * speech_component + 0.25 * cadence_component, 3)
        else:
            score = round(0.60 * lufs_component + 0.40 * speech_component, 3)

        w["word_count"] = word_count
        w["words_per_sec"] = words_per_sec
        w["segment_rate_per_min"] = seg_rate_per_min
        w["turn_transitions"] = turn_transitions
        w["energy_score"] = score

    if not windows:
        return {"candidate_count": 0, "candidates": []}

    scores = sorted(w["energy_score"] for w in windows)
    threshold = max(0.45, scores[int(len(scores) * 0.65)])
    hot = [w for w in windows if w["energy_score"] >= threshold]
    if not hot:
        hot = sorted(windows, key=lambda x: x["energy_score"], reverse=True)[: max(1, min(5, len(windows)))]
        hot.sort(key=lambda x: x["start_sec"])

    merged: list[list[dict[str, Any]]] = []
    for w in hot:
        if not merged:
            merged.append([w])
            continue
        prev_group = merged[-1]
        gap = float(w["start_sec"]) - float(prev_group[-1]["end_sec"])
        proposed_len = float(w["end_sec"]) - float(prev_group[0]["start_sec"])
        if gap <= 5.0 and proposed_len <= max_clip_sec:
            prev_group.append(w)
        else:
            merged.append([w])

    candidates: list[dict[str, Any]] = []
    total_duration = float(windows[-1]["end_sec"])
    for idx, group in enumerate(merged):
        start_sec = float(group[0]["start_sec"])
        end_sec = float(group[-1]["end_sec"])
        if (end_sec - start_sec) < min_clip_sec and total_duration >= min_clip_sec:
            need = min_clip_sec - (end_sec - start_sec)
            start_sec = max(0.0, start_sec - need * 0.35)
            end_sec = min(total_duration, start_sec + min_clip_sec)

        if segments:
            hit_segs = [s for s in segments if float(s["end_sec"]) > start_sec and float(s["start_sec"]) < end_sec]
            if hit_segs:
                snapped_start = float(hit_segs[0]["start_sec"])
                snapped_end = float(hit_segs[-1]["end_sec"])
                if snapped_end - snapped_start <= max_clip_sec and snapped_end > snapped_start:
                    start_sec, end_sec = snapped_start, snapped_end
            preview_segs = [s for s in segments if float(s["end_sec"]) > start_sec and float(s["start_sec"]) < end_sec]
            preview_text = " ".join(str(s["text"]).strip() for s in preview_segs)
            word_count = sum(len(str(s["text"]).split()) for s in preview_segs)
        else:
            preview_text = ""
            word_count = 0

        mean_score = round(sum(float(w["energy_score"]) for w in group) / len(group), 3)
        mean_delta = round(sum(float(w["lufs_delta_db"]) for w in group) / len(group), 2)
        mean_silence = round(sum(float(w["silence_ratio"]) for w in group) / len(group), 3)
        total_turns = sum(int(w["turn_transitions"]) for w in group)
        flags: list[str] = []
        if mean_delta >= 1.5:
            flags.append("high_energy")
        if total_turns >= 2:
            flags.append("rapid_banter")
        if segments and word_count < 8:
            flags.append("possible_mic_bump_or_music")

        candidates.append(
            {
                "candidate_id": f"cand_{idx + 1:02d}",
                "start_sec": round(start_sec, 3),
                "end_sec": round(end_sec, 3),
                "duration_sec": round(end_sec - start_sec, 3),
                "energy_score": mean_score,
                "lufs_delta_db": mean_delta,
                "silence_ratio": mean_silence,
                "turn_transitions": total_turns,
                "word_count": word_count,
                "flags": flags,
                "preview_text": preview_text[:600],
            }
        )

    candidates.sort(key=lambda c: c["energy_score"], reverse=True)
    ranked = candidates[:top_k]
    return {
        "candidate_count": len(ranked),
        "candidates": ranked,
    }
