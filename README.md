# Vera bot — magicpin AI Challenge

FastAPI service implementing the 5 judge endpoints (`/v1/healthz`, `/v1/metadata`, `/v1/context`, `/v1/tick`, `/v1/reply`) plus optional `/v1/teardown`.

## Approach
- `composer.py` — routes on trigger `kind` (24 kinds + generic fallback) over category / merchant / trigger / customer contexts. Every message is anchored on a fact present in the pushed contexts (numbers, dates, digest source, offers, slots). Nothing is invented. Hindi-English mix when the merchant/customer language says `hi`. Customer-facing triggers are sent as `merchant_on_behalf`.
- `conversation_handlers.py` — reply logic: auto-reply detection (patterns + repeats, tracked per merchant), intent → immediate action (no more qualifying questions), opt-out/hostile → graceful exit, off-topic → polite redirect, unclear → one nudge then back off.
- `bot.py` — state in memory, idempotent versioned context store, one action per merchant per tick, suppression-key dedup, anti-repetition, 20s tick budget.
- `llm_polish.py` — optional; only active if `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is set. Falls back to the rule-based text on any error, and rejects output whose numbers differ from the draft.

## Run locally
    pip install -r requirements.txt
    uvicorn bot:app --host 0.0.0.0 --port 8080
    BOT_URL=http://localhost:8080 python judge_simulator.py   # needs an LLM key for scoring

## Deploy on Render
1. Push this folder to a GitHub repo.
2. Render → New → Web Service → connect the repo (or New → Blueprint to use `render.yaml`).
3. Build: `pip install -r requirements.txt` · Start: `uvicorn bot:app --host 0.0.0.0 --port $PORT`.
4. Open `https://<your-service>.onrender.com/v1/healthz` — expect `{"status":"ok",...}`.
5. Free instances sleep when idle: wake it (open healthz) just before the test, and do not redeploy during the test window (state is in memory).
