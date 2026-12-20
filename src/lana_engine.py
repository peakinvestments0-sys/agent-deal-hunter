"""
Lana Engine - On-Market Infill Land Specialist & Residual Underwriting Agent
Third Desk of Agent Hunter (Lauren: On-Market Fixers, Brooke: Pocket Listings, Lana: Infill Land)

Core Capabilities:
1. Infill Land Targeting Filters (4,000 sqft - 0.5 acre, active, residential, DOM >= 60; flexible list price)
2. Residual Land Value Underwriting Calculator:
   max_payable = finished_newbuild_value - (build_cost_psf * planned_sqft) - builder_profit - fees
   Primary Offer Rule: offer = max_payable - $10,000 negotiation buffer
   Negotiation: step up in $2k-$3k increments if agent counters
   Spread Gate: offer must be at least $40,000 below list price (or proportional for sub-$80k lots)
   Fallback Rule: 60% of list price when comp data is thin
3. Direct Cash Offer Opener (no 20-questions survey, default 21-day close)
4. Dual LOI Delivery (1-click via SMS text or formal Email)
5. Clean Follow-Up & Negotiation:
   - Friday Follow-Up: "Would your client reconsider my offer of $X?"
   - Multi-Lot Agent Consolidation: packaged bundle offer
   - Land Math Drop: full structural & margin breakdown
   - Builder Credentials & verified cash POF
6. Zero Em/En Dashes SMS rule (preserves standard plain hyphens like '21-day')
7. Human-Review Safeguard: drafts every LOI, never auto-sends without review
"""

import os
import re
import json
import time
from typing import Dict, Any, Optional, List, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
LOTS_DATA_FILE = os.path.join(DATA_DIR, "on_market_lots.json")
BUILD_COSTS_FILE = os.path.join(DATA_DIR, "build_costs.json")
TEMPLATES_FILE = os.path.join(DATA_DIR, "lana_templates.json")

try:
    from src.sdf_parser import get_area_comp_benchmarks
except ImportError:
    from sdf_parser import get_area_comp_benchmarks


try:
    from src.sms_gateway import strip_hyphens_for_sms, clean_address_for_sms
except ImportError:
    from sms_gateway import strip_hyphens_for_sms, clean_address_for_sms

try:
    from src.lauren_engine import format_street_address, format_short_k
except ImportError:
    from lauren_engine import format_street_address, format_short_k

sanitize_sms_no_hyphens = strip_hyphens_for_sms

LANA_LEAK_FORBIDDEN_PHRASES = (
    "max cash basis",
    "maximum ceiling",
    "max payable",
    "max allowable",
    "builder margin",
    "our ceiling",
    "walk away",
)


def check_lana_sms_for_leak(text: str) -> Tuple[bool, str]:
    """Backend guardrail: returns (is_safe, reason) blocking internal ceiling/margin leaks in Lana SMS."""
    lowered = (text or "").lower()
    for phrase in LANA_LEAK_FORBIDDEN_PHRASES:
        if phrase in lowered:
            return False, f"Blocked outgoing Lana SMS containing forbidden internal phrase: '{phrase}'"
    if re.search(r"\bmao\b", lowered):
        return False, "Blocked outgoing Lana SMS containing internal term 'MAO'"
    return True, ""


def load_build_costs() -> List[Dict[str, Any]]:
    """Loads per-market structure build costs from data/build_costs.json."""
    if os.path.exists(BUILD_COSTS_FILE):
        try:
            with open(BUILD_COSTS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return []


def get_build_cost_psf(county: str = "ORANGE") -> Tuple[float, str]:
    """
    Looks up $/sqft structure cost for a county/metro.
    Returns (build_cost_psf, source_label).
    """
    costs = load_build_costs()
    target_county = county.upper().strip()
    
    for row in costs:
        if row.get("county", "").upper() == target_county:
            return float(row.get("build_cost_psf", 165)), row.get("source", "Market baseline")
            
    # Check regional fallback
    for row in costs:
        if "SOUTH_ATLANTIC" in row.get("county", "").upper():
            return float(row.get("build_cost_psf", 147)), row.get("source", "South Atlantic baseline")
            
    return 162.0, "National fallback"


def load_lana_templates() -> Dict[str, Any]:
    """Loads Lana desk copy templates from data/lana_templates.json."""
    if os.path.exists(TEMPLATES_FILE):
        try:
            with open(TEMPLATES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def load_lots() -> List[Dict[str, Any]]:
    """Loads all infill land listings on Lana's desk."""
    if os.path.exists(LOTS_DATA_FILE):
        try:
            with open(LOTS_DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
    return []


def save_lots(lots: List[Dict[str, Any]]):
    """Saves all infill land listings to data/on_market_lots.json."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(LOTS_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(lots, f, indent=2)


def passes_infill_filters(lot: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """
    Evaluates whether a listing qualifies for Lana's Infill Land Buy Box:
    - Vacant residential land only
    - List price: >= $40,000 floor
    - Lot size: 4,000 sqft to 0.50 acre (21,780 sqft)
    - Days on Market: 60+ DOM floor
    - Active listing status
    - Excludes floodway/conservation/unbuildable/triangular/irregular/flag/retention remarks
    """
    reasons = []
    
    # 1. Minimum list price floor ($40,000)
    list_price = float(lot.get("list_price") or lot.get("price") or 0.0)
    if list_price < 40000:
        reasons.append(f"List price ${list_price:,.0f} below $40,000 minimum floor")

    # 2. Days On Market Floor (60+ DOM)
    dom = int(lot.get("days_on_market") or lot.get("dom") or 0)
    if dom < 60:
        reasons.append(f"DOM {dom} is under 60-day stale listing threshold")

    # 3. Lot Size (4,000 sqft - 0.50 acre / 21,780 sqft)
    acres = float(lot.get("lot_acres") or 0.0)
    sqft = float(lot.get("lot_sqft") or 0.0)
    if acres > 0 and sqft == 0:
        sqft = acres * 43560.0
    elif sqft > 0 and acres == 0:
        acres = sqft / 43560.0

    if sqft > 0:
        if sqft < 4000:
            reasons.append(f"Lot size {sqft:,.0f} sqft is below 4,000 sqft infill minimum")
        elif sqft > 21780:  # > 0.50 acre exceeds infill ceiling
            reasons.append(f"Lot size {acres:.2f} acres ({sqft:,.0f} sqft) exceeds 0.50 acre infill ceiling")

    # 4. Zoning Verification (Residential / Duplex only)
    zoning = str(lot.get("zoning") or "").lower()
    if zoning:
        if any(bad in zoning for bad in ["commercial", "industrial", "c-", "i-", "business"]) and not any(ok in zoning for ok in ["residential", "res", "r-", "duplex", "mixed"]):
            reasons.append(f"Zoning '{zoning}' is non-residential")

    # 5. Remarks & Unbuildable / Irregular Shape Exclusions
    remarks = str(lot.get("remarks") or lot.get("description") or "").lower()
    exclusion_keywords = [
        "floodway", "conservation easement", "unbuildable", "non buildable",
        "cannot build", "wetlands throughout", "wetlands entire", "no road access",
        "landlocked", "commercial zoned only",
        "triangular", "triangle", "pie-shaped", "pie shaped",
        "irregular", "flag lot", "wedge", "narrow strip", "retention", "drainage",
    ]
    for kw in exclusion_keywords:
        if kw in remarks:
            reasons.append(f"Listing remarks disclose exclusion: '{kw}'")
            break

    qualifies = (len(reasons) == 0)
    return qualifies, reasons


def step_up_counter_offer(current_offer: float, max_payable: float, step: float = 2500.0) -> float:
    """
    Negotiates up in $2k-$3k steps if the agent counters or engages,
    capped at the residual max_payable limit.
    """
    new_offer = min(max_payable, current_offer + step)
    return round(new_offer, -2)


def calculate_residual_land_value(
    list_price: Optional[float] = None,
    county: str = "ORANGE",
    neighborhood_code: Optional[str] = None,
    market_area: Optional[str] = None,
    planned_sqft: float = 2000.0,
    finished_newbuild_value: Optional[float] = None,
    builder_profit_pct: float = 0.18,
    fees_pct: float = 0.04,
    lot: Optional[Dict[str, Any]] = None,
    force_fallback: bool = False
) -> Dict[str, Any]:
    """
    Computes Residual Land Value & LOI Send Feasibility for Lana Desk:
    
    Formula:
      max_payable = finished_newbuild_value
                    - (build_cost_psf * planned_sqft)
                    - builder_profit
                    - fees
    
    Primary Offer Rule:
      offer = max_payable - $10,000 negotiation buffer
      The desk may negotiate up in $2k-$3k steps if the agent engages.
    
    Gate:
      Offer must be at least $40,000 below list price (or >= 25% discount on lower-priced lots).
    
    Fallback:
      When comp data is thin, offer = 60% of list price.
    """
    if lot and isinstance(lot, dict):
        if list_price is None:
            list_price = float(lot.get("list_price") or lot.get("price") or 0.0)
        county = lot.get("county") or county
        neighborhood_code = lot.get("neighborhood_code") or neighborhood_code
        market_area = lot.get("market_area") or market_area

    if list_price is None or list_price <= 0:
        return {"error": "List price must be greater than zero"}

    # 1. Structure build cost
    build_cost_psf, build_cost_source = get_build_cost_psf(county)
    total_build_cost = planned_sqft * build_cost_psf

    # 2. Finished new-build resale comp
    is_thin_comps = False
    if not finished_newbuild_value or finished_newbuild_value <= 0:
        comp_bm = get_area_comp_benchmarks(county, neighborhood_code, market_area)
        finished_newbuild_value = float(comp_bm.get("median_finished_value", 440000.0))
        comp_source = comp_bm.get("source_level", "COUNTY_BASELINE")
        if comp_bm.get("comps_count", 0) < 3 or comp_source in ["COUNTY_BASELINE", "DEFAULT"]:
            is_thin_comps = True
    else:
        comp_source = "USER_SPECIFIED"

    # For imported lots where micro-comps are thin, dynamically scale finished new-build
    # Infill land generally represents 22% - 28% of finished new-build value.
    if is_thin_comps and list_price > 0:
        estimated_newbuild = max(finished_newbuild_value, round(list_price * 3.5, -3))
        finished_newbuild_value = estimated_newbuild

    # 3. Builder margin & transaction fees
    builder_profit = finished_newbuild_value * builder_profit_pct
    fees = max(7500.0, finished_newbuild_value * fees_pct)

    # 4. Maximum allowable land purchase price
    max_payable = max(0.0, finished_newbuild_value - total_build_cost - builder_profit - fees)

    # 5. Offer Calculation: Primary vs. Thin-Comp Fallback
    if force_fallback or is_thin_comps:
        offer_price = round(list_price * 0.60, -2)
        pricing_rule = "FALLBACK_60_PCT"
        if max_payable < offer_price:
            max_payable = round(list_price * 0.70, -2)
    else:
        # Primary: (residual max payable) - $10,000 negotiation buffer
        calculated_offer = max(10000.0, max_payable - 10000.0)
        offer_price = round(calculated_offer, -2)
        pricing_rule = "PRIMARY_RESIDUAL_BUFFER"

    discount_pct = round((1.0 - (offer_price / list_price)) * 100.0, 1) if list_price > 0 else 40.0

    # 6. Spread Gate Check
    spread_dollars = list_price - offer_price
    # If list price is high (>= $100k), enforce $40k gate. If lower ($40k-$80k), scale floor to 25% discount.
    required_min_spread = min(40000.0, list_price * 0.35) if list_price < 100000 else 40000.0
    passes_spread_gate = (spread_dollars >= required_min_spread)

    # 7. Send Rule Evaluation
    passes_send_rule = (offer_price <= max_payable and passes_spread_gate)
    can_send_loi = passes_send_rule
    variance = max_payable - offer_price
    spread_deficit = round(max(0.0, offer_price - max_payable), 2)

    math_explanation = (
        f"Finished New-Build (${finished_newbuild_value:,.0f}) "
        f"- Build Structure Cost (${total_build_cost:,.0f} @ ${build_cost_psf:.0f}/sqft for {planned_sqft:,.0f} sqft) "
        f"- {builder_profit_pct*100:.0f}% Builder Margin (${builder_profit:,.0f}) "
        f"- Holding/Closing Fees (${fees:,.0f}) = Max Allowable Land Value: ${max_payable:,.0f}. "
        f"Offer: ${offer_price:,.0f} ({'PASSES' if can_send_loi else 'EXCEEDS CEILING OR SPREAD GATE'})."
    )

    return {
        "list_price": round(list_price, 2),
        "target_offer": round(offer_price, 2),
        "offer_price": round(offer_price, 2),
        "discount_pct": discount_pct,
        "pricing_rule": pricing_rule,
        "finished_newbuild_value": round(finished_newbuild_value, 2),
        "comp_source": comp_source,
        "planned_sqft": round(planned_sqft, 2),
        "build_cost_psf": round(build_cost_psf, 2),
        "build_cost_source": build_cost_source,
        "total_build_cost": round(total_build_cost, 2),
        "builder_profit": round(builder_profit, 2),
        "builder_margin_dollars": round(builder_profit, 2),
        "builder_profit_pct": round(builder_profit_pct * 100.0, 1),
        "fees": round(fees, 2),
        "fees_dollars": round(fees, 2),
        "max_payable": round(max_payable, 2),
        "variance": round(variance, 2),
        "spread_dollars": round(spread_dollars, 2),
        "passes_spread_gate": passes_spread_gate,
        "spread_deficit": spread_deficit,
        "can_send_loi": can_send_loi,
        "passes_send_rule": passes_send_rule,
        "math_explanation": math_explanation
    }


class LanaEngine:
    """
    On-Market Infill Land Conversation & Underwriting Engine
    Specialist: Lana (Infill Land Acquisitions Coordinator)
    """

    def __init__(self):
        self.templates = load_lana_templates()

    def get_initial_lot_state(self, lot_data: Dict[str, Any]) -> Dict[str, Any]:
        """Initializes state and runs residual underwriting on a new lot listing."""
        list_price = float(lot_data.get("list_price") or lot_data.get("price") or 100000.0)
        county = (lot_data.get("county") or "ORANGE").upper().strip()
        address = lot_data.get("address", "")
        city = lot_data.get("city", "Orlando")
        nbrhd = lot_data.get("neighborhood_code")
        mkt_ar = lot_data.get("market_area")

        underwriting = calculate_residual_land_value(
            list_price=list_price,
            county=county,
            neighborhood_code=nbrhd,
            market_area=mkt_ar,
            planned_sqft=float(lot_data.get("planned_sqft") or 2000.0)
        )

        qualifies, filter_reasons = passes_infill_filters(lot_data)

        lot_id = lot_data.get("id") or f"lot_{int(time.time())}_{address.replace(' ', '_')[:20]}"

        remarks_str = lot_data.get("remarks", "") or ""
        redfin_url = (lot_data.get("redfin_url") or lot_data.get("url") or "").strip()
        photo_url = (lot_data.get("photo_url") or lot_data.get("image_url") or "").strip()
        if not redfin_url and remarks_str:
            m_rf = re.search(r"(https?://(?:www\.)?redfin\.com/[^\s,;\"']+)", remarks_str)
            if m_rf:
                redfin_url = m_rf.group(1).strip()
        if not photo_url and remarks_str:
            m_ph = re.search(r"Photo:\s*(https?://[^\s,;\"']+)", remarks_str, re.IGNORECASE) or re.search(
                r"(https?://ssl\.cdn-redfin\.com/photo/[^\s,;\"']+)", remarks_str
            )
            if m_ph:
                photo_url = m_ph.group(1).strip()

        return {
            "id": lot_id,
            "address": address,
            "city": city,
            "county": county,
            "zip": lot_data.get("zip", ""),
            "parcel_id": lot_data.get("parcel_id", ""),
            "list_price": list_price,
            "days_on_market": int(lot_data.get("days_on_market") or lot_data.get("dom") or 65),
            "lot_acres": float(lot_data.get("lot_acres") or 0.20),
            "lot_sqft": float(lot_data.get("lot_sqft") or 8712.0),
            "zoning": lot_data.get("zoning", "Residential"),
            "agent_name": lot_data.get("agent_name", "Listing Agent"),
            "agent_phone": lot_data.get("agent_phone", ""),
            "agent_email": lot_data.get("agent_email", ""),
            "brokerage": lot_data.get("brokerage", "Local Realty"),
            "remarks": remarks_str,
            "redfin_url": redfin_url,
            "photo_url": photo_url,
            "neighborhood_code": nbrhd,
            "market_area": mkt_ar,
            "close_days": int(lot_data.get("close_days") or 30),
            "qualifies_infill": qualifies,
            "filter_notes": filter_reasons,
            "underwriting": underwriting,
            "current_node": "DRAFT_PENDING_REVIEW",
            "status": "QUALIFIED_DRAFT" if qualifies else "FLAGGED_REVIEW",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "messages": [],
            "last_outbound_date": None,
            "loi_sent": False
        }

    def generate_opener_sms(self, lot: Dict[str, Any], close_days: int = 30) -> str:
        """
        Direct Lana Cash Offer Opener (single-segment human SMS, 30 day close, street consistent).
        """
        agent_name = (lot.get("agent_name") or "there").split()[0].title()
        street = format_street_address(lot.get("address") or "the lot")

        uw = lot.get("underwriting") or {}
        offer = float(uw.get("offer_price") or uw.get("target_offer") or round(lot.get("list_price", 100000) * 0.60, -2))
        eff_close = int(lot.get("close_days") or close_days or 30)

        rendered = (
            f"Hi {agent_name}, Lana here. Interested in {street} at "
            f"{format_short_k(offer)} cash, {eff_close} day close. "
            "Would your seller look at that?"
        )
        return strip_hyphens_for_sms(rendered)

    def generate_doorbell_sms(self, lot: Dict[str, Any], close_days: int = 30) -> str:
        """Alias for generate_opener_sms."""
        return self.generate_opener_sms(lot, close_days=close_days)

    def generate_friday_followup_sms(self, lot: Dict[str, Any]) -> str:
        """
        Friday Follow-Up:
        'Hi [Name], is [Street] still available? Would your client take another look at [Offer]k?'
        """
        agent_name = (lot.get("agent_name") or "there").split()[0].title()
        street = format_street_address(lot.get("address") or "the lot")

        uw = lot.get("underwriting") or {}
        offer = float(uw.get("offer_price") or uw.get("target_offer") or round(lot.get("list_price", 100000) * 0.60, -2))

        rendered = f"Hi {agent_name}, is {street} still available? ||| Would your client take another look at {format_short_k(offer)}?"
        return strip_hyphens_for_sms(rendered)

    def generate_friday_sequence(self, lots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Generates Friday followup sequence drafts for a list of lots."""
        results = []
        for lot in lots:
            sms = self.generate_friday_followup_sms(lot)
            results.append({
                "lot_id": lot.get("id"),
                "lot": lot,
                "agent_name": lot.get("agent_name"),
                "address": lot.get("address"),
                "friday_sms": sms,
                "message": sms
            })
        return results

    def generate_loi_sms(self, lot: Dict[str, Any], close_days: int = 30) -> str:
        """
        Generates condensed LOI terms text for 1-click delivery via SMS/text.
        """
        street = format_street_address(lot.get("address") or "the lot")
        uw = lot.get("underwriting") or {}
        offer = float(uw.get("offer_price") or uw.get("target_offer") or round(lot.get("list_price", 100000) * 0.60, -2))
        effective_close = int(lot.get("close_days") or close_days or 30)

        rendered = (
            f"Here are the terms for {street}: {format_short_k(offer)} cash, $2,500 EMD, "
            f"14 day inspection, {effective_close} day close, good for 3 days "
            "||| Your commission is protected. What does the seller think?"
        )
        return strip_hyphens_for_sms(rendered)

    def generate_loi_email(
        self,
        lot: Dict[str, Any],
        offer_override: Optional[float] = None,
        close_days: Optional[int] = None,
        inspection_days: int = 14,
        acceptance_days: int = 3,
    ) -> Tuple[str, str]:
        """
        Locked Pair 1 — Lana Vacant Land LOI Offer Email (matches Lauren's clean human style).
        Returns (subject, html_body).
        """
        raw_agent_name = (lot.get("agent_name") or "there").strip()
        agent_first = raw_agent_name.split()[0].title() if raw_agent_name else "there"
        street = format_street_address(lot.get("address") or "the lot")

        uw = lot.get("underwriting") or {}
        comps_uw = lot.get("comps_underwriting") or {}
        has_comps = bool((uw.get("comps") if isinstance(uw.get("comps"), list) else []) or (comps_uw.get("comps") if isinstance(comps_uw.get("comps"), list) else []))
        if offer_override is not None and float(offer_override) > 0:
            offer = float(offer_override)
        else:
            offer = float(uw.get("offer_price") or uw.get("target_offer") or round(lot.get("list_price", 100000) * 0.60, -2))

        eff_close = int(close_days or lot.get("close_days") or 30)
        closing_timeline = f"{eff_close} days or sooner"
        insp = int(inspection_days or 14)
        acc = int(acceptance_days or 3)

        comp_clause = ", with our comp report attached" if has_comps else ""
        subject = f"Offer on {street}"
        html = (
            f"<p>Hello {agent_first},</p>\n"
            f"<p>Following up for Lana on {street}. I put together a cash offer for you to share with the seller{comp_clause}.</p>\n"
            f"<p>I can be at ${offer:,.0f} cash for the lot. It's a $2,500 EMD with a {insp} day inspection "
            f"so I can verify building plans with the city, and closing in {closing_timeline}. "
            "I cover closing costs, and since I'm unrepresented you keep both sides and the full commission. "
            f"The offer is good for {acc} days.</p>\n"
            "<p>Let me know what the seller thinks, and if it works I'll get a contract right over.</p>\n"
            "<p>Thanks,<br>\n"
            "Johnathan Roberts<br>\n"
            "john@407flips.com<br>\n"
            "(407) 815-5043<br>\n"
            "407flips.com</p>"
        )
        return subject, html

    def generate_loi_email_html(self, lot: Dict[str, Any], close_days: int = 30) -> str:
        """Backwards-compatible wrapper returning the locked Lana LOI HTML body."""
        _, html = self.generate_loi_email(lot, close_days=close_days)
        return html

    def generate_loi_heads_up_sms(self, lot: Dict[str, Any], offer_override: Optional[float] = None) -> str:
        """
        Locked Pair 1 — Lana LOI Heads-Up SMS (auto-sent only after SMTP2GO confirms email success).
        No mid-thread re-introduction.
        """
        street = format_street_address(lot.get("address") or "the lot")

        uw = lot.get("underwriting") or {}
        comps_uw = lot.get("comps_underwriting") or {}
        has_comps = bool((uw.get("comps") if isinstance(uw.get("comps"), list) else []) or (comps_uw.get("comps") if isinstance(comps_uw.get("comps"), list) else []))
        if offer_override is not None and float(offer_override) > 0:
            offer = float(offer_override)
        else:
            offer = float(uw.get("offer_price") or uw.get("target_offer") or round(lot.get("list_price", 100000) * 0.60, -2))

        comps_tail = " with comps attached" if has_comps else ""
        sms_text = (
            f"Just emailed the offer on {street} at {format_short_k(offer)} cash{comps_tail} "
            "||| Let me know what the seller thinks."
        )
        return strip_hyphens_for_sms(sms_text)

    def generate_contract_offer_email(
        self,
        lot: Dict[str, Any],
        offer_override: Optional[float] = None,
        inspection_days: int = 14,
        closing_timeline: str = "30 days or sooner",
        acceptance_days: int = 3,
    ) -> Tuple[str, str]:
        """
        Written Cash Offer Email for a Lana vacant lot (attached filled offer PDF,
        never says 'FAR/BAR', clearly framed as an offer for seller review).
        Returns (subject, html_body).
        """
        raw_agent_name = (lot.get("agent_name") or "there").strip()
        agent_first = raw_agent_name.split()[0].title() if raw_agent_name else "there"
        street = format_street_address(lot.get("address") or "the property")

        uw = lot.get("underwriting") or {}
        if offer_override is not None and float(offer_override) > 0:
            offer = float(offer_override)
        else:
            offer = float(uw.get("offer_price") or uw.get("target_offer") or round(lot.get("list_price", 100000) * 0.60, -2))

        subject = f"Cash Offer - {street}"
        html_body = (
            f"<p>Hi {agent_first},</p>"
            f"<p>I have reviewed the lot at <strong>{street}</strong> and attached our written cash offer "
            f"at <strong>${offer:,.0f}</strong>, as-is, for your seller to review.</p>"
            f"<p>Here is a quick summary of the proposed terms:</p>"
            f"<ul>"
            f"<li><strong>Purchase Price:</strong> ${offer:,.0f} cash, as-is</li>"
            f"<li><strong>Earnest Money Deposit:</strong> $2,500</li>"
            f"<li><strong>Inspection Period:</strong> {int(inspection_days)} days</li>"
            f"<li><strong>Closing:</strong> {closing_timeline}</li>"
            f"<li><strong>Closing Costs:</strong> Buyer pays standard closing costs</li>"
            f"<li><strong>Brokerage Commission:</strong> No buyer's agent, listing side commission fully protected</li>"
            f"<li><strong>Offer Review Window:</strong> {int(acceptance_days)} days</li>"
            f"</ul>"
            f"<p>Please present this written offer to your seller and let us know their thoughts. "
            f"Once agreed, we can send the final copy through PandaDoc for quick electronic signature.</p>"
            f"<p>Thanks,<br>"
            f"<strong>Johnathan Roberts</strong><br>"
            f"<a href=\"mailto:john@407flips.com\" style=\"color: #0284c7; text-decoration: underline;\">john@407flips.com</a><br>"
            f"(407) 815-5043<br>"
            f"<a href=\"https://407flips.com\" target=\"_blank\" style=\"color: #0284c7; text-decoration: underline;\">407flips.com</a></p>"
        )
        return subject, html_body

    def generate_contract_offer_heads_up_sms(self, lot: Dict[str, Any], offer_override: Optional[float] = None) -> str:
        """
        Lana Written Offer Heads-Up SMS (pre-agreement offer for seller review;
        distinct from PandaDoc post-acceptance final contract SMS and never says 'FAR/BAR').
        """
        raw_agent_name = (lot.get("agent_name") or "there").strip()
        agent_first = raw_agent_name.split()[0].title() if raw_agent_name else "there"
        street = format_street_address(lot.get("address") or "the lot")

        uw = lot.get("underwriting") or {}
        if offer_override is not None and float(offer_override) > 0:
            offer = float(offer_override)
        else:
            offer = float(uw.get("offer_price") or uw.get("target_offer") or round(lot.get("list_price", 100000) * 0.60, -2))

        sms_text = (
            f"Just emailed the written offer on {street} at {format_short_k(offer)} cash "
            "||| Let me know what the seller thinks."
        )
        return strip_hyphens_for_sms(sms_text)

    def generate_pandadoc_heads_up_sms(self, lot: Dict[str, Any]) -> str:
        """
        Locked Pair 2 — Lana PandaDoc Final Contract Heads-Up SMS (2 tight bubbles, no mid-thread re-intro).
        """
        street = format_street_address(lot.get("address") or "the lot")

        sms_text = (
            f"Just sent the {street} contract through PandaDoc for signature "
            "||| Let me know if you need anything else from us."
        )
        return strip_hyphens_for_sms(sms_text)

    def consolidate_agent_listings(self, agent_name: str, lots: List[Dict[str, Any]], close_days: int = 30) -> Dict[str, Any]:
        """
        Consolidation Rule: one agent with multiple qualifying lots gets ONE combined package text.
        """
        first_name = agent_name.split()[0].title() if agent_name else "there"
        total_offer = 0.0
        street_list = []
        for l in lots:
            uw = l.get("underwriting") or {}
            off = float(uw.get("offer_price") or uw.get("target_offer") or round(l.get("list_price", 100000) * 0.60, -2))
            total_offer += off
            addr = l.get("address", "the lot")
            street_match = re.search(r'^\d+\s+(.*)$', addr.split(',')[0].strip())
            street = street_match.group(1) if street_match else addr.split(',')[0].strip()
            street_list.append(street)
        
        lot_count = len(lots)
        streets_str = " and ".join(street_list[:2]) if len(street_list) <= 2 else f"{street_list[0]} and {len(street_list)-1} other parcels"
        
        sms_text = (
            f"Hi {first_name}, this is Lana. I'm interested in your listings on {streets_str} and I've run the numbers. "
            f"I can be at ${total_offer:,.0f} cash with a {close_days} day close for the package, "
            f"and if your clients are open I'll get contracts over."
        )
        sms_clean = strip_hyphens_for_sms(sms_text)
        return {
            "agent_name": agent_name,
            "lot_count": lot_count,
            "total_offer": total_offer,
            "sms_text": sms_clean,
            "consolidated_message": sms_clean
        }

    def generate_consolidated_agent_sms(self, agent_name: str, lots: List[Dict[str, Any]], close_days: int = 30) -> str:
        """Helper returning just the consolidated SMS string."""
        res = self.consolidate_agent_listings(agent_name, lots, close_days)
        return res["sms_text"]

    def evaluate_inbound(self, arg1: Any, arg2: Any = None) -> Dict[str, Any]:
        """
        Evaluates an inbound agent text message and generates the appropriate Lana reply.
        Accepts both (lot, inbound_text) and (inbound_text, lot).
        Streamlined flow: zero ceiling leaks, counteroffers escalate to Needs_Human.
        """
        if isinstance(arg1, dict):
            lot = arg1
            inbound_text = str(arg2 or "")
        else:
            inbound_text = str(arg1 or "")
            lot = arg2 if isinstance(arg2, dict) else {}

        clean = inbound_text.lower().strip()
        agent_name = (lot.get("agent_name") or "there").split()[0].title()
        street = format_street_address(lot.get("address") or "the lot")
        
        uw = lot.get("underwriting") or calculate_residual_land_value(lot.get("list_price", 100000), lot.get("county", "ORANGE"))
        target_offer = float(uw.get("offer_price") or uw.get("target_offer") or 60000.0)
        offer_k = format_short_k(target_offer)
        close_days = int(lot.get("close_days") or 30)

        # 0a. Auto-extract and save any new email address provided by the agent
        email_match = re.search(r'\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b', inbound_text or "")
        if email_match:
            new_email = email_match.group(1).strip()
            old_email = (lot.get("agent_email") or "").strip()
            if new_email.lower() != old_email.lower():
                if old_email:
                    lot["previous_agent_email"] = old_email
                lot["agent_email"] = new_email
                lot["email_updated_note"] = f"Agent provided updated email {new_email} (was {old_email or 'blank'})."

        # 0b. Hard Opt-Out -> DEAD (no reply)
        if any(w in clean for w in ["stop", "unsubscribe", "remove", "wrong number", "don't text", "dont text", "do not contact", "lose my number"]):
            return {
                "node": "DEAD",
                "status": "DEAD",
                "reply_text": "",
                "suggested_reply": "",
                "action": "OPT_OUT"
            }

        # 0b2. "Are you a bot?" Guard -> Immediate Needs_Human
        if re.search(r"\b(are you a bot|is this a bot|you a bot|talking to a bot|automated|ai bot|repeating yourself)\b", clean):
            lot["needs_human_reason"] = "Agent asked if texting a bot — step in personally"
            return {
                "node": "NEEDS_HUMAN",
                "status": "Needs_Human",
                "reply_text": "",
                "suggested_reply": "",
                "needs_human_reason": lot["needs_human_reason"],
                "action": "ESCALATE_HUMAN"
            }

        # 0c. POF Request -> Tight 3-bubble POF reply (each bubble <= 120 chars, ends with question)
        if re.search(r'\b(proof\s+of\s+funds|pof|bank\s+letter|bank\s+statement|show\s+funds)\b', clean):
            agent_email = (lot.get("agent_email") or "").strip()
            close_q = (
                f"Want me to shoot the offer to {agent_email}?"
                if agent_email
                else "What's the best email to shoot the offer to?"
            )
            pof_reply = (
                "Happy to send a POF, takes our bank about 3 days for a fresh one per property "
                "||| If seller entertains it I'll request right away and we can make it contingent on POF "
                f"||| {close_q}"
            )
            clean_reply = strip_hyphens_for_sms(pof_reply)
            return {
                "node": "LANA_POF_ANSWERED",
                "status": "POF_ANSWERED",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "POF_REPLY"
            }

        # 0d. Hard / Non-Refundable EMD or Zero-Day Inspection -> Immediate Needs_Human
        if re.search(r'\b(non[- ]?refundable|hard\s+emd|hard\s+earnest|zero[- ]?day\s+inspection|0[- ]?day\s+inspection|no\s+inspection|waive\s+inspection)\b', clean):
            lot["needs_human_reason"] = f"Hard EMD / no-inspection request: {inbound_text.strip()[:120]}"
            return {
                "node": "NEEDS_HUMAN",
                "status": "Needs_Human",
                "reply_text": "",
                "suggested_reply": "",
                "needs_human_reason": lot["needs_human_reason"],
                "action": "ESCALATE_HUMAN"
            }

        # 0e. Foreclosure / Tax Deed / Auction -> Priority holding reply + Needs_Human
        if re.search(r'\b(foreclos(?:ure|ing)|tax\s+deed|auction\s+date|sheriff\s+sale|pre[- ]?foreclosure)\b', clean):
            lot["needs_human_reason"] = f"Foreclosure / auction priority: {inbound_text.strip()[:120]}"
            reply = strip_hyphens_for_sms("We can close fast cash ahead of auction ||| When's the auction date?")
            return {
                "node": "NEEDS_HUMAN",
                "status": "Needs_Human",
                "reply_text": reply,
                "suggested_reply": reply,
                "needs_human_reason": lot["needs_human_reason"],
                "action": "HOLDING_REPLY_AND_ESCALATE"
            }

        # 0f. Sold / Closed / Off-Market -> Clean close + DEAD
        if re.search(r'\b(already\s+sold|just\s+sold|it\s+sold|closed\s+already|off\s+the\s+market|off\s+market|took\s+it\s+off|withdrawn|no\s+longer\s+available|pulled\s+it)\b', clean):
            reply = strip_hyphens_for_sms(
                "Appreciate the heads up ||| Feel free to ping me if another lot comes across your desk."
            )
            return {
                "node": "DEAD",
                "status": "DEAD",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "SOLD_OFF_MARKET"
            }

        # 0g. Back on Market (BOM) / Buyer Fell Through -> Goldmine question
        if re.search(r'\b(back\s+on\s+(?:the\s+)?market|fell\s+through|buyer\s+walked|buyer\s+backed\s+out|deal\s+fell\s+apart)\b', clean):
            reply = strip_hyphens_for_sms(
                "Good to know ||| Did the last buyer fall through on financing or inspection?"
            )
            return {
                "node": "LANA_BOM_INQUIRY",
                "status": "BOM_ACTIVE",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "BOM_QUESTION"
            }

        # 0h. Already Pending / Under Contract -> Backup offer pitch
        if re.search(r'\b(already\s+pending|under\s+contract|in\s+escrow|accepted\s+an\s+offer|pending\s+right\s+now)\b', clean):
            reply = strip_hyphens_for_sms(
                "Got it, thanks for the heads up ||| If that buyer falls through, want us to stay in as a cash backup?"
            )
            return {
                "node": "LANA_BACKUP",
                "status": "BACKUP_POSITIONED",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "BACKUP_CASH"
            }

        # 0i. "Didn't get the email" -> Spam nudge + resend check
        if re.search(r"\b(didn'?t\s+get\s+(?:the\s+)?email|never\s+got\s+(?:the\s+)?email|no\s+email|haven'?t\s+seen\s+(?:the\s+)?email|not\s+in\s+my\s+inbox|resend\s+(?:the\s+)?email)\b", clean):
            reply = strip_hyphens_for_sms(
                "Check spam for Johnathan Roberts (john@407flips.com) "
                "||| Still nothing? Confirm the best email and I'll resend it now."
            )
            return {
                "node": "LANA_RESEND_CHECK",
                "status": "RESEND_CHECK",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "RESEND_EMAIL_CHECK"
            }

        # 0j. Basic Offer Terms (EMD / closing costs / close timeline / contract)
        if re.search(r'\b(who\s+pays\s+closing|closing\s+costs|how\s+much\s+emd|earnest\s+money|how\s+fast\s+can\s+you\s+close|earliest\s+you\s+can\s+close|what\s+contract|vacant\s+land\s+contract|waive\s+financing)\b', clean):
            reply = strip_hyphens_for_sms(
                f"All cash, $2,500 EMD, 14 day inspection, {close_days} day close, we pay standard closing costs "
                "||| Want me to email the offer over?"
            )
            return {
                "node": "LANA_TERMS_ANSWERED",
                "status": "TERMS_ANSWERED",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "TERMS_REPLY"
            }

        # 0k. Ambiguous / "Which property?" / "?"
        if clean in ("?", "??", "what", "what?", "huh", "huh?", "offer?") or re.search(r'\b(which\s+property|which\s+lot|which\s+one|which\s+listing|what\s+address)\b', clean):
            reply = strip_hyphens_for_sms(
                f"Sorry, texting about your {street} lot at {offer_k} cash ||| Want me to email the offer over?"
            )
            return {
                "node": "LANA_CLARIFY_ADDRESS",
                "status": "CLARIFIED",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "CLARIFY"
            }

        # 0l. "Let me talk to the seller / I'll get back to you"
        if re.search(r"\b(talk\s+to\s+(?:the\s+|my\s+)?seller|check\s+with\s+(?:the\s+|my\s+)?seller|present\s+it\s+to|i'?ll\s+get\s+back\s+to\s+you|let\s+you\s+know\s+what\s+(?:they|he|she)\s+say)\b", clean):
            reply = strip_hyphens_for_sms(
                "Sounds good, appreciate you presenting it ||| I'll check back in a couple days if I don't hear from you."
            )
            return {
                "node": "LANA_HOLD_PRESENTING",
                "status": "PRESENTING_TO_SELLER",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "HOLD_FOLLOWUP"
            }

        # 0m. Liens / Mowing Liens / Code Violations or Probate
        if re.search(r'\b(code\s+violation|mowing\s+lien|municipal\s+lien|tax\s+lien|back\s+taxes|liens?)\b', clean):
            reply = strip_hyphens_for_sms(
                "Liens aren't a dealbreaker, title clears them at closing ||| Want me to email the written offer over?"
            )
            return {
                "node": "LANA_LIEN_ACK",
                "status": "LIEN_NOTED",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "LIEN_ACK"
            }

        if re.search(r'\b(probate|estate\s+sale|heirs?)\b', clean):
            reply = strip_hyphens_for_sms(
                "Probate is no problem, we're flexible on closing ||| Want me to email the written offer over?"
            )
            return {
                "node": "LANA_PROBATE_ACK",
                "status": "PROBATE_NOTED",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "PROBATE_ACK"
            }

        # 0n. "We'll Just Wait It Out" Pocket Reply
        if re.search(r"\b(wait\s+it\s+out|just\s+wait|hold\s+out|wait\s+for\s+a\s+retail|wait\s+for\s+higher|wait\s+for\s+more|in\s+no\s+rush|not\s+in\s+a\s+rush|no\s+hurry)\b", clean):
            reply = strip_hyphens_for_sms(
                "Completely understand. With prices softening and lots sitting longer right now, "
                "just keep my number if things shift."
            )
            return {
                "node": "LANA_WAIT_IT_OUT",
                "status": "30_DAY_FOLLOWUP",
                "reply_text": reply,
                "suggested_reply": reply,
                "action": "WAIT_IT_OUT_FOLLOWUP"
            }

        # 1. Agent asks for LOI / contract / agrees ("send it", "email it", "present it", "yes")
        # Check company/identity first if they asked "what company are you with? I can present it"
        asked_company = bool(re.search(r'\b(who is this|what company|who are you|who am i speaking with|company are you with|what\'?s your name|have we spoke)\b', clean))
        if not asked_company and (
            re.search(r'\b(send\s+(?:over\s+)?(?:me\s+)?(?:the\s+|an\s+)?(?:loi|contract|offer|email)|email\s+it|text\s+it|what\'?s\s+your\s+offer|send\s+it\s+over|let\s+me\s+see\s+it|present\s+it|yes|send\s+contract)\b', clean)
            or re.search(r'\b(send|email|text)\b.*\b(contract|loi)\b', clean)
        ):
            asked_cash = bool(re.search(r'\b(all\s+cash|cash\s+right|is\s+it\s+cash|cash\s+offer)\b', clean))
            agent_email = (lot.get("agent_email") or "").strip()
            last_out = next((m.get("text", "") for m in reversed(lot.get("messages") or []) if m.get("direction") == "OUTBOUND"), "")
            already_offered_email = ("email" in last_out.lower()) or ("email" in clean) or bool(email_match)

            if agent_email and already_offered_email:
                lead = f"Yes, all cash. Sending it to {agent_email} now" if asked_cash else f"Sounds good, sending it to {agent_email} now"
                reply = f"{lead} ||| Let me know once you get a chance to review with the seller."
            else:
                lead = "Yes, all cash" if asked_cash else "Sounds good"
                reply = f"{lead} ||| Would you rather get the offer here by text or in your email?"
            clean_reply = strip_hyphens_for_sms(reply)
            return {
                "node": "LANA_SEND_LOI",
                "status": "LOI_REQUESTED",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "DISPATCH_WRITTEN_LOI"
            }

        # 2. Agent Counters / Negotiates -> Send holding reply + Escalate to Needs_Human (never leak ceiling or auto-bump)
        if re.search(r'\b(counter|can you do|come up|raise|bump|better|closer|meet in the middle|seller wants|needs above|too low can you)\b', clean):
            lot["needs_human_reason"] = f"Counteroffer received: {inbound_text.strip()[:120]}"
            holding_reply = strip_hyphens_for_sms(
                "I'm tight on my numbers, let me sharpen my pencil and see if we can get closer "
                "||| I'll get back to you on that shortly."
            )
            return {
                "node": "NEEDS_HUMAN",
                "status": "Needs_Human",
                "reply_text": holding_reply,
                "suggested_reply": holding_reply,
                "needs_human_reason": lot["needs_human_reason"],
                "action": "HOLDING_REPLY_AND_ESCALATE"
            }

        # 3. Wholesaler / Direct Buyer Vetting -> Tight 2-bubble reply (each bubble <= 120 chars)
        # Also answer inspection period if asked in the same message (e.g. "how long of an inspection, are you a builder?")
        asked_inspection = bool(re.search(r'\b(inspection|due\s+diligence|feasibility)\b', clean))
        insp_prefix = "14 day inspection to verify plans with the city. " if asked_inspection else ""
        if re.search(r'\b(wholesaler|wholesale|are you the buyer|are you a buyer|who is your client|are they real|who is the builder|real buyer|scam|actual builder|investor)\b', clean):
            reply = (
                f"{insp_prefix}Nope, we're buyers. Flip, partner, or assign depending on workload. Cash close, commission protected "
                "||| Want me to email the written offer over?"
            ) if not asked_inspection else (
                f"{insp_prefix}Nope, we're buyers, cash close & commission protected "
                "||| Want me to email the written offer over?"
            )
            clean_reply = strip_hyphens_for_sms(reply)
            return {
                "node": "LANA_BUILDER_CREDS",
                "status": "BUILDER_CREDS_SHARED",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "BUILDER_CREDIBILITY"
            }

        # 3b. Standalone Inspection Period Question
        if asked_inspection:
            reply = (
                "14 day inspection to verify building plans with the city "
                "||| Want me to email the written offer over?"
            )
            clean_reply = strip_hyphens_for_sms(reply)
            return {
                "node": "LANA_INSPECTION_ANSWERED",
                "status": "INSPECTION_ANSWERED",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "INSPECTION_REPLY"
            }

        # 4. Price is Firm / No Lowballs Objection (3-day window, zero ceiling leak, 2 tight bubbles)
        if re.search(r'\b(firm|not negotiable|won\'?t take less|won\'?t take lowball|no lowballs?|asking price only|full price|no discounts)\b', clean):
            reply = (
                "I respect where your seller wants to be. We have to leave room to build "
                f"||| We can do {offer_k} cash, {close_days} day close, good for 3 days. Want me to send it over anyway?"
            )
            clean_reply = strip_hyphens_for_sms(reply)
            return {
                "node": "LANA_FIRM_PRICE",
                "status": "OBJECTION_FIRM_PRICE",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "HOLD_FIRM"
            }

        # 5. "Why so low" / "Too low" -> Zero ceiling leaks; distinct pre-LOI vs post-LOI pushback
        if re.search(r'\b(why so low|so low|how did you get|breakdown|too low|insulting|explain the price|ridiculous|makes no sense)\b', clean):
            loi_already_sent = bool(lot.get("loi_sent")) or (lot.get("status") in ("LOI_SENT", "OFFER_SENT", "CONTRACT_SENT"))
            if loi_already_sent:
                reply = (
                    "I hear you, not trying to throw out a lowball. Once we build in vertical costs, carry, and resale fees, this is "
                    "||| just where the dirt makes sense right now. Totally fine waiting for a retail buyer, or is a fast cash close worth it?"
                )
            else:
                reply = (
                    "Fair question, lots like this usually trade under list and we have to leave room to build "
                    "||| Want me to email the written offer so you can present it?"
                )
            clean_reply = strip_hyphens_for_sms(reply)
            return {
                "node": "LANA_MATH_DROP",
                "status": "MATH_DROP_DELIVERED",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "MATH_DROP"
            }

        # 6. Identity -> Local Builder Partner (NEVER repeat "Would your seller look at 60k?" — always move forward!)
        if asked_company:
            reply = (
                "Peak Investments, we partner with local builders on infill lots "
                "||| Want me to email the written offer so you can present it?"
            )
            clean_reply = strip_hyphens_for_sms(reply)
            return {
                "node": "LANA_IDENTITY",
                "status": "IDENTITY_CONFIRMED",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "IDENTITY"
            }

        # 7. Other Buyer Interest (3-day window, 2 tight bubbles)
        if re.search(r'\b(other offers?|multiple offers?|lot of interest|have an offer|about to go under contract)\b', clean):
            reply = (
                f"Makes sense. If that buyer stalls on financing or feasibility, we can step in at {offer_k} cash, {close_days} day close "
                "||| Want me to keep this offer active for 3 days as a backup?"
            )
            clean_reply = strip_hyphens_for_sms(reply)
            return {
                "node": "LANA_OTHER_INTEREST",
                "status": "BACKUP_POSITIONED",
                "reply_text": clean_reply,
                "suggested_reply": clean_reply,
                "action": "BACKUP_CASH"
            }

        # Default fallback: 2 tight bubbles
        fallback_reply = (
            f"Thanks for following up {agent_name}. We're at {offer_k} cash, {close_days} day close on {street} "
            "||| Want me to send a written offer over?"
        )
        clean_fallback = strip_hyphens_for_sms(fallback_reply)
        return {
            "node": "LANA_GENERAL_REPLY",
            "status": "GENERAL_FOLLOWUP",
            "reply_text": clean_fallback,
            "suggested_reply": clean_fallback,
            "action": "GENERAL"
        }


lana_engine = LanaEngine()
