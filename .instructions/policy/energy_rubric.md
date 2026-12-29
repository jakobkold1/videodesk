# Video Desk — Energi- og Kadencerubrik (Audio Telemetry)

Lyd- og kadencetelemetri (`energy_windows.json` og `candidates.json`) er **signaler, ikke facit**.
Brug dem sammen med den danske transskription til at adskille ægte energi fra akustisk støj.

## Sådan læser du felterne

| Felt | Hvad det måler | Redaktionel betydning |
| --- | --- | --- |
| `lufs_mean` | Gennemsnitlig lydstyrke (EBU R128 LUFS) i vinduet | Højere end episodens gennemsnit (`lufs_delta_db > +2.0`) peger ofte på engagement, latter eller livlig diskussion. |
| `lufs_peak` | Spidsbelastning i vinduet | En skarp spids med få ord i `transcript.json` er næsten altid et mikrofonstød, stol eller host — tjek teksten! |
| `silence_ratio` | Andel af vinduet med stilhed (`< -35 dB`) | Lav stilhed (`< 0.12`) og hurtige skift tyder på stramt tempo. Høj stilhed (`> 0.35`) tyder på langsom tænkepause. |
| `segment_rate_per_min` | Tale-segmenter pr. minut | Proxy for hurtig ping-pong og replikskifte. Høje tal (`>= 18/min`) markerer ofte grin eller skarp Q&A. |
| `turn_transitions` | Taler- eller pauseskift i vinduet | Mange skift + klar tekst = dynamisk samtale. |
| `energy_score` | Deterministisk samlet score (`0.0–1.0`) | Forfiltrering til hurtigt at finde hotspots. Vurdér altid indholdet i teksten før udvælgelse. |

## Gode mønstre
- **Livlig uenighed:** `lufs_delta_db >= +1.5` + `turn_transitions >= 3` + lav `silence_ratio`.
- **Stille overbevisning (oversé dem ikke!):** Rolig stemmeføring (`lufs_delta_db` tæt på `0` eller let negativ) med en knivskarp påstand i teksten. Afvis aldrig et stærkt citat bare fordi taleren taler roligt.
- **Latter + pointe:** Kort lydstyrketop lige efter et klart setup.

## Falske positiver der skal sorteres fra
- **Mikrofonstød / bordslag:** Høj `lufs_peak`, næsten nul ord i `transcript.json`.
- **Lang enetale uden retning:** Vedvarende høj `lufs_mean` i 2+ minutter uden replikskift og uden tydelig pointe.
- **Intro-/outromusik:** Jævn høj LUFS helt i starten eller slutningen af filen.
