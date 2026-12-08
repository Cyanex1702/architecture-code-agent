# Testing Without a Funded DeepSeek Key

> **Important Assignment Requirement:** The assignment requires **`deepseek-v4-pro`** via the official DeepSeek API (`https://api.deepseek.com`). That remains the out-of-the-box default, and the graded acceptance run **must** use it (`official_submission_run: true`). Non-DeepSeek providers are strictly for testing (`official_submission_run: false`) and label terminal status as `testing mode: <provider> / <model>`.

---

## Option A: Local Ollama ($0 local, no API key needed)

1. Install and start [Ollama](https://ollama.com) with an expanded context length (Ollama's default `4096`-token context truncates the agent's multi-turn planning prompt):
   ```powershell
   $env:OLLAMA_CONTEXT_LENGTH = "16384"   # or 32768
   ollama serve
   ```
2. Pull a local model that supports tool/function calling (for example Qwen 2.5 Coder):
   ```powershell
   ollama pull qwen2.5-coder:14b
   ```
   > **Hardware & Speed Note:** Per-request read timeout is **`600s`** for `ollama` and `custom` providers (`60s` for DeepSeek/OpenRouter). Non-DeepSeek runs default to `--loop-cap-scale 3.0` (`AGENT_LOOP_CAP_SCALE`, scaling phase caps from `8/32/20` to `24/96/60`; DeepSeek stays `1.0` -> `8/32/20`), append a worked `submit_plan` example (`plan_local_addendum.txt` + `plan_example.json`), tolerate minor JSON formatting near-misses via `coerced` audit notes, and return `FINISH_REJECTED` (with exact missing items and `next_step`) on premature `finish_phase` calls. On **CPU-only** or 8 GB GPUs, 7B models struggle with multi-step planning schemas; use a `14B+` tool-calling model on >=16 GB VRAM (Option C) or **OpenRouter** (Option B).
3. **In the Desktop GUI:**
   - Set **Provider** to `Ollama (local, testing only)`.
   - Enter your model tag (e.g. `qwen2.5-coder:14b`) in **Model** (leave **API key** empty).
   - Pick `Architecture_Documentation.md`, `Architecture_View.md`, and an **Output parent** folder, then click **Run**.
4. **Or via Headless CLI:**
   ```powershell
   .\.venv\Scripts\python.exe -m agent_app run `
     --provider ollama --model qwen2.5-coder:14b `
     --loop-cap-scale 3.0 `
     --doc examples/tiny/Architecture_Documentation.md `
     --views examples/tiny/Architecture_View.md `
     --out ./runs --accept-remote-processing --max-seconds 3600
   ```

---

## Option B: OpenRouter (free account + free tool-calling model)

1. Create a free account at [https://openrouter.ai](https://openrouter.ai) and create an API key.
2. Choose a free OpenRouter model ID with tool-calling support (for example `nvidia/nemotron-3.5-super-vl:free`). Free accounts get 50 requests per day; one Space Fractions run uses about 40.
3. **In the Desktop GUI:**
   - Set **Provider** to `OpenRouter (testing only)`.
   - Enter `nvidia/nemotron-3.5-super-vl:free` in **Model** and paste your OpenRouter key into **API key**, then click **Run**.
4. **Or via Headless CLI:**
   ```powershell
   $env:OPENROUTER_API_KEY = "sk-or-v1-..."
   .\.venv\Scripts\python.exe -m agent_app run `
     --provider openrouter --model nvidia/nemotron-3.5-super-vl:free `
     --doc examples/space_fractions/Architecture_Documentation.md `
     --views examples/space_fractions/Architecture_View.md `
     --out ./runs --accept-remote-processing
   ```

---

## Option C: Google Colab (Free T4 16 GB GPU, $0 local Ollama)

If your local PC has 8 GB VRAM or less, open [notebooks/colab_t4_test.ipynb](../notebooks/colab_t4_test.ipynb) in Google Colab:

1. In Colab, choose **Runtime → Change runtime type → T4 GPU**.
2. Click **Runtime → Run all** and upload the lightweight source zip (`ArchitectureCodeAgent-colab-src.zip`) when prompted in Cell 2 (or set `REPO_URL` to `https://github.com/Cyanex1702/architecture-code-agent.git`).
3. The notebook installs Ollama (`OLLAMA_CONTEXT_LENGTH=16384`), pulls `qwen2.5-coder:14b` onto the T4's 16 GB VRAM, runs `examples/tiny` (or `space_fractions`), prints `RUN_REPORT.md`, and downloads the generated `run-*.zip` bundle. Like all non-DeepSeek runs, this is strictly testing mode (`official_submission_run: false`).
