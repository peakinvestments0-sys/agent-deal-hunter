"""Bridge between Agent Deal Hunter and the external florida_real_estate_underwriter project."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_UNDERWRITER_PATH = Path(
    r"c:\Users\johng\.gemini\antigravity\scratch\florida_real_estate_underwriter"
)


def _get_underwriter_root() -> Path:
    env_path = os.environ.get("FLORIDA_UNDERWRITER_PATH")
    root = Path(env_path).resolve() if env_path else DEFAULT_UNDERWRITER_PATH
    if not root.exists():
        raise FileNotFoundError(
            f"florida_real_estate_underwriter directory not found at {root}"
        )
    return root


def _parse_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        cleaned = re.sub(r"[^0-9]", "", str(value).split(".")[0])
        return int(cleaned) if cleaned else None
    except Exception:
        return None


def _parse_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except Exception:
        m = re.search(r"\d+(?:\.\d+)?", str(value))
        return float(m.group(0)) if m else None


def build_full_address(fixer: dict[str, Any]) -> str:
    street = (fixer.get("address") or "").strip()
    city = (fixer.get("city") or "").strip()
    zipcode = (fixer.get("zip") or "").strip()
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


def _ensure_underwriter_on_path() -> Path:
    root = _get_underwriter_root()
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    return root


def run_triage_for_fixer(fixer: dict[str, Any], *, max_photos: int = 8) -> dict[str, Any]:
    """Run Stage 1 Flash-Lite fixer triage on 6-8 subject photos + remarks."""
    _ensure_underwriter_on_path()
    from agents.service import triage_property

    full_address = build_full_address(fixer)
    if not full_address:
        raise ValueError("Fixer record is missing an address")

    raw_urls = fixer.get("photo_urls")
    photo_urls = [u for u in raw_urls if isinstance(u, str) and u.startswith("http")] if isinstance(raw_urls, list) else None

    result = triage_property(
        address=full_address,
        redfin_url=fixer.get("redfin_url") or None,
        photo_urls=photo_urls or None,
        remarks=fixer.get("remarks") or None,
        max_photos=max_photos,
    )
    result["triaged_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return result


def run_underwriter_for_fixer(
    fixer: dict[str, Any],
    *,
    max_photos: int = 8,
    reuse_bundle: bool = True,
) -> dict[str, Any]:
    """Invoke florida_real_estate_underwriter for a Lauren Desk fixer record."""
    _ensure_underwriter_on_path()
    from agents.service import underwrite_property

    full_address = build_full_address(fixer)
    if not full_address:
        raise ValueError("Fixer record is missing an address")

    year_built = _parse_int(fixer.get("year_built"))
    if year_built is not None and (year_built < 1850 or year_built > 2030):
        year_built = None

    sqft_val = _parse_int(fixer.get("sqft"))
    if sqft_val is None and isinstance(fixer.get("underwriting"), dict):
        sqft_val = _parse_int(fixer["underwriting"].get("sqft"))

    raw_urls = fixer.get("photo_urls")
    photo_urls = [u for u in raw_urls if isinstance(u, str) and u.startswith("http")] if isinstance(raw_urls, list) else None

    result = underwrite_property(
        address=full_address,
        redfin_url=fixer.get("redfin_url") or None,
        photo_urls=photo_urls or None,
        beds=_parse_int(fixer.get("beds")),
        baths=_parse_float(fixer.get("baths")),
        sqft=sqft_val,
        year_built=year_built,
        remarks=fixer.get("remarks") or None,
        wholesale_fee=10_000,
        max_photos=max_photos,
        reuse_bundle=reuse_bundle,
    )
    result["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return result
