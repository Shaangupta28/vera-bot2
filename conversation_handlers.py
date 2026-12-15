"""Multi-turn reply logic: auto-reply detection, intent routing, hostility/opt-out, off-topic."""
from __future__ import annotations

import re
from typing import Optional

AUTO_PATTERNS = [
    r"thank you for contacting", r"thanks for contacting", r"our team will (get back|respond|reach)",
    r"will respond (shortly|soon)", r"automated (assistant|message|reply)", r"auto[- ]?reply",
    r"aapki jaankari ke liye", r"hamari team tak", r"main ek automated", r"currently unavailable",
    r"we are (currently )?(closed|away)", r"business hours", r"shukriya.*sampark", r"dhanyavaad.*sampark",
    r"this is an automated",
]
STOP_PATTERNS = [
    r"\bstop\b", r"not interested", r"don'?t (message|contact|text)", r"do not (message|contact)",
    r"unsubscribe", r"leave me alone", r"\bspam\b", r"useless", r"bother", r"nahi chahiye",
    r"mat bhej", r"band karo", r"disturb", r"remove (me|my number)",
]
ABUSE_PATTERNS = [r"\bidiot", r"\bstupid", r"\bfuck", r"\bbastard", r"\bshut up", r"bakwaas", r"\bchutiya", r"\bmadarchod"]
INTENT_PATTERNS = [
    r"\byes\b", r"\bhaan\b", r"\bha\b", r"\bokay\b", r"\bok\b", r"let'?s do it", r"go ahead", r"do it", r"sounds good",
    r"please (send|do|proceed|update)", r"send (me )?(it|the|that)", r"karo", r"kar do", r"bhej do", r"chalega",
    r"i want to join", r"join", r"judna", r"judrna", r"what'?s next", r"whats next", r"proceed", r"confirm", r"sure",
    r"batao", r"show me", r"draft",
]
OFFTOPIC_PATTERNS = [r"\bgst\b", r"income tax", r"\bitr\b", r"loan", r"visa", r"insurance", r"cricket score", r"weather", r"politics",
                     r"legal advice", r"lawyer", r"stock", r"crypto"]
QUESTION_WORDS = [r"\?", r"\bhow\b", r"\bwhat\b", r"\bkaise\b", r"\bkya\b", r"\bkitna\b", r"\bwhy\b"]


def _any(patterns, text):
    return any(re.search(p, text, re.I) for p in patterns)


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", (t or "").lower())).strip()


def detect_hinglish(text: str) -> bool:
    return bool(re.search(r"\b(hai|hain|kya|nahi|nhi|aap|aapka|karo|kar do|bhej|chahiye|batao|haan|kaise|mujhe|judna|judrna)\b", text, re.I))


def respond(state: dict, message: str, merchant: Optional[dict] = None, category: Optional[dict] = None,
            last_bot_body: str = "") -> dict:
    """state: {history:[{from,msg}], auto_count:int, nudges:int, ...} (mutated). Returns /v1/reply response."""
    text = message or ""
    n = _norm(text)
    hist = state.setdefault("history", [])
    prior_merchant_msgs = [_norm(h["msg"]) for h in hist if h["from"] in ("merchant", "customer")][:-1]
    hi = detect_hinglish(text) or state.get("hi", False)
    state["hi"] = hi
    who = ""
    if merchant:
        first = (merchant.get("identity") or {}).get("owner_first_name") or ""
        if first and merchant.get("category_slug") == "dentists" and not first.startswith("Dr"):
            first = f"Dr. {first}"
        who = f"{first}, " if first else ""

    # 1a) explicit opt-out -> end gracefully
    if _any(STOP_PATTERNS, text):
        state["ended"] = True
        return {"action": "end", "rationale": "Merchant opted out; exiting politely without further nudges."}
    # 1b) abuse without opt-out -> one calm de-escalation, stay available; second time -> exit
    if _any(ABUSE_PATTERNS, text):
        state["abuse"] = state.get("abuse", 0) + 1
        if state["abuse"] >= 2:
            state["ended"] = True
            return {"action": "end", "rationale": "Repeated abuse; exiting politely."}
        return {"action": "send",
                "body": (f"{who}maaf kijiye agar pareshaani hui. Main sirf aapke Google profile aur offers mein madad ke liye hoon — jab zarurat ho, yahin likh dijiye." if hi else
                         f"{who}sorry for the trouble. I'm only here to help with your Google profile and offers — message here whenever it's useful."),
                "cta": "none", "rationale": "Hostile tone: apologised once, no pitch, stayed on-mission and left the door open."}

    # 2) auto-reply: pattern OR same message seen before
    repeated = n and n in prior_merchant_msgs
    if _any(AUTO_PATTERNS, text) or repeated:
        state["auto_count"] = state.get("auto_count", 0) + 1
        if state["auto_count"] >= 2 or repeated:
            state["ended"] = True
            return {"action": "end", "rationale": "Repeated canned auto-reply detected; stopping to avoid wasting turns. Will retry via owner later."}
        return {"action": "send",
                "body": ("Lagta hai yeh auto-reply hai. Jab owner/manager free ho, unse kehna ki Vera ne ek zaroori update bheja hai — bas 'YES' likh dein." if hi else
                         "Looks like an auto-reply. When the owner or manager is free, please ask them to reply YES to this message and I'll take it from there."),
                "cta": "binary_yes_stop",
                "rationale": "First auto-reply: one short flag for the owner, then exit if it repeats."}

    # 3) off-topic request -> polite redirect, stay on mission
    if _any(OFFTOPIC_PATTERNS, text):
        return {"action": "send",
                "body": (f"{who}yeh mere scope se bahar hai — iske liye aapke CA/advisor se baat karna sahi rahega. Main aapke Google profile, offers aur customers ke liye madad kar sakti hoon. Pichla update dekhna chahenge? Reply YES." if hi else
                         f"{who}that's outside what I can help with — your CA/advisor is the right person for it. I can help with your Google profile, offers and customers. Want to pick up where we left off? Reply YES."),
                "cta": "binary_yes_stop", "rationale": "Off-topic ask declined politely; redirected to the merchant-growth thread."}

    # 4) commitment / intent -> action mode immediately (no qualifying questions)
    if _any(INTENT_PATTERNS, text):
        topic = ""
        if merchant and category:
            offers = [o.get("title") for o in merchant.get("offers", []) if o.get("status") == "active"]
            topic = (f" Aapka live offer '{offers[0]}' use kar rahi hoon." if hi else f" Using your live offer '{offers[0]}'.") if offers else ""
        body = (f"{who}done — main abhi draft bana rahi hoon aur 10 minute mein yahin bhej dungi.{topic} Draft aane ke baad bas confirm karna hai; kuch aur chahiye toh yahin likh dijiye."
                if hi else
                f"{who}done — I'm drafting it now and will send it here in about 10 minutes.{topic} Once it's here, just confirm and I'll proceed; reply with anything you'd like changed.")
        state["nudges"] = 0
        return {"action": "send", "body": body, "cta": "open_ended",
                "rationale": "Merchant committed; switched straight to action (draft + confirm) rather than asking more questions."}

    # 5) questions -> short helpful answer + single next step
    if _any(QUESTION_WORDS, text):
        return {"action": "send",
                "body": (f"{who}achha sawaal. Short mein: main aapke profile data (views, calls, offers) ke basis pe suggest karti hoon, aur sab kuch aapke approval ke baad hi live hota hai. Kya main iska ek draft bhej doon? Reply YES." if hi else
                         f"{who}good question. In short: I suggest based on your profile data (views, calls, offers), and nothing goes live without your approval. Want me to send a draft? Reply YES."),
                "cta": "binary_yes_stop", "rationale": "Answered the question briefly; single binary next step."}

    # 6) unclear / lukewarm -> one gentle nudge, then back off
    state["nudges"] = state.get("nudges", 0) + 1
    if state["nudges"] >= 3:
        state["ended"] = True
        return {"action": "end", "rationale": "Three unanswered/unclear turns; exiting gracefully."}
    if state["nudges"] == 2:
        return {"action": "wait", "wait_seconds": 86400, "rationale": "Merchant lukewarm; back off 24h."}
    return {"action": "send",
            "body": ("Samajh gayi. Ek line mein: aapko draft chahiye ya baad mein baat karein? 'YES' for draft." if hi else
                     "Got it. In one line: want me to send the draft now, or catch you later? Reply YES for the draft."),
            "cta": "binary_yes_stop", "rationale": "Unclear reply; one gentle clarification with a binary option."}
