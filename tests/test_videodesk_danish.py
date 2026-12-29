"""Danish-first end-to-end, NFD/NFC Unicode, read-only .instructions, inbox brief, and stdio MCP tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INST_ROOT = REPO_ROOT / ".instructions"
if str(INST_ROOT) not in sys.path:
    sys.path.insert(0, str(INST_ROOT))

from runtime import gdrive, worker
from runtime.cutter import render_clips
from runtime.feedback import record_feedback
from runtime.ingest import get_episode_context, handle_episode, scan_inbox, upload_video
from runtime.manifest import hook_matches_transcript, save_and_validate_manifest
from runtime.media import doctor, find_binary, find_whisper_model, probe_media, run_cmd
from runtime.paths import atomic_write_text, slugify


def _make_synthetic_danish_episode(inbox: Path) -> tuple[Path, Path, Path]:
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg required for integration tests")

    # Filename deliberately uses Danish æ/ø/å (and macOS NFD normalization will be tested too)
    mp4 = inbox / "Afsmagning_og_Prissætning_År2026.mp4"
    audio_expr = "'0.25*sin(2*PI*220*t)*between(t,1,19)+0.45*sin(2*PI*330*t)*between(t,21,38)'"
    proc = run_cmd(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=40:size=320x180:rate=24",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc={audio_expr}:s=48000:d=40",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(mp4),
        ],
        timeout=120,
    )
    if proc.returncode != 0 or not mp4.is_file():
        raise RuntimeError(f"Failed to synthesize video: {proc.stderr}")

    brief_md = inbox / "ønsker.md"
    brief_md.write_text(
        "# Ønsker til klipning\n\n"
        "- **Gæst:** Søren Østergaard\n"
        "- **Kanal:** YouTube Shorts\n\n"
        "## Øremærket indhold\n"
        "1. Øjeblikket hvor vi satte prisen op på en tirsdag og beholdt alle årskunder.\n"
        "2. Pointen om håndværk og hvorfor små hold skal prøve idéen af først.\n\n"
        "## Udelad\n"
        "- Intet om sponsorer.\n",
        encoding="utf-8",
    )

    srt = inbox / "Afsmagning_og_Prissætning_År2026.srt"
    srt.write_text(
        "1\n"
        "00:00:01,500 --> 00:00:07,000\n"
        "Vært: Vi satte prisen op på en tirsdag, og ingen årskunder opsagde.\n\n"
        "2\n"
        "00:00:07,300 --> 00:00:12,500\n"
        "Søren: Vent, helt seriøst? Hvad skete der med jeres øvrige kunder?\n\n"
        "3\n"
        "00:00:12,800 --> 00:00:18,200\n"
        "Vært: Nul opsigelser, fordi værdien og håndværket matchede prisen.\n\n"
        "4\n"
        "00:00:21,500 --> 00:00:27,000\n"
        "Søren: Små hold dør hvis de ikke tør prøve deres idé af på rigtige kunder.\n\n"
        "5\n"
        "00:00:27,300 --> 00:00:32,800\n"
        "Vært: Hvorfor er det så svært i Danmark at sælge før produktet er færdigt?\n\n"
        "6\n"
        "00:00:33,000 --> 00:00:37,500\n"
        "Søren: Fordi vi elsker håndværk og vil have alting på plads først.\n",
        encoding="utf-8",
    )
    return mp4, brief_md, srt


class VideoDeskDanishTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="videodesk-da-test-")
        self.tmp = Path(self._tmp.name)
        self.state_dir = self.tmp / "state"
        self.export_dir = self.tmp / "Video Desk"
        self.inbox_dir = self.export_dir / "Indbakke"
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self._old_env = {
            k: os.environ.get(k)
            for k in ("VIDEODESK_STATE_DIR", "VIDEODESK_EXPORT_DIR", "VIDEODESK_INBOX_DIR")
        }
        os.environ["VIDEODESK_STATE_DIR"] = str(self.state_dir)
        os.environ["VIDEODESK_EXPORT_DIR"] = str(self.export_dir)
        os.environ["VIDEODESK_INBOX_DIR"] = str(self.inbox_dir)

    def tearDown(self) -> None:
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_danish_slugify_and_nfd_nfc_hook_matching(self) -> None:
        self.assertEqual(slugify("Prissætning & håndværk på en tirsdag"), "prissaetning-haandvaerk-paa-en-tirsdag")
        self.assertEqual(slugify("År 2026 — Øremærket!"), "aar-2026-oeremaerket")

        # macOS APFS often produces NFD decomposed 'å' (a + \u030a); Whisper produces NFC 'å'
        nfd_quote = unicodedata.normalize("NFD", "prøve håndværket på årskunder og sælge")
        nfc_segs = [
            {
                "id": 0,
                "start_sec": 1.0,
                "end_sec": 15.0,
                "speaker": "Søren",
                "text": unicodedata.normalize("NFC", "Vi tør prøve håndværket på årskunder og sælge nu."),
            }
        ]
        matched, ratio, _ = hook_matches_transcript(nfd_quote, nfc_segs, 1.0, 15.0)
        self.assertTrue(matched)
        self.assertEqual(ratio, 1.0)

    def test_readonly_instructions_write_refusal(self) -> None:
        with self.assertRaises(PermissionError):
            atomic_write_text(INST_ROOT / "CLAUDE.md", "tampered")
        with self.assertRaises(PermissionError):
            atomic_write_text(INST_ROOT / "policy" / "clip_policy.md", "tampered")

    def test_english_only_whisper_model_refused_for_danish(self) -> None:
        fake_en = self.tmp / "ggml-base.en.bin"
        fake_en.write_bytes(b"fake")
        with self.assertRaises(ValueError):
            find_whisper_model(fake_en, language="da")

    def test_full_danish_inbox_to_bom_srt_and_mcp(self) -> None:
        # Put example template alongside real brief to confirm example is ignored when real ønsker.md exists
        (self.inbox_dir / "OENSKER_EKSEMPEL.md").write_text("# Eksempel", encoding="utf-8")
        mp4, brief_md, srt = _make_synthetic_danish_episode(self.inbox_dir)

        # 1. Scan inbox pairs video + ønsker.md + .srt automatically
        inbox_res = scan_inbox()
        self.assertEqual(inbox_res["video_count"], 1)
        item = inbox_res["items"][0]
        self.assertEqual(Path(item["video_path"]).resolve(), mp4.resolve())
        self.assertEqual(Path(item["matched_brief_md"]).resolve(), brief_md.resolve())
        self.assertEqual(Path(item["matched_transcript"]).resolve(), srt.resolve())
        self.assertIn("Øremærket indhold", item["matched_brief_preview"])

        # 2. Upload + Handle in Danish
        ep = upload_video(
            item["video_path"],
            context_file=item["matched_brief_md"],
            transcript_path=item["matched_transcript"],
            language="da",
            episode_id="prissaetning-aar-2026",
        )
        self.assertEqual(ep["language"], "da")

        handled = handle_episode("prissaetning-aar-2026")
        self.assertEqual(handled["summary"]["language"], "da")
        self.assertEqual(handled["summary"]["asr_status"], "ok")
        self.assertEqual(handled["summary"]["segment_count"], 6)

        ctx = get_episode_context("prissaetning-aar-2026")
        self.assertIn("Søren Østergaard", ctx["episode_context_md"])
        self.assertEqual(ctx["diarization_summary"]["mode"], "explicit_speakers")

        # 3. Validate Danish manifest with æ/ø/å in title, idea, hook_quote
        manifest = {
            "channel_goal": "YouTube Shorts",
            "clips": [
                {
                    "slug": "prissaetning-paa-en-tirsdag",
                    "title": "Vi satte prisen op på en tirsdag (nul opsigelser)",
                    "idea": "Direkte på brugerens øremærkede pointe om årskunder og håndværk.",
                    "start_sec": 1.5,
                    "end_sec": 18.2,
                    "hook_quote": "Vi satte prisen op på en tirsdag, og ingen årskunder opsagde",
                    "energy_rationale": "Skarpt replikskifte mellem Vært og Søren uden pauser.",
                    "speaker_turns": 3,
                    "confidence": 0.94,
                    "overlap_flags": ["hurtig_dialog"],
                },
                {
                    "slug": "haandvaerk-og-smaa-hold",
                    "title": "Derfor skal små hold prøve idéen af først",
                    "idea": "Brugerens andet øremærkede punkt om dansk håndværk og salg.",
                    "start_sec": 21.5,
                    "end_sec": 37.5,
                    "hook_quote": "Små hold dør hvis de ikke tør prøve deres idé af på rigtige kunder",
                    "energy_rationale": "Højere LUFS-lomme med stærk dansk pointe og 3 skift.",
                    "speaker_turns": 3,
                    "confidence": 0.91,
                    "overlap_flags": [],
                },
            ],
            "rejected_candidates": [
                {"start_sec": 18.5, "end_sec": 21.0, "reason": "Kort pause mellem emner uden selvstændig pointe."}
            ],
        }
        val = save_and_validate_manifest("prissaetning-aar-2026", manifest)
        self.assertTrue(val["valid"], f"Unexpected errors: {val['errors']}")

        # 4. Render & verify UTF-8-BOM Danish SRT + Danish README
        report = render_clips("prissaetning-aar-2026", export_date="2026-12-29")
        self.assertTrue(report["all_qa_passed"], f"QA failed: {report}")
        clip1_dir = (self.export_dir / "2026-12-29" / "prissaetning-aar-2026" / "01_prissaetning-paa-en-tirsdag").resolve()
        raw_srt_bytes = (clip1_dir / "transcript.srt").read_bytes()
        self.assertTrue(raw_srt_bytes.startswith(b"\xef\xbb\xbf"), "SRT must start with UTF-8 BOM for Premiere/Resolve Danish æøå")
        srt_text = raw_srt_bytes.decode("utf-8-sig")
        self.assertIn("årskunder", srt_text)
        self.assertIn("[Søren]", srt_text)
        readme_text = (clip1_dir / "README.md").read_text(encoding="utf-8")
        self.assertIn("prisen op på en tirsdag", readme_text)
        self.assertIn("GODKENDT", readme_text)

        # 5. Stdio MCP subprocess check including videodesk_scan_inbox
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "videodesk_scan_inbox", "arguments": {}}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "videodesk_record_feedback",
                    "arguments": {
                        "episode_id": "prissaetning-aar-2026",
                        "clip_slug": "prissaetning-paa-en-tirsdag",
                        "verdict": "winner",
                        "note": "Stærk dansk åbning om årskunder og håndværk.",
                        "append_policy_example": True,
                    },
                },
            },
        ]
        proc = subprocess.run(
            [sys.executable, "-I", str(INST_ROOT / "mcp_server.py")],
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            capture_output=True,
            text=True,
            timeout=30,
            env={
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "VIDEODESK_STATE_DIR": str(self.state_dir),
                "VIDEODESK_EXPORT_DIR": str(self.export_dir),
                "VIDEODESK_INBOX_DIR": str(self.inbox_dir),
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resps = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        tools = {t["name"] for t in resps[1]["result"]["tools"]}
        self.assertIn("videodesk_scan_inbox", tools)
        inbox_mcp = json.loads(resps[2]["result"]["content"][0]["text"])
        self.assertEqual(inbox_mcp["video_count"], 1)
        fb = json.loads(resps[3]["result"]["content"][0]["text"])
        self.assertTrue(fb["recorded"])
        self.assertNotIn(".instructions", fb["past_work_path"])
        self.assertIn("årskunder", (self.state_dir / "policy" / "clip_policy.md").read_text(encoding="utf-8"))

        # Confirm doctor runs cleanly
        self.assertTrue(doctor()["ok"])

    def test_gdrive_link_parsing_and_secure_client_import(self) -> None:
        self.assertEqual(
            gdrive.extract_drive_file_id("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/view?usp=sharing"),
            "1AbCdEfGhIjKlMnOpQrStUvWxYz",
        )
        self.assertEqual(
            gdrive.extract_drive_file_id("https://docs.google.com/document/d/1DocId1234567890abcdef/edit"),
            "1DocId1234567890abcdef",
        )
        self.assertTrue(gdrive.is_drive_link("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQrStUvWxYz"))
        self.assertFalse(gdrive.is_drive_link("/Users/example/local.mp4"))

        # Reject invalid client JSON
        bad_json = self.tmp / "bad.json"
        bad_json.write_text('{"installed": {}}', encoding="utf-8")
        with self.assertRaises(ValueError):
            gdrive.import_oauth_client(bad_json)

        # Accept valid Desktop OAuth client JSON and enforce 0600 permissions
        good_json = self.tmp / "client.json"
        good_json.write_text(
            json.dumps({"installed": {"client_id": "1234567890-test.apps.googleusercontent.com", "client_secret": "not-real"}}),
            encoding="utf-8",
        )
        res = gdrive.import_oauth_client(good_json)
        self.assertTrue(res["imported"])
        saved_mode = os.stat(res["path"]).st_mode & 0o777
        self.assertEqual(saved_mode, 0o600)
        st = gdrive.status()
        self.assertTrue(st["has_oauth_client"])
        self.assertFalse(st["connected"])

    def test_worker_end_to_end_with_fake_claude_calling_real_mcp(self) -> None:
        mp4, brief_md, _ = _make_synthetic_danish_episode(self.inbox_dir)

        # Create a fake `claude` CLI executable that reads --mcp-config and speaks real JSON-RPC to mcp_server.py!
        fake_bin_dir = self.tmp / "fake_claude_bin"
        fake_bin_dir.mkdir(parents=True, exist_ok=True)
        fake_claude = fake_bin_dir / "claude"
        fake_claude.write_text(
            f"#!{sys.executable}\n"
            "import json, re, subprocess, sys\n"
            "args = sys.argv[1:]\n"
            "prompt = args[args.index('-p') + 1]\n"
            "mcp_path = args[args.index('--mcp-config') + 1]\n"
            "m = re.search(r'episode `([^`]+)`', prompt)\n"
            "ep_id = m.group(1)\n"
            "cfg = json.load(open(mcp_path))['mcpServers']['videodesk']\n"
            "manifest = {\n"
            "  'channel_goal': 'YouTube Shorts',\n"
            "  'clips': [{\n"
            "    'slug': 'dansk-klip-test',\n"
            "    'title': 'Dansk klip med æ ø å',\n"
            "    'idea': 'Test af skjult worker',\n"
            "    'start_sec': 1.5,\n"
            "    'end_sec': 18.0,\n"
            "    'hook_quote': 'Prissætning og håndværk',\n"
            "    'energy_rationale': 'Klar lydlomme',\n"
            "    'speaker_turns': 1,\n"
            "    'confidence': 0.9,\n"
            "    'overlap_flags': []\n"
            "  }],\n"
            "  'rejected_candidates': []\n"
            "}\n"
            "reqs = [\n"
            "  {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}},\n"
            "  {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'videodesk_save_and_validate_manifest', 'arguments': {'episode_id': ep_id, 'manifest': manifest}}},\n"
            "  {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'videodesk_render_clips', 'arguments': {'episode_id': ep_id, 'export_date': '2026-12-29'}}},\n"
            "]\n"
            "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'mcp__videodesk__videodesk_save_and_validate_manifest'}]}}), flush=True)\n"
            "p = subprocess.run([cfg['command']] + cfg['args'], input='\\n'.join(json.dumps(r) for r in reqs) + '\\n', capture_output=True, text=True, env=cfg.get('env'))\n"
            "assert p.returncode == 0, p.stderr\n"
            "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'mcp__videodesk__videodesk_render_clips'}]}}), flush=True)\n"
            "print(json.dumps({'type': 'result', 'result': 'Færdig med 1 dansk klip.'}), flush=True)\n",
            encoding="utf-8",
        )
        os.chmod(fake_claude, 0o755)

        orig_find = worker.find_claude_binary
        orig_handle = worker.handle_episode
        events: list[dict] = []
        try:
            worker.find_claude_binary = lambda: str(fake_claude)
            worker.handle_episode = lambda ep_id, **kw: orig_handle(ep_id, skip_asr=True, language=kw.get("language", "da"))
            res = worker.run_job(
                video_input=str(mp4),
                wishes_text="Øremærk punktet om håndværk og prissætning.",
                wishes_source=str(brief_md),
                language="da",
                export_date="2026-12-29",
                emit=events.append,
            )
        finally:
            worker.find_claude_binary = orig_find
            worker.handle_episode = orig_handle

        self.assertTrue(res["ok"])
        self.assertEqual(res["clip_count"], 1)
        self.assertTrue(res["all_qa_passed"])
        self.assertTrue(Path(res["export_dir"]).is_dir())
        self.assertTrue(any(e.get("phase") == "done" and "Dine klip er klar!" in e.get("message", "") for e in events))


if __name__ == "__main__":
    unittest.main(verbosity=2)
