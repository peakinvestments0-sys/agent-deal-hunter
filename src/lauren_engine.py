"""
Lauren Engine - On-Market Redfin Fixer-Upper & Trojan Horse Specialist
Acquisitions Underwriter for 407 Flips

Core Capabilities:
1. "Don't Look Stupid" Listing Awareness (analyzes public remarks before texting)
2. Socratic Trojan Horse Interrogation (scope confirm, soft comps/ARV ask, pencil-it-out + email confirm)
3. Exact 407-Flips Calculator MAO Formula:
   Dispo Price (MAO) = ARV - Rehab (Sqft * $/sqft + High Ticket) - 9% Fees (2% Close, 2% Carry, 5% Comm) - 15% Flipper Profit
   Offer Price = Dispo Price - Wholesale Fee
4. Short-k SMS formatting with street address only (no city/ZIP, no em-dashes, no ellipses, no dollar signs)
5. 30-Day Recurring Check-in Cadence & Global Opt-Out Suppression
"""

import os
import re
import json
import time
import random
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timedelta
from typing import Dict, Any, Optional, List, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
FIXERS_DATA_FILE = os.path.join(DATA_DIR, "on_market_fixers.json")
BOT_SETTINGS_FILE = os.path.join(DATA_DIR, "bot_settings.json")

# Retail condition target terms (zero hyphens)
RETAIL_CONDITION_TARGETS = [
    "market ready",
    "fully renovated",
    "top dollar",
    "the finish line",
    "turnkey",
]

# Disclosed listing item patterns for "Don't Look Stupid" Hook filtering
DISCLOSED_ITEM_PATTERNS = {
    "roof": re.compile(r"\b(?:roof(?:ing|ed)?|shingles?)\b", re.IGNORECASE),
    "ac": re.compile(
        r"\b(?:a/?c|hvac|air\s*condition(?:er|ing)|heat\s*pump|central\s*air|mini[- ]?split)\b",
        re.IGNORECASE,
    ),
    "water_heater": re.compile(r"\b(?:water\s*heater|hot\s*water\s*heater|tankless)\b", re.IGNORECASE),
    "windows": re.compile(r"\b(?:windows?|impact\s*glass)\b", re.IGNORECASE),
    "plumbing": re.compile(r"\b(?:plumbing|re-?pip(?:e|ed|ing)|cast\s*iron|polybutylene|sewer|drain\s*lines?)\b", re.IGNORECASE),
    "electrical": re.compile(r"\b(?:electrical|breaker\s*panel|main\s*panel|panel|200[- ]?amp|rewir(?:e|ed|ing)|fuse\s*box)\b", re.IGNORECASE),
    "foundation": re.compile(r"\b(?:foundation|structural|settling|cracks?\s+in\s+(?:the\s+)?(?:slab|foundation)|slab\s+issue|sinkhole)\b", re.IGNORECASE),
}

FIVE_MAJORS = ("roof", "ac", "plumbing", "electrical", "foundation")


def extract_disclosed_items(remarks: Optional[str]) -> set:
    """Return the set of property items already disclosed in the listing remarks."""
    if not remarks:
        return set()
    text = str(remarks)
    return {
        item for item, pattern in DISCLOSED_ITEM_PATTERNS.items()
        if pattern.search(text)
    }


try:
    from src.sms_gateway import strip_hyphens_for_sms, clean_address_for_sms
except ImportError:
    from sms_gateway import strip_hyphens_for_sms, clean_address_for_sms

sanitize_sms_no_hyphens = strip_hyphens_for_sms


def format_street_address(addr: Optional[str]) -> str:
    """Return number + street + suffix only (e.g. '123 Main St'), never city or ZIP."""
    if not addr or not str(addr).strip():
        return "your listing"
    street = str(addr).split(",")[0].strip()
    # Strip any trailing state + ZIP if someone passed a non-comma full address
    street = re.sub(r"\s+\b(?:FL|Florida)\b(?:\s+\d{5}(?:-\d{4})?)?\s*$", "", street, flags=re.IGNORECASE).strip()
    street = re.sub(r"\s+\d{5}(?:-\d{4})?\s*$", "", street).strip()
    return street or str(addr).strip()


def format_short_k(val: Optional[float]) -> str:
    """Format a dollar number in short SMS k form with half-up rounding (e.g. 203850 -> 203.9k, 60000 -> 60k)."""
    if val is None:
        return "0k"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "0k"
    if num <= 0:
        return "0k"
    if num < 1000:
        return str(int(Decimal(str(num)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
    k_dec = (Decimal(str(num)) / Decimal("1000")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    text = format(k_dec, "f").rstrip("0").rstrip(".")
    return f"{text}k"


def get_rehab_tier_label(rehab_per_sqft: Optional[float], explicit_tier: Optional[str] = None) -> str:
    """Map $/sqft into John's Light / Medium / Heavy / Gut tier label for texts and LOI SMS."""
    try:
        rate = float(rehab_per_sqft) if rehab_per_sqft is not None else 40.0
    except (TypeError, ValueError):
        rate = 40.0

    if rate <= 0:
        return "Turnkey"
    if rate < 35:
        return "Light Rehab"
    if rate <= 50:
        return "Medium Rehab"
    if rate < 90:
        return "Heavy Rehab"
    return "Gut Rehab"


def resolve_spin(text: str) -> str:
    """Resolves nested or unnested {option1|option2|option3} spin syntax."""
    pattern = re.compile(r'\{([^{}]+)\}')
    while True:
        match = pattern.search(text)
        if not match:
            break
        options = match.group(1).split('|')
        text = text[:match.start()] + random.choice(options) + text[match.end():]
    return sanitize_sms_no_hyphens(text)


# --- Standard Rehab Cost Baselines ($/sqft) — matches 407-Flips-Calculator sheet ---
REHAB_TIERS = {
    "TURNKEY": 0,
    "LIPSTICK": 25,
    "LG_COSMETIC": 30,
    "MG_COSMETIC_35": 35,
    "MG_COSMETIC": 35,
    "MG_COSMETIC_40": 40,
    "HG_COSMETIC": 45,
    "MEDIUM_REHAB": 50,
    "MEDIUM_HIGH": 55,
    "FULL_GUT": 60,
    "FULL_GUT_HIGH": 65,
    "MILLION_DOLLAR": 75,
    "NEW_BUILD_LOW": 125,
    "NEW_BUILD_MID": 150,
    "NEW_BUILD_HIGH": 175,
}

CALCULATOR_REHAB_TIERS = [
    {"key": "TURNKEY", "label": "Turn Key", "rate": 0},
    {"key": "LIPSTICK", "label": "Lipstick", "rate": 25},
    {"key": "LG_COSMETIC", "label": "L.G. Cosmetics", "rate": 30},
    {"key": "MG_COSMETIC_35", "label": "M.G. Cosmetics ($35)", "rate": 35},
    {"key": "MG_COSMETIC_40", "label": "M.G. Cosmetics ($40)", "rate": 40},
    {"key": "HG_COSMETIC", "label": "H.G. Cosmetics", "rate": 45},
    {"key": "MEDIUM_REHAB", "label": "Medium Rehab", "rate": 50},
    {"key": "MEDIUM_HIGH", "label": "Medium High Grade", "rate": 55},
    {"key": "FULL_GUT", "label": "Full Gut", "rate": 60},
    {"key": "FULL_GUT_HIGH", "label": "Full Gut High Grade", "rate": 65},
    {"key": "MILLION_DOLLAR", "label": "Million Dollars Homes", "rate": 75},
    {"key": "NEW_BUILD_LOW", "label": "New Build ($125)", "rate": 125},
    {"key": "NEW_BUILD_MID", "label": "New Build ($150)", "rate": 150},
    {"key": "NEW_BUILD_HIGH", "label": "New Build ($175)", "rate": 175},
]

# High Ticket Item Defaults ($)
DEFAULT_HIGH_TICKET = {
    "roof_under_1000sqft": 7500,
    "roof_standard": 12500,
    "hvac_full": 6000,
    "hvac_repair_reduct": 3000,
    "water_heater": 3000,
    "whole_house_replumb": 15000,
    "electrical_rewiring": 10000,
}


def load_fixers() -> List[Dict[str, Any]]:
    if os.path.exists(FIXERS_DATA_FILE):
        try:
            with open(FIXERS_DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
    return []


def save_fixers(fixers: List[Dict[str, Any]]):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(FIXERS_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(fixers, f, indent=2)


def calculate_trojan_horse_mao(
    arv: float,
    sqft: float,
    rehab_per_sqft: float = 35.0,
    high_ticket_total: float = 0.0,
    closing_cost_pct: float = 0.02,
    carrying_cost_pct: float = 0.02,
    commission_pct: float = 0.05,
    flipper_profit_pct: float = 0.15,
    wholesale_fee: float = 0.0,
) -> Dict[str, Any]:
    """
    Computes Max Allowable Offer (MAO) according to the 407-Flips Calculator sheet.
    Formula:
      Total Rehab = (sqft * rehab_per_sqft) + high_ticket_total
      Total Fees = arv * (closing_cost_pct + carrying_cost_pct + commission_pct) [Typically 9%]
      Flippers Profit = arv * flipper_profit_pct [Typically 15%]
      Dispo Price (MAO) = ARV - Total Rehab - Total Fees - Flippers Profit
      Offer Price = Dispo Price - wholesale_fee
    """
    if arv <= 0:
        return {"error": "ARV must be greater than zero"}

    sqft_rehab = sqft * rehab_per_sqft
    total_rehab = sqft_rehab + high_ticket_total

    total_fees_pct = closing_cost_pct + carrying_cost_pct + commission_pct
    total_fees = arv * total_fees_pct

    flippers_profit = arv * flipper_profit_pct
    dispo_target = max(0.0, arv - total_rehab - total_fees - flippers_profit)
    offer_price = max(0.0, dispo_target - wholesale_fee)

    return {
        "arv": round(arv, 2),
        "sqft": round(sqft, 2),
        "rehab_per_sqft": round(rehab_per_sqft, 2),
        "sqft_rehab_cost": round(sqft_rehab, 2),
        "high_ticket_total": round(high_ticket_total, 2),
        "total_rehab": round(total_rehab, 2),
        "rehab_pct_of_arv": round((total_rehab / arv) * 100, 1) if arv > 0 else 0,
        "closing_cost": round(arv * closing_cost_pct, 2),
        "carrying_cost": round(arv * carrying_cost_pct, 2),
        "agent_commission": round(arv * commission_pct, 2),
        "total_fees": round(total_fees, 2),
        "total_fees_pct": round(total_fees_pct * 100, 1),
        "flippers_profit": round(flippers_profit, 2),
        "flippers_profit_pct": round(flipper_profit_pct * 100, 1),
        "dispo_target": round(dispo_target, 2),
        "wholesale_fee": round(wholesale_fee, 2),
        "offer_price": round(offer_price, 2),
        "discount_from_arv_pct": round((1 - (offer_price / arv)) * 100, 1) if arv > 0 else 0,
        "math_explanation": (
            f"ARV (${arv:,.0f}) - Repairs (${total_rehab:,.0f}) - Fees (${total_fees:,.0f}) "
            f"- {round(flipper_profit_pct * 100):.0f}% Profit (${flippers_profit:,.0f}) = Target Offer: ${offer_price:,.0f}"
        ),
    }


def infer_florida_county(city: str, address: str = "", zip_code: str = "") -> str:
    c = (city or "").upper().strip()
    if any(k in c for k in ["ST PETERSBURG", "ST. PETERSBURG", "ST PETE", "CLEARWATER", "LARGO", "PINELLAS PARK", "DUNEDIN", "TARPON SPRINGS", "SAFETY HARBOR", "SEMINOLE", "GULFPORT", "PALM HARBOR", "OLDSMAR", "MADEIRA BEACH", "TREASURE ISLAND", "ST PETE BEACH", "BELLEAIR", "KENNETH CITY", "INDIAN ROCKS", "SOUTH PASADENA"]):
        return "PINELLAS"
    if any(k in c for k in ["TAMPA", "BRANDON", "RIVERVIEW", "PLANT CITY", "VALRICO", "RUSKIN", "APOLLO BEACH", "LUTZ", "TEMPLE TERRACE", "SEFFNER", "GIBSONTON", "WIMAUMA"]):
        return "HILLSBOROUGH"
    if any(k in c for k in ["NEW PORT RICHEY", "PORT RICHEY", "WESLEY CHAPEL", "ZEPHYRHILLS", "LAND O LAKES", "HUDSON", "HOLIDAY", "DADE CITY", "TRINITY", "ODESSA"]):
        return "PASCO"
    if any(k in c for k in ["ORLANDO", "WINTER PARK", "APOPKA", "OCOEE", "WINTER GARDEN", "WINDERMERE", "MAITLAND", "BELLE ISLE", "PINE HILLS"]):
        return "ORANGE"
    if any(k in c for k in ["SANFORD", "LAKE MARY", "ALTAMONTE", "OVIEDO", "CASSELBERRY", "LONGWOOD", "WINTER SPRINGS"]):
        return "SEMINOLE"
    if any(k in c for k in ["MELBOURNE", "PALM BAY", "TITUSVILLE", "COCOA", "ROCKLEDGE", "MERRITT ISLAND", "SATELLITE BEACH", "CAPE CANAVERAL", "WEST MELBOURNE", "INDIALANTIC", "MIMS", "MALABAR", "GRANT"]):
        return "BREVARD"
    if any(k in c for k in ["SARASOTA", "VENICE", "NORTH PORT", "ENGLEWOOD", "OSPREY", "NOKOMIS"]):
        return "SARASOTA"
    if any(k in c for k in ["BRADENTON", "LAKEWOOD RANCH", "PALMETTO", "ELLENTON", "PARRISH", "ANNA MARIA"]):
        return "MANATEE"
    if any(k in c for k in ["LAKELAND", "WINTER HAVEN", "DAVENPORT", "HAINES CITY", "BARTOW", "LAKE WALES"]):
        return "POLK"
    if any(k in c for k in ["KISSIMMEE", "ST CLOUD", "ST. CLOUD", "CELEBRATION", "POINCIANA"]):
        return "OSCEOLA"
    if any(k in c for k in ["DAYTONA", "DELTONA", "DELAND", "PORT ORANGE", "ORMOND BEACH", "NEW SMYRNA"]):
        return "VOLUSIA"
    if any(k in c for k in ["FORT MYERS", "CAPE CORAL", "LEHIGH ACRES", "BONITA SPRINGS", "ESTERO"]):
        return "LEE"
    if any(k in c for k in ["WEST PALM BEACH", "BOCA RATON", "BOYNTON BEACH", "DELRAY BEACH", "JUPITER", "WELLINGTON", "LAKE WORTH"]):
        return "PALM BEACH"
    if any(k in c for k in ["FORT LAUDERDALE", "PEMBROKE PINES", "HOLLYWOOD", "CORAL SPRINGS", "MIRAMAR", "POMPANO BEACH", "DAVIE", "PLANTATION"]):
        return "BROWARD"
    if any(k in c for k in ["MIAMI", "HIALEAH", "HOMESTEAD", "CORAL GABLES", "DORAL", "KENDALL", "AVENTURA"]):
        return "MIAMI-DADE"
    if any(k in c for k in ["JACKSONVILLE", "ATLANTIC BEACH", "NEPTUNE BEACH"]):
        return "DUVAL"
    if any(k in c for k in ["OCALA", "BELLEVIEW"]):
        return "MARION"
    if any(k in c for k in ["CLERMONT", "LEESBURG", "EUSTIS", "MOUNT DORA", "TAVARES"]):
        return "LAKE"
    return "FLORIDA"


def check_underwriting_contradictions(fixer: Dict[str, Any], current_msg: str = "") -> Tuple[bool, List[str]]:
    """
    Checks if agent-provided intel indicates mechanicals/systems are in good or updated condition
    while the underwriting still includes high-ticket repair line items.
    """
    all_text = (fixer.get("repair_notes", "") + " " + current_msg + " " + " ".join(
        m.get("text", "") for m in fixer.get("messages", []) if m.get("direction") == "INBOUND"
    )).lower()

    contradictions = []

    # 1. Roof
    roof_good = bool(re.search(r'\b(roof|shingle|tile)\b.*?\b(new|good|great|fine|replaced|updated|done|(\d{1,2})\s*years?|201[89]|202[0-9])\b', all_text) or
                     re.search(r'\b(new|good|great|fine|replaced|updated|done|(\d{1,2})\s*years?|201[89]|202[0-9])\b.*?\b(roof|shingle|tile)\b', all_text))
    if roof_good:
        contradictions.append("Agent reported Roof in good/recent condition. Check if roof replacement is still in high-ticket repairs.")

    # 2. HVAC / AC
    hvac_good = bool(re.search(r'\b(hvac|ac|a\/c|air conditioner|compressor)\b.*?\b(new|good|great|fine|working|replaced|updated|serviced|(\d{1,2})\s*years?|201[789]|202[0-9])\b', all_text) or
                     re.search(r'\b(new|good|great|fine|working|replaced|updated|serviced|(\d{1,2})\s*years?|201[789]|202[0-9])\b.*?\b(hvac|ac|a\/c|air conditioner|compressor)\b', all_text))
    if hvac_good:
        contradictions.append("Agent reported HVAC/AC is working or recently replaced. Verify HVAC repair allocation.")

    # 3. Plumbing
    plumbing_good = bool(re.search(r'\b(plumbing|pipes|repiped|repipe|pvc|copper)\b.*?\b(new|good|great|fine|updated|repiped|replaced)\b', all_text))
    if plumbing_good:
        contradictions.append("Agent reported Plumbing repiped or updated. Verify whole house replumb line item.")

    # 4. Electrical
    electrical_good = bool(re.search(r'\b(electrical|panel|breaker|wiring|rewired)\b.*?\b(new|good|great|fine|updated|200\s*amp|replaced)\b', all_text))
    if electrical_good:
        contradictions.append("Agent reported Electrical panel or wiring updated. Verify rewiring line item.")

    return len(contradictions) > 0, contradictions


class LaurenEngine:
    """
    On-Market Trojan Horse Conversation & Underwriting Agent
    Specialist: Lauren (Acquisitions Underwriter at 407 Flips)
    """

    def __init__(self):
        pass

    def get_initial_fixer_state(self, property_data: Dict[str, Any]) -> Dict[str, Any]:
        list_price = float(property_data.get("list_price") or 0.0)
        redfin_est = float(property_data.get("redfin_estimate") or property_data.get("zestimate") or (list_price * 1.25 if list_price else 275000.0))
        sqft = float(property_data.get("sqft") or 1200)

        # Baseline calculation at $40/sqft (no assumed high-ticket items unless checked)
        baseline_calc = calculate_trojan_horse_mao(
            arv=redfin_est,
            sqft=sqft,
            rehab_per_sqft=40.0,
            high_ticket_total=0.0,
            flipper_profit_pct=0.15,
            wholesale_fee=0.0,
        )

        city = property_data.get("city", "Florida")
        address = property_data.get("address", "")
        zip_code = property_data.get("zip", "")
        raw_county = property_data.get("county")
        county = raw_county if (raw_county and raw_county not in ["BREVARD", "FLORIDA"] or "BREVARD" in city.upper()) else infer_florida_county(city, address, zip_code)
        if not county or county == "FLORIDA":
            county = infer_florida_county(city, address, zip_code)

        return {
            "id": property_data.get("id") or f"fixer_{int(time.time())}_{property_data.get('address', 'prop').replace(' ', '_')[:20]}",
            "address": address,
            "city": city,
            "county": county,
            "zip": zip_code,
            "list_price": list_price,
            "redfin_estimate": redfin_est,
            "dom": int(property_data.get("dom") or 1),
            "sqft": sqft,
            "beds": property_data.get("beds", ""),
            "baths": property_data.get("baths", ""),
            "year_built": property_data.get("year_built", ""),
            "photo_url": property_data.get("photo_url", ""),
            "redfin_url": property_data.get("redfin_url", ""),
            "remarks": property_data.get("remarks", ""),
            # Listing Agent
            "agent_name": property_data.get("agent_name", "Listing Agent"),
            "agent_phone": property_data.get("agent_phone", ""),
            "agent_email": property_data.get("agent_email", ""),
            "brokerage": property_data.get("brokerage", ""),
            # Underwriting State
            "underwriting": baseline_calc,
            "agent_repair_estimate": None,
            "agent_arv_estimate": None,
            "effective_arv": redfin_est,
            "current_node": "OPENING_HOOK",
            "status": "NEW",
            "messages": [],
            "standing_loi_sent": False,
            "underwriting_contradiction_flag": False,
            "contradiction_details": [],
            "followup_task": None,
            "last_interaction": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def generate_opening_hook(self, fixer: Dict[str, Any]) -> str:
        """
        Remarks-aware 1-bubble Step 1 Opener (<= 122 chars, proves Lauren read remarks & saw photos).
        """
        raw_agent_name = (fixer.get("agent_name") or "").strip()
        agent_first = raw_agent_name.split()[0] if raw_agent_name else "there"
        street = format_street_address(fixer.get("address") or "the property")
        disclosed = extract_disclosed_items(fixer.get("remarks") or "")
        majors_in_remarks = [m for m in FIVE_MAJORS if m in disclosed]

        if len(majors_in_remarks) >= 2:
            full_text = f"Hi {agent_first}, Lauren here. Looking at {street} for a flip. Saw the listing notes, besides the photos anything else I should know?"
        elif "roof" in majors_in_remarks:
            full_text = f"Hi {agent_first}, Lauren here. Looking at {street} for a flip. Saw the roof note, besides the photos anything else I should know?"
        elif "ac" in majors_in_remarks:
            full_text = f"Hi {agent_first}, Lauren here. Looking at {street} for a flip. Saw the AC note, besides the photos anything else I should know?"
        else:
            full_text = f"Hi {agent_first}, Lauren here. Looking at {street} for a flip. Besides what's in the photos, anything else I should know about?"
        return sanitize_sms_no_hyphens(full_text)

    def generate_loi_offer_email(
        self,
        fixer: Dict[str, Any],
        offer_override: Optional[float] = None,
        inspection_days: int = 7,
        closing_timeline: str = "21 days or sooner",
        acceptance_days: int = 2,
    ) -> Tuple[str, str]:
        """
        Locked Pair 1 — Lauren LOI Offer Email (+ Comp Report PDF), signed by Johnathan Roberts.
        Returns (subject, html_body).
        """
        raw_agent_name = (fixer.get("agent_name") or "there").strip()
        agent_first = raw_agent_name.split()[0].title() if raw_agent_name else "there"
        street = format_street_address(fixer.get("address") or "the property")

        uw = fixer.get("underwriting") or {}
        arv_uw = fixer.get("arv_underwriting") or {}
        sqft = float(fixer.get("sqft") or uw.get("sqft") or 1200.0)

        arv_val = float(uw.get("arv") or fixer.get("effective_arv") or fixer.get("redfin_estimate") or 0.0)
        repairs_val = float(uw.get("total_rehab") or arv_uw.get("total_rehab") or (sqft * 40.0))
        if offer_override is not None and float(offer_override) > 0:
            offer_val = float(offer_override)
        else:
            offer_val = float(uw.get("offer_price") or uw.get("dispo_target") or 0.0)

        insp = int(inspection_days or 7)
        close_str = str(closing_timeline or "21 days or sooner").strip() or "21 days or sooner"
        acc = int(acceptance_days or 2)

        subject = f"Offer on {street}"
        html_body = (
            f"<p>Hello {agent_first},</p>\n"
            f"<p>Thanks for chatting with Lauren about {street}. I put together a cash offer for you to share with the seller.</p>\n"
            f"<p>I'm at ${offer_val:,.0f} cash, as is, based on renovated comps around ${arv_val:,.0f} and roughly ${repairs_val:,.0f} in repairs. The comp report is attached.</p>\n"
            f"<p>It's 1% EMD, {insp} day inspection, and closing in {close_str}. I cover closing costs, and since I'm unrepresented you keep both sides and the full commission. The offer is open for {acc} days.</p>\n"
            "<p>Let me know what the seller thinks, and if it works I'll get a contract right over.</p>\n"
            "<p>Thanks,<br>\n"
            "Johnathan Roberts<br>\n"
            "john@407flips.com<br>\n"
            "(407) 815-5043<br>\n"
            "407flips.com</p>"
        )
        return subject, html_body

    def generate_offer_heads_up_sms(self, fixer: Dict[str, Any], offer_override: Optional[float] = None) -> str:
        """
        Locked Pair 1 — LOI Offer Heads-Up SMS (no mid-thread re-intro).
        """
        street = format_street_address(fixer.get("address") or "the property")

        uw = fixer.get("underwriting") or {}
        if offer_override is not None and float(offer_override) > 0:
            offer_val = float(offer_override)
        else:
            offer_val = float(uw.get("offer_price") or uw.get("dispo_target") or 0.0)

        sms_text = (
            f"Just emailed the offer on {street} at {format_short_k(offer_val)} cash as is with comps attached "
            "||| Let me know what the seller thinks."
        )
        return sanitize_sms_no_hyphens(sms_text)

    def generate_farbar_offer_email(
        self,
        fixer: Dict[str, Any],
        offer_override: Optional[float] = None,
        inspection_days: int = 7,
        closing_timeline: str = "21 days or sooner",
        acceptance_days: int = 2,
    ) -> Tuple[str, str]:
        """
        Locked Pair 2 — Direct FAR/BAR Offer Email (+ filled 14-page FAR/BAR PDF + Comp Report PDF).
        Returns (subject, html_body).
        """
        raw_agent_name = (fixer.get("agent_name") or "there").strip()
        agent_first = raw_agent_name.split()[0] if raw_agent_name else "there"
        street = format_street_address(fixer.get("address") or "the property")

        uw = fixer.get("underwriting") or {}
        arv_uw = fixer.get("arv_underwriting") or {}
        sqft = float(fixer.get("sqft") or uw.get("sqft") or 1200.0)

        arv_val = float(uw.get("arv") or fixer.get("effective_arv") or fixer.get("redfin_estimate") or 0.0)
        repairs_val = float(uw.get("total_rehab") or arv_uw.get("total_rehab") or (sqft * 40.0))
        if offer_override is not None and float(offer_override) > 0:
            offer_val = float(offer_override)
        else:
            offer_val = float(uw.get("offer_price") or uw.get("dispo_target") or 0.0)

        insp = int(inspection_days or 7)
        close_str = str(closing_timeline or "21 days or sooner").strip() or "21 days or sooner"
        acc = int(acceptance_days or 2)

        subject = f"Cash offer and contract for {street}"
        html_body = (
            f"<p>Hello {agent_first},</p>\n"
            f"<p>Thanks for chatting with Lauren about {street}. I put our offer on a contract for you to share with the seller.</p>\n"
            f"<p>I'm at ${offer_val:,.0f} cash, as is, based on renovated comps around ${arv_val:,.0f} and roughly ${repairs_val:,.0f} in repairs. The contract and the comp report are both attached.</p>\n"
            f"<p>It's 1% EMD, {insp} day inspection, and closing in {close_str}. I cover closing costs, and since I'm unrepresented you keep both sides and the full commission. The offer is open for {acc} days.</p>\n"
            "<p>Let me know what the seller thinks.</p>\n"
            "<p>Thanks,<br>\n"
            "Johnathan Roberts<br>\n"
            "john@407flips.com<br>\n"
            "(407) 815-5043<br>\n"
            "407flips.com</p>"
        )
        return subject, html_body

    def generate_farbar_heads_up_sms(self, fixer: Dict[str, Any], offer_override: Optional[float] = None) -> str:
        """
        Locked Pair 2 — Contract Offer Heads-Up SMS (no mid-thread re-intro).
        """
        street = format_street_address(fixer.get("address") or "the property")

        uw = fixer.get("underwriting") or {}
        if offer_override is not None and float(offer_override) > 0:
            offer_val = float(offer_override)
        else:
            offer_val = float(uw.get("offer_price") or uw.get("dispo_target") or 0.0)

        sms_text = (
            f"Just emailed the contract and comps for {street} at {format_short_k(offer_val)} cash as is "
            "||| Let me know what the seller thinks."
        )
        return sanitize_sms_no_hyphens(sms_text)

    def generate_pandadoc_heads_up_sms(self, fixer: Dict[str, Any]) -> str:
        """
        Locked Pair 3 — PandaDoc Final Contract Heads-Up SMS (2 tight bubbles, no mid-thread re-intro).
        """
        street = format_street_address(fixer.get("address") or "the property")

        sms_text = (
            f"Just sent the {street} contract through PandaDoc for signature "
            "||| Let me know if you need anything else to get it wrapped up."
        )
        return sanitize_sms_no_hyphens(sms_text)

    def generate_loi_sms(self, fixer: Dict[str, Any]) -> str:
        """
        Locked-in LOI SMS template (synced to FAR/BAR master: 1% EMD, 7 day inspection, 21 day close, 2 day expiry).
        """
        raw_agent_name = (fixer.get("agent_name") or "there").strip()
        agent_first = raw_agent_name.split()[0] if raw_agent_name else "there"
        street = format_street_address(fixer.get("address") or "Property")

        uw = fixer.get("underwriting") or {}
        arv_uw = fixer.get("arv_underwriting") or {}
        sqft = float(fixer.get("sqft") or uw.get("sqft") or 1200.0)

        arv_val = float(uw.get("arv") or fixer.get("effective_arv") or fixer.get("redfin_estimate") or 0.0)
        repairs_val = float(uw.get("total_rehab") or arv_uw.get("total_rehab") or (sqft * 40.0))
        offer_val = float(uw.get("offer_price") or uw.get("dispo_target") or 0.0)
        rehab_rate = uw.get("rehab_per_sqft")
        if rehab_rate is None:
            rehab_rate = arv_uw.get("rehab_per_sqft")
        if rehab_rate is None and sqft > 0:
            rehab_rate = repairs_val / sqft

        tier_label = get_rehab_tier_label(rehab_rate, uw.get("rehab_tier") or arv_uw.get("rehab_tier"))

        sms_text = (
            f"Hi {agent_first}, ran the numbers on {street}. "
            f"Comps {format_short_k(arv_val)} renovated, {tier_label} {format_short_k(repairs_val)}, "
            f"puts me at {format_short_k(offer_val)} cash as is. "
            f"1% EMD, 7 day inspection, 21 day close, 2 day expiry, I pay closing. "
            f"You keep both sides, full commission. "
            f"Can you present it? John, 407 Flips"
        )
        return sanitize_sms_no_hyphens(sms_text)

    def _current_rehab_and_tier(self, fixer: Dict[str, Any]) -> Tuple[float, float, str]:
        """Return (total_rehab, rehab_per_sqft, tier_label) from the best underwriting source on the card."""
        uw = fixer.get("underwriting") or {}
        arv_uw = fixer.get("arv_underwriting") or {}
        sqft = float(fixer.get("sqft") or uw.get("sqft") or 1200.0)

        agreed = fixer.get("agreed_rehab") or fixer.get("agent_repair_estimate")
        if agreed and float(agreed) > 0:
            total_rehab = float(agreed)
        elif arv_uw.get("total_rehab") and float(arv_uw["total_rehab"]) > 0:
            total_rehab = float(arv_uw["total_rehab"])
        elif uw.get("total_rehab") and float(uw["total_rehab"]) > 0:
            total_rehab = float(uw["total_rehab"])
        else:
            total_rehab = sqft * 40.0

        rate = arv_uw.get("rehab_per_sqft") or uw.get("rehab_per_sqft")
        if not rate and sqft > 0:
            rate = total_rehab / sqft
        rate = float(rate or 40.0)
        tier_label = get_rehab_tier_label(rate, uw.get("rehab_tier") or arv_uw.get("rehab_tier"))
        return total_rehab, rate, tier_label

    def _current_arv(self, fixer: Dict[str, Any]) -> float:
        uw = fixer.get("underwriting") or {}
        arv_uw = fixer.get("arv_underwriting") or {}
        return float(
            fixer.get("effective_arv")
            or uw.get("arv")
            or arv_uw.get("arv")
            or fixer.get("redfin_estimate")
            or 250000.0
        )

    def _rehab_float_line(self, fixer: Dict[str, Any]) -> Tuple[str, float]:
        total_rehab, _, tier_label = self._current_rehab_and_tier(fixer)
        tier_lower = tier_label.lower()
        if not tier_lower.endswith("rehab") and tier_lower != "turnkey":
            tier_phrase = f"{tier_lower} rehab"
        else:
            tier_phrase = tier_lower
        line = f"With the repairs needed it looks like a {tier_phrase}, should be around {format_short_k(total_rehab)}, that sound about right?"
        return line, total_rehab

    def _rehab_bracket_line(self, total_rehab: float) -> str:
        low = max(10000.0, round((total_rehab * 0.85) / 5000.0) * 5000.0)
        high = max(low + 10000.0, round((total_rehab * 1.15) / 5000.0) * 5000.0)
        return f"More like {format_short_k(low)} or {format_short_k(high)} to get it turnkey?"

    def _build_scope_confirm_reply(self, fixer: Dict[str, Any], message: str) -> Tuple[str, bool]:
        """
        Build the Step 3 scope-confirm reply reflecting what the agent said is wrong.
        Returns (reply_text, used_float_backup).
        """
        clean = message.lower()
        disclosed = extract_disclosed_items(fixer.get("remarks") or "")

        mentioned_heavy = any(
            re.search(pat, clean)
            for pat in (
                r"\broof\b", r"\ba/?c\b", r"\bhvac\b", r"\bplumbing\b", r"\brepipe\b",
                r"\belectrical\b", r"\bpanel\b", r"\bfoundation\b", r"\bstructural\b", r"\bfull gut\b",
            )
        )

        # If agent already described big-ticket/heavy items, scope confirm "mostly cosmetic" does not fit -> float backup
        if mentioned_heavy:
            float_line, total_rehab = self._rehab_float_line(fixer)
            fixer["floated_rehab"] = total_rehab
            return float_line, True

        # Reflect cosmetic items the agent mentioned, or default to kitchen, baths, floors
        cosmetic_map = [
            (r"\bkitchen\b", "kitchen"),
            (r"\bbath(?:room)?s?\b", "baths"),
            (r"\bfloor(?:ing|s)?\b|\bcarpet\b|\btile\b", "floors"),
            (r"\bpaint(?:ing)?\b", "paint"),
            (r"\bappliances?\b", "appliances"),
        ]
        found_items = [label for pat, label in cosmetic_map if re.search(pat, clean)]
        items_str = ", ".join(found_items) if found_items else "kitchen, baths, floors"

        roof_done = "roof" in disclosed
        ac_done = "ac" in disclosed
        if not roof_done and not ac_done:
            tail = "Nothing big like roof or AC left?"
        elif roof_done and not ac_done:
            tail = "Nothing big like AC left?"
        elif ac_done and not roof_done:
            tail = "Nothing big like roof left?"
        else:
            tail = "Nothing else big left?"

        return f"So it's mostly cosmetic then, {items_str}? {tail}", False

    def _recompute_underwriting_from_agreed(
        self,
        fixer: Dict[str, Any],
        agreed_arv: float,
        agreed_rehab: float,
    ) -> Dict[str, Any]:
        """
        Recomputes fixer['underwriting'] using the EXACT agreed ARV and agreed rehab
        (9% fees, 15% profit, no arbitrary haircuts or sqft*40 overwrites).
        """
        existing_uw = dict(fixer.get("underwriting") or {})
        arv_uw = fixer.get("arv_underwriting") or {}
        sqft = float(fixer.get("sqft") or existing_uw.get("sqft") or 1200.0)
        ws_fee = float(existing_uw.get("wholesale_fee") or 0.0)

        # Keep existing $/sqft + high_ticket breakdown if it reproduces agreed_rehab; otherwise derive cleanly
        orig_rate = arv_uw.get("rehab_per_sqft") if arv_uw.get("rehab_per_sqft") is not None else existing_uw.get("rehab_per_sqft")
        orig_ht = arv_uw.get("high_ticket_total") if arv_uw.get("high_ticket_total") is not None else existing_uw.get("high_ticket_total", 0.0)
        if orig_rate is not None and abs((sqft * float(orig_rate) + float(orig_ht or 0.0)) - agreed_rehab) <= 50.0:
            rehab_per_sqft = float(orig_rate)
            high_ticket_total = round(max(0.0, agreed_rehab - (sqft * rehab_per_sqft)), 2)
        elif sqft > 0:
            rehab_per_sqft = round(agreed_rehab / sqft, 2)
            high_ticket_total = 0.0
        else:
            rehab_per_sqft = 0.0
            high_ticket_total = round(agreed_rehab, 2)

        calc = calculate_trojan_horse_mao(
            arv=agreed_arv,
            sqft=sqft,
            rehab_per_sqft=rehab_per_sqft,
            high_ticket_total=high_ticket_total,
            closing_cost_pct=0.02,
            carrying_cost_pct=0.02,
            commission_pct=0.05,
            flipper_profit_pct=0.15,
            wholesale_fee=ws_fee,
        )
        # Ensure total_rehab equals exact agreed_rehab (no float rounding drift)
        calc["total_rehab"] = round(agreed_rehab, 2)
        calc["rehab_pct_of_arv"] = round((agreed_rehab / agreed_arv) * 100.0, 1) if agreed_arv > 0 else 0.0
        dispo = max(0.0, agreed_arv - agreed_rehab - calc["total_fees"] - calc["flippers_profit"])
        offer = max(0.0, dispo - ws_fee)
        calc["dispo_target"] = round(dispo, 2)
        calc["offer_price"] = round(offer, 2)
        calc["discount_from_arv_pct"] = round((1 - (offer / agreed_arv)) * 100.0, 1) if agreed_arv > 0 else 0.0
        calc["math_explanation"] = (
            f"ARV (${agreed_arv:,.0f}) - Repairs (${agreed_rehab:,.0f}) - Fees (${calc['total_fees']:,.0f}) "
            f"- 15% Profit (${calc['flippers_profit']:,.0f}) = Target Offer: ${offer:,.0f}"
        )

        # Preserve useful metadata from existing/Get ARV underwriting
        for key in ("rehab_tier", "comps", "completed_capex", "one_line_justification", "arv_below_as_is_flag", "sanity_warnings"):
            if key in existing_uw:
                calc[key] = existing_uw[key]
            elif key in arv_uw:
                calc[key] = arv_uw[key]
        if "rehab_tier" not in calc or not calc["rehab_tier"]:
            calc["rehab_tier"] = get_rehab_tier_label(rehab_per_sqft)

        # Update three offer card figures from the new ARV & MAO
        calc["clean_cash_offer"] = round((dispo * 0.96) / 100.0) * 100.0
        calc["inspection_offer"] = round(dispo, 2)
        calc["terms_offer"] = round((agreed_arv * 0.68) / 100.0) * 100.0

        fixer["effective_arv"] = round(agreed_arv, 2)
        fixer["underwriting"] = calc
        return calc

    def _acknowledge_reported_issues(self, message: str, default_ack: str = "Thanks for letting me know.") -> str:
        """Acknowledge the specific mechanical/major items the agent just named so replies sound human."""
        found = extract_disclosed_items(message)
        labels = []
        if "roof" in found:
            labels.append("roof")
        if "ac" in found:
            labels.append("AC")
        if "electrical" in found:
            labels.append("panel" if re.search(r"\bpanel\b", message or "", re.IGNORECASE) else "electrical")
        if "plumbing" in found:
            labels.append("plumbing")
        if re.search(r"\bfoundation\b|\bstructural\b", message or "", re.IGNORECASE):
            labels.append("foundation")
        if "water_heater" in found:
            labels.append("water heater")

        if not labels:
            return default_ack
        if len(labels) == 1:
            return f"Got {labels[0]}."
        if len(labels) == 2:
            return f"Got {labels[0]} & {labels[1]}."
        # No-echoing rule: never parrot back a 3-5 item list
        return "Got it, appreciate the details."

    def _agent_already_cleared_rest(self, message: str) -> bool:
        """Return True if the agent already volunteered that the rest of the home is cosmetic/fine."""
        clean = (message or "").lower()
        return bool(re.search(
            r"\b(other than that|rest is (?:mostly |just |all )?cosmetic|all cosmetic|just cosmetic|"
            r"needs cosmetic|otherwise (?:fine|good|ok|okay|solid)|nothing else|everything else is (?:fine|good|ok|okay))\b",
            clean,
        ))

    def _missing_five_majors(self, fixer: Dict[str, Any], message: str = "") -> List[str]:
        """Return which of the 5 majors (roof, ac, plumbing, electrical, foundation) are still undisclosed."""
        combined = " ".join([
            str(fixer.get("remarks") or ""),
            str(fixer.get("repair_notes") or ""),
            str(message or ""),
            " ".join(str(m.get("text") or "") for m in fixer.get("messages", []) if m.get("direction") == "INBOUND"),
        ])
        disclosed = extract_disclosed_items(combined)
        return [m for m in FIVE_MAJORS if m not in disclosed]

    def _build_followup_reply(self, fixer: Dict[str, Any], message: str) -> str:
        """
        Step 2 Follow-up (5 Majors Rule: Roof, AC, Plumbing, Electrical, Foundation).
        Always asks about the remaining undisclosed majors ONCE, acknowledging what was just shared.
        """
        missing = self._missing_five_majors(fixer, message)
        ack = self._acknowledge_reported_issues(message, default_ack="Thanks for letting me know.")

        roof_known = "roof" not in missing
        ac_known = "ac" not in missing
        other_missing = [m for m in ("foundation", "electrical", "plumbing") if m in missing]
        if len(other_missing) == 1:
            others_str = other_missing[0]
            others_q = f"any {others_str} issues?"
        elif len(other_missing) == 2:
            others_str = f"{other_missing[0]} or {other_missing[1]}"
            others_q = f"any {others_str} issues?"
        elif len(other_missing) == 3:
            others_str = f"{other_missing[0]}, {other_missing[1]}, or {other_missing[2]}"
            others_q = f"any {others_str} issues?"
        else:
            others_str = ""
            others_q = ""

        if roof_known and ac_known:
            if others_str:
                return f"{ack} Any issues with {others_str}?"
            return f"{ack} Any other major issues I should factor in?"
        if not roof_known and not ac_known:
            tail = f", and {others_q}" if others_q else "?"
            return f"{ack} How old are the roof and AC{tail}"
        if roof_known and not ac_known:
            tail = f", and {others_q}" if others_q else "?"
            return f"{ack} How old is the AC{tail}"
        tail = f", and {others_q}" if others_q else "?"
        return f"{ack} How old is the roof{tail}"

    def _build_pencil_out_reply(self, fixer: Dict[str, Any], message: str = "") -> str:
        """
        Step 3 Pencil-it-out + confirm actual agent email (2 tight bubbles <= 120 chars each).
        """
        ack = self._acknowledge_reported_issues(message, default_ack="Got it, appreciate the details")
        agent_email = (fixer.get("agent_email") or "").strip()
        if agent_email:
            return f"{ack} ||| I'll pencil it out and send an offer. Is {agent_email} still best?"
        return f"{ack} ||| I'll pencil it out and send an offer. What's the best email?"

    def evaluate_inbound(self, fixer: Dict[str, Any], message: str) -> Dict[str, Any]:
        """
        Processes an agent reply through Lauren's simplified 4-step SMS flow:
        1. Opener -> 2. Follow Up (roof/AC aware) -> 3. Pencil Out (confirm email) -> 4. Offer Sent (heads-up after LOI email)
        Plus locked replies: Who is this, Wholesaler, POF, Who is John, Pushback, Just send your offer, Lower comp.
        """
        from src.storage import add_global_opt_out, extract_reroute_phone_number

        clean_msg = message.lower().strip()
        curr_node = fixer.get("current_node", "OPENING_HOOK")
        street = format_street_address(fixer.get("address") or "the property")
        our_arv = self._current_arv(fixer)

        # 0a. Auto-extract and save any new email address provided by the agent
        email_match = re.search(r'\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b', message or "")
        if email_match:
            new_email = email_match.group(1).strip()
            old_email = (fixer.get("agent_email") or "").strip()
            if new_email.lower() != old_email.lower():
                if old_email:
                    fixer["previous_agent_email"] = old_email
                fixer["agent_email"] = new_email
                fixer["email_updated_note"] = f"Agent provided updated email {new_email} (was {old_email or 'blank'})."

        # 0b. Number-Change Re-route Detection
        new_reroute_phone = extract_reroute_phone_number(message)
        if new_reroute_phone:
            old_phone = fixer.get("agent_phone", "")
            if old_phone and re.sub(r'\D', '', old_phone)[-10:] != re.sub(r'\D', '', new_reroute_phone)[-10:]:
                fixer["agent_phone"] = new_reroute_phone
                fixer["rerouted_from_phone"] = old_phone
                fixer["reroute_note"] = f"Agent requested texting at {new_reroute_phone}."

        # 1. Hard Opt Out Guard -> Global Suppression
        if any(w in clean_msg for w in ["stop", "unsubscribe", "remove", "wrong number", "don't text", "dont text", "f*** off", "fuck off", "lose my number", "do not contact", "harassment"]):
            if fixer.get("agent_phone"):
                add_global_opt_out(fixer.get("agent_phone"), source_desk="LAUREN", reason="Agent requested opt-out.")
            fixer["status"] = "DEAD"
            fixer["current_node"] = "DEAD"
            return {
                "action": "OPT_OUT",
                "reply_text": "",
                "node": "DEAD",
                "reason": "Agent requested opt-out. Suppressed globally across Brooke & Lauren desks.",
            }

        # 1b. "Are you a bot?" Guard -> Immediate Needs_Human (never argue with a suspicious agent)
        if re.search(r"\b(are you a bot|is this a bot|you a bot|talking to a bot|automated|ai bot|repeating yourself)\b", clean_msg):
            fixer["status"] = "Needs_Human"
            fixer["needs_human_reason"] = "Agent asked if texting a bot — step in personally"
            return {
                "action": "ESCALATE_HUMAN",
                "reply_text": "",
                "node": "NEEDS_HUMAN",
                "reason": fixer["needs_human_reason"],
            }

        # 2. "Who is John" Inquiry (ONLY if the agent explicitly asks about John)
        if re.search(r"\bwho(?:'?s|\s+is)\s+john\b", clean_msg) or re.search(r"\bwho\s+is\s+johnathan\b", clean_msg):
            reply = (
                "John's my partner, he handles the buying side "
                "||| The offer in your email is from him, ready to contract once accepted. Did it come through okay?"
            )
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Agent asked who John is. Explained John is buying partner who sent the LOI email.",
            }

        # 2b. POF Request -> Locked 3-bubble POF reply (each bubble <= 120 chars, ends with question)
        if re.search(r'\b(proof\s+of\s+funds|pof|bank\s+letter|bank\s+statement|show\s+funds)\b', clean_msg):
            agent_email = (fixer.get("agent_email") or "").strip()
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
            next_node = "PENCIL_OUT" if email_match or curr_node == "PENCIL_OUT" else curr_node
            if next_node == "PENCIL_OUT":
                fixer["current_node"] = "PENCIL_OUT"
                fixer["status"] = "PENCIL_OUT"
            return {
                "action": "SUGGEST",
                "reply_text": sanitize_sms_no_hyphens(pof_reply),
                "node": next_node,
                "reason": "Agent requested POF. Sent tight 3-bubble POF + contingency reply with closing question.",
            }

        # 2c. Hard / Non-Refundable EMD or Zero-Day Inspection -> Immediate Needs_Human (check BEFORE counteroffer!)
        if re.search(r'\b(non[- ]?refundable|hard\s+emd|hard\s+earnest|zero[- ]?day\s+inspection|0[- ]?day\s+inspection|no\s+inspection|waive\s+inspection)\b', clean_msg):
            fixer["status"] = "Needs_Human"
            fixer["needs_human_reason"] = f"Hard EMD / no-inspection request: {message.strip()[:120]}"
            return {
                "action": "ESCALATE_HUMAN",
                "reply_text": "",
                "node": "NEEDS_HUMAN",
                "needs_human_reason": fixer["needs_human_reason"],
                "reason": "Hard EMD or zero-day inspection requested. Escalated to Needs_Human.",
            }

        # 2d. Counteroffer -> Send holding reply + Escalate to Needs_Human (never auto-bump or leave agent on read)
        if re.search(r'\b(counter|can you do|come up|raise|bump|meet in the middle|seller wants|needs above|have to be above|closer to)\b', clean_msg):
            fixer["status"] = "Needs_Human"
            fixer["needs_human_reason"] = f"Counteroffer received: {message.strip()[:120]}"
            holding_reply = sanitize_sms_no_hyphens(
                "I'm tight on my numbers, let me sharpen my pencil and see if we can get closer "
                "||| I'll get back to you on that shortly."
            )
            return {
                "action": "HOLDING_REPLY_AND_ESCALATE",
                "reply_text": holding_reply,
                "node": "NEEDS_HUMAN",
                "needs_human_reason": fixer["needs_human_reason"],
                "reason": "Counteroffer received. Sent holding reply and flagged Needs_Human for John.",
            }

        # 2e. Foreclosure / Auction -> Priority holding reply + Needs_Human
        if re.search(r'\b(foreclos(?:ure|ing)|auction\s+date|sheriff\s+sale|pre[- ]?foreclosure|short\s+sale)\b', clean_msg):
            fixer["status"] = "Needs_Human"
            fixer["needs_human_reason"] = f"Foreclosure / auction priority: {message.strip()[:120]}"
            fixer["repair_notes"] = (fixer.get("repair_notes", "") + " | " + message).strip(" |")
            reply = sanitize_sms_no_hyphens("We can close fast cash ahead of auction ||| When's the auction date?")
            return {
                "action": "HOLDING_REPLY_AND_ESCALATE",
                "reply_text": reply,
                "node": "NEEDS_HUMAN",
                "needs_human_reason": fixer["needs_human_reason"],
                "reason": "Foreclosure detected. Asked auction date and escalated to Needs_Human.",
            }

        # 2f. Sold / Closed / Off-Market -> Clean close + DEAD
        if re.search(r'\b(already\s+sold|just\s+sold|it\s+sold|closed\s+already|off\s+the\s+market|off\s+market|took\s+it\s+off|withdrawn|no\s+longer\s+available|pulled\s+it)\b', clean_msg):
            fixer["status"] = "DEAD"
            fixer["current_node"] = "DEAD"
            reply = sanitize_sms_no_hyphens(
                "Appreciate the heads up ||| Feel free to ping me if another fixer comes across your desk."
            )
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": "DEAD",
                "reason": "Listing sold or off-market. Sent polite close and marked DEAD.",
            }

        # 2g. Back on Market (BOM) / Buyer Fell Through -> Goldmine question
        if re.search(r'\b(back\s+on\s+(?:the\s+)?market|fell\s+through|buyer\s+walked|buyer\s+backed\s+out|deal\s+fell\s+apart)\b', clean_msg):
            fixer["repair_notes"] = (fixer.get("repair_notes", "") + " | " + message).strip(" |")
            reply = sanitize_sms_no_hyphens(
                "Good to know ||| Did the last buyer fall through on financing or inspection?"
            )
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Back-on-market signal detected. Asked why prior buyer fell through.",
            }

        # 2h. Already Pending / Under Contract -> Backup offer pitch
        if re.search(r'\b(already\s+pending|under\s+contract|in\s+escrow|accepted\s+an\s+offer|pending\s+right\s+now)\b', clean_msg):
            fixer["status"] = "BACKUP_POSITIONED"
            reply = sanitize_sms_no_hyphens(
                "Got it, thanks for the heads up ||| If that buyer falls through, want us to stay in as a cash backup?"
            )
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": "BACKUP_POSITIONED",
                "reason": "Listing pending/under contract. Positioned as cash backup.",
            }

        # 2i. "Didn't get the email" -> Spam nudge + resend check
        if re.search(r"\b(didn'?t\s+get\s+(?:the\s+)?email|never\s+got\s+(?:the\s+)?email|no\s+email|haven'?t\s+seen\s+(?:the\s+)?email|not\s+in\s+my\s+inbox|resend\s+(?:the\s+)?email)\b", clean_msg):
            reply = sanitize_sms_no_hyphens(
                "Check spam for Johnathan Roberts (john@407flips.com) "
                "||| Still nothing? Confirm the best email and I'll resend it now."
            )
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Agent did not see offer email. Sent spam check + resend offer.",
            }

        # 2j. Basic Offer Terms (EMD / closing costs / close timeline / offer)
        if re.search(r'\b(who\s+pays\s+closing|closing\s+costs|how\s+much\s+emd|earnest\s+money|how\s+fast\s+can\s+you\s+close|earliest\s+you\s+can\s+close|what\s+contract|far/?bar|waive\s+financing)\b', clean_msg):
            reply = sanitize_sms_no_hyphens(
                "All cash, 1% EMD, 7 day inspection, 21 day close, we pay standard closing costs "
                "||| Want me to email the offer over?"
            )
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Answered basic Lauren offer terms (1% EMD, 7d, 21d, buyer pays closing).",
            }

        # 2k. Ambiguous / "Which property?" / "?"
        if clean_msg in ("?", "??", "what", "what?", "huh", "huh?", "offer?") or re.search(r'\b(which\s+property|which\s+house|which\s+one|which\s+listing|what\s+address)\b', clean_msg):
            next_q = "Besides what's in the photos, anything else I should know about?" if curr_node in ["OPENING_HOOK", "NEW", None, ""] else "Want me to email our offer over?"
            reply = sanitize_sms_no_hyphens(f"Sorry, texting about your {street} listing ||| {next_q}")
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Clarified subject street address on ambiguous reply.",
            }

        # 2l. "Let me talk to the seller / I'll get back to you" (when no repair details given)
        if not extract_disclosed_items(message) and re.search(r"\b(talk\s+to\s+(?:the\s+|my\s+)?seller|check\s+with\s+(?:the\s+|my\s+)?seller|present\s+it\s+to|i'?ll\s+get\s+back\s+to\s+you|let\s+you\s+know\s+what\s+(?:they|he|she)\s+say)\b", clean_msg):
            reply = sanitize_sms_no_hyphens(
                "Sounds good, appreciate you presenting it ||| I'll check back in a couple days if I don't hear from you."
            )
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Agent presenting to seller. Sent clean polite follow-up hold.",
            }

        # 2m. Liens / Code Violations or Probate (lightweight ack + keep flow moving without stalling)
        if not extract_disclosed_items(message) and re.search(r'\b(code\s+violation|open\s+permit|municipal\s+lien|tax\s+lien|liens?)\b', clean_msg):
            fixer["repair_notes"] = (fixer.get("repair_notes", "") + " | " + message).strip(" |")
            next_step = self._build_pencil_out_reply(fixer) if curr_node in ["FOLLOW_UP", "PENCIL_OUT"] else "How are the roof, AC, and major systems looking?"
            next_tail = next_step.split("|||")[-1].strip()
            reply = sanitize_sms_no_hyphens(f"Liens aren't a dealbreaker, title clears them at closing ||| {next_tail}")
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Logged lien/code violation note and kept conversation moving.",
            }

        if not extract_disclosed_items(message) and re.search(r'\b(probate|estate\s+sale|heirs?)\b', clean_msg):
            fixer["repair_notes"] = (fixer.get("repair_notes", "") + " | " + message).strip(" |")
            next_step = self._build_pencil_out_reply(fixer) if curr_node in ["FOLLOW_UP", "PENCIL_OUT"] else "How are the roof, AC, and major systems looking?"
            next_tail = next_step.split("|||")[-1].strip()
            reply = sanitize_sms_no_hyphens(f"Probate is no problem, we're flexible on closing ||| {next_tail}")
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": curr_node,
                "reason": "Logged probate note and kept conversation moving.",
            }

        # 3 & 4. Identity / Investor / Wholesaler / Representation Inquiry (bubble-split with |||, ALWAYS ends with a question)
        asked_identity = any(
            w in clean_msg
            for w in ["who is this", "who's this", "whos this", "who are you", "what company", "who is texting", "have we spoke", "have we talked"]
        )
        asked_wholesaler = bool(re.search(r'\b(wholesaler|wholesale|assign(?:ing|ment)?)\b', clean_msg))
        asked_buyer_type = asked_wholesaler or any(
            w in clean_msg
            for w in [
                "are you an agent", "are you a realtor", "are you licensed", "are you the buyer",
                "do you have an agent", "who is your agent", "are you represented", "is this an agent",
                "what brokerage", "investor",
            ]
        )
        if asked_identity or asked_buyer_type:
            # Always capture any repair info shared in the same message
            disclosed_in_msg = extract_disclosed_items(message)
            if disclosed_in_msg or len(clean_msg) > 40:
                fixer["repair_notes"] = (fixer.get("repair_notes", "") + " | " + message).strip(" |")
                has_contradiction, contradiction_details = check_underwriting_contradictions(fixer, message)
                fixer["underwriting_contradiction_flag"] = has_contradiction
                fixer["contradiction_details"] = contradiction_details

            if asked_wholesaler:
                intro = "Nope, we're buyers. Flip, partner, or assign depending on workload. Cash close, commission protected."
            elif asked_buyer_type:
                intro = "Nope, we're direct cash buyers and unrepresented, so you keep full commission."
            else:
                intro = f"It's Lauren with 407 Flips about your {street} listing."

            missing_majors = self._missing_five_majors(fixer, message)
            if curr_node in ["OPENING_HOOK", "NEW", None, ""]:
                if missing_majors and (disclosed_in_msg or len(missing_majors) < len(FIVE_MAJORS)):
                    followup = self._build_followup_reply(fixer, message)
                    fixer["current_node"] = "FOLLOW_UP"
                    fixer["status"] = "VETTING_REPAIRS"
                    next_node = "FOLLOW_UP"
                elif not missing_majors:
                    followup = self._build_pencil_out_reply(fixer, message)
                    fixer["current_node"] = "PENCIL_OUT"
                    fixer["status"] = "PENCIL_OUT"
                    next_node = "PENCIL_OUT"
                else:
                    followup = "Anything I should know about the property before I run my numbers?"
                    next_node = curr_node
                reply = f"{intro} ||| {followup}"
            elif curr_node in ["FOLLOW_UP", "PENCIL_OUT"]:
                followup = self._build_pencil_out_reply(fixer, message)
                fixer["current_node"] = "PENCIL_OUT"
                fixer["status"] = "PENCIL_OUT"
                next_node = "PENCIL_OUT"
                reply = f"{intro} ||| {followup}"
            else:
                reply = f"{intro} ||| Is a fast as is cash close something your seller would consider?"
                next_node = curr_node

            return {
                "action": "SUGGEST",
                "reply_text": sanitize_sms_no_hyphens(reply),
                "node": next_node,
                "reason": "Answered identity/wholesaler question in tight ||| bubbles with next 5-majors or close question.",
            }

        # 5. Soft-No Detection -> Auto-log 30-Day Follow-Up Task
        SOFT_NO_PATTERNS = [
            "keep you in mind", "keep you guys in mind", "keep your info", "keep in mind",
            "nothing right now", "not right now", "nothing at this time", "nothing at the moment",
            "not at this time", "not at the moment", "maybe in the future", "maybe later",
            "will keep an eye out", "ill let you know if something comes up", "will let you know",
            "will reach out if anything pops up", "don't have anything right now", "dont have anything right now",
        ]
        if any(p in clean_msg for p in SOFT_NO_PATTERNS):
            followup_date = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
            fixer["followup_task"] = {
                "type": "30_DAY_CHECKIN",
                "scheduled_date": followup_date,
                "status": "PENDING",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "note": "Agent replied with soft no. Auto-logged 30-day follow-up task.",
            }
            fixer["current_node"] = "30_DAY_FOLLOWUP"
            fixer["status"] = "30_DAY_FOLLOWUP"
            reply = (
                "Appreciate it, we'll check back in a few weeks "
                "||| Feel free to ping me if anything changes or another fixer pops up."
            )
            return {
                "action": "SUGGEST",
                "reply_text": sanitize_sms_no_hyphens(reply),
                "node": "30_DAY_FOLLOWUP",
                "reason": "Agent gave a soft no. Auto-logged 30-day follow-up task instead of closing thread.",
            }

        # 5b. "We'll Just Wait It Out" Pocket Reply -> Auto-log 30-Day Follow-Up Task
        if re.search(r"\b(wait\s+it\s+out|just\s+wait|hold\s+out|wait\s+for\s+a\s+retail|wait\s+for\s+higher|wait\s+for\s+more|in\s+no\s+rush|not\s+in\s+a\s+rush|no\s+hurry)\b", clean_msg):
            followup_date = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
            fixer["followup_task"] = {
                "type": "30_DAY_CHECKIN",
                "scheduled_date": followup_date,
                "status": "PENDING",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "note": "Seller wants to wait it out. Auto-logged 30-day follow-up task.",
            }
            fixer["current_node"] = "30_DAY_FOLLOWUP"
            fixer["status"] = "30_DAY_FOLLOWUP"
            reply = (
                "Completely understand. With prices softening and homes sitting longer right now, "
                "just keep my number if things shift."
            )
            return {
                "action": "SUGGEST",
                "reply_text": sanitize_sms_no_hyphens(reply),
                "node": "30_DAY_FOLLOWUP",
                "reason": "Seller wants to wait it out. Sent pocket reply and auto-logged 30-day follow-up.",
            }

        # 6. Pushback on the number — ONLY fire after an offer has been sent (or pure "no lowballs" with no repair details)
        LOWBALL_PUSHBACK_PATTERNS = [
            "lowball", "low ball", "low offer", "any lower", "not going lower", "going lower",
            "won't go lower", "wont go lower", "lower than list", "below list", "not taking low",
            "turned down", "tuned down", "too low", "no way", "seller won't", "seller wont",
            "anything under", "insulting", "firm on", "waste of time", "pass on",
            "cannot accept", "cant accept", "no low",
        ]
        offer_already_sent = (
            curr_node in ("OFFER_SENT", "FARBAR_SENT", "CONTRACT_SENT")
            or fixer.get("status") in ("OFFER_SENT", "FARBAR_SENT", "CONTRACT_SENT")
        )
        has_repair_intel = bool(extract_disclosed_items(message))
        if any(p in clean_msg for p in LOWBALL_PUSHBACK_PATTERNS) and (offer_already_sent or (not has_repair_intel and "lowball" in clean_msg)):
            reply = (
                "I get how it looks on paper, it's not a lowball. Once you pull repairs, 5% commissions, and 4% in closing and carry "
                "||| plus a 20% flip margin to hold it 6 to 9 months in a softer market, the math just puts us right here. No fluff in it. "
                "||| If they want retail they're better off fixing it up themselves. If they want a fast as is cash exit, we're ready to go."
            )
            return {
                "action": "SUGGEST",
                "reply_text": sanitize_sms_no_hyphens(reply),
                "node": curr_node,
                "reason": "Pushback on the number detected. Sent locked 3-bubble math + retail vs cash exit reply.",
            }

        # 7. "Just send your offer"
        JUST_SEND_OFFER_PATTERNS = [
            "just send your offer", "send your offer", "just send an offer", "send an offer",
            "send over an offer", "submit an offer", "make an offer", "just send the offer",
            "send the offer", "send over your offer", "put it in writing", "write it up",
        ]
        if any(p in clean_msg for p in JUST_SEND_OFFER_PATTERNS):
            agent_email = (fixer.get("agent_email") or "").strip()
            if agent_email:
                reply = f"Sounds good, I'll get it over today ||| Is {agent_email} still the best email?"
            else:
                reply = "Sounds good, I'll get it over today ||| What's the best email to send it to?"
            fixer["current_node"] = "PENCIL_OUT"
            fixer["status"] = "PENCIL_OUT"
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": "PENCIL_OUT",
                "reason": "Agent asked to just send the offer. Confirmed email address and moved to Pencil Out.",
            }

        # 8. Agent volunteers a lower comp number (ONLY if strictly lower than our current ARV AND explicitly about comps/ARV, never "turned down 230k offer")
        cand_amount = self._extract_dollar_amount(message)
        has_comp_word = bool(re.search(
            r'\b(comps?|arv|resale|worth|sell for|list for|fixed up|renovated|sold for|going for|market)\b',
            clean_msg,
        ))
        is_prior_offer_mention = bool(re.search(r'\b(turned down|rejected|offer|wants|asking)\b', clean_msg))
        if (
            cand_amount is not None
            and our_arv > 0
            and cand_amount < our_arv
            and has_comp_word
            and not is_prior_offer_mention
        ):
            note_entry = f"Agent volunteered lower comp: ${cand_amount:,.0f} ({message.strip()})"
            fixer["agent_volunteered_comp"] = cand_amount
            fixer["comp_notes"] = (fixer.get("comp_notes", "") + " | " + note_entry).strip(" |")
            fixer["repair_notes"] = (fixer.get("repair_notes", "") + " | " + note_entry).strip(" |")
            agent_email = (fixer.get("agent_email") or "").strip()
            email_q = f"Is {agent_email} still best?" if agent_email else "What's the best email?"
            reply = f"That helps, appreciate it ||| I'll plug that in and get my offer over. {email_q}"
            fixer["current_node"] = "PENCIL_OUT"
            fixer["status"] = "PENCIL_OUT"
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": "PENCIL_OUT",
                "reason": f"Agent volunteered lower comp (${cand_amount:,.0f} < ARV ${our_arv:,.0f}). Saved as note without modifying ARV/offer.",
            }

        # Record any condition details the agent shared and flag underwriting contradictions
        fixer["repair_notes"] = (fixer.get("repair_notes", "") + " | " + message).strip(" |")
        has_contradiction, contradiction_details = check_underwriting_contradictions(fixer, message)
        fixer["underwriting_contradiction_flag"] = has_contradiction
        fixer["contradiction_details"] = contradiction_details

        # 9. Step 1 (Opener) -> Step 2 (5 Majors Follow Up), skipping ONLY if all 5 majors are already covered
        if curr_node in ["OPENING_HOOK", "NEW", None, ""]:
            missing_majors = self._missing_five_majors(fixer, message)
            if not missing_majors:
                reply = self._build_pencil_out_reply(fixer, message)
                fixer["current_node"] = "PENCIL_OUT"
                fixer["status"] = "PENCIL_OUT"
                return {
                    "action": "SUGGEST",
                    "reply_text": reply,
                    "node": "PENCIL_OUT",
                    "contradiction_flag": has_contradiction,
                    "contradiction_details": contradiction_details,
                    "reason": "Step 2 skipped: All 5 majors (roof, AC, plumbing, electrical, foundation) already covered. Moved to Step 3 Pencil Out.",
                }

            reply = self._build_followup_reply(fixer, message)
            fixer["current_node"] = "FOLLOW_UP"
            fixer["status"] = "VETTING_REPAIRS"
            return {
                "action": "SUGGEST",
                "reply_text": reply,
                "node": "FOLLOW_UP",
                "contradiction_flag": has_contradiction,
                "contradiction_details": contradiction_details,
                "reason": f"Step 2 Follow Up: Asked once about missing majors ({', '.join(missing_majors)}).",
            }

        # 10. Step 2 (Follow Up) -> Step 3 (Pencil Out & confirm email)
        reply = self._build_pencil_out_reply(fixer, message)
        fixer["current_node"] = "PENCIL_OUT"
        fixer["status"] = "PENCIL_OUT"
        return {
            "action": "SUGGEST",
            "reply_text": reply,
            "node": "PENCIL_OUT",
            "contradiction_flag": has_contradiction,
            "contradiction_details": contradiction_details,
            "reason": "Step 3 Pencil Out: Confirming agent email before sending LOI + comp report."
            + (" [⚠️ Contradiction flagged: review repairs before sending]" if has_contradiction else ""),
        }

    def _extract_dollar_amount(self, text: str) -> Optional[float]:
        """
        Extracts a dollar amount or range from agent text.
        Handles ranges like '350-355k' or '350k to 355k' (returns the conservative low bound 350000.0),
        short k notation like '87.5k' or '$260k', and full dollar numbers like '350,000'.
        """
        clean = text.lower().replace(",", "")
        # Range with trailing k: e.g. '350-355k', '350 to 355k', '$350k - $355k'
        range_k = re.search(r'\$?(\d+(?:\.\d+)?)\s*k?\s*(?:-|–|—|to)\s*\$?(\d+(?:\.\d+)?)\s*k\b', clean)
        if range_k:
            low_val = float(range_k.group(1))
            high_val = float(range_k.group(2))
            chosen = min(low_val, high_val)
            return chosen * 1000.0
        # Single k value: e.g. '350k', '87.5k', '$260k'
        k_m = re.search(r'\$?(\d+(?:\.\d+)?)\s*k\b', clean)
        if k_m:
            return float(k_m.group(1)) * 1000.0
        # Full numeric value >= 5000: e.g. '$350000' or '260000'
        n_m = re.search(r'\$?(\d{4,8})\b', clean)
        if n_m:
            val = float(n_m.group(1))
            if val >= 5000:
                return val
        return None


lauren_engine = LaurenEngine()
