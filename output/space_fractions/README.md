# Space Fractions — Standalone Desktop Application

A **native Python 3.11 Tkinter desktop learning game** (not a web server or browser app) teaching sixth-grade fraction addition, subtraction, multiplication, division, and simplification, built from `examples/space_fractions/{Architecture_Documentation.md,Architecture_View.md}` per the course desktop-application specification.

## Generation & Provenance Note

- **Form Factor:** Standalone local desktop GUI (`tkinter` + `sqlite3`, zero HTTP/Express/browser dependencies).
- **Provenance:** Reference desktop implementation authored directly against the preprocessed Space Fractions specification (`architecture.json` + 13 PlantUML views + instructor desktop requirement), without OpenRouter or post-generation web scaffolding. Because no funded `DEEPSEEK_API_KEY` balance was available (`HTTP 402 Insufficient Balance`), no paid `deepseek-v4-pro` `RUN_REPORT.md` is claimed here; meanwhile, the parent `ArchitectureCodeAgent` (`target_mode="desktop"` default) is configured to target this same standalone desktop form factor when run with a funded key.

---

## Requirements & UML Coverage

| ID | Category | Status | Desktop Implementation |
|----|----------|--------|------------------------|
| `FR-1` | Functional (`Play game`) | Implemented | Native Tkinter window (`app.py`, `space_fractions/desktop_gui.py`) with animated starfield Intro Briefing, Main Menu (`Play Game`, `View Score`, `View Help`, `Admin: Update Questions`), multiple-choice + equivalent-fraction input, `Playing <-> Paused -> GameOver` state machine, and Ending Debriefing scene |
| `NFR-1` | Performance | Implemented | In-process `fractions.Fraction` solver & `Game` state machine (<1 ms per answer; verified sub-50 ms across 500 evaluations) |
| `ASR-1` | Data Durability | Implemented | Embedded `SQLiteStore` (`WAL` mode, `space_fractions/persistence.py`) persisting curriculum questions, active game sessions, and high scores across restarts (`sql/game_ddl.sql`, `sql/question_ddl.sql`) |
| `ASR-2` | Security | Partial | Salted `PBKDF2-HMAC-SHA256` (`120,000` iterations) `Admin` authentication (`space_fractions/auth.py`) protecting curriculum updates; cloud OAuth2/Istio/pen-testing deferred (see `docs/architecture-decisions.md`) |

---

## Prerequisites & Setup

Requires Python 3.11+ (uses only Python standard library at runtime; `pytest` is used for automated tests):

```powershell
python -m pip install -r requirements.txt
```

## Run (Desktop Window)

```powershell
python app.py
```

- **Default local demo Admin login** (for the **Admin: Update Questions** console): username `admin`, password `admin-space-2026` (override initial seed password via `SPACE_FRACTIONS_ADMIN_PASSWORD` or database path via `--db path/to/space_fractions.db`).

## Test

```powershell
python -m pytest
```

---

## Project Layout

```text
app.py                              - Desktop application CLI/GUI entrypoint (`python app.py`)
space_fractions/
  desktop_gui.py                    - Tkinter desktop window (Intro, Menu, Play, Ending, Scores, Help, Admin)
  game.py                           - GameComponent (`Game`, Playing/Paused/GameOver state machine, scoring)
  questions.py                      - QuestionComponent (`Question`, fraction parser, 10-problem 6th-grade bank)
  persistence.py                    - SQLite WAL repository & PBKDF2 password hashing (ASR-1, ASR-2)
  auth.py                           - UserComponent (`User`) & AdminComponent (`Admin` auth guard)
sql/{game_ddl.sql,question_ddl.sql} - Relational schemas (closing missing sql/question_ddl.sql reference)
openapi.yaml / internal.proto       - Preserved Section L logical interface contracts
k8s/spacefractions-deployment.yaml  - Preserved Section L container manifest
docs/traceability.csv               - Full FR-1, NFR-1, ASR-1, ASR-2 traceability matrix
docs/architecture-decisions.md      - DEC-1..DEC-5 (desktop adaptation, SQLite, PBKDF2, CONFLICTING_SLO)
tests/test_space_fractions.py       - Unit, persistence, security, performance, and desktop GUI tests
```

## Limitations & Deferred Cloud Items

- External PostgreSQL, Redis, RabbitMQ, Elasticsearch, Kubernetes service mesh, and OAuth2 provider from the cloud prose are intentionally adapted/deferred in favor of a self-contained local desktop application (`DEC-1`..`DEC-3`).
- `CONFLICTING_SLO` (`99.99%` uptime vs `1%` error budget in Section G) is preserved verbatim and flagged in `DEC-5`.
