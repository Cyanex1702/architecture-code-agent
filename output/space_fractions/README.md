# Space Fractions Game Service

A minimal Node.js/Express service implementing the Space Fractions game locally.
This project satisfies the documented requirements FR-1, NFR-1, ASR-1, and ASR-2
as a local MVP (PostgreSQL, full OAuth2, and penetration testing are deferred).

## Requirements coverage

| ID | Title | Status | Notes |
|----|-------|--------|-------|
| FR-1 | Play game | implemented | `GET /play` returns `{ gameId }` |
| NFR-1 | Performance | implemented | Game state machine + scoring, `internal.proto` contract |
| ASR-1 | Data durability | implemented | Durable JSON file store (`src/persistence.js`) |
| ASR-2 | Security | partial | OAuth2-stub bearer auth middleware; pen testing/vuln scanning deferred |

## Prerequisites

- Node.js >= 18 (documented baseline 18–20 in DEC-1, tested on Node 24)
- npm (bundled with Node)

## Setup

```bash
npm install
```

## Run

### Locally

```bash
npm start
# or: node src/app.js
```

Open `http://localhost:3000/` in a browser to play the **Space Fractions** web UI (Main Menu -> Active Mission -> Summary), or call the JSON API directly (`PORT` configurable via env).

### With Docker

```bash
docker build -t spacefractions-game .
docker run -p 3000:3000 spacefractions-game
```

The container runs as non-root `node` with a pre-created writable `/data` directory (`GAME_STORE_DIR=/data`).

## API & Gameplay

- **Browser UI:** `GET /` serves `public/index.html` (start mission, solve 6th-grade fraction `+`, `-`, `×`, `÷` problems, pause/resume/end, review flight log). Equivalent fractions (e.g. `2/4` for `1/2`) are accepted; players start with 3 lives (shields).
- **Health Check:** `GET /health` -> `200 { "status": "ok" }` (unauthenticated).
- **Start Game (`GET /play`):** Requires `Authorization: Bearer stub-token-123`; returns `200 { "gameId": "<uuid>" }`.
- **Fetch Game (`GET /games/:id`):** Returns public game state (`score`, `lives`, `streak`, `currentQuestion` without the answer key, and `history`).
- **Submit Answer (`POST /games/:id/answer`):** Accepts `{ "answer": "3/4" }` (or boolean `{ "correct": true }`); returns `400` on malformed fractions and `409` if paused/over.
- **State Controls:** `POST /games/:id/pause`, `POST /games/:id/resume`, `POST /games/:id/end` (invalid transitions return `409`).

## Test

```bash
npm test
```

Tests cover FR-1, NFR-1, ASR-1, and ASR-2 including error paths
(missing/invalid auth, corrupt persistence file, invalid state transitions).

## Project layout

```
src/app.js          - Express app, static UI, health, /play, and /games/:id/* endpoints
src/game.js         - Game state machine, 6th-grade fraction generator, equivalent-fraction grading
src/persistence.js  - Atomic unique-temp JSON file store (ASR-1) with dynamic env paths
src/auth.js         - OAuth2-stub bearer auth middleware (ASR-2 partial)
public/index.html   - Self-contained Space Fractions browser UI (Menu / Mission / Summary)
openapi.yaml        - External REST API contract (artifact A-001, FR-1)
internal.proto      - Internal gRPC GameService.Play contract (artifact A-002, NFR-1)
sql/game_ddl.sql    - Games table DDL (artifact A-003, ASR-1)
k8s/...             - Kubernetes Deployment + PersistentVolumeClaim + health probes (ASR-1)
tests/test_app.js   - Isolated unit & HTTP integration tests for all requirements and error paths
docs/traceability.csv - Requirement traceability matrix
docs/architecture-decisions.md - Architecture decisions log
```

## Architecture decisions

See `docs/architecture-decisions.md` for DEC-1 through DEC-5, including the
CONFLICTING_SLO, the file-store-for-PostgreSQL substitution, and the ASR-2
partial implementation.

## Limitations

- PostgreSQL 14–15 is the documented production target (ASR-1); the local MVP
  uses a file-based durable JSON store. Migration path documented in DEC-2.
- Full OAuth2 provider is not implemented; a bearer-stub middleware is used
  instead (ASR-2 partial). Penetration testing and vulnerability scanning are
  deferred to CI/production (DEC-3).
- The SLO states 99.99% uptime vs 1% error budget (CONFLICTING_SLO); both
  values are preserved and flagged for stakeholder resolution (DEC-5).
- `sql/question_ddl.sql` is referenced but missing; `sql/game_ddl.sql`
  substitutes (DEC-2).
