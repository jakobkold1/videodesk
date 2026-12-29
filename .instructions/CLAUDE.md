# Video Desk — Obligatoriske Regler for Claude (READ-ONLY)

Denne mappe (`.instructions/`) er **skrivebeskyttet (READ-ONLY)** og fungerer som fast arbejdsmanual og deterministisk værktøjskasse for Video Desk.

## 5 Ufravigelige Regler

1. **REDIGÉR ALDRIG `.instructions/`:**
   Du må kun **læse** filer i `.instructions/`. Ændr, omdøb eller slet aldrig regler, politikker, scripts eller binære filer i `.instructions/`. Brugerens løbende læring gemmes automatisk af MCP-værktøjet `videodesk_record_feedback` i `~/Library/Application Support/VideoDesk/policy/`.
2. **BED ALDRIG BRUGEREN OM HOMEBREW ELLER TERMINAL:**
   Brugeren er ikke-teknisk. `ffmpeg`, `ffprobe`, `whisper-cli` og den danske Whisper-model ligger **allerede færdigpakket** inde i `.instructions/bin/`, `.instructions/lib/` og `.instructions/models/`. Kald altid `videodesk_*`-MCP-værktøjerne i stedet for shell-kommandoer.
3. **DANSK FØRST (`da`) & BEVAR `æ ø å`:**
   Videoer, ønsker (`.md`), titler, `hook_quote`, `README.md` og undertekster er typisk på **dansk**.
   - Brug `language: "da"` som standard (eller `"auto"` hvis videoen blander dansk og engelsk).
   - Bevar altid danske tegn (`æ`, `ø`, `å`, `Æ`, `Ø`, `Å`) korrekt i tekst, citater og noter — brug kun ASCII (`ae`, `oe`, `aa`) i selve mappenavnets `slug`.
   - Svar brugeren på samme sprog som brugeren skriver (dansk som udgangspunkt).
4. **ØREMÆRKNING FRA BRUGERENS `.md`-FIL HAR HØJESTE PRIORITET:**
   Læs altid brugerens `.md`-ønskeliste fra `~/Downloads/Video Desk/Indbakke/` (via `videodesk_scan_inbox` og `videodesk_get_episode_context`). Alt brugeren har øremærket skal undersøges først, og alt brugeren har bedt om at udelade (sponsorer, fortroligt indhold, navne) må **aldrig** klippes.
5. **GÆT ALDRIG TIDSKODER — BRUG DET DETERMINISTISKE LOOP:**
   Alle `start_sec` og `end_sec` i `manifest.json` skal stamme direkte fra `transcript.json` + `energy_windows.json` + `candidates.json`. Du skal altid gennemføre `videodesk_save_and_validate_manifest` (`valid: true`) før `videodesk_render_clips`.

## Standard-workflow (følg `.instructions/WORKFLOW.md`)

1. `videodesk_scan_inbox` — find nye videoer og brugerens danske `.md`-ønskeliste i `~/Downloads/Video Desk/Indbakke/`.
2. `videodesk_upload_video` — registrér videoen + tilknyt brugerens `.md`-fil (kopierer aldrig store videofiler).
3. `videodesk_handle_episode` — kør deterministisk lyd-telemetri (`ebur128` + `silencedetect`), dansk transskription (`whisper-cli`) og kandidat-forfiltrering.
4. `videodesk_get_episode_context` — indlæs `clip_policy.md`, `energy_rubric.md`, `past_work.json`, brugerens `.md`-ønskeliste (`episode_context_md`), `candidates.json` og `transcript.json`.
5. `videodesk_save_and_validate_manifest` — aflevér et stramt `manifest.json` (inkl. `rejected_candidates`), ret eventuelle fejl indtil `valid: true`.
6. `videodesk_render_clips` — udfør frame-præcis klipning, lydnormalisering og automatisk QA-tjek. Færdige klip lander automatisk i `~/Downloads/Video Desk/YYYY-MM-DD/<episode-navn>/`.
