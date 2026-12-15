"""Optional LLM polish. Off unless ANTHROPIC_API_KEY (or OPENAI_API_KEY) is set.

The rule-based draft is already grounded; the LLM may only rephrase it using the same facts.
Any error, timeout, or suspicious output falls back to the rule-based draft.
"""
from __future__ import annotations

import json
import os
import re
from urllib import request as urlrequest

TIMEOUT = float(os.getenv("LLM_TIMEOUT", "8"))
SYSTEM = ("You rewrite a WhatsApp message from Vera (magicpin's merchant assistant). Keep EVERY number, date, name, price and "
          "source exactly as in the draft. Do not add facts, offers, competitors or citations. Match the language mix of the draft. "
          "Keep it under 90 words, peer tone, no hype, single CTA in the last sentence. Return only the message text.")


def _numbers(s: str) -> set:
    return set(re.findall(r"\d[\d,\.]*", s))


def maybe_polish(msg: dict, category: dict, merchant: dict, trigger: dict, customer) -> str:
    draft = msg["body"]
    akey, okey = os.getenv("ANTHROPIC_API_KEY"), os.getenv("OPENAI_API_KEY")
    if not (akey or okey):
        return draft
    try:
        user = f"Category voice: {json.dumps((category or {}).get('voice', {}))[:600]}\nDraft:\n{draft}"
        if akey:
            req = urlrequest.Request("https://api.anthropic.com/v1/messages", method="POST",
                data=json.dumps({"model": os.getenv("LLM_MODEL", "claude-sonnet-4-5"), "max_tokens": 400, "temperature": 0,
                                 "system": SYSTEM, "messages": [{"role": "user", "content": user}]}).encode(),
                headers={"x-api-key": akey, "anthropic-version": "2023-06-01", "content-type": "application/json"})
            out = json.loads(urlrequest.urlopen(req, timeout=TIMEOUT).read())["content"][0]["text"].strip()
        else:
            req = urlrequest.Request("https://api.openai.com/v1/chat/completions", method="POST",
                data=json.dumps({"model": os.getenv("LLM_MODEL", "gpt-4o-mini"), "temperature": 0, "max_tokens": 400,
                                 "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}).encode(),
                headers={"Authorization": f"Bearer {okey}", "content-type": "application/json"})
            out = json.loads(urlrequest.urlopen(req, timeout=TIMEOUT).read())["choices"][0]["message"]["content"].strip()
        # guardrail: every number in the draft must survive, and no new numbers may appear
        if out and _numbers(out) == _numbers(draft) and len(out) < 900:
            return out
    except Exception:
        pass
    return draft
