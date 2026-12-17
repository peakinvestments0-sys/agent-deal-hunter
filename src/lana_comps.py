"""
Local Sold Vacant Land Comp Fetcher & Underwriting for Lana's Desk.

Finds sold vacant residential lots around a subject infill lot
(same ZIP and nearby streets, last 12 months, <= 0.50 acre, similar lot size),
checks for neighboring houses (true infill check), selects the best 3 sold land
comps, takes their median sale price as the local lot market value, and computes:
  - max_payable = round(land_comp_value * 0.75, -2)
  - offer_price = min(round(list_price * 0.60, -2), round(land_comp_value * 0.65, -2))

If fewer than 3 qualifying local sold vacant land comps are found, flags the lot
as "no comps, probably no buyers" and places it on hold (never falls back to a
county-wide median).
"""

from __future__ import annotations

import json
import math
import re
import statistics
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from curl_cffi import requests

IMPERSONATE = "chrome124"
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

MIN_REQUIRED_COMPS = 3
MAX_SOLD_AGE_DAYS = 370  # ~12 months with slight calendar buffer
MIN_VALID_LAND_PRICE = 30_000
MIN_LAND_SQFT = 4_000
MAX_LAND_SQFT = 21_780  # 0.50 acre max
MAX_NEARBY_RADIUS_MILES = 1.5
MAX_SAME_ZIP_RADIUS_MILES = 3.0
MIN_NEIGHBOR_HOUSES = 2
NEIGHBOR_CHECK_RADIUS_METERS = 150  # ~492 ft

LAND_COMP_EXCLUSION_KEYWORDS = (
    "commercial",
    "industrial",
    "triangular",
    "triangle",
    "pie-shaped",
    "pie shaped",
    "irregular",
    "flag lot",
    "wedge",
    "narrow strip",
    "retention",
    "drainage",
    "unbuildable",
    "non buildable",
    "cannot build",
    "wetlands throughout",
    "wetlands entire",
    "landlocked",
    "floodway",
    "conservation easement",
)


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in miles between two (lat, lon) points."""
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 2)


def build_lot_full_address(lot: Dict[str, Any]) -> str:
    """Build a geocodable full address string from a Lana lot record."""
    street = str(lot.get("address") or "").strip()
    city = str(lot.get("city") or "").strip()
    zipcode = str(lot.get("zip") or "").strip()
    if not street:
        return ""
    lower = street.lower()
    parts = [street]
    if city and city.lower() not in lower:
        parts.append(city)
    if zipcode and zipcode not in street:
        parts.append(f"FL {zipcode}")
    elif " fl" not in lower and ", fl" not in lower:
        parts.append("FL")
    return ", ".join(parts)


def extract_zip_code(lot: Dict[str, Any]) -> str:
    """Extract 5-digit ZIP code from lot record or its address/redfin_url."""
    raw_zip = str(lot.get("zip") or "").strip()
    m = re.search(r"\b(\d{5})\b", raw_zip)
    if m:
        return m.group(1)
    for field in ("address", "redfin_url", "remarks"):
        val = str(lot.get(field) or "")
        m = re.search(r"\b(3\d{4})\b", val)
        if m:
            return m.group(1)
    return ""


def extract_subject_lot_sqft(lot: Dict[str, Any]) -> Optional[float]:
    """Return subject lot area in square feet if known."""
    sqft = float(lot.get("lot_sqft") or 0.0)
    if sqft > 0:
        return sqft
    acres = float(lot.get("lot_acres") or 0.0)
    if acres > 0:
        return round(acres * 43560.0, 1)
    return None


def _normalize_street_core(address: str) -> str:
    """Extract normalized street name without house number or suffix for same-street matching."""
    first = (address or "").split(",")[0].strip().lower()
    first = re.sub(r"^\d+\s+", "", first)
    tokens = [
        t for t in re.split(r"[\s\-\.]+", first)
        if t and t not in {
            "n", "s", "e", "w", "ne", "nw", "se", "sw",
            "north", "south", "east", "west",
            "st", "street", "ave", "avenue", "rd", "road", "dr", "drive",
            "ln", "lane", "ct", "court", "blvd", "boulevard", "way", "pl",
            "place", "cir", "circle", "ter", "terrace", "trl", "trail", "pkwy",
        }
    ]
    return " ".join(tokens)


def geocode_lot(lot: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    """Geocode a lot using existing coords, US Census Geocoder, or Nominatim fallback."""
    if lot.get("lat") is not None and lot.get("lng") is not None:
        try:
            return float(lot["lat"]), float(lot["lng"])
        except (TypeError, ValueError):
            pass

    full_address = build_lot_full_address(lot)
    if not full_address:
        return None, None

    # 1. US Census Geocoder
    try:
        c_url = (
            "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?"
            + urllib.parse.urlencode({
                "address": full_address,
                "benchmark": "Public_AR_Current",
                "format": "json",
            })
        )
        r = requests.get(c_url, timeout=10)
        if r.status_code == 200:
            matches = (r.json().get("result") or {}).get("addressMatches") or []
            if matches:
                coords = matches[0].get("coordinates") or {}
                if coords.get("y") is not None and coords.get("x") is not None:
                    return float(coords["y"]), float(coords["x"])
    except Exception:
        pass

    # 2. OpenStreetMap Nominatim fallback
    try:
        n_url = (
            "https://nominatim.openstreetmap.org/search?"
            + urllib.parse.urlencode({"q": full_address, "format": "json", "limit": 1})
        )
        r = requests.get(n_url, headers={"User-Agent": "AgentDealHunter-LanaComps/1.0"}, timeout=8)
        if r.status_code == 200:
            results = r.json()
            if results:
                return float(results[0]["lat"]), float(results[0]["lon"])
    except Exception:
        pass

    return None, None


def _extract_homes_from_redfin_html(html: str) -> List[Dict[str, Any]]:
    """Extract GIS listing payloads embedded in Redfin's server-rendered React state."""
    prefix = "root.__reactServerState.InitialContext = "
    idx = html.find(prefix)
    if idx == -1:
        return []
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[idx + len(prefix):])
    except Exception:
        return []

    cache = obj.get("ReactServerAgent.cache", {}).get("dataCache", {})
    homes: List[Dict[str, Any]] = []
    for ck, cv in cache.items():
        if "gis?" in ck and "aggregates" not in ck and "filter-defaults" not in ck:
            body = (cv.get("res") or {}).get("text", "")
            if body.startswith("{}&&"):
                body = body[4:]
            try:
                payload_homes = json.loads(body).get("payload", {}).get("homes", [])
                if isinstance(payload_homes, list):
                    homes.extend(payload_homes)
            except Exception:
                continue
    return homes


def fetch_redfin_zip_sold_land(zip_code: str) -> List[Dict[str, Any]]:
    """Fetch sold vacant land in a ZIP code from the last 12 months via Redfin."""
    if not zip_code:
        return []
    url = f"https://www.redfin.com/zipcode/{zip_code}/filter/property-type=land,include=sold-1yr"
    html_text = ""
    try:
        r = requests.get(url, impersonate=IMPERSONATE, headers=DEFAULT_HEADERS, timeout=15)
        if r.status_code == 200:
            html_text = r.text
    except Exception:
        pass

    if not html_text:
        # Playwright fallback if Redfin returned 202 WAF challenge
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
                try:
                    ctx = browser.new_context(user_agent=DEFAULT_HEADERS["User-Agent"])
                    page = ctx.new_page()
                    page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                    page.goto(url, wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(1500)
                    html_text = page.content()
                finally:
                    browser.close()
        except Exception:
            return []

    return _extract_homes_from_redfin_html(html_text)


def fetch_redfin_gis_sold_land(
    lat: float,
    lng: float,
    radius_miles: float = MAX_NEARBY_RADIUS_MILES,
    max_homes: int = 100,
    sold_within_days: int = 365,
) -> List[Dict[str, Any]]:
    """Fetch sold vacant land within radius_miles of (lat, lng) over the last 12 months."""
    delta_lat = radius_miles * 0.015
    delta_lng = radius_miles * 0.017
    poly = (
        f"{lng - delta_lng} {lat + delta_lat},"
        f"{lng + delta_lng} {lat + delta_lat},"
        f"{lng + delta_lng} {lat - delta_lat},"
        f"{lng - delta_lng} {lat - delta_lat},"
        f"{lng - delta_lng} {lat + delta_lat}"
    )
    params = {
        "al": "1",
        "market": "florida",
        "num_homes": str(max_homes),
        "ord": "redfin-recommended-asc",
        "page_number": "1",
        "poly": poly,
        "sf": "1,2,3,5,6,7",
        "status": "9",       # sold
        "uipt": "5",         # vacant land
        "v": "8",
        "sold_within_days": str(sold_within_days),
    }
    url = "https://www.redfin.com/stingray/api/gis?" + urllib.parse.urlencode(params)
    try:
        r = requests.get(url, impersonate=IMPERSONATE, headers=DEFAULT_HEADERS, timeout=15)
        if r.status_code == 200:
            content = r.text
            if content.startswith("{}&&"):
                content = content[4:]
            data = json.loads(content)
            homes = data.get("payload", {}).get("homes", [])
            if isinstance(homes, list):
                return homes
    except Exception:
        pass
    return []


def check_neighboring_houses(
    lat: Optional[float],
    lng: Optional[float],
    radius_meters: int = NEIGHBOR_CHECK_RADIUS_METERS,
) -> Dict[str, Any]:
    """Check whether existing neighboring houses sit within radius_meters (~500 ft) via OSM Overpass.

    Best-effort: returns neighbor_houses_count=None if Overpass is unreachable or coords missing,
    so transient network errors never falsely hold a valid infill lot.
    """
    if lat is None or lng is None:
        return {"neighbor_houses_count": None, "has_neighbors": None, "source": "no_coords"}

    query = (
        f'[out:json][timeout:6];'
        f'(way["building"](around:{int(radius_meters)},{lat:.6f},{lng:.6f}););'
        f'out count;'
    )
    try:
        r = requests.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            headers={"User-Agent": "AgentDealHunter-LanaComps/1.0"},
            timeout=8,
        )
        if r.status_code == 200:
            elements = r.json().get("elements") or []
            if elements:
                tags = elements[0].get("tags") or {}
                total = int(tags.get("total") or tags.get("ways") or 0)
                return {
                    "neighbor_houses_count": total,
                    "has_neighbors": total >= MIN_NEIGHBOR_HOUSES,
                    "source": "osm_overpass",
                }
    except Exception:
        pass
    return {"neighbor_houses_count": None, "has_neighbors": None, "source": "unavailable"}


def _unwrap(val: Any) -> Any:
    return val.get("value") if isinstance(val, dict) else val


def normalize_sold_land_comp(
    raw: Dict[str, Any],
    subject_lat: Optional[float],
    subject_lng: Optional[float],
    subject_zip: str,
    subject_street_core: str,
    subject_lot_sqft: Optional[float] = None,
    now_utc: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """
    Parse a raw Redfin payload into a normalized sold vacant residential land comp dict.
    Returns None if the record is not a qualifying sold vacant lot (<= 0.50 acre, last 12 months).
    """
    now_utc = now_utc or datetime.now(timezone.utc)

    # 1. Must be Vacant Land (Redfin uiPropertyType == 5), never a house
    uipt = raw.get("uiPropertyType")
    if uipt is not None and int(uipt) != 5:
        return None
    prop_type = str(raw.get("property_type") or "").strip().lower()
    if prop_type and prop_type not in ("land", "vacant land", "lot", "residential land"):
        return None
    # Reject records with living square footage (improved houses)
    living_sqft_raw = _unwrap(raw.get("sqFt") or raw.get("sqft"))
    try:
        if living_sqft_raw is not None and float(living_sqft_raw) > 0:
            return None
    except (TypeError, ValueError):
        pass

    # 2. Must be Closed / Sold (ignore active listings)
    mls_status = str(raw.get("mlsStatus") or raw.get("status") or "").strip().lower()
    if mls_status in ("active", "pending", "contingent", "coming soon"):
        return None

    # 3. Sold Price floor ($30,000 minimum to exclude quitclaims/slivers)
    price_raw = _unwrap(raw.get("price") or raw.get("sale_price"))
    try:
        price = int(round(float(price_raw or 0)))
    except (TypeError, ValueError):
        return None
    if price < MIN_VALID_LAND_PRICE:
        return None

    # 4. Lot Size check (4,000 sqft to 0.50 acre / 21,780 sqft, plus 0.5x-2.0x parity when subject size known)
    lot_sqft_raw = _unwrap(raw.get("lotSize") or raw.get("lot_sqft"))
    lot_sqft: Optional[int] = None
    if lot_sqft_raw is not None and lot_sqft_raw != "":
        try:
            val = int(round(float(lot_sqft_raw)))
            if val > 0:
                lot_sqft = val
        except (TypeError, ValueError):
            lot_sqft = None
    elif raw.get("lot_acres"):
        try:
            ac = float(raw["lot_acres"])
            if ac > 0:
                lot_sqft = int(round(ac * 43560.0))
        except (TypeError, ValueError):
            lot_sqft = None

    if lot_sqft is not None:
        if lot_sqft < MIN_LAND_SQFT or lot_sqft > MAX_LAND_SQFT:
            return None
        if subject_lot_sqft and subject_lot_sqft >= MIN_LAND_SQFT:
            lo = max(MIN_LAND_SQFT, subject_lot_sqft * 0.5)
            hi = min(MAX_LAND_SQFT, subject_lot_sqft * 2.0)
            if lot_sqft < lo or lot_sqft > hi:
                return None

    # 5. Exclude commercial / irregular / triangular / unbuildable remarks
    remarks = str(raw.get("listingRemarks") or raw.get("remarks") or "").lower()
    if remarks and any(kw in remarks for kw in LAND_COMP_EXCLUSION_KEYWORDS):
        return None

    # 6. Address & ZIP
    street = str(_unwrap(raw.get("streetLine") or raw.get("address")) or "").strip()
    if not street:
        return None
    comp_zip = str(raw.get("zip") or raw.get("postalCode") or "").strip()
    if isinstance(raw.get("postalCode"), dict):
        comp_zip = str(raw["postalCode"].get("value") or "").strip()
    city = str(raw.get("city") or "").strip()

    # 7. Sold Date check (last 12 months)
    sold_raw = raw.get("soldDate") or raw.get("sold_date") or (raw.get("lastSaleData") or {}).get("lastSoldDate")
    sold_dt: Optional[datetime] = None
    sold_date_str = ""
    if isinstance(sold_raw, (int, float)) and sold_raw > 1_000_000_000:
        sold_dt = datetime.fromtimestamp(sold_raw / 1000.0, tz=timezone.utc)
        sold_date_str = sold_dt.strftime("%Y-%m-%d")
    elif isinstance(sold_raw, str) and sold_raw.strip():
        sold_date_str = sold_raw.strip()[:10]
        try:
            sold_dt = datetime.strptime(sold_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            sold_dt = None

    if sold_dt is None:
        return None
    age_days = (now_utc - sold_dt).days
    if age_days > MAX_SOLD_AGE_DAYS:
        return None
    days_ago = max(0, age_days)

    # 8. Coordinates & Distance
    lat_long = _unwrap(raw.get("latLong")) or {}
    comp_lat = lat_long.get("latitude") if isinstance(lat_long, dict) else raw.get("latitude")
    comp_lng = lat_long.get("longitude") if isinstance(lat_long, dict) else raw.get("longitude")

    dist_miles: Optional[float] = None
    if comp_lat is not None and comp_lng is not None and subject_lat is not None and subject_lng is not None:
        try:
            dist_miles = haversine_miles(subject_lat, subject_lng, float(comp_lat), float(comp_lng))
        except (TypeError, ValueError):
            dist_miles = None
    elif raw.get("distance_miles") is not None:
        try:
            dist_miles = round(float(raw["distance_miles"]), 2)
        except (TypeError, ValueError):
            dist_miles = None

    same_zip = bool(subject_zip and comp_zip and comp_zip == subject_zip)
    if dist_miles is not None:
        if same_zip and dist_miles > MAX_SAME_ZIP_RADIUS_MILES:
            return None
        if not same_zip and dist_miles > MAX_NEARBY_RADIUS_MILES:
            return None
    elif not same_zip:
        return None

    comp_street_core = _normalize_street_core(street)
    same_street = bool(subject_street_core and comp_street_core and subject_street_core == comp_street_core)

    raw_url = str(raw.get("url") or "").strip()
    if raw_url.startswith("/"):
        full_url = f"https://www.redfin.com{raw_url}"
    else:
        full_url = raw_url

    lot_acres = round(lot_sqft / 43560.0, 2) if lot_sqft else None
    price_per_lot_sqft = round(price / lot_sqft, 2) if lot_sqft and lot_sqft > 0 else None

    return {
        "address": street,
        "city": city,
        "zip": comp_zip,
        "price": price,
        "lot_sqft": lot_sqft,
        "lot_acres": lot_acres,
        "price_per_lot_sqft": price_per_lot_sqft,
        "sold_date": sold_date_str,
        "days_ago": days_ago,
        "distance_miles": dist_miles,
        "same_zip": same_zip,
        "same_street": same_street,
        "url": full_url,
    }


def select_best_land_comps(
    candidates: List[Dict[str, Any]],
    subject_lot_sqft: Optional[float] = None,
    top_n: int = 3,
) -> List[Dict[str, Any]]:
    """
    Rank qualifying local sold vacant land comps and return the best `top_n`.
    Prioritizes:
      1. Same ZIP
      2. Closest distance to the lot (same street gets a small bonus)
      3. Closest lot size to subject_lot_sqft
      4. Most recent sale date
    """
    seen: Dict[str, Dict[str, Any]] = {}
    for c in candidates:
        key = (c.get("address") or "").strip().lower()
        if not key:
            continue
        if key not in seen or (c.get("days_ago", 999) < seen[key].get("days_ago", 999)):
            seen[key] = c

    deduped = list(seen.values())
    ref_sqft = float(subject_lot_sqft or 7500.0)

    def rank_key(c: Dict[str, Any]) -> Tuple[Any, ...]:
        dist = c.get("distance_miles")
        effective_dist = (dist - 0.05 if c.get("same_street") else dist) if dist is not None else 50.0
        size_diff = abs(float(c.get("lot_sqft") or ref_sqft) - ref_sqft)
        return (
            0 if c.get("same_zip") else 1,
            round(effective_dist, 2),
            round(size_diff, -2),
            int(c.get("days_ago") or 365),
        )

    deduped.sort(key=rank_key)
    selected = []
    for idx, comp in enumerate(deduped[:top_n], start=1):
        entry = dict(comp)
        entry["role"] = f"Comp {idx}"
        selected.append(entry)
    return selected


def fetch_local_land_comps(
    lot: Dict[str, Any],
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Fetch and rank local sold vacant residential land comps around a lot
    (same ZIP & nearby streets, last 12 months, <= 0.50 acre) and check neighboring houses.
    """
    now_utc = now_utc or datetime.now(timezone.utc)
    subject_zip = extract_zip_code(lot)
    subject_street_core = _normalize_street_core(str(lot.get("address") or ""))
    subject_lot_sqft = extract_subject_lot_sqft(lot)
    subject_lat, subject_lng = geocode_lot(lot)

    raw_records: List[Dict[str, Any]] = []
    sources_queried: List[str] = []

    if subject_zip:
        sources_queried.append(f"redfin_zip_land:{subject_zip}")
        raw_records.extend(fetch_redfin_zip_sold_land(subject_zip))

    candidates: List[Dict[str, Any]] = []
    for rh in raw_records:
        comp = normalize_sold_land_comp(
            rh,
            subject_lat=subject_lat,
            subject_lng=subject_lng,
            subject_zip=subject_zip,
            subject_street_core=subject_street_core,
            subject_lot_sqft=subject_lot_sqft,
            now_utc=now_utc,
        )
        if comp:
            candidates.append(comp)

    # Supplement with nearby GIS sold vacant land query if ZIP returned fewer than 3 qualifying lots
    if len(candidates) < MIN_REQUIRED_COMPS and subject_lat is not None and subject_lng is not None:
        sources_queried.append("redfin_gis_land_nearby")
        gis_records = fetch_redfin_gis_sold_land(
            subject_lat,
            subject_lng,
            radius_miles=MAX_NEARBY_RADIUS_MILES,
            max_homes=100,
            sold_within_days=365,
        )
        for rh in gis_records:
            comp = normalize_sold_land_comp(
                rh,
                subject_lat=subject_lat,
                subject_lng=subject_lng,
                subject_zip=subject_zip,
                subject_street_core=subject_street_core,
                subject_lot_sqft=subject_lot_sqft,
                now_utc=now_utc,
            )
            if comp:
                candidates.append(comp)

    best_comps = select_best_land_comps(
        candidates,
        subject_lot_sqft=subject_lot_sqft,
        top_n=MIN_REQUIRED_COMPS,
    )
    neighbor_info = check_neighboring_houses(subject_lat, subject_lng)

    return {
        "subject_address": build_lot_full_address(lot),
        "subject_zip": subject_zip,
        "subject_lat": subject_lat,
        "subject_lng": subject_lng,
        "subject_lot_sqft": subject_lot_sqft,
        "sources_queried": sources_queried,
        "total_land_comps_found": len(candidates),
        "best_comps": best_comps,
        "neighbor_houses_count": neighbor_info.get("neighbor_houses_count"),
        "has_neighbors": neighbor_info.get("has_neighbors"),
        "neighbor_check_source": neighbor_info.get("source"),
    }


def underwrite_lot_from_land_comps(
    lot: Dict[str, Any],
    comps_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Underwrite a Lana infill lot purely from local sold vacant residential land comps:
      - land_comp_value = median(price of top 3 sold vacant land comps)
      - max_payable = round(land_comp_value * 0.75, -2)
      - offer_price = min(round(list_price * 0.60, -2), round(land_comp_value * 0.65, -2))
      - If < 3 comps: HOLD_NO_COMPS (never falls back to a county median).
      - If OSM confirms < 2 neighboring houses within ~500 ft: flags no_neighbors_flag and holds.
    """
    list_price = float(lot.get("list_price") or lot.get("price") or 0.0)
    if list_price <= 0:
        raise ValueError("Lot list_price must be greater than zero")

    best_comps: List[Dict[str, Any]] = list(comps_payload.get("best_comps") or [])
    total_found = int(
        comps_payload.get("total_land_comps_found")
        or comps_payload.get("total_newbuild_comps_found")
        or len(best_comps)
    )
    subject_zip = comps_payload.get("subject_zip") or extract_zip_code(lot)
    neighbor_count = comps_payload.get("neighbor_houses_count")
    has_neighbors = comps_payload.get("has_neighbors")
    no_neighbors_flag = (neighbor_count is not None and int(neighbor_count) < MIN_NEIGHBOR_HOUSES)
    updated_at = time.strftime("%Y-%m-%d %H:%M:%S")

    fallback_offer = round(list_price * 0.60, -2)
    required_min_spread = min(40000.0, list_price * 0.35) if list_price < 100000 else 40000.0

    # Fewer than 3 sold vacant land comps -> flag & hold, NEVER use county median
    if len(best_comps) < MIN_REQUIRED_COMPS:
        spread_dollars = round(list_price - fallback_offer, 2)
        passes_spread_gate = spread_dollars >= required_min_spread
        discount_pct = round((1.0 - (fallback_offer / list_price)) * 100.0, 1) if list_price > 0 else 40.0
        hold_reason = (
            f"No comps — probably no buyers (found {len(best_comps)} of {MIN_REQUIRED_COMPS} required "
            f"sold vacant lots <= 0.50 ac in ZIP {subject_zip or 'area'} / nearby streets over the last 12 months). "
            f"Hold lot; county median not used."
        )
        underwriting = {
            "list_price": round(list_price, 2),
            "target_offer": round(fallback_offer, 2),
            "offer_price": round(fallback_offer, 2),
            "discount_pct": discount_pct,
            "pricing_rule": "HOLD_NO_COMPS",
            "land_comp_value": 0.0,
            "finished_newbuild_value": 0.0,
            "comp_source": "NO_COMPS_HOLD",
            "comp_source_label": f"No Land Comps ({len(best_comps)} found — Hold Lot)",
            "max_payable": 0.0,
            "variance": round(0.0 - fallback_offer, 2),
            "spread_dollars": spread_dollars,
            "passes_spread_gate": passes_spread_gate,
            "spread_deficit": round(fallback_offer, 2),
            "can_send_loi": False,
            "passes_send_rule": False,
            "no_comps_flag": True,
            "no_neighbors_flag": no_neighbors_flag,
            "neighbor_houses_count": neighbor_count,
            "has_neighbors": has_neighbors,
            "hold_reason": hold_reason,
            "comps": best_comps,
            "comps_count": len(best_comps),
            "total_land_comps_found": total_found,
            "total_newbuild_comps_found": total_found,
            "comps_updated_at": updated_at,
            "math_explanation": hold_reason,
        }
        return {
            "underwriting": underwriting,
            "no_comps_hold": True,
            "hold_reason": hold_reason,
            "subject_lat": comps_payload.get("subject_lat"),
            "subject_lng": comps_payload.get("subject_lng"),
            "comps": best_comps,
            "total_land_comps_found": total_found,
            "neighbor_houses_count": neighbor_count,
            "has_neighbors": has_neighbors,
            "updated_at": updated_at,
        }

    # >= 3 sold vacant land comps -> median sets local lot market value
    top_comps = best_comps[:MIN_REQUIRED_COMPS]
    prices = [float(c["price"]) for c in top_comps]
    land_comp_value = round(float(statistics.median(prices)), 2)

    max_payable = round(land_comp_value * 0.75, -2)
    offer_60_list = round(list_price * 0.60, -2)
    offer_65_comp = round(land_comp_value * 0.65, -2)
    offer_price = float(min(offer_60_list, offer_65_comp))
    if offer_price < 10000.0:
        offer_price = 10000.0

    discount_pct = round((1.0 - (offer_price / list_price)) * 100.0, 1) if list_price > 0 else 40.0
    spread_dollars = round(list_price - offer_price, 2)
    passes_spread_gate = spread_dollars >= required_min_spread

    passes_send_rule = (offer_price <= max_payable) and passes_spread_gate and (not no_neighbors_flag)
    can_send_loi = passes_send_rule
    variance = round(max_payable - offer_price, 2)
    spread_deficit = round(max(0.0, offer_price - max_payable), 2)

    hold_reason = None
    if no_neighbors_flag:
        hold_reason = (
            f"Hold lot — only {neighbor_count} neighboring house(s) detected within ~500 ft "
            f"(requires >= {MIN_NEIGHBOR_HOUSES} for true infill)."
        )

    neighbor_note = (
        f" Neighbors within ~500 ft: {neighbor_count}."
        if neighbor_count is not None
        else ""
    )
    pass_label = (
        "PASSES"
        if passes_send_rule
        else ("HOLD — FEW NEIGHBORS" if no_neighbors_flag else "DOES NOT PASS SPREAD/MAX GATE")
    )
    math_explanation = (
        f"Median of {len(top_comps)} sold vacant lots: ${land_comp_value:,.0f}. "
        f"Max Payable (75%): ${max_payable:,.0f}. "
        f"Opening Offer (min of 60% list ${offer_60_list:,.0f}, 65% comp ${offer_65_comp:,.0f}): "
        f"${offer_price:,.0f} ({pass_label}).{neighbor_note}"
    )

    comp_source_label = (
        f"Median of {len(top_comps)} Sold Vacant Lots (ZIP {subject_zip}, Last 12 Mo)"
        if subject_zip
        else f"Median of {len(top_comps)} Nearby Sold Vacant Lots (Last 12 Mo)"
    )

    underwriting = {
        "list_price": round(list_price, 2),
        "target_offer": round(offer_price, 2),
        "offer_price": round(offer_price, 2),
        "discount_pct": discount_pct,
        "pricing_rule": "HOLD_NO_NEIGHBORS" if no_neighbors_flag else "LOCAL_LAND_COMPS",
        "land_comp_value": land_comp_value,
        "finished_newbuild_value": land_comp_value,
        "comp_source": "LOCAL_LAND_COMPS",
        "comp_source_label": comp_source_label,
        "max_payable": max_payable,
        "variance": variance,
        "spread_dollars": spread_dollars,
        "passes_spread_gate": passes_spread_gate,
        "spread_deficit": spread_deficit,
        "can_send_loi": can_send_loi,
        "passes_send_rule": passes_send_rule,
        "no_comps_flag": False,
        "no_neighbors_flag": no_neighbors_flag,
        "neighbor_houses_count": neighbor_count,
        "has_neighbors": has_neighbors,
        "hold_reason": hold_reason,
        "comps": top_comps,
        "comps_count": len(top_comps),
        "total_land_comps_found": total_found,
        "total_newbuild_comps_found": total_found,
        "comps_updated_at": updated_at,
        "math_explanation": math_explanation,
    }

    return {
        "underwriting": underwriting,
        "no_comps_hold": no_neighbors_flag,
        "hold_reason": hold_reason,
        "subject_lat": comps_payload.get("subject_lat"),
        "subject_lng": comps_payload.get("subject_lng"),
        "comps": top_comps,
        "total_land_comps_found": total_found,
        "neighbor_houses_count": neighbor_count,
        "has_neighbors": has_neighbors,
        "updated_at": updated_at,
    }


def run_lot_comps_underwriting(lot: Dict[str, Any]) -> Dict[str, Any]:
    """End-to-end Get Comps runner for a single Lana lot record."""
    comps_payload = fetch_local_land_comps(lot)
    return underwrite_lot_from_land_comps(lot, comps_payload)


# Backwards-compatible aliases
normalize_sold_newbuild_comp = normalize_sold_land_comp
select_best_newbuild_comps = select_best_land_comps
fetch_local_newbuild_comps = fetch_local_land_comps
underwrite_lot_from_newbuild_comps = underwrite_lot_from_land_comps
