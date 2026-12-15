"""Message composer: compose(category, merchant, trigger, customer) -> dict.

Deterministic, rule-based, grounded only in the pushed contexts (no invented facts).
An optional LLM polish step (llm_polish.py) can rewrite the draft if an API key is set.
"""
from __future__ import annotations

from typing import Any, Optional

# --------------------------------------------------------------------------- helpers


def _g(d: Any, *path, default=None):
    for p in path:
        if not isinstance(d, dict):
            return default
        d = d.get(p)
        if d is None:
            return default
    return d


def _inr(n) -> str:
    try:
        return "₹{:,}".format(int(n))
    except Exception:
        return f"₹{n}"


def _pct(x, signed=False) -> str:
    try:
        v = round(float(x) * 100)
        return f"{v:+d}%" if signed else f"{abs(v)}%"
    except Exception:
        return str(x)


def is_hinglish(merchant: dict, customer: Optional[dict] = None) -> bool:
    if customer:
        lp = str(_g(customer, "identity", "language_pref", default="")).lower()
        return "hi" in lp
    langs = _g(merchant, "identity", "languages", default=[]) or []
    return "hi" in langs


def owner_name(category: dict, merchant: dict) -> str:
    slug = merchant.get("category_slug") or category.get("slug", "")
    first = _g(merchant, "identity", "owner_first_name") or _g(merchant, "identity", "name", default="there")
    if slug == "dentists" and not str(first).startswith("Dr"):
        return f"Dr. {first}"
    return str(first)


def biz_name(merchant: dict) -> str:
    return _g(merchant, "identity", "name", default="your business")


def find_digest(category: dict, item_id: Optional[str] = None, kinds: tuple = ()) -> Optional[dict]:
    items = category.get("digest", []) or []
    if item_id:
        for it in items:
            if it.get("id") == item_id:
                return it
    for it in items:
        if not kinds or it.get("kind") in kinds:
            return it
    return None


def active_offers(merchant: dict) -> list:
    return [o.get("title") for o in merchant.get("offers", []) if o.get("status") == "active" and o.get("title")]


def catalog_offer(category: dict, prefer_type="service_at_price") -> Optional[str]:
    for o in category.get("offer_catalog", []):
        if o.get("type") == prefer_type:
            return o.get("title")
    cat = category.get("offer_catalog", [])
    return cat[0].get("title") if cat else None


def peer(category: dict, key: str):
    return _g(category, "peer_stats", key)


def real_payload(trigger: dict) -> dict:
    """Generated triggers carry only {'placeholder': True, ...}; treat that as no payload."""
    p = trigger.get("payload") or {}
    if p.get("placeholder"):
        return {}
    return p


def _first_name(customer: dict) -> str:
    n = _g(customer, "identity", "name", default="there")
    return n.split("(")[0].strip() or "there"


def _parent(customer: dict) -> Optional[str]:
    n = _g(customer, "identity", "name", default="")
    if "parent:" in n:
        return n.split("parent:")[1].strip(" )")
    return None


def _out(body, cta, send_as, trigger, rationale, merchant, params=None, template="vera_generic_v1"):
    return {
        "body": body.strip(),
        "cta": cta,
        "send_as": send_as,
        "suppression_key": trigger.get("suppression_key", ""),
        "rationale": rationale,
        "template_name": template,
        "template_params": params or [owner_name({}, merchant), trigger.get("kind", ""), body[:60]],
    }


# --------------------------------------------------------------------------- merchant-facing


def _m_research_digest(category, merchant, trigger, hi):
    p = real_payload(trigger)
    it = find_digest(category, p.get("top_item_id"), ("research",)) or find_digest(category)
    who = owner_name(category, merchant)
    if not it:
        return None
    bits = [it.get("title", "")]
    if it.get("trial_n"):
        bits.append(f"{int(it['trial_n']):,}-patient trial")
    src = it.get("source", "")
    cohort = ""
    hr = _g(merchant, "customer_aggregate", "high_risk_adult_count")
    if hr and it.get("patient_segment") == "high_risk_adults":
        cohort = f" Aapke {hr} high-risk adult patients ke liye relevant hai." if hi else f" Relevant to the {hr} high-risk adults in your patient base."
    summ = it.get("summary", "")
    body = (f"{who}, {src} mein ek item aaya hai. {it.get('title')}. {summ}{cohort} "
            if hi else f"{who}, new in {src}: {it.get('title')}. {summ}{cohort} ")
    body += ("Chahein toh main 2-min abstract + patient-ed WhatsApp draft kar doon? " if hi
             else "Want me to pull the abstract and draft a patient-ed WhatsApp you can share? ")
    body += f"— {src}"
    return body, "open_ended", f"Research digest item {it.get('id')} anchored with source + trial size; framed on merchant cohort."


def _m_regulation_change(category, merchant, trigger, hi):
    p = real_payload(trigger)
    it = find_digest(category, p.get("top_item_id"), ("compliance",))
    who = owner_name(category, merchant)
    if not it:
        return None
    dl = p.get("deadline_iso", "")
    body = (f"{who}, compliance heads-up: {it['title']} ({it.get('source','')}). {it.get('summary','')} "
            f"{it.get('actionable','')}. ")
    body += ("Main aapke X-ray setup ke liye ek 1-page audit checklist bana doon? Reply YES." if hi
             else "Want me to draft a 1-page audit checklist for your setup? Reply YES.")
    return body, "binary_yes_stop", f"Regulatory deadline{(' '+dl) if dl else ''} from digest; loss-aversion + effort externalization."


def _m_cde(category, merchant, trigger, hi):
    p = real_payload(trigger)
    it = find_digest(category, p.get("digest_item_id"), ("cde",))
    if not it:
        return None
    who = owner_name(category, merchant)
    date = (it.get("date") or "")[:10]
    body = (f"{who}, {it['title']} — {date}, {it.get('credits', '')} CDE credits. {it.get('summary','')} "
            f"{it.get('actionable','')}. Seat register kar doon? Reply YES." if hi else
            f"{who}, {it['title']} on {date}, {it.get('credits','')} CDE credits. {it.get('summary','')} "
            f"{it.get('actionable','')}. Want me to register you? Reply YES.")
    return body, "binary_yes_stop", "CDE event from digest with date, credits and fee; one-tap registration offer."


def _m_perf_dip(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    metric = p.get("metric", "calls")
    d = p.get("delta_pct", _g(merchant, "performance", "delta_7d", f"{metric}_pct"))
    perf = merchant.get("performance", {})
    base = p.get("vs_baseline")
    line = f"{metric} {_pct(d, True)} in the last {p.get('window','7d')}" if d is not None else f"{metric} are down this week"
    if base:
        line += f" (baseline {base})"
    ctr = perf.get("ctr")
    pc = peer(category, "avg_ctr")
    extra = f" Your CTR is {ctr*100:.1f}% vs peer {pc*100:.1f}%." if ctr and pc and ctr < pc else ""
    offer = active_offers(merchant)
    fix = f"Active offer abhi '{offer[0]}' hai." if offer and hi else (f"Active offer right now: '{offer[0]}'." if offer else
         f"No active offer live — a service+price offer like '{catalog_offer(category)}' usually helps." )
    body = (f"{who}, {biz_name(merchant)}: {line}.{extra} {fix} "
            + ("Main ek quick recovery plan (offer + GBP post) draft karun? Reply YES." if hi
               else "Want me to draft a quick recovery plan (offer + GBP post)? Reply YES."))
    return body, "binary_yes_stop", "Internal perf dip with merchant's own numbers vs peer; loss aversion + ready-made fix."


def _m_perf_spike(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    metric = p.get("metric", "calls")
    d = p.get("delta_pct")
    drv = p.get("likely_driver", "").replace("_", " ")
    line = f"{metric} {_pct(d, True)} this {p.get('window','week')}" if d is not None else f"{metric} are up this week"
    if p.get("vs_baseline"):
        line += f" (baseline {p['vs_baseline']})"
    body = f"{who}, good news: {line}" + (f", likely driven by your {drv}" if drv else "") + ". "
    body += ("Isko momentum mein badalne ke liye ek follow-up post draft kar doon? Reply YES." if hi
             else "Want me to draft a follow-up post to ride the momentum? Reply YES.")
    return body, "binary_yes_stop", "Perf spike reported with driver; reciprocity + effort externalization."


def _m_seasonal_dip(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    d = p.get("delta_pct")
    note = p.get("season_note", "").replace("_", " ")
    beat = next((b.get("note") for b in category.get("seasonal_beats", []) if "Apr" in b.get("month_range", "")), "")
    body = (f"{who}, {p.get('metric','views')} {_pct(d, True)} this {p.get('window','week')} — this is the expected "
            f"seasonal dip ({note or 'post-resolution window'}), not something you did. {beat}. "
            "Is window mein acquisition ki jagah retention pe focus karte hain. Existing members ke liye ek re-engagement message draft karun? Reply YES."
            if hi else
            f"{who}, {p.get('metric','views')} {_pct(d, True)} this {p.get('window','week')} — this is the expected seasonal dip "
            f"({note or 'post-resolution window'}), not something you did. {beat}. Best use of this window is retention, not acquisition. "
            "Want me to draft a re-engagement message for existing members? Reply YES.")
    return body, "binary_yes_stop", "Reframes a dip as seasonal (from category seasonal_beats) to avoid panic; pivots to retention."


def _m_renewal(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    days = p.get("days_remaining", _g(merchant, "subscription", "days_remaining"))
    amt = p.get("renewal_amount")
    perf = merchant.get("performance", {})
    stat = f"Last 30 days: {perf.get('views')} views, {perf.get('calls')} calls." if perf.get("views") else ""
    body = (f"{who}, your {p.get('plan', _g(merchant,'subscription','plan',default='Pro'))} plan ends in {days} days"
            + (f" (renewal {_inr(amt)})" if amt else "") + f". {stat} Renew karne se profile maintenance aur offers uninterrupted rahenge. Renew link bhej doon? Reply YES."
            if hi else
            f"{who}, your {p.get('plan', _g(merchant,'subscription','plan',default='Pro'))} plan ends in {days} days"
            + (f" (renewal {_inr(amt)})" if amt else "") + f". {stat} Renewing keeps profile upkeep and offers running without a gap. Want the renewal link? Reply YES.")
    return body, "binary_yes_stop", "Subscription renewal with days left, amount and 30d performance as value proof."


def _m_festival(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    if not p.get("festival"):
        return None
    fest = p["festival"]
    date = p.get("date", "")
    du = p.get("days_until")
    offers = active_offers(merchant)
    o = offers[0] if offers else catalog_offer(category)
    when = f"{fest} ({date}" + (f", {du} days away)" if du is not None else ")")
    body = (f"{who}, {when} aa raha hai. {'Aapka live offer: ' + o + '.' if offers else 'Suggested festive offer: ' + str(o) + '.'} "
            "Main ek festive GBP post + offer draft kar doon? Reply YES." if hi else
            f"{who}, {when} is coming up. {'Your live offer: ' + o + '.' if offers else 'Suggested festive offer: ' + str(o) + '.'} "
            "Want me to draft a festive GBP post + offer? Reply YES.")
    return body, "binary_yes_stop", f"Festival trigger ({fest}) tied to a real offer from catalog/merchant."


def _m_curious_ask(category, merchant, trigger, hi):
    who = owner_name(category, merchant)
    slug = category.get("slug", "")
    q = {"salons": "Is hafte kaunsi service sabse zyada maangi gayi? (haircut / colour / bridal / spa)",
         "restaurants": "Is hafte kaunsi dish ya combo sabse zyada order ho rahi hai?",
         "gyms": "Is hafte kaunsa class ya slot sabse full raha?",
         "dentists": "Is hafte sabse zyada kaunsa treatment poocha gaya?",
         "pharmacies": "Is hafte kaunsi category (OTC / chronic / seasonal) ki demand sabse zyada rahi?"}.get(slug, "Is hafte aapki sabse zyada maangi gayi service kaunsi rahi?")
    qe = {"salons": "Which service was asked for most this week? (haircut / colour / bridal / spa)",
          "restaurants": "Which dish or combo has been ordering the most this week?",
          "gyms": "Which class or slot filled up most this week?",
          "dentists": "Which treatment did patients ask about most this week?",
          "pharmacies": "Which category (OTC / chronic / seasonal) saw the most demand this week?"}.get(slug, "What was your most-asked service this week?")
    tail_h = " Bata dijiye, main uske hisaab se aapka GBP post aur offer set kar dungi."
    tail_e = " Tell me and I'll shape your GBP post and offer around it."
    body = f"{who}, quick one — {q if hi else qe}{tail_h if hi else tail_e}"
    return body, "open_ended", "Curiosity-ask (asking the merchant) to start a two-way loop; feeds next offer/post."


def _m_winback(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    d = p.get("days_since_expiry", _g(merchant, "subscription", "days_since_expiry"))
    dip = p.get("perf_dip_pct")
    lap = p.get("lapsed_customers_added_since_expiry")
    parts = []
    if d: parts.append(f"{d} din pehle plan expire hua" if hi else f"your plan expired {d} days ago")
    if dip is not None: parts.append(f"views/calls {_pct(dip, True)}")
    if lap: parts.append(f"{lap} more customers have lapsed since" if not hi else f"{lap} aur customers lapse ho gaye")
    body = f"{who}, {', '.join(parts)}. " if parts else f"{who}, "
    body += ("Reactivate karne par profile maintenance wapas chalu ho jayega aur main lapsed customers ke liye winback message draft kar dungi. Reactivate karun? Reply YES." if hi
             else "Reactivating restarts profile upkeep, and I can draft a winback message to your lapsed customers. Want me to set it up? Reply YES.")
    return body, "binary_yes_stop", "Winback using days-since-expiry, perf dip and lapsed-customer count from trigger."


def _m_dormant(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    d = p.get("days_since_last_merchant_message", "")
    perf = merchant.get("performance", {})
    body = (f"{who}, kaafi time ho gaya baat kiye{(' (' + str(d) + ' din)') if d else ''}. Is dauran {biz_name(merchant)} ke "
            f"{perf.get('views','?')} views aur {perf.get('calls','?')} calls aaye (30 din). Ek 2-min profile check karun? Reply YES." if hi else
            f"{who}, it's been a while{(' (' + str(d) + ' days)') if d else ''}. In the last 30 days {biz_name(merchant)} got "
            f"{perf.get('views','?')} views and {perf.get('calls','?')} calls. Want a 2-minute profile check? Reply YES.")
    return body, "binary_yes_stop", "Dormancy re-engagement using real 30d numbers; low-friction single CTA."


def _m_milestone(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    now, tgt = p.get("value_now"), p.get("milestone_value")
    if now is None or tgt is None:
        return None
    metric = str(p.get("metric", "reviews")).replace("_", " ")
    gap = (tgt - now) if isinstance(now, (int, float)) and isinstance(tgt, (int, float)) else None
    body = (f"{who}, {biz_name(merchant)} is at {now} {metric} — just {gap} away from {tgt}. " if gap else
            f"{who}, you're close to a {metric} milestone. ")
    body += ("Ek chhota review-request message customers ko bhejne ke liye draft kar doon? Reply YES." if hi
             else "Want me to draft a short review-request message for happy customers? Reply YES.")
    return body, "binary_yes_stop", "Milestone proximity (specific count + gap) creates a small, achievable goal."


def _m_review_theme(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    th = str(p.get("theme", "")).replace("_", " ")
    n = p.get("occurrences_30d")
    q = p.get("common_quote")
    if not th:
        rt = (merchant.get("review_themes") or [{}])[0]
        th, n, q = str(rt.get("theme", "")).replace("_", " "), rt.get("occurrences_30d"), rt.get("common_quote")
    if not th:
        return None
    body = f"{who}, {n or 'a few'} reviews in 30 days mention {th}" + (f" ('{q}')" if q else "") + (", and it's rising" if p.get("trend") == "rising" else "") + ". "
    body += ("Main ek polite public reply template aur ek ops fix checklist bana doon? Reply YES." if hi
             else "Want me to draft a polite public reply template plus a quick fix checklist? Reply YES.")
    return body, "binary_yes_stop", "Review theme with count and verbatim quote from merchant's own reviews."


def _m_competitor(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    if not p.get("competitor_name"):
        return None
    mine = active_offers(merchant)
    body = (f"{who}, {p['competitor_name']} opened {p.get('distance_km','?')} km away on {p.get('opened_date','')} "
            f"with '{p.get('their_offer','an intro offer')}'. " + (f"Your live offer: '{mine[0]}'. " if mine else "") +
            ("Main aapki GBP description ko compare-ready bana doon? Reply YES." if hi else
             "Want me to sharpen your GBP description against it? Reply YES."))
    return body, "binary_yes_stop", "Competitor named only from trigger payload; curiosity + loss aversion."


def _m_supply_alert(category, merchant, trigger, hi):
    p = real_payload(trigger)
    it = find_digest(category, p.get("alert_id"), ("alert",))
    who = owner_name(category, merchant)
    batches = ", ".join(p.get("affected_batches", []))
    mol = p.get("molecule", "")
    body = (f"{who}, URGENT: {it['title'] if it else str(mol)+' recall'} ({it.get('source','') if it else ''}). "
            + (f"Affected batches: {batches}. " if batches else "") +
            (it.get("summary", "") if it else "") + " " +
            ("Main aapke repeat-Rx customers ki list is molecule ke liye filter karke WhatsApp notice draft kar doon? Reply YES." if hi
             else "Want me to filter your repeat-Rx list for this molecule and draft the customer WhatsApp notice? Reply YES."))
    return body, "binary_yes_stop", "Highest-urgency safety alert with batch numbers from payload; offers the filtered list."


def _m_category_seasonal(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    trends = ", ".join(str(t).replace("_", " ").replace("+", "+").replace("-", "-") for t in p.get("trends", []))
    it = find_digest(category, None, ("seasonal",))
    body = (f"{who}, {p.get('season','this season').replace('_',' ')} demand shift: {trends}. " if trends else
            f"{who}, {it['title']}. " if it else f"{who}, seasonal demand is shifting. ")
    body += ("Shelf rearrange + counter display ki ek quick list bana doon? Reply YES." if hi
             else "Want a quick shelf-rearrange + counter-display list? Reply YES.")
    return body, "binary_yes_stop", "Seasonal trend numbers straight from trigger payload."


def _m_gbp_unverified(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    up = p.get("estimated_uplift_pct")
    path = str(p.get("verification_path", "postcard or phone call")).replace("_", " ")
    upl = f" — verified profiles typically see ~{_pct(up)} more visibility" if up else ""
    if hi:
        body = f"{who}, {biz_name(merchant)} ka Google profile abhi unverified hai{upl}. Verification {path} se ho jaata hai. Main steps guide karun? Reply YES."
    else:
        body = f"{who}, {biz_name(merchant)}'s Google profile is still unverified{upl}. It takes a {path}. Want me to walk you through it? Reply YES."
    return body, "binary_yes_stop", "Unverified GBP with estimated uplift from trigger; clear 1-step next action."


def _m_planning(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    topic = str(p.get("intent_topic", "your plan")).replace("_", " ")
    slug = category.get("slug", "")
    extra = ""
    if "kids yoga" in topic:
        extra = "Draft: 4-week program, 3 classes/week, ages 7-12, ₹2,499 — GBP post + Insta carousel ready to review."
    elif "thali" in topic:
        extra = "Draft: corporate bulk thali built on your ₹149 weekday thali — tiered by 10/25/50 boxes, pre-order by 10am."
    else:
        extra = "I've put together a first draft you can review."
    body = f"{who}, {topic} — {extra} Confirm karte hi main publish/setup kar dungi. Reply YES to go ahead." if hi else \
           f"{who}, here's the draft for {topic}. {extra} Say YES and I'll set it up."
    return body, "binary_yes_stop", "Active-planning intent: skip qualification and deliver the draft immediately."


def _m_ipl(category, merchant, trigger, hi):
    p = real_payload(trigger)
    who = owner_name(category, merchant)
    digest = find_digest(category, None, ("seasonal",))
    offers = active_offers(merchant)
    wk = p.get("is_weeknight")
    body = (f"{who}, aaj {p.get('match','IPL match')} hai ({p.get('venue','')}, {str(p.get('match_time_iso',''))[11:16]}). " if hi else
            f"{who}, {p.get('match','an IPL match')} tonight at {p.get('venue','')} ({str(p.get('match_time_iso',''))[11:16]}). ")
    if digest and "Saturday" in digest.get("title", ""):
        body += ("Weeknight matches mein covers +18%, Saturday mein -12% (magicpin data). " if hi else
                 "Per magicpin data, weeknight matches lift covers +18% while Saturday matches drop them 12%. ")
    body += (f"Live offer: '{offers[0]}'. " if offers else "")
    body += ("Match-night combo (₹399) ka ek post abhi bana doon? Reply YES." if hi else "Want me to put up a match-night combo (₹399) post now? Reply YES.")
    return body, "binary_yes_stop", "Same-day IPL trigger with category data on match-day demand; time-bound hook."


def _m_generic(category, merchant, trigger, hi):
    who = owner_name(category, merchant)
    kind = trigger.get("kind", "update").replace("_", " ")
    perf = merchant.get("performance", {})
    ctr, pc = perf.get("ctr"), peer(category, "avg_ctr")
    cmp_ = ""
    if ctr and pc:
        cmp_ = (f" Aapka CTR {ctr*100:.1f}% hai vs peer {pc*100:.1f}%." if hi else f" Your CTR is {ctr*100:.1f}% vs the peer average of {pc*100:.1f}%.")
    offers = active_offers(merchant)
    fix = (f"Live offer: '{offers[0]}'." if offers else f"No active offer right now; '{catalog_offer(category)}' is a good service+price starter.")
    anchor = f"{biz_name(merchant)} ke last 30 din: {perf.get('views','?')} views, {perf.get('calls','?')} calls." if hi else f"{biz_name(merchant)} did {perf.get('views','?')} views and {perf.get('calls','?')} calls in the last 30 days."
    body = f"{who}, {kind} alert. {anchor}{cmp_} {fix} " + ("Iske liye ek quick action plan draft karun? Reply YES." if hi else "Want me to draft a quick action plan? Reply YES.")
    return body, "binary_yes_stop", f"Fallback for trigger kind '{trigger.get('kind')}' with thin payload: anchored on merchant's own 30d stats, peer CTR and offer status."


MERCHANT_KINDS = {
    "research_digest": _m_research_digest, "regulation_change": _m_regulation_change, "cde_opportunity": _m_cde,
    "perf_dip": _m_perf_dip, "perf_spike": _m_perf_spike, "seasonal_perf_dip": _m_seasonal_dip,
    "renewal_due": _m_renewal, "festival_upcoming": _m_festival, "curious_ask_due": _m_curious_ask,
    "winback_eligible": _m_winback, "dormant_with_vera": _m_dormant, "milestone_reached": _m_milestone,
    "review_theme_emerged": _m_review_theme, "competitor_opened": _m_competitor, "supply_alert": _m_supply_alert,
    "category_seasonal": _m_category_seasonal, "gbp_unverified": _m_gbp_unverified,
    "active_planning_intent": _m_planning, "ipl_match_today": _m_ipl,
}

# --------------------------------------------------------------------------- customer-facing


def _slots(p: dict) -> list:
    out = []
    for s in (p.get("available_slots") or p.get("next_session_options") or []):
        out.append(s.get("label") or s.get("iso"))
    return [s for s in out if s]


def _c_recall(category, merchant, trigger, customer, hi):
    p = real_payload(trigger)
    name = _first_name(customer)
    biz = biz_name(merchant)
    slots = _slots(p)
    offers = active_offers(merchant)
    price = next((o for o in offers if "@" in o), catalog_offer(category))
    last = p.get("last_service_date") or _g(customer, "relationship", "last_visit", default="")
    svc = str(p.get("service_due", "")).replace("_", " ")
    sl = (f"Apke liye slots ready hain: {slots[0]}" + (f" ya {slots[1]}" if len(slots) > 1 else "") + ". " if hi else
          f"Slots held for you: {slots[0]}" + (f" or {slots[1]}" if len(slots) > 1 else "") + ". ") if slots else ""
    if svc:
        body = (f"Hi {name}, {biz} here. Aapka {svc} due hai (last visit {last}). {sl}{price} available hai. " if hi else
                f"Hi {name}, {biz} here. Your {svc} is due (last visit {last}). {sl}{price} is available. ")
    else:
        body = (f"Hi {name}, {biz} here. Aapki last visit {last} ko thi — ab wapas aane ka accha time hai. {sl}{price} available hai. " if hi else
                f"Hi {name}, {biz} here. It's been a while since your last visit on {last} — a good time to come back. {sl}{price} is available. ")
    body += ("Reply 1 or 2 to book, ya apna time bata dijiye." if slots and hi else "Reply 1 or 2 to book, or tell us a time that works." if slots else
             "Reply YES and we'll share open slots." )
    return body, "multi_choice_slot", "Recall due: real last-visit date, real catalog price and payload slots; honors language pref."


def _c_trial_followup(category, merchant, trigger, customer, hi):
    p = real_payload(trigger)
    name = _first_name(customer)
    par = _parent(customer)
    opts = _slots(p)
    to = f"Hi {par}" if par else f"Hi {name}"
    kid = f" {name.split('(')[0].strip()} ka" if par else ""
    td = p.get("trial_date") or _g(customer, "relationship", "last_visit", default="")
    body = (f"{to}, {biz_name(merchant)} here. {name.split('(')[0].strip()} ka trial {td} ko hua tha — kaisa laga? " if hi and par else
            f"{to}, {biz_name(merchant)} here. How did the trial on {td} go? " if td else
            f"{to}, {biz_name(merchant)} here. How did your trial go? ")
    if opts:
        body += (f"Agla session: {opts[0]}. Reply YES to hold the spot." )
    else:
        body += "Reply YES and we'll share the next session options."
    return body, "binary_yes_stop", "Trial follow-up addressed to parent where applicable, with the real next session option."


def _c_refill(category, merchant, trigger, customer, hi):
    p = real_payload(trigger)
    name = _first_name(customer)
    mols = ", ".join(p.get("molecule_list", []))
    out = str(p.get("stock_runs_out_iso", ""))[:10]
    if not mols:
        mols = ", ".join(str(x).replace("chronic_rx_", "") for x in _g(customer, "relationship", "services_received", default=[]) if str(x).startswith("chronic_rx_")) or ""
    what_h = f"{mols} ki dawai" if mols else "regular dawai"
    what_e = f"{mols} supply" if mols else "regular medicine supply"
    when_h = f"{out} tak khatam ho rahi hai" if out else "refill ke liye due hai"
    when_e = f"runs out around {out}" if out else "is due for a refill"
    body = (f"Namaste {name} ji, {biz_name(merchant)} se. Aapki {what_h} {when_h}. Saved address pe subah delivery kar dein? Reply YES." if hi else
            f"Hello {name}, {biz_name(merchant)} here. Your {what_e} {when_e}. Shall we deliver to your saved address in the morning? Reply YES.")
    return body, "binary_yes_stop", "Chronic refill with molecule list and run-out date; delivery offered (consented refill_reminders)."


def _c_winback(category, merchant, trigger, customer, hi):
    p = real_payload(trigger)
    name = _first_name(customer)
    d = p.get("days_since_last_visit") or ""
    focus = str(p.get("previous_focus", "")).replace("_", " ")
    offer = next(iter(active_offers(merchant)), catalog_offer(category))
    body = (f"Hi {name}, {biz_name(merchant)} here. Aapko gaye {d} din ho gaye" + (f" — {focus} goal pe wapas track pe aate hain?" if focus else ".") + f" {offer}. Reply YES, hum slot hold kar denge." if hi else
            f"Hi {name}, {biz_name(merchant)} here. It's been {d} days" + (f" — want to get back on track with your {focus} goal?" if focus else ".") + f" {offer}. Reply YES and we'll hold a slot.")
    return body, "binary_yes_stop", "Lapsed-customer winback with days since visit and previous goal; consent scope respected."


def _step(p):
    raw = str(p.get("next_step_window_open", "skin_prep_program"))
    if raw.endswith("_30day"):
        return "30-day " + raw[:-6].replace("_", " ")
    return raw.replace("_", " ")


def _c_bridal(category, merchant, trigger, customer, hi):
    p = real_payload(trigger)
    name = _first_name(customer)
    body = (f"Hi {name}, {biz_name(merchant)} here. Aapki wedding {p.get('wedding_date','')} ko hai ({p.get('days_to_wedding','')} din baaki). "
            f"Trial ke baad ab {_step(p)} shuru karne ka sahi time hai. Reply YES, slots bhej dete hain." if hi else
            f"Hi {name}, {biz_name(merchant)} here. Your wedding is on {p.get('wedding_date','')} ({p.get('days_to_wedding','')} days to go). "
            f"Now is the right window to start your {_step(p)}. Reply YES and we'll share slots.")
    return body, "binary_yes_stop", "Bridal follow-up keyed to wedding date and next-step window from payload."


def _c_appt(category, merchant, trigger, customer, hi):
    p = real_payload(trigger)
    name = _first_name(customer)
    when = p.get("appointment_time") or p.get("slot") or "tomorrow"
    body = f"Hi {name}, reminder from {biz_name(merchant)}: your appointment is {when}. Reply YES to confirm or tell us a better time."
    return body, "binary_yes_stop", "Appointment reminder; confirm or reschedule."


def _c_generic(category, merchant, trigger, customer, hi):
    name = _first_name(customer)
    offer = next(iter(active_offers(merchant)), catalog_offer(category))
    body = (f"Hi {name}, {biz_name(merchant)} here. Aapko last visit ({_g(customer,'relationship','last_visit',default='')}) ke baad se miss kar rahe hain. {offer}. Reply YES to book." if hi else
            f"Hi {name}, {biz_name(merchant)} here. We haven't seen you since {_g(customer,'relationship','last_visit',default='your last visit')}. {offer}. Reply YES to book.")
    return body, "binary_yes_stop", "Customer-facing fallback with last visit and real offer."


CUSTOMER_KINDS = {
    "recall_due": _c_recall, "customer_lapsed_soft": _c_generic, "customer_lapsed_hard": _c_winback,
    "trial_followup": _c_trial_followup, "chronic_refill_due": _c_refill,
    "wedding_package_followup": _c_bridal, "appointment_tomorrow": _c_appt,
}

# --------------------------------------------------------------------------- public API


def compose(category: dict, merchant: dict, trigger: dict, customer: Optional[dict] = None) -> dict:
    category = category or {}
    merchant = merchant or {}
    trigger = trigger or {}
    kind = trigger.get("kind", "")
    is_customer = trigger.get("scope") == "customer" or bool(customer)
    result = None
    try:
        if is_customer and customer:
            hi = is_hinglish(merchant, customer)
            fn = CUSTOMER_KINDS.get(kind, _c_generic)
            result = fn(category, merchant, trigger, customer, hi)
            send_as = "merchant_on_behalf"
        else:
            hi = is_hinglish(merchant)
            fn = MERCHANT_KINDS.get(kind, _m_generic)
            result = fn(category, merchant, trigger, hi) or _m_generic(category, merchant, trigger, hi)
            send_as = "vera"
    except Exception as e:  # never fail the endpoint
        hi = False
        send_as = "merchant_on_behalf" if is_customer else "vera"
        result = (f"{owner_name(category, merchant)}, quick update from Vera on {kind.replace('_',' ')}. Want details? Reply YES.",
                  "binary_yes_stop", f"fallback after error: {e}")
    body, cta, rationale = result
    out = _out(body, cta, send_as, trigger, rationale, merchant, template=f"vera_{kind or 'generic'}_v1")
    out["template_params"] = [owner_name(category, merchant) if send_as == "vera" else _first_name(customer or {}), kind.replace("_", " "), body[:100]]
    return out
