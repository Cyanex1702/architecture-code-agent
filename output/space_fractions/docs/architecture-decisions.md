# Architecture Decisions Log

Space Fractions game service. Decisions trace to the approved plan and the
architecture documentation. Each decision lists its source references,
alternative considered, impact, and implementation status.

## DEC-1 — Stack: Node.js 18 + Express.js 4

**Decision:** Use Node.js 18 + Express.js 4 for the local MVP, per the
documentation's recommended stack.

**Source refs:** documentation lines 52-53, 221.

**Alternative:** Monolithic or serverless architecture (documentation section J).

**Impact:** Matches documented stack; simple to install and test locally with
NODE_INSTALL / NODE_TEST recipes.

**Status:** Implemented. See `src/app.js`, `src/game.js`, `public/index.html`, `package.json`, `Dockerfile` (writable `/data` for non-root `node`).

## DEC-2 — Persistence: file-based durable JSON store instead of PostgreSQL

**Decision:** Use a file-based durable JSON store for ASR-1 locally instead of
PostgreSQL 14-15.

**Source refs:** documentation lines 35, 55, 307.

**Alternative:** PostgreSQL 14-15 (documented production target).

**Impact:** PostgreSQL unavailable offline; file store is durable across
restarts. `sql/game_ddl.sql` substitutes for the missing `sql/question_ddl.sql`
(referenced_only at documentation lines 35 and 307). Documented as a deferral
with a migration path to PostgreSQL.

**Status:** Implemented (local). See `src/persistence.js`, `sql/game_ddl.sql`.
PostgreSQL migration is deferred.

## DEC-3 — Security: OAuth2-stub bearer auth; defer pen testing / vuln scanning

**Decision:** Implement ASR-2 as an OAuth2-stub bearer-token middleware; defer
penetration testing and vulnerability scanning.

**Source refs:** documentation lines 26, 54, 59.

**Alternative:** Full OAuth2 provider + pen testing tooling.

**Impact:** Auth enforcement shape present and unit-testable; active security
scanning deferred to CI/production.

**Status:** Implemented (partial). See `src/auth.js`, `src/app.js`.
`tests/test_app.js` covers missing/invalid/valid token paths.

## DEC-4 — Traceability: include ASR-2 in docs/traceability.csv

**Decision:** Include ASR-2 in `docs/traceability.csv`, closing the
TRACEABILITY_GAP warning.

**Source refs:** documentation line 26, 191-197.

**Alternative:** Leave ASR-2 out of the matrix as documented.

**Impact:** Traceability matrix now maps all four requirements (FR-1, NFR-1,
ASR-1, ASR-2) and fills previously blank test cells.

**Status:** Implemented. See `docs/traceability.csv`.

## DEC-5 — SLO: document CONFLICTING_SLO without altering values

**Decision:** Document the CONFLICTING_SLO (99.99% uptime vs 1% error budget)
without altering either value.

**Source refs:** documentation lines 180-181.

**Alternative:** Pick one SLO value and silently drop the other.

**Impact:** Preserves both stated values; flags the inconsistency for
stakeholder resolution.

**Status:** Documented. See `README.md` Limitations.

## Requirement coverage summary

| Requirement | Status   | Files                                  | Tests        |
|-------------|----------|----------------------------------------|--------------|
| FR-1        | implemented | src/app.js, src/game.js, openapi.yaml | T-FR-1       |
| NFR-1       | implemented | src/game.js, internal.proto           | T-NFR-1      |
| ASR-1       | implemented | src/persistence.js, sql/game_ddl.sql, k8s/... | T-ASR-1 |
| ASR-2       | partial   | src/auth.js, src/app.js               | T-ASR-2      |

## Deferred items

- PostgreSQL 14-15 production target (ASR-1): file store substitutes locally.
- Full OAuth2 provider (ASR-2): bearer-stub middleware used locally.
- Penetration testing and vulnerability scanning (ASR-2): deferred to CI/prod.
- `sql/question_ddl.sql`: missing/referenced_only; `sql/game_ddl.sql` substitutes.
- CONFLICTING_SLO resolution: flagged to stakeholders.
