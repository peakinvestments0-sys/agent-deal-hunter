import json
import re
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

CENSUS_GEOCODER_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
NOMINATIM_GEOCODER_URL = "https://nominatim.openstreetmap.org/search"
FDOR_CADASTRAL_QUERY_URL = (
    "https://services9.arcgis.com/Gh9awoU677aKree0/arcgis/rest/services/"
    "Florida_Statewide_Cadastral/FeatureServer/0/query"
)
FDOR_OUT_FIELDS = "PARCELNO,PARCEL_ID,OWN_NAME,S_LEGAL,CO_NO,PHY_ADDR1,PHY_CITY,PHY_ZIPCD"
USER_AGENT = "AgentDealHunter/1.0 (FL Parcel Lookup)"

# Official FDOR 2-digit county codes (11-77, all 67 Florida counties)
FDOR_COUNTY_MAP: Dict[int, str] = {
    11: "Alachua",
    12: "Baker",
    13: "Bay",
    14: "Bradford",
    15: "Brevard",
    16: "Broward",
    17: "Calhoun",
    18: "Charlotte",
    19: "Citrus",
    20: "Clay",
    21: "Collier",
    22: "Columbia",
    23: "Miami-Dade",
    24: "DeSoto",
    25: "Dixie",
    26: "Duval",
    27: "Escambia",
    28: "Flagler",
    29: "Franklin",
    30: "Gadsden",
    31: "Gilchrist",
    32: "Glades",
    33: "Gulf",
    34: "Hamilton",
    35: "Hardee",
    36: "Hendry",
    37: "Hernando",
    38: "Highlands",
    39: "Hillsborough",
    40: "Holmes",
    41: "Indian River",
    42: "Jackson",
    43: "Jefferson",
    44: "Lafayette",
    45: "Lake",
    46: "Lee",
    47: "Leon",
    48: "Levy",
    49: "Liberty",
    50: "Madison",
    51: "Manatee",
    52: "Marion",
    53: "Martin",
    54: "Monroe",
    55: "Nassau",
    56: "Okaloosa",
    57: "Okeechobee",
    58: "Orange",
    59: "Osceola",
    60: "Palm Beach",
    61: "Pasco",
    62: "Pinellas",
    63: "Polk",
    64: "Putnam",
    65: "St. Johns",
    66: "St. Lucie",
    67: "Santa Rosa",
    68: "Sarasota",
    69: "Seminole",
    70: "Sumter",
    71: "Suwannee",
    72: "Taylor",
    73: "Union",
    74: "Volusia",
    75: "Wakulla",
    76: "Walton",
    77: "Washington",
}


def _http_get_json(url: str, params: Dict[str, Any], timeout: int = 12) -> Any:
    full_url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(full_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _leading_street_number(addr: str) -> str:
    """Extract the leading numeric street number (e.g. '400' from '400 S Orange Ave')."""
    if not addr:
        return ""
    m = re.match(r"^\s*(\d+)", str(addr))
    return m.group(1).lstrip("0") or "0" if m else ""


def _street_tokens(addr: str) -> set:
    """Extract normalized alphanumeric street words (excluding street number and common suffixes)."""
    stop = {
        "N", "S", "E", "W", "NE", "NW", "SE", "SW",
        "ST", "STREET", "AVE", "AVENUE", "RD", "ROAD", "DR", "DRIVE",
        "LN", "LANE", "CT", "COURT", "BLVD", "BOULEVARD", "CIR", "CIRCLE",
        "PL", "PLACE", "WAY", "TRL", "TRAIL", "PKWY", "PARKWAY", "TER", "TERRACE",
        "APT", "UNIT", "STE", "SUITE", "FL",
    }
    words = re.findall(r"[A-Z0-9]+", str(addr or "").upper())
    if words and words[0].isdigit():
        words = words[1:]
    return {w for w in words if w not in stop and len(w) > 1}


def _geocode_census(full_address: str) -> Optional[Tuple[float, float]]:
    try:
        data = _http_get_json(
            CENSUS_GEOCODER_URL,
            {
                "address": full_address,
                "benchmark": "Public_AR_Current",
                "format": "json",
            },
            timeout=12,
        )
        matches = data.get("result", {}).get("addressMatches", [])
        if matches:
            coords = matches[0].get("coordinates") or {}
            lon = coords.get("x")
            lat = coords.get("y")
            if lon is not None and lat is not None:
                return float(lon), float(lat)
    except Exception:
        pass
    return None


def _geocode_nominatim(full_address: str) -> Optional[Tuple[float, float]]:
    try:
        data = _http_get_json(
            NOMINATIM_GEOCODER_URL,
            {
                "q": full_address,
                "format": "json",
                "limit": "1",
                "countrycodes": "us",
            },
            timeout=12,
        )
        if isinstance(data, list) and data:
            lon = data[0].get("lon")
            lat = data[0].get("lat")
            if lon is not None and lat is not None:
                return float(lon), float(lat)
    except Exception:
        pass
    return None


def _query_fdor_point(lon: float, lat: float) -> List[Dict[str, Any]]:
    try:
        data = _http_get_json(
            FDOR_CADASTRAL_QUERY_URL,
            {
                "geometry": f"{lon},{lat}",
                "geometryType": "esriGeometryPoint",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": FDOR_OUT_FIELDS,
                "returnGeometry": "false",
                "f": "json",
            },
            timeout=15,
        )
        return [f.get("attributes") or {} for f in data.get("features", [])]
    except Exception:
        return []


def _query_fdor_envelope(lon: float, lat: float, delta: float = 0.00055) -> List[Dict[str, Any]]:
    try:
        data = _http_get_json(
            FDOR_CADASTRAL_QUERY_URL,
            {
                "geometry": f"{lon - delta},{lat - delta},{lon + delta},{lat + delta}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": FDOR_OUT_FIELDS,
                "returnGeometry": "false",
                "f": "json",
            },
            timeout=15,
        )
        return [f.get("attributes") or {} for f in data.get("features", [])]
    except Exception:
        return []


def _select_matching_parcel(
    candidates: List[Dict[str, Any]],
    req_address: str,
) -> Optional[Dict[str, Any]]:
    """
    Enforce the street-number guardrail: only return a parcel whose PHY_ADDR1
    leading street number matches req_address. Never return a neighbor's parcel.
    """
    req_num = _leading_street_number(req_address)
    if not req_num:
        return None

    matched: List[Tuple[int, Dict[str, Any]]] = []
    req_tokens = _street_tokens(req_address)

    for attrs in candidates:
        phy_addr1 = str(attrs.get("PHY_ADDR1") or "").strip()
        if not phy_addr1:
            continue
        if _leading_street_number(phy_addr1) != req_num:
            continue
        # Score by overlapping street name tokens so corner/parallel street collisions pick the right street
        phy_tokens = _street_tokens(phy_addr1)
        overlap = len(req_tokens & phy_tokens) if req_tokens else 0
        matched.append((overlap, attrs))

    if not matched:
        return None

    # Sort descending by street token overlap; if request had street tokens, require at least 1 match when multiple exist
    matched.sort(key=lambda item: item[0], reverse=True)
    best_score, best_attrs = matched[0]
    if req_tokens and best_score == 0 and len(matched) > 1:
        return None
    return best_attrs


def _clean_fl_zip(zip_code: str) -> str:
    """Return a 5-digit Florida ZIP (32000-34999) or '' if missing/invalid (e.g. a 5-digit street number)."""
    m = re.match(r"^\s*(3[2-4]\d{3})(?:-\d{4})?\s*$", str(zip_code or ""))
    return m.group(1) if m else ""


def _empty_result(source: str = "FDOR Statewide Cadastral GIS") -> Dict[str, Any]:
    return {
        "verified": False,
        "apn": "",
        "seller_name": "",
        "legal_description": "",
        "county": "",
        "phy_addr1": "",
        "phy_zip": "",
        "source": source,
    }


def lookup_florida_parcel(
    address: str,
    city: str = "",
    zip_code: str = "",
) -> Dict[str, Any]:
    """
    Look up Florida parcel metadata (apn, seller_name, legal_description, county)
    via free Census/Nominatim geocoding + FDOR Statewide Cadastral ArcGIS REST API.
    """
    clean_addr = str(address or "").strip()
    clean_city = str(city or "").strip()
    clean_zip = _clean_fl_zip(zip_code)

    if not clean_addr:
        return _empty_result()

    # Build one-line Florida address for geocoding
    parts = [clean_addr]
    if clean_city:
        parts.append(clean_city)
    state_zip = f"FL {clean_zip}".strip()
    parts.append(state_zip)
    full_address = ", ".join(parts)

    # Step A: Geocode (Census primary, Nominatim fallback)
    geo_source = "Census"
    coords = _geocode_census(full_address)
    if coords is None:
        geo_source = "Nominatim"
        coords = _geocode_nominatim(full_address)
    if coords is None:
        return _empty_result()

    lon, lat = coords

    # Step B: Point-in-polygon first, then ~55m envelope, then ~180m block envelope
    # (Census TIGER interpolation can sit 60-150m down the block; street-number guardrail keeps it exact)
    candidates = _query_fdor_point(lon, lat)
    parcel = _select_matching_parcel(candidates, clean_addr)

    if parcel is None:
        env_candidates = _query_fdor_envelope(lon, lat, delta=0.00055)
        parcel = _select_matching_parcel(env_candidates, clean_addr)

    if parcel is None:
        wide_candidates = _query_fdor_envelope(lon, lat, delta=0.0018)
        parcel = _select_matching_parcel(wide_candidates, clean_addr)

    # If Census point missed (e.g. slightly off block), retry once with Nominatim rooftop/parcel coords
    if parcel is None and geo_source == "Census":
        nom_coords = _geocode_nominatim(full_address)
        if nom_coords is not None:
            n_lon, n_lat = nom_coords
            geo_source = "Nominatim"
            parcel = _select_matching_parcel(_query_fdor_point(n_lon, n_lat), clean_addr)
            if parcel is None:
                parcel = _select_matching_parcel(_query_fdor_envelope(n_lon, n_lat, delta=0.00055), clean_addr)

    if parcel is None:
        return _empty_result()

    # Step C: Map & format fields
    raw_co = parcel.get("CO_NO")
    try:
        co_int = int(str(raw_co).strip()) if raw_co is not None else 0
    except ValueError:
        co_int = 0
    county_name = FDOR_COUNTY_MAP.get(co_int, "")

    apn = str(parcel.get("PARCELNO") or parcel.get("PARCEL_ID") or "").strip()
    seller_name = re.sub(r"\s+", " ", str(parcel.get("OWN_NAME") or "").strip())
    s_legal = re.sub(r"\s+", " ", str(parcel.get("S_LEGAL") or "").strip())
    legal_description = s_legal if s_legal else (f"Per Tax Parcel ID # {apn}" if apn else "")
    phy_addr1 = re.sub(r"\s+", " ", str(parcel.get("PHY_ADDR1") or "").strip())
    phy_zip = _clean_fl_zip(str(parcel.get("PHY_ZIPCD") or ""))

    return {
        "verified": True,
        "apn": apn,
        "seller_name": seller_name,
        "legal_description": legal_description,
        "county": county_name,
        "phy_addr1": phy_addr1,
        "phy_zip": phy_zip,
        "source": f"FDOR Statewide Cadastral GIS ({geo_source})",
    }
