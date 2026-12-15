"""magicpin AI Challenge — Vera bot. FastAPI app exposing the 5 judge endpoints.

Run locally:  uvicorn bot:app --host 0.0.0.0 --port 8080
On Render:    uvicorn bot:app --host 0.0.0.0 --port $PORT
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from composer import compose
from conversation_handlers import respond
from llm_polish import maybe_polish

app = FastAPI(title="Vera bot")
START = time.time()
LOCK = threading.Lock()

VALID_SCOPES = {"category", "merchant", "customer", "trigger"}
contexts: dict[tuple[str, str], dict] = {}   # (scope, id) -> {version, payload}
conversations: dict[str, dict] = {}          # conv_id -> state
sent_keys: set[str] = set()                  # suppression keys already used
sent_pairs: set[tuple] = set()               # (merchant, trigger) already sent
merchant_auto: dict[Optional[str], int] = {}  # consecutive auto-replies seen per merchant

TEAM = os.getenv("TEAM_NAME", "Shaan Gupta")
CONTACT = os.getenv("CONTACT_EMAIL", "shaan@example.com")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def ctx(scope: str, cid: Optional[str]) -> Optional[dict]:
    if not cid:
        return None
    rec = contexts.get((scope, cid))
    return rec["payload"] if rec else None


@app.get("/")
async def root():
    return {"service": "vera-bot", "status": "ok"}


@app.get("/v1/healthz")
async def healthz():
    counts = {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}
    for (scope, _cid) in list(contexts.keys()):
        counts[scope] = counts.get(scope, 0) + 1
    return {"status": "ok", "uptime_seconds": int(time.time() - START), "contexts_loaded": counts}


@app.get("/v1/metadata")
async def metadata():
    return {
        "team_name": TEAM,
        "team_members": [TEAM],
        "model": "rule-based composer" + (" + LLM polish" if os.getenv("ANTHROPIC_API_KEY") or os.getenv("OPENAI_API_KEY") else ""),
        "approach": "Trigger-kind router over 4 contexts; grounded templates (no invented facts), auto-reply/intent/opt-out aware reply handler",
        "contact_email": CONTACT,
        "version": "2.0.0",
        "submitted_at": os.getenv("SUBMITTED_AT", now_iso()),
    }


class CtxBody(BaseModel):
    scope: str
    context_id: str
    version: int
    payload: dict[str, Any]
    delivered_at: Optional[str] = None


@app.post("/v1/context")
async def push_context(body: CtxBody):
    if body.scope not in VALID_SCOPES:
        return JSONResponse(status_code=400, content={"accepted": False, "reason": "invalid_scope",
                                                      "details": f"scope must be one of {sorted(VALID_SCOPES)}"})
    key = (body.scope, body.context_id)
    with LOCK:
        cur = contexts.get(key)
        if cur and cur["version"] > body.version:
            return JSONResponse(status_code=409, content={"accepted": False, "reason": "stale_version",
                                                          "current_version": cur["version"]})
        if cur and cur["version"] == body.version:  # idempotent no-op
            return {"accepted": True, "ack_id": f"ack_{body.context_id}_v{body.version}", "stored_at": now_iso()}
        contexts[key] = {"version": body.version, "payload": body.payload}
    return {"accepted": True, "ack_id": f"ack_{body.context_id}_v{body.version}", "stored_at": now_iso()}


class TickBody(BaseModel):
    now: Optional[str] = None
    available_triggers: list[str] = []


@app.post("/v1/tick")
async def tick(body: TickBody):
    candidates = []
    for tid in body.available_triggers:
        trg = ctx("trigger", tid)
        if not trg:
            continue
        mid = trg.get("merchant_id") or (trg.get("payload") or {}).get("merchant_id")
        merchant = ctx("merchant", mid)
        if not merchant:
            continue
        category = ctx("category", merchant.get("category_slug"))
        if not category:
            continue
        candidates.append((trg.get("urgency", 1), tid, trg, mid, merchant, category))
    candidates.sort(key=lambda c: -c[0])

    actions, merchants_this_tick = [], set()
    deadline = time.time() + 20  # stay well inside the 30s budget
    for _urg, tid, trg, mid, merchant, category in candidates:
        if len(actions) >= 20 or time.time() > deadline:
            break
        skey = trg.get("suppression_key") or tid
        if skey in sent_keys or (mid, tid) in sent_pairs or mid in merchants_this_tick:
            continue
        customer = ctx("customer", trg.get("customer_id")) if trg.get("customer_id") else None
        if trg.get("scope") == "customer" and not customer:
            continue  # cannot message a customer we know nothing about
        if customer and not (customer.get("consent") or {}).get("scope") and (customer.get("preferences") or {}).get("reminder_opt_in") is False:
            continue  # no consent / opted out
        try:
            msg = compose(category, merchant, trg, customer)
            msg["body"] = maybe_polish(msg, category, merchant, trg, customer)
        except Exception:
            continue
        if not msg.get("body"):
            continue
        conv_id = f"conv_{mid}_{tid}"
        conversations[conv_id] = {"history": [{"from": "bot", "msg": msg["body"]}], "merchant_id": mid,
                                  "customer_id": trg.get("customer_id"), "trigger_id": tid,
                                  "last_bot_body": msg["body"], "auto_count": 0, "nudges": 0}
        sent_keys.add(skey)
        sent_pairs.add((mid, tid))
        merchants_this_tick.add(mid)
        actions.append({
            "conversation_id": conv_id, "merchant_id": mid, "customer_id": trg.get("customer_id"),
            "send_as": msg["send_as"], "trigger_id": tid, "template_name": msg["template_name"],
            "template_params": msg["template_params"], "body": msg["body"], "cta": msg["cta"],
            "suppression_key": msg["suppression_key"], "rationale": msg["rationale"],
        })
    return {"actions": actions}


class ReplyBody(BaseModel):
    conversation_id: str
    merchant_id: Optional[str] = None
    customer_id: Optional[str] = None
    from_role: str = "merchant"
    message: str = ""
    received_at: Optional[str] = None
    turn_number: int = 1


@app.post("/v1/reply")
async def reply(body: ReplyBody):
    st = conversations.setdefault(body.conversation_id, {"history": [], "merchant_id": body.merchant_id,
                                                         "auto_count": 0, "nudges": 0})
    if st.get("ended"):
        return {"action": "end", "rationale": "Conversation already closed."}
    st["history"].append({"from": body.from_role, "msg": body.message})
    mid = body.merchant_id or st.get("merchant_id")
    merchant = ctx("merchant", mid)
    category = ctx("category", (merchant or {}).get("category_slug"))
    # auto-replies are tracked per merchant too: a canned reply often arrives under a fresh conversation id
    before = merchant_auto.get(mid, 0)
    st["auto_count"] = max(st.get("auto_count", 0), before)
    try:
        out = respond(st, body.message, merchant, category, st.get("last_bot_body", ""))
        merchant_auto[mid] = st["auto_count"] if st["auto_count"] > before else 0
    except Exception:
        out = {"action": "send", "body": "Got it — I'll take this forward and share the next step shortly.",
               "cta": "open_ended", "rationale": "fallback after handler error"}
    # anti-repetition: never send the exact same body twice in a conversation
    if out.get("action") == "send":
        prev = {h["msg"] for h in st["history"] if h["from"] == "bot"}
        if out["body"] in prev:
            out = {"action": "end", "rationale": "Would repeat a previous message verbatim; exiting instead."}
        else:
            st["history"].append({"from": "bot", "msg": out["body"]})
            st["last_bot_body"] = out["body"]
    return out


@app.post("/v1/teardown")
async def teardown():
    with LOCK:
        contexts.clear(); conversations.clear(); sent_keys.clear(); sent_pairs.clear(); merchant_auto.clear()
    return {"ok": True}
