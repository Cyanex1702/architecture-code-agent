# Demo & Manual Acceptance Guide

## 1. Offline Preprocessing Demo (Zero Cost)

Verify deterministic extraction on both the Space Fractions acceptance fixture and the independent Tiny Inventory fixture:

```powershell
.\.venv\Scripts\python.exe -m agent_app preprocess `
  --doc examples/space_fractions/Architecture_Documentation.md `
  --views examples/space_fractions/Architecture_View.md `
  --out ./runs_demo

.\.venv\Scripts\python.exe -m agent_app preprocess `
  --doc examples/tiny/Architecture_Documentation.md `
  --views examples/tiny/Architecture_View.md `
  --out ./runs_demo
```

Expected Space Fractions preprocessing summary:
- Explicit requirements: `ASR-1`, `ASR-2`, `FR-1`, `NFR-1`
- PlantUML diagrams: `13` (view counts `1 / 3 / 5 / 2 / 2`)
- Warnings recorded: `TRACEABILITY_GAP` (`ASR-2` omitted from table), `CONFLICTING_SLO` (`99.99%` vs `1%`), `BLANK_TEST_MATRIX`, `DUPLICATE_ARTIFACT`, `MISSING_REFERENCED_FILE` (`sql/question_ddl.sql`), `MISSING_EXTERNAL_DOC`

Expected Tiny Inventory preprocessing summary:
- Explicit requirements: `ASR-1`, `FR-1`
- PlantUML diagrams: `2` (`InventoryUseCase`, `InventorySequence`)

---

## 2. Packaged Windows Executable Smoke Test

```powershell
.\scripts\build.ps1
.\scripts\smoke.ps1
```

---

## 3. Manual Paid Live Acceptance (Author Key Required)

Live DeepSeek runs are not executed automatically during automated testing (`DEEPSEEK_API_KEY` is unset in the build environment). To run a bounded paid acceptance test on a disposable Windows environment:

```powershell
$env:DEEPSEEK_API_KEY = "sk-your-key-here"

# Step 1: Tiny generic fixture (with interactive verification approval)
.\.venv\Scripts\python.exe scripts/live_smoke.py --fixture tiny --out ./runs_live --allow-execution

# Step 2: Space Fractions acceptance fixture
.\.venv\Scripts\python.exe scripts/live_smoke.py --fixture space_fractions --out ./runs_live --allow-execution
```

Or launch `dist\ArchitectureCodeAgent.exe` by double-clicking on a clean Windows 10/11 x64 VM without Python installed:
1. Verify the GUI launches and generates `project/` without requiring a local Python runtime (verifier recipes are reported as unavailable/skipped -> `PARTIAL` if no external Python/Node exists).
2. In a separate verification environment with Python 3.11 installed, test the generated Space Fractions app:
   - `python -m pytest` passes on generated tests
   - Introductory screen / menu (Play, View Score, Help) works
   - Playing fraction questions updates score, supports Pause/Resume and Game Over, persists across restarts
   - Admin question update requires configured credential/CSRF and rejects unauthorized requests
   - `docs/traceability.csv` and `docs/architecture-decisions.md` map all explicit IDs (`FR-1`, `NFR-1`, `ASR-1`, `ASR-2`) and document deviations (`SQLite` vs `JSONB`, single-container MVP vs distributed microservices/K8s/Redis/RabbitMQ/Elasticsearch, missing `sql/question_ddl.sql`).
