# Video Desk — Redaktionel Klippolitik (Dansk / Danish-First)

Denne politik styrer redaktionelt valg af klip fra danske (og engelske) podcasts og videoer.
`.instructions/policy/` er skrivebeskyttet; din løbende læring gemmes i `~/Library/Application Support/VideoDesk/policy/`.

## Grundregel

**Gæt aldrig tidskoder efter hukommelsen.** Hver eneste `start_sec` og `end_sec` i `manifest.json` skal stamme direkte fra `transcript.json` + `energy_windows.json` + `candidates.json`.

## Prioritet 1: Brugerens `.md`-ønskeliste (`episode_context.md`)

Hvis brugeren har skrevet øremærkede emner, citater eller øjeblikke i sin `.md`-fil i `Indbakke/`, har de **altid førsteprioritet**. Overhold samtidig enhver udeladelse (sponsorer, fortrolige navne, embargoer) uden undtagelse.

## Hvad der fortjener et klip

- **Mållængde:** `20–75 sekunder` (hård grænse `12–120 sekunder`, medmindre brugerens `.md`-fil siger andet).
- **Ideel start (cold open):**
  - Start direkte på en skarp påstand, et konkret eksempel, en overraskende pointe eller et stærkt spørgsmål.
  - **Ingen opvarmning / fyldord:** Klip dansk og engelsk fyld væk fra starten — fx *"øh"*, *"altså"*, *"ik' også"*, *"jo"*, *"på en måde"*, *"det er et rigtig godt spørgsmål"*, *"ja, helt sikkert"*, *"so yeah"*, *"um"*, eller 2 sekunders pause.
  - **Ingen løse stedord:** Undgå at åbne på *"det"*, *"han"*, *"de"* eller *"den der ting"*, medmindre det inden for de første 3 sekunder er helt tydeligt, hvad der tales om.
- **Ideel slutning:**
  - Land rent på pointen, punchlinen, lattertoppen eller hovedkonklusionen.
  - Klip aldrig midt i en bisætning, og lad ikke taleren glide over i et nyt emne.
- **Selvstændig bue:** En seer der scroller koldt forbi skal forstå opsætning, spænding og pointe uden at have set de foregående 10 minutter.

## Hvad der skal fravælges (og logges i `rejected_candidates`)

Log altid fravalgte høj-energi-øjeblikke i `manifest.json` under `rejected_candidates` med en kort dansk begrundelse:
- Mikrofonstød, bordslag, hoste eller rumstøj uden redaktionelt indhold.
- Interne referencer der kræver 5 minutters forhistorie.
- Sponsorlæsninger, reklamer eller fortrolige afsnit fra brugerens `.md`-fil.
- Emner der allerede er udgivet for nylig i `past_work.json`, medmindre der er en helt ny vinkel.

## Kalibreringseksempler

### Gode eksempler (hvorfor de virkede)
1. **Prissætning på en tirsdag (38 sek.):** Åbnede direkte på *"Vi satte prisen op med 300 procent på en tirsdag, og ingen kunder opsagde"* — øjeblikkelig nysgerrighed, hurtig latter-reaktion efter 18 sek., ren afslutning på pointen.
2. **Håndværk vs. proces (49 sek.):** Åbnede på skarp uenighed (*"At ansætte for tungt for tidligt kvæler små hold"*), underbygget af ét konkret eksempel og nul opvarmning.

### Svage eksempler (hvorfor de faldt fladt)
1. **Midt i en sidehistorie (44 sek.):** Høj lydstyrke pga. overlap, men klippet åbnede på *"Og det var derfor han gjorde det"* uden forklaring på hvem "han" var.
2. **Langsom optakt (68 sek.):** De første 9 sekunder var *"Ja, altså, det er jo et rigtig godt spørgsmål, på en måde..."* — seerne scrollede væk før pointen kom.
