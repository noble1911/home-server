# Home Server Registry

Single source of truth for **every project sharing this Mac Mini** (`192.168.1.117`).
If you add, move, or remove a service, update this file and `services.yaml`, then run
`./doctor.sh` to check for drift. Cloudflare tunnel routes are maintained in the
Cloudflare dashboard (domain `noblehaus.uk`) — mirror them here so they're discoverable.

> New here? Read `CONVENTIONS.md` before adding anything.

## Projects

| Project | Path (server) | Repo (local) | What it is |
|---|---|---|---|
| **home-server** | `~/home-server` | `~/random/HomeServer` | Umbrella: butler (AI brain+PWA+voice) + media/photos/books/smart-home/download stacks. Public via `cloudflared`. |
| **vector-llm** | `~/vector-llm` | `~/random/vector-llm` | Always-on-mic LLM brain for the Anki Vector robot. Runs as a **host Python process** (`python src/main.py`): host mic → faster-whisper STT → Ollama (qwen) → Kokoro TTS; escalates to butler; shares Postgres as user `vector-robot`. Its compose **provides the `ollama` container** (:11434). **Paused 2026-05-25** — host process stopped. Its launchd job `com.vector-llm` (RunAtLoad+KeepAlive) came back on the 2026-08-06 reboot and crash-looped ~11k times against an offline robot; **disabled 2026-09-06** (`launchctl enable gui/501/com.vector-llm` + bootstrap to resume). |
| **claude-esp** | `~/esp-gateway` | `~/random/claude-esp` | ESP32 AMOLED voice device. `esp-gateway` container (:8770) bridges device ↔ Groq STT ↔ butler ↔ Kokoro; Claude draws cards via `display_on_device`. **Deployed & running** from `~/esp-gateway`. |
| **games site** | `~/home-server/games` | this repo, `games/` | `games-gateway` (Caddy) on **:3010**: **https://games.noblehaus.uk/** — a hub page, and each game below under its own path (`/skidmarks/`, `/dont-lie/`, `/gunpey/`, `/tycoon-town/`, `/modern-combat/`, `/froths/`, `/sneaky-santa/`). Adding a game needs no Cloudflare change: `docs/17-games.md`. |
| **pet-esp / Little Meadow** | `butler/api/routes/pet.py` + shared `~/esp-gateway` | `~/IdeaProjects/pet-esp` | Child's pixel pet: hold-to-talk, live state per turn, dedicated `pet-meadow-3cdc756e3104` identity + pgvector memory. Reuses :8770, :8000 and :8880; no additional service/port. |
| **dont-lie** | `~/dont-lie` | — (not a git repo) | "Word Poker" web game — Expo/React-Native app (`App.tsx`, `app.json`, `eas.json`) built into an nginx image serving on **:3001** (`dont-lie-app`), on the `homeserver` net. Built with Expo `baseUrl` `/dont-lie` for the games site. |
| **wire-pod-backup** | `~/wire-pod-backup` | — | Backup/escrow data for wire-pod (Anki Vector auth), supporting vector-llm. **Not a running service.** |
| **gunpey** | `~/gunpey` | [noble1911/gunpey](https://github.com/noble1911/gunpey) | Gunpey 99 — the Node multiplayer server (which also serves the game) in a container `gunpey` on **:3003** (`git pull && docker compose up -d --build` in `~/gunpey`). |
| **super-skidmarks** | `~/super-skidmarks` | `~/IdeaProjects/super-skidmarks` ([noble1911/super-skidmarks](https://github.com/noble1911/super-skidmarks), private) | Web remake of Super Skidmarks — the built game and its WebSocket relay (`/ws`) in one Node container `super-skidmarks` on **:3002**. Source is rsynced from the laptop (never `reference/`), then `docker compose up -d --build`. |
| **tycoon-town** | `~/tycoon-town` | `~/IdeaProjects/tycoon-town` (laptop, no remote) | Tycoon Town — buy, run and flip a town's property against AI rivals, solo or up to 4 online. One Node container `tycoon-town` on **:3005** serves the game and its multiplayer relay (`/ws`), with a `/healthz` healthcheck. Deploy a commit from the laptop repo (`git archive` → rsync to `~/tycoon-town`, no git there → `docker compose up -d --build`); `.deployed-commit` records which commit is live. Static files in `~/games-static/tycoon-town` until 2026-09-27. |
| **modern-combat** | `~/modern-combat` | `~/IdeaProjects/modern-combat` ([noble1911/modern-combat](https://github.com/noble1911/modern-combat)) | Modern Combat — Close Combat-style tactics in three.js, with online 1v1 and co-op. One Node container `modern-combat` on **:3004** serves the built game and its multiplayer relay (`/ws`). Deploy from the laptop repo with `npm run deploy` (exports a commit to `~/modern-combat`, no git there, then `docker compose up -d --build`); `.deployed-commit` in that folder records which commit is live. |
| **froths-party** | `~/froths-party` | `~/IdeaProjects/froths-party` ([noble1911/froths-party](https://github.com/noble1911/froths-party), private) | Froths Party — Jackbox-style party pack (Quip Clash, British trivia quiz, Porky Pies bluffing, Odd One Out imposter game, Count Me In letters & numbers, Pub Debate brackets) for 3–10 phones. Node + Socket.IO server that also serves the React client, container `froths-party` on **:3006**, at games.noblehaus.uk/froths/. Custom question packs in the `froths-party_froths-data` volume; `PACKS_PASSWORD` in `~/froths-party/.env`. A committed version is rsynced from the laptop (`git archive`), then `docker compose up -d --build`; `.deployed-commit` records which commit is live. |
| **sneaky-santa** | `~/sneaky-santa` | `~/IdeaProjects/sneaky-santa` ([noble1911/sneaky-santa](https://github.com/noble1911/sneaky-santa), private) | Sneaky Santa — Secret Santa party game for 3–20 phones + a TV (secret draw, wrap a made-up present, guess the Santa). Node + Socket.IO server that also serves the React client, container `sneaky-santa` on **:3012**, at games.noblehaus.uk/sneaky-santa/. Uses the shared **Kokoro** (`kokoro-tts:8880`, voice `am_santa`) to read gifts aloud; fixed announcer lines are pre-rendered Breeze-TTS-2 clips in the repo. Rooms in memory (no volume). Deploy a commit from the laptop with `npm run deploy` (git archive → `~/sneaky-santa`, no git there → `docker compose up -d --build`); `.deployed-commit` records which commit is live. |

## Native (host) services — not Docker

| Service | Host port | Notes |
|---|---|---|
| **Jellyfin** | `8096` | `/Applications/Jellyfin.app` (12.2 arm64 as of 2026-12-20; rollback copy + data backup in `/Volumes/HomeServer/Backups/jellyfin/`) — runs natively (uses Apple VideoToolbox for HW transcode, which the Linux container can't). Reach from containers via `host.docker.internal:8096`. Container retired 2026-05-25. |
| **host-agent** | `7101` | `docker/host-agent/app.py` via launchd `uk.noblehaus.host-agent` — bare-metal CPU/RAM/swap, native apps + `docker stats`, all three drives, allow-listed move jobs for the media inbox. butler-api calls `host.docker.internal:7101` with `X-Agent-Token` (`HOST_AGENT_TOKEN` in `butler/.env`). Install: `scripts/16-host-agent.sh`. |
| **trading-bot** | `3015` (127.0.0.1 only) | "Trading Sim" in `~/trading-bot` (not a git repo on the server; deployed from the laptop with `scripts/deploy.sh`). Node/tsx server under launchd `uk.noblehaus.trading-bot` (RunAtLoad+KeepAlive). Replays FTSE 100 history and lets headless Claude Code (host `claude` CLI, `--safe-mode`) manage a pot, so it runs natively for the keychain login. **Public** at `trading.noblehaus.uk` (cloudflared → `host.docker.internal:3015`), password-protected (`TRADING_PASSWORD` in `~/trading-bot/.env`). Data `~/trading-bot/data/trading.db`, daily snapshots in `~/ServerBackups/trading-bot` (last 14). Logs `/tmp/trading-bot.{log,err}`. |
| **wire-pod** | — | WirePod macOS app (Anki Vector auth/server), supporting vector-llm. **Not running as of 2026-09-06** (only its mDNS helper launchd job is up). |

## Shared services (the contracts every project should reuse, not duplicate)

| Service | Internal address (homeserver net) | LAN address | Notes |
|---|---|---|---|
| **butler-api** | `http://butler-api:8000` | `http://192.168.1.117:8000` | Brain + per-user memory + tools. Auth: `X-API-Key: $INTERNAL_API_KEY` (internal → `user_id` in body) or user JWT. Memory is keyed by `user_id`. |
| **Notification socket** | `ws://butler-api:8000/api/notifications/ws` | via `butler.noblehaus.uk` (butler-app nginx) | The Android app's live connection (#214). Device-token auth (`butler.devices`); outbox `butler.notifications` (7 days). |
| **ebook-convert** | `http://ebook-convert:8080` | — (no host port) | Calibre `ebook-convert` behind `POST /convert {"path", "to": "epub"}` for Send to Kindle (#213). `Books/eBooks` mounted read-only; `X-Convert-Token` = `EBOOK_CONVERT_TOKEN` in `butler/.env`. Built from `butler/ebook_convert/` with butler-api. |
| **Kokoro TTS** | `http://kokoro-tts:8880` | `:8880` | OpenAI-compatible `/v1/audio/speech` (wav/mp3). |
| **Postgres** | `immich-postgres:5432` | `:5432` | DB `immich`, schema `butler` (+pgvector). Shared by butler & vector-llm. |
| **Ollama** | `http://ollama:11434` | `:11434` | Embeddings (`nomic-embed-text`) + qwen brain. The `ollama` **container** (from vector-llm's compose) is stopped; since 2026-09-06 the **native `/Applications/Ollama.app`** serves `:11434` on the host and butler reaches it via `http://host.docker.internal:11434` (`OLLAMA_URL` in `butler/.env`). Containers must use `host.docker.internal`, not `ollama`, until the container is brought back on the `homeserver` net. |
| **LiveKit** | `ws://livekit:7880` | `:7880-7882` | WebRTC for PWA voice. **LAN-only** — media (UDP/7882, TCP/7881) does NOT traverse the Cloudflare tunnel. |
| **Groq** (cloud) | — | — | Whisper STT. Key in `~/home-server/docker/voice-stack/.env`. |
| **homeserver** (Docker network) | — | — | `external: true`. How containers reach each other by name. |
| **cloudflared** | — | — | Public ingress; routes in the Cloudflare dashboard. |

See `services.yaml` for the full machine-readable port map (the source of truth for
"which host port is taken").

## Cloudflare tunnel routes (mirror of the dashboard — keep in sync)

| Hostname | → service |
|---|---|
| `butler.noblehaus.uk` | `butler-app:80` (PWA) |
| `butler-api.noblehaus.uk` | `butler-api:8000`. Kept for the ESP pet devices (pet-esp), which may call Butler from outside the LAN; the app itself goes through `butler.noblehaus.uk`. |
| ~~`esp-gateway.noblehaus.uk`~~ | **Not routed:** the hostname has no DNS record (checked 2026-10-07). The gateway runs on the LAN at `:8770`; add this route in the dashboard if ESP devices need it from outside. |
| `games.noblehaus.uk` | `games-gateway:80` — every game, under its own path (`docs/17-games.md`). **New games need no route of their own.** |
| `jellyfin.noblehaus.uk` | Jellyfin (native app): `host.docker.internal:8096` |
| `requests.noblehaus.uk` | `seerr:5055` |
| `books.noblehaus.uk` | `audiobookshelf:80` |
| `photos.noblehaus.uk` | `immich-server:2283` |
| `files.noblehaus.uk` | `nextcloud:80` |
| `ha.noblehaus.uk` | `homeassistant:8123`. Needs HA's `http.trusted_proxies` (docs/11-smart-home.md) or every request gets 400 |
| `trading.noblehaus.uk` | `host.docker.internal:3015`: native trading-bot (see Native services) |

Routes read from cloudflared's own log (`docker logs cloudflared \| grep "Updated to new configuration"`) on 2026-12-20.
Removed 2026-12-20: `lazylibrarian` (unused), `gunpey` (pointed at dont-lie's port), `dontlie` (duplicate of games.noblehaus.uk/dont-lie/).
cloudflared uses `--protocol http2`, not QUIC (see `docker/smart-home-stack/docker-compose.yml`).
Radarr, Sonarr, Prowlarr, Bazarr, qBittorrent and Dispatcharr
have **no** public hostname: they're home-network only, and the Services tab links them for admins
at `http://<LAN_HOST>:<port>` (`LAN_HOST` in `butler/.env`).

> `doctor.sh` can verify host ports against live containers, but it **cannot** see
> dashboard tunnel routes — those must be mirrored here by hand.
