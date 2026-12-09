# Architecture Decisions Log — Space Fractions (Desktop Application)

Each decision traces explicitly to `Architecture_Documentation.md`, `Architecture_View.md`, and the course desktop delivery specification.

## DEC-1 — Standalone Python Tkinter Desktop Application Instead of Web Server

- **Decision:** Deliver Space Fractions as a **standalone native desktop GUI application** using Python 3.11 standard-library `tkinter` (`app.py` / `space_fractions/desktop_gui.py`), with zero HTTP web server, zero browser UI, and zero `localhost` port binding.
- **Source refs:** Course instructor specification (*"should be a desktop application instead of a web-based application"*), overriding the web/Express prose in `Architecture_Documentation.md` lines 7 and 52–53 while preserving all 13 PlantUML views in `Architecture_View.md`.
- **Alternative:** Node.js + Express web server on `localhost:3000` with a browser frontend.
- **Impact:** Launches directly as a native desktop window (`python app.py`) implementing the documented introductory scene, main menu (`Play Game`, `View Score`, `View Help`, `Admin: Update Questions`), fraction questions with multiple-choice options and equivalent-fraction input, `Playing <-> Paused -> GameOver` transitions, and ending feedback scene. Domain logic is decoupled from `root.mainloop()` so `pytest` verifies every requirement headlessly. Specification contract artifacts (`openapi.yaml`, `internal.proto`, `k8s/spacefractions-deployment.yaml`) are retained for Section L traceability.

## DEC-2 — Embedded SQLite WAL Durability Instead of External PostgreSQL + Closing Missing `sql/question_ddl.sql`

- **Decision:** Use embedded Python `sqlite3` in Write-Ahead Logging (`WAL`) mode (`space_fractions/persistence.py`) for durable local persistence (`ASR-1`), and supply both `sql/game_ddl.sql` and `sql/question_ddl.sql`.
- **Source refs:** `Architecture_Documentation.md` lines 35, 55, 298–301, 307 (`MISSING_REFERENCED_FILE` on `sql/question_ddl.sql`).
- **Alternative:** External PostgreSQL 14–15 server, Redis, RabbitMQ, and Elasticsearch.
- **Impact:** Zero external server setup required on a student or grader desktop PC; game sessions, high scores, and admin-edited curriculum questions survive application restarts atomically, and corrupt database files raise a deterministic `CorruptDatabaseError`.

## DEC-3 — Salted PBKDF2-HMAC-SHA256 Admin Guard (`ASR-2`) & Undocumented `AdminComponent`

- **Decision:** Implement `Admin` (`AdminComponent`, `SequenceDiagram2`, `ComponentDiagram` `D-011`) with salted `hashlib.pbkdf2_hmac('sha256', ..., 120_000)` password verification in SQLite before permitting `Admin.update_questions(...)`.
- **Source refs:** `Architecture_Documentation.md` lines 26, 59, 160; `Architecture_View.md` `UseCaseDiagram`, `ClassDiagram`, `SequenceDiagram2`, `ComponentDiagram` (`COMPONENT_UNDOCUMENTED` warning on `AdminComponent`).
- **Alternative:** Unprotected question editing or external cloud OAuth2/Vault infrastructure.
- **Impact:** Enforces real cryptographic credential verification locally without plaintext password storage; external OAuth2 identity provider, service mesh (Istio), and penetration/load testing suites remain deferred to distributed production deployments.

## DEC-4 — Closing `ASR-2` Traceability Matrix Gap & Blank Test Matrix

- **Decision:** Include `ASR-2` in `docs/traceability.csv` and map concrete `pytest` suites (`T-FR-1`, `T-NFR-1`, `T-ASR-1`, `T-ASR-2`) across `GameComponent`, `QuestionComponent`, `UserComponent`, and `AdminComponent`.
- **Source refs:** `Architecture_Documentation.md` lines 26, 31–36 (`TRACEABILITY_GAP`), 191–198 (`BLANK_TEST_MATRIX`).
- **Alternative:** Leave `ASR-2` and test cells blank as in the raw input document.
- **Impact:** Full requirement-to-code-to-test traceability across all four explicit requirement IDs.

## DEC-5 — Preserving `CONFLICTING_SLO` (`99.99%` Uptime vs `1%` Error Budget)

- **Decision:** Record both `99.99%` uptime (which implies a `0.01%` error budget) and the stated `1%` error budget without silently discarding either figure.
- **Source refs:** `Architecture_Documentation.md` lines 180–181 (`CONFLICTING_SLO`).
- **Alternative:** Arbitrarily delete one of the two numbers.
- **Impact:** Preserves stakeholder auditability and flags the discrepancy explicitly for resolution if the desktop trainer is ever paired with a cloud telemetry backend.
