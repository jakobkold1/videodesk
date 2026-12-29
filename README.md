# Video Desk (Mac App — Dansk / Danish-First)

Én enkel Mac-app til automatisk, teknisk præcis klipning af danske (og engelske) podcasts og videoer — med **privat Google Drive-login**, **skjult Claude MCP-worker** i baggrunden og en **"Dine klip er klar!"**-popup.

Helt uden Terminal, helt uden Homebrew og helt uden at rode i skjulte mapper.

---

## Kom i gang (1 app, 2 forbindelser, 2 knapper)

1. **Hent `VideoDesk-macOS-arm64.zip` under [Releases](../../releases/latest)** (Apple Silicon Mac: M1/M2/M3/M4).
   Pak zip-filen ud — du får én samlet app: **`Video Desk.app`** (indeholder allerede `ffmpeg`, `ffprobe`, `whisper-cli`, selvstændig Python 3.12 og den danske Whisper-model `ggml-large-v3-turbo-q5_0.bin`).
2. **Åbn `Video Desk.app`:**
   *(Første gang kan macOS spørge om tilladelse fordi appen ikke er fra App Store: højreklik på `Video Desk.app` → **Åbn**, eller **Systemindstillinger → Anonymitet og sikkerhed → Åbn alligevel**.)*
3. **Forbind én gang øverst i appen:**
   - **Forbind Google Drive:** Klik på pillen øverst → vælg din Google Desktop OAuth JSON-fil (første gang) → log ind med din Google-konto i browseren.
   - **Forbind Claude:** Klik på pillen øverst → appen installerer/forbinder Claude CLI i baggrunden og åbner browser-login til din Claude Pro/Max-konto.
4. **Klip videoer med 2 knapper:**
   - **Knap 1:** Indsæt et privat **Google Drive-link** (eller vælg/træk en lokal video) + skriv eller vedhæft dine danske ønsker/øremærkninger (valgfrit).
   - **Knap 2:** Klik **"Start klipning"**. Appen viser en rolig indlæsningsskærm mens den henter videoen, analyserer lydstyrke, transskriberer på dansk og lader Claude udvælge, validere og klippe videoerne via MCP.
   - Når den er færdig, får du en **"Dine klip er klar!"**-popup med **"Åbn mappe i Finder"** direkte til:
     ```text
     ~/Downloads/Video Desk/YYYY-MM-DD/<episode>/
       manifest.json          # valideret plan + QA-rapport + fravalgte kandidater
       01_<klip-navn>/
         clip.mp4             # frame-præcist klip med EBU R128-lyd og micro-fades
         README.md            # dansk beskrivelse, hook-citat og QA-status
         transcript.srt       # dansk undertekstfil (UTF-8 BOM — klar til Premiere/Resolve)
     ```

---

## Opsætning af privat Google Drive OAuth (til admin — 2 minutter én gang)

For at holde dette offentlige repo 100 % frit for nøgler og persondata følger Google OAuth-klientfilen **ikke** med i Git:

1. Gå til [Google Cloud Console → APIs & Services → Credentials](https://console.cloud.google.com/apis/credentials), slå **Google Drive API** til, og opret en **OAuth Client ID** af typen **Desktop app**.
2. Under **OAuth consent screen → Audience / Test users**, tilføj de bruger-emails der skal have privat Google Drive-adgang.
3. Download klientens JSON-fil (omdøb den evt. til `google_oauth_client.json`) og send den direkte til brugeren (eller læg den ind i `Video Desk.app/Contents/Resources/google_oauth_client.json` før du deler appen).

Brugerens token gemmes kun lokalt på deres egen Mac i `~/Library/Application Support/VideoDesk/google_token.json` med `0600`-rettigheder.

---

## For udviklere (byg & test)

```bash
python3 -I -m unittest discover -s tests -v
python3 -I scripts/build_release.py
```
