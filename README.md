# Video Desk (Dansk / Danish-First)

Automatisk, teknisk præcis klipning af danske (og engelske) podcast- og videooptagelser med **Claude + MCP** — helt uden Terminal og helt uden Homebrew.

---

## Kom i gang på 3 minutter (ingen Terminal)

1. **Hent hele pakken under [Releases](../../releases/latest):**
   Download **`VideoDesk-macOS-arm64.zip`** (til Apple Silicon Mac: M1/M2/M3/M4). Pakken indeholder allerede `ffmpeg`, `ffprobe`, `whisper-cli` og en lokal dansk Whisper-model (`large-v3-turbo-q5_0`) — du skal ikke installere noget selv.
2. **Pak ud i mappen `~/Downloads/Video Desk`:**
   Dobbeltklik på `.zip`-filen og træk mappen **`Video Desk`** ind i dine **Overførsler (`Downloads`)**, så stien er:
   `Overførsler/Video Desk/`
3. **Kør opsætningen én gang:**
   Dobbeltklik på **`Opsæt Video Desk.app`** inde i `Video Desk`-mappen og klik **"Opsæt Video Desk til Claude"**.
   *(Første gang kan macOS spørge om tilladelse fordi appen ikke er fra App Store: højreklik på appen → **Åbn**, eller gå til **Systemindstillinger → Anonymitet og sikkerhed → Åbn alligevel**.)*
   Appen gør automatisk 4 ting for dig:
   - Låser `.instructions/` som **skrivebeskyttet (read-only)**, så hverken du eller Claude ved et uheld kan ændre regler eller værktøjer.
   - Registrerer `videodesk`-MCP-serveren i **Claude Desktop** (uden at røre dine andre indstillinger).
   - Verificerer at `ffmpeg`, `whisper-cli` og den danske sprogmodel virker lokalt.
   - Åbner `Overførsler/Video Desk/Indbakke/` i Finder.
4. **Genstart Claude Desktop** — nu er Video Desk klar!

---

## Sådan klipper du en video (hver gang)

1. Træk din video (`.mp4`, `.mov`, `.m4a`, `.wav`) ind i **`Overførsler/Video Desk/Indbakke/`**.
2. Skriv en kort `.md`-fil i samme mappe (fx `ønsker.md` — se skabelonen `Indbakke/OENSKER_EKSEMPEL.md`) med de emner, citater eller øjeblikke, du vil have **øremærket** (og hvad der skal udelades).
3. Skriv til Claude:
   > *"Tjek Video Desk-indbakken, læs mine ønsker, og klip videoen efter reglerne."*
4. Claude analyserer automatisk lydstyrke, pauser, dansk transskription (`æ ø å`), foreslår et valideret `manifest.json` og klipper videoerne via den indbyggede deterministiske klipper.
5. Dine færdige klip lander automatisk i:
   ```text
   Overførsler/Video Desk/YYYY-MM-DD/<episode-navn>/
     manifest.json                # valideret plan + QA-rapport + fravalgte kandidater
     01_<klip-navn>/
       clip.mp4                   # frame-præcist klip med EBU R128-lyd og bløde micro-fades
       README.md                  # idé, hook-citat, energibegrundelse, QA-status (på dansk)
       transcript.srt             # dansk undertekstfil (UTF-8 BOM — klar til Premiere/Resolve)
   ```

---

## Mappestruktur

- `~/Downloads/Video Desk/.instructions/` — **Skrivebeskyttet (read-only)** systemmappe med regler (`CLAUDE.md`, `WORKFLOW.md`), redaktionel politik (`policy/`), Python-scripts (`runtime/`), MCP-server (`mcp_server.py`) samt indbyggede `bin/`, `lib/` og `models/`. Skjult i Finder som standard så den aldrig ødelægges ved et uheld.
- `~/Downloads/Video Desk/Indbakke/` — Synlig mappe hvor du lægger rå video + din danske `.md`-ønskeliste.
- `~/Downloads/Video Desk/YYYY-MM-DD/` — Dato-mapper med færdige, agent-klippede videoer.

---

## For udviklere (byg ny macOS arm64 Release-zip)

```bash
python3 -I -m unittest discover -s tests -v
python3 -I scripts/build_release.py
```

Byggescriptet samler en selvstændig `dist/VideoDesk-macOS-arm64.zip` med relokerede `arm64`-binære filer (`otool -L`-verificeret uden Homebrew-stier), `Opsæt Video Desk.app` og `ggml-large-v3-turbo-q5_0.bin`.
