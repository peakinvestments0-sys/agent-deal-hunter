"""Two-stage Redfin intake, fixer triage, auto-underwriting, and city rotation pipeline.

Stage 1: Deduplicate + buy-box filter + Gemini Flash-Lite visual fixer triage (6-8 photos).
Stage 2: Auto-underwrite passing fixers via florida_real_estate_underwriter (reusing Stage 1 photos)
         and promote them to Lauren's Desk as `Ready_for_Outreach` (or `Needs_Human` on errors).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.lauren_engine import lauren_engine, load_fixers, save_fixers
from src.underwriter_bridge import run_triage_for_fixer, run_underwriter_for_fixer

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
SAVED_SEARCHES_FILE = os.path.join(DATA_DIR, "saved_searches.json")
REJECTED_FIXERS_FILE = os.path.join(DATA_DIR, "rejected_fixers.json")

_PIPELINE_LOCK = threading.Lock()
_PIPELINE_STATE: Dict[str, Any] = {
    "running": False,
    "last_run_at": None,
    "last_source": None,
    "last_summary": None,
    "current_item": None,
    "processed": 0,
    "total": 0,
}

DEFAULT_SAVED_SEARCHES_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "frequency": "once",          # "once" or "twice"
    "run_times": ["07:30", "13:30"],
    "rotation_mode": "next_city", # "next_city" or "all_cities"
    "spacing_minutes": 5,
    "next_index": 0,
    "max_listings_per_run": 0,    # 0 = unlimited; set e.g. 3 for light smoke tests
    "buy_box": {
        "max_price": 500000,
        "min_dom": 0,
        "max_dom": 365,
        "allowed_rehab_levels": ["cosmetic", "medium", "heavy"],
        "min_confidence": 60,
    },
    "searches": [],
}


def _normalize_addr_key(address: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (address or "").lower())


def load_saved_searches() -> Dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_SAVED_SEARCHES_CONFIG))
    if os.path.exists(SAVED_SEARCHES_FILE):
        try:
            with open(SAVED_SEARCHES_FILE, "r", encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                buy_box = dict(cfg["buy_box"])
                if isinstance(stored.get("buy_box"), dict):
                    buy_box.update(stored["buy_box"])
                cfg.update(stored)
                cfg["buy_box"] = buy_box
        except Exception:
            pass
    return cfg


def save_saved_searches(cfg: Dict[str, Any]) -> Dict[str, Any]:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SAVED_SEARCHES_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return cfg


def add_saved_search(label: str, url: str, city: str = "") -> Dict[str, Any]:
    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")) or "redfin.com" not in clean_url.lower():
        raise ValueError("Please provide a valid Redfin city/county filtered search URL.")
    if "#userfeed" in clean_url.lower() or clean_url.rstrip("/").lower() in ("https://www.redfin.com", "https://redfin.com"):
        raise ValueError("Please open a filtered city/county Redfin search page (not the homepage/userFeed).")

    cfg = load_saved_searches()
    searches: List[Dict[str, Any]] = list(cfg.get("searches") or [])

    existing = next((s for s in searches if s.get("url") == clean_url), None)
    if existing:
        if label:
            existing["label"] = label.strip()
        if city:
            existing["city"] = city.strip()
        existing["enabled"] = True
        cfg["searches"] = searches
        return save_saved_searches(cfg)

    slug = re.sub(r"[^a-z0-9]+", "_", (label or city or "search").lower()).strip("_")[:32] or "search"
    entry = {
        "id": f"srch_{int(time.time())}_{slug}",
        "label": (label or city or "Redfin Search").strip(),
        "city": (city or label or "").strip(),
        "url": clean_url,
        "enabled": True,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "last_run_at": None,
        "last_count": 0,
    }
    searches.append(entry)
    cfg["searches"] = searches
    return save_saved_searches(cfg)


def remove_saved_search(search_id: str) -> Dict[str, Any]:
    cfg = load_saved_searches()
    cfg["searches"] = [s for s in (cfg.get("searches") or []) if s.get("id") != search_id]
    if cfg["searches"]:
        cfg["next_index"] = int(cfg.get("next_index", 0)) % len(cfg["searches"])
    else:
        cfg["next_index"] = 0
    return save_saved_searches(cfg)


def update_schedule_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_saved_searches()
    if "enabled" in updates and updates["enabled"] is not None:
        cfg["enabled"] = bool(updates["enabled"])
    if updates.get("frequency") in ("once", "twice"):
        cfg["frequency"] = updates["frequency"]
    if isinstance(updates.get("run_times"), list):
        valid_times = [
            t.strip() for t in updates["run_times"]
            if isinstance(t, str) and re.match(r"^\d{2}:\d{2}$", t.strip())
        ]
        if valid_times:
            cfg["run_times"] = valid_times[:2]
    if updates.get("rotation_mode") in ("next_city", "all_cities"):
        cfg["rotation_mode"] = updates["rotation_mode"]
    if "spacing_minutes" in updates and updates["spacing_minutes"] is not None:
        cfg["spacing_minutes"] = max(1, min(60, int(updates["spacing_minutes"])))
    if isinstance(updates.get("buy_box"), dict):
        bb = dict(cfg.get("buy_box") or {})
        bb.update(updates["buy_box"])
        cfg["buy_box"] = bb
    return save_saved_searches(cfg)


def pop_next_rotation_searches(advance: bool = True) -> Dict[str, Any]:
    """Return the next city search (or all enabled cities) according to rotation_mode."""
    cfg = load_saved_searches()
    enabled_searches = [s for s in (cfg.get("searches") or []) if s.get("enabled", True)]
    if not enabled_searches:
        return {"searches": [], "rotation_mode": cfg.get("rotation_mode", "next_city"), "spacing_minutes": cfg.get("spacing_minutes", 5)}

    mode = cfg.get("rotation_mode", "next_city")
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")

    if mode == "all_cities":
        selected = enabled_searches
        if advance:
            for s in selected:
                s["last_run_at"] = now_str
            save_saved_searches(cfg)
    else:
        idx = int(cfg.get("next_index", 0)) % len(enabled_searches)
        chosen = enabled_searches[idx]
        selected = [chosen]
        if advance:
            chosen["last_run_at"] = now_str
            cfg["next_index"] = (idx + 1) % len(enabled_searches)
            save_saved_searches(cfg)

    return {
        "searches": selected,
        "rotation_mode": mode,
        "spacing_minutes": int(cfg.get("spacing_minutes", 5)),
    }


def load_rejected_fixers() -> Dict[str, Any]:
    if os.path.exists(REJECTED_FIXERS_FILE):
        try:
            with open(REJECTED_FIXERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_rejected_fixers(rejected: Dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(REJECTED_FIXERS_FILE, "w", encoding="utf-8") as f:
        json.dump(rejected, f, indent=2)


def passes_buy_box(listing: Dict[str, Any], buy_box: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    bb = buy_box or load_saved_searches().get("buy_box", {})
    max_price = float(bb.get("max_price") or 0)
    min_dom = int(bb.get("min_dom") or 0)
    max_dom = int(bb.get("max_dom") or 0)

    list_price = float(listing.get("list_price") or 0)
    dom = int(listing.get("dom") or 0)
    prop_type = str(listing.get("property_type") or "").lower()

    if prop_type and any(bad in prop_type for bad in ("vacant", "land", "lot", "mobile", "manufactured", "condo", "co-op")):
        return False, f"Excluded property_type: {prop_type}"
    if max_price > 0 and list_price > max_price:
        return False, f"List price ${list_price:,.0f} exceeds buy-box cap ${max_price:,.0f}"
    if min_dom > 0 and dom < min_dom:
        return False, f"DOM {dom} below min_dom {min_dom}"
    if max_dom > 0 and dom > max_dom:
        return False, f"DOM {dom} exceeds max_dom {max_dom}"
    return True, "ok"


def passes_stage1_triage(triage: Dict[str, Any], buy_box: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    bb = buy_box or load_saved_searches().get("buy_box", {})
    allowed = [str(x).lower() for x in (bb.get("allowed_rehab_levels") or ["cosmetic", "medium", "heavy"])]
    min_conf = int(bb.get("min_confidence") or 60)

    is_fixer = bool(triage.get("is_fixer_upper"))
    rehab_level = str(triage.get("rehab_level") or "turnkey").lower()
    confidence = int(triage.get("confidence_score") or 0)

    if not is_fixer or rehab_level == "turnkey":
        return False, f"Stage 1 failed: turnkey/not a fixer (level={rehab_level}, conf={confidence})"
    if rehab_level not in allowed:
        return False, f"Stage 1 failed: rehab_level '{rehab_level}' not in {allowed}"
    if confidence < min_conf:
        return False, f"Stage 1 failed: confidence {confidence} < {min_conf}"
    return True, "ok"


def apply_underwriting_to_fixer(fixer: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """Populate a fixer record from florida_real_estate_underwriter's output."""
    fixer["arv_underwriting"] = result
    fixer["effective_arv"] = result["arv"]
    if not fixer.get("year_built") and result.get("year_built"):
        fixer["year_built"] = result["year_built"]
    if not fixer.get("remarks") and result.get("remarks_used"):
        fixer["remarks"] = result["remarks_used"]

    if "underwriting" not in fixer or not isinstance(fixer["underwriting"], dict):
        fixer["underwriting"] = {}
    uw = fixer["underwriting"]

    arv_val = float(result.get("arv") or 0.0)
    sqft_val = float(result.get("sqft") or fixer.get("sqft") or 0)
    total_rehab_val = float(result.get("total_rehab") or 0.0)
    sqft_rehab_val = float(result.get("sqft_rehab_cost", total_rehab_val))
    high_ticket_val = float(result.get("high_ticket_total", 0.0))
    closing_val = float(result.get("closing_cost", round(arv_val * 0.02, 2)))
    carrying_val = float(result.get("carrying_cost", round(arv_val * 0.02, 2)))
    commission_val = float(result.get("agent_commission", round(arv_val * 0.05, 2)))
    fees_9pct_val = float(result.get("non_profit_fees", closing_val + carrying_val + commission_val))
    profit_val = float(result.get("flippers_profit", round(arv_val * 0.15, 2)))
    mao_val = float(result.get("mao") or 0.0)

    uw["arv"] = arv_val
    uw["sqft"] = sqft_val
    uw["rehab_tier"] = result.get("rehab_tier", "")
    uw["rehab_per_sqft"] = float(result.get("rehab_per_sqft") or 0.0)
    uw["sqft_rehab_cost"] = sqft_rehab_val
    uw["high_ticket_total"] = high_ticket_val
    uw["total_rehab"] = total_rehab_val
    uw["rehab_pct_of_arv"] = round((total_rehab_val / arv_val) * 100.0, 1) if arv_val > 0 else 0.0
    uw["closing_cost"] = closing_val
    uw["carrying_cost"] = carrying_val
    uw["agent_commission"] = commission_val
    uw["total_fees"] = fees_9pct_val
    uw["total_fees_pct"] = 9.0
    uw["flippers_profit"] = profit_val
    uw["flippers_profit_pct"] = 15.0
    uw["dispo_target"] = mao_val
    uw["wholesale_fee"] = 0.0
    uw["offer_price"] = mao_val
    uw["discount_from_arv_pct"] = round(((arv_val - mao_val) / arv_val) * 100.0, 1) if arv_val > 0 else 0.0
    uw["lowball_cash_offer"] = result.get("lowball_cash_offer")
    uw["clean_cash_offer"] = result.get("offer_1_clean_cash")
    uw["inspection_offer"] = result.get("offer_2_inspection_target")
    uw["terms_offer"] = result.get("offer_3_novation_terms")
    uw["completed_capex"] = list(result.get("completed_capex") or [])
    uw["one_line_justification"] = result.get("one_line_justification", "")
    uw["comps"] = list(result.get("comps") or [])
    uw["math_explanation"] = result.get("one_line_justification", "")
    uw["arv_below_as_is_flag"] = bool(result.get("arv_below_as_is_flag", False))
    uw["sanity_warnings"] = list(result.get("sanity_warnings") or [])

    if uw["arv_below_as_is_flag"]:
        fixer["underwriting_contradiction_flag"] = True
        details = list(fixer.get("contradiction_details") or [])
        for w in uw["sanity_warnings"]:
            if w not in details:
                details.append(w)
        fixer["contradiction_details"] = details
    else:
        existing_details = [
            d for d in (fixer.get("contradiction_details") or [])
            if "SANITY CHECK FLAGGED" not in str(d)
        ]
        fixer["contradiction_details"] = existing_details
        if not existing_details:
            fixer["underwriting_contradiction_flag"] = False

    fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return fixer


def validate_fixer_for_offer_dispatch(fixer: Dict[str, Any], *, require_comps: bool = False) -> Tuple[bool, str]:
    """Hard backend guardrail: block LOI email dispatch if ARV or offer price is blank, 0, or errored.

    For pipeline-managed leads (or when `require_comps=True`), also requires verified
    `arv_underwriting` with comps.
    """
    uw = fixer.get("underwriting") if isinstance(fixer.get("underwriting"), dict) else {}
    arv_uw = fixer.get("arv_underwriting") if isinstance(fixer.get("arv_underwriting"), dict) else None

    if str(fixer.get("status") or "").strip() == "Needs_Human":
        return False, str(fixer.get("needs_human_reason") or "Lead is currently flagged Needs_Human.")

    if uw.get("error"):
        return False, f"Underwriting errored: {uw.get('error')}"
    if arv_uw and arv_uw.get("error"):
        return False, f"Underwriting errored: {arv_uw.get('error')}"

    try:
        arv_val = float(uw.get("arv") or (arv_uw.get("arv") if arv_uw else 0.0) or 0.0)
    except (TypeError, ValueError):
        arv_val = 0.0

    try:
        offer_val = float(
            uw.get("offer_price")
            or uw.get("dispo_target")
            or (arv_uw.get("mao") if arv_uw else 0.0)
            or 0.0
        )
    except (TypeError, ValueError):
        offer_val = 0.0

    if arv_val <= 0:
        return False, "ARV is blank or $0."
    if offer_val <= 0:
        return False, "Offer price / MAO is blank or $0."

    try:
        list_price = float(fixer.get("list_price") or 0.0)
    except (TypeError, ValueError):
        list_price = 0.0
    if list_price > 0 and offer_val > list_price:
        return False, f"Offer price (${offer_val:,.0f}) exceeds list price (${list_price:,.0f})."

    is_pipeline_lead = bool(fixer.get("stage1_triage")) or str(fixer.get("status") or "") == "Ready_for_Outreach"
    if require_comps or is_pipeline_lead:
        if not arv_uw:
            return False, "Missing verified underwriting (arv_underwriting not populated)."
        comps = arv_uw.get("comps") or uw.get("comps") or []
        arv_comps = [c for c in comps if not (isinstance(c, dict) and c.get("is_as_is"))]
        if len(arv_comps) < 2:
            return False, f"Insufficient ARV comps ({len(arv_comps)} found; minimum 2 required)."
        now_dt = datetime.now()
        for c in arv_comps:
            if not isinstance(c, dict):
                continue
            sold_str = str(c.get("sold_date") or "").strip()
            if not sold_str:
                continue
            sold_dt = None
            for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
                try:
                    sold_dt = datetime.strptime(sold_str[:10], fmt)
                    break
                except ValueError:
                    continue
            if sold_dt is not None and (now_dt - sold_dt).days > 180:
                return False, f"ARV comp '{c.get('address', 'unknown')}' sold {(now_dt - sold_dt).days} days ago (> 6 months max)."

    return True, "ok"


def _upsert_fixer(fixer_state: Dict[str, Any]) -> None:
    fixers = load_fixers()
    addr_key = _normalize_addr_key(fixer_state.get("address", ""))
    replaced = False
    for idx, existing in enumerate(fixers):
        if _normalize_addr_key(existing.get("address", "")) == addr_key:
            fixers[idx] = fixer_state
            replaced = True
            break
    if not replaced:
        fixers.insert(0, fixer_state)
    save_fixers(fixers)


def process_fixer_batch(
    listings: List[Dict[str, Any]],
    *,
    source: str = "extension",
) -> Dict[str, Any]:
    """Run Buy-Box -> Stage 1 Flash-Lite Triage -> Stage 2 Underwriting on a batch of Redfin listings."""
    cfg = load_saved_searches()
    buy_box = cfg.get("buy_box") or {}
    existing_fixers = load_fixers()
    existing_addrs = {_normalize_addr_key(f.get("address", "")) for f in existing_fixers}
    existing_urls = {(f.get("redfin_url") or "").strip().lower() for f in existing_fixers if f.get("redfin_url")}
    rejected = load_rejected_fixers()

    summary: Dict[str, Any] = {
        "source": source,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "received": len(listings),
        "skipped_duplicate": 0,
        "dropped_buy_box": 0,
        "dropped_not_fixer": 0,
        "ready_for_outreach": 0,
        "needs_human": 0,
        "errors": [],
    }

    with _PIPELINE_LOCK:
        _PIPELINE_STATE.update({
            "running": True,
            "last_source": source,
            "processed": 0,
            "total": len(listings),
            "current_item": None,
        })

    max_new = int(cfg.get("max_listings_per_run") or 0)
    new_analyzed = 0

    try:
        for idx, raw in enumerate(listings, start=1):
            if max_new > 0 and new_analyzed >= max_new:
                break
            addr = (raw.get("address") or "").strip()
            url = (raw.get("redfin_url") or "").strip()
            if not addr:
                continue

            addr_key = _normalize_addr_key(addr)
            url_key = url.lower()

            with _PIPELINE_LOCK:
                _PIPELINE_STATE["processed"] = idx
                _PIPELINE_STATE["current_item"] = addr

            # 1. Dedupe against active desk and previously rejected listings
            if addr_key in existing_addrs or (url_key and url_key in existing_urls) or addr_key in rejected:
                summary["skipped_duplicate"] += 1
                continue

            # 2. Buy-box filter (free, instant)
            bb_ok, bb_reason = passes_buy_box(raw, buy_box)
            if not bb_ok:
                summary["dropped_buy_box"] += 1
                rejected[addr_key] = {
                    "address": addr,
                    "redfin_url": url,
                    "reason": bb_reason,
                    "rejected_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                save_rejected_fixers(rejected)
                continue

            # Build base Lauren fixer record
            fixer_state = lauren_engine.get_initial_fixer_state(raw)
            opening_hook = lauren_engine.generate_opening_hook(fixer_state)
            fixer_state["opening_hook"] = opening_hook
            fixer_state["suggested_reply"] = opening_hook
            if isinstance(raw.get("photo_urls"), list):
                fixer_state["photo_urls"] = [u for u in raw["photo_urls"] if isinstance(u, str) and u.startswith("http")][:8]
            fixer_state["summary_for_outreach"] = ""
            fixer_state["red_flags"] = []

            # 3. Stage 1 — Visual Fixer Triage (Gemini Flash-Lite, 6-8 photos, Bing fallback disabled)
            new_analyzed += 1
            try:
                triage = run_triage_for_fixer(fixer_state, max_photos=8)
            except Exception as exc:
                # Listing URL unresolved or no photos -> flag Needs_Human (never Bing fallback)
                fixer_state["status"] = "Needs_Human"
                fixer_state["needs_human_reason"] = f"Stage 1 photo/URL resolution failed: {exc}"
                fixer_state["red_flags"] = ["photo_resolution_failed"]
                fixer_state["summary_for_outreach"] = ""
                _upsert_fixer(fixer_state)
                existing_addrs.add(addr_key)
                if url_key:
                    existing_urls.add(url_key)
                summary["needs_human"] += 1
                summary["errors"].append(f"{addr}: {exc}")
                continue

            fixer_state["stage1_triage"] = triage
            fixer_state["summary_for_outreach"] = str(triage.get("summary_for_outreach") or "").strip()
            fixer_state["red_flags"] = list(triage.get("red_flags") or [])

            triage_ok, triage_reason = passes_stage1_triage(triage, buy_box)
            if not triage_ok:
                summary["dropped_not_fixer"] += 1
                rejected[addr_key] = {
                    "address": addr,
                    "redfin_url": url,
                    "reason": triage_reason,
                    "triage": triage,
                    "rejected_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                save_rejected_fixers(rejected)
                continue

            # 4. Stage 2 — Auto-Underwriting & Batched Comp Verification (reuses Stage 1 photos)
            try:
                uw_result = run_underwriter_for_fixer(fixer_state, max_photos=8, reuse_bundle=True)
                apply_underwriting_to_fixer(fixer_state, uw_result)
                valid_offer, guard_reason = validate_fixer_for_offer_dispatch(fixer_state, require_comps=True)
                if valid_offer and not fixer_state.get("underwriting", {}).get("arv_below_as_is_flag"):
                    fixer_state["status"] = "Ready_for_Outreach"
                    summary["ready_for_outreach"] += 1
                else:
                    fixer_state["status"] = "Needs_Human"
                    fixer_state["needs_human_reason"] = (
                        "ARV below As-Is Floor sanity flag"
                        if fixer_state.get("underwriting", {}).get("arv_below_as_is_flag")
                        else guard_reason
                    )
                    summary["needs_human"] += 1
            except Exception as exc:
                fixer_state["status"] = "Needs_Human"
                fixer_state["needs_human_reason"] = f"Stage 2 underwriting failed: {exc}"
                fixer_state["arv_underwriting"] = {"error": str(exc)}
                summary["needs_human"] += 1
                summary["errors"].append(f"{addr}: {exc}")

            _upsert_fixer(fixer_state)
            existing_addrs.add(addr_key)
            if url_key:
                existing_urls.add(url_key)

    finally:
        summary["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with _PIPELINE_LOCK:
            _PIPELINE_STATE.update({
                "running": False,
                "last_run_at": summary["finished_at"],
                "last_summary": summary,
                "current_item": None,
            })

    return summary


def enqueue_intake_batch(listings: List[Dict[str, Any]], *, source: str = "extension") -> bool:
    """Kick off Stage 1 -> Stage 2 processing in a background thread."""
    with _PIPELINE_LOCK:
        if _PIPELINE_STATE["running"]:
            return False
    t = threading.Thread(
        target=process_fixer_batch,
        args=(list(listings),),
        kwargs={"source": source},
        daemon=True,
        name="intake-pipeline-worker",
    )
    t.start()
    return True


def get_intake_status() -> Dict[str, Any]:
    with _PIPELINE_LOCK:
        return dict(_PIPELINE_STATE)
