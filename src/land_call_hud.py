"""Lana's call workspace. Writes only call records; underwriting stays read-only."""
import json
import math
import os
import tempfile
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src import lana_engine
from src.sdf_parser import load_land_comps

router = APIRouter()
NOTES_FILE = Path(lana_engine.DATA_DIR) / "land_call_hud.json"
_lock = threading.RLock()


class LotChecklist(BaseModel):
    model_config = ConfigDict(extra="forbid")
    zoning: Literal["Confirmed", "Needs Verification", "Unknown"] = "Unknown"
    buildability: Literal["Verified", "Needs Verification", "Known Issue"] = "Needs Verification"
    water: Literal["Available", "Well Required", "Unknown"] = "Unknown"
    sewer: Literal["Available", "Septic Required", "Unknown"] = "Unknown"
    access: Literal["Confirmed", "Issue", "Unknown"] = "Unknown"
    flood: Literal["Reviewed", "Concern", "Unknown"] = "Unknown"
    wetlands: Literal["Reviewed", "Concern", "Unknown"] = "Unknown"
    survey: Literal["Available", "Not Available", "Unknown"] = "Unknown"
    clearing: Literal["Minimal", "Significant", "Unknown"] = "Unknown"
    hoa: Literal["None Known", "Restrictions", "Unknown"] = "Unknown"


class StagePositions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initial: int = Field(default=0, ge=-1, le=5)
    callback: int = Field(default=0, ge=-1, le=3)


class LandCallNotes(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=10000)
    agent_name: str = ""
    agent_phone: str = ""
    agent_email: str = ""
    checklist: LotChecklist = Field(default_factory=LotChecklist)
    lot_notes: str = ""
    buildability_concerns: str = ""
    utility_notes: str = ""
    independent_review: bool = False
    verification_notes: str = ""
    seller_motivation: str = ""
    previous_offers: str = ""
    seller_timing: str = ""
    price_flexibility: str = ""
    agent_land_value: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)
    agent_resale: float | None = Field(default=None, gt=0, le=1e12, allow_inf_nan=False)
    agent_site_costs: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)
    outcome: Literal["", "offer_ready", "need_information", "follow_up", "no_deal"] = ""
    follow_up_date: date | None = None
    next_action: str = ""
    general_notes: str = ""
    open_to_land: bool = False
    stages: StagePositions = Field(default_factory=StagePositions)

    @model_validator(mode="after")
    def require_independent_verification(self):
        if self.checklist.buildability == "Verified" and (
            not self.independent_review or not self.verification_notes.strip()
            or self.checklist.access == "Issue"
        ):
            raise ValueError("Verified buildability needs independent review, evidence notes, and no known access issue.")
        return self


def _property(lot_id):
    lot = next((lot for lot in lana_engine.load_lots() if lot.get("id") == lot_id), None)
    if lot is None:
        raise HTTPException(404, "Land listing not found")
    return lot


def _read():
    if not NOTES_FILE.exists():
        return {}
    records = json.loads(NOTES_FILE.read_text(encoding="utf-8"))
    if not isinstance(records, dict):
        raise ValueError("Invalid land call notes file")
    return records


def _land_comparison(lot):
    """Read only recorded comp medians with actual vacant sales, never defaults."""
    county = load_land_comps().get(str(lot.get("county") or "").upper().strip()) or {}
    candidates = [
        ((county.get("neighborhood_benchmarks") or {}).get(str(lot.get("neighborhood_code") or "")) or {}, "Neighborhood vacant-sale median", "vacant_count"),
        ((county.get("market_area_benchmarks") or {}).get(str(lot.get("market_area") or "")) or {}, "Market-area vacant-sale median", "vacant_count"),
        ({**(county.get("county_benchmarks") or {}), "count": county.get("total_vacant_sales_found", 0)}, "County vacant-sale median", "count"),
    ]
    for data, source, count_key in candidates:
        value, count = data.get("median_vacant_lot_price"), data.get(count_key)
        if (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
                and isinstance(count, (int, float)) and count > 0):
            return {"value": value, "source": source, "count": count}
    return None


@router.get("/api/lana/lots/{lot_id}/call-hud")
def get_call_notes(lot_id: str):
    lot = _property(lot_id)
    with _lock:
        try:
            record = _read().get(lot_id)
        except (OSError, ValueError):
            raise HTTPException(500, "Land call notes could not be read. Existing notes have been preserved.")
    return {"lot": lot, "record": record, "land_comparison": _land_comparison(lot)}


@router.put("/api/lana/lots/{lot_id}/call-hud")
def save_call_notes(lot_id: str, notes: LandCallNotes):
    lot = _property(lot_id)
    record = {"property_id": lot_id, "property_address": lot.get("address", ""),
              "notes": notes.model_dump(mode="json"), "saved_at": datetime.now(timezone.utc).isoformat()}
    with _lock:
        temp_name = None
        try:
            records = _read()
            records[lot_id] = record
            NOTES_FILE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=NOTES_FILE.parent,
                                             prefix="land-call-", suffix=".tmp", delete=False) as stream:
                temp_name = stream.name
                json.dump(records, stream, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, NOTES_FILE)
        except (OSError, ValueError):
            raise HTTPException(500, "Land call notes were not saved. Please retry. Existing notes have been preserved.")
        finally:
            if temp_name and os.path.exists(temp_name):
                os.unlink(temp_name)
    return {"status": "success", "record": record}


class AgentScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_resale: float | None = Field(default=None, gt=0, le=1e12, allow_inf_nan=False)
    agent_site_costs: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)
    agent_land_value: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)
    underwriting: dict


@router.post("/api/lana/lots/{lot_id}/call-hud/agent-scenario")
def calculate_agent_scenario(lot_id: str, scenario: AgentScenario):
    """Use the actual residual function only when saved assumptions reproduce MAO.

    The existing function has no separate site-cost input. Never silently deduct
    site costs using a second formula, or treat a land opinion as home resale.
    """
    lot = _property(lot_id)
    uw = lot.get("underwriting") or {}
    if scenario.underwriting != uw:
        raise HTTPException(409, "Underwriting has changed. Reopen the HUD before calculating.")
    missing = []
    result = {"label": "HYPOTHETICAL / UNVERIFIED", "max_payable": None,
              "benchmark": round(scenario.agent_resale * .20, 2) if scenario.agent_resale else None,
              "missing_inputs": missing}
    if scenario.agent_resale is None:
        missing.append("Agent's new-construction resale estimate")
    if scenario.agent_site_costs is None:
        missing.append("Agent's site-preparation estimate (enter 0 only if none are needed)")
    elif scenario.agent_site_costs > 0:
        missing.append("The existing residual calculator has no separate site-cost input; a reliable MAO including these costs is unavailable")

    def amount(key, positive=False):
        value = uw.get(key)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0 or (positive and value == 0)):
            missing.append("Saved underwriting: " + key.replace("_", " "))
            return None
        return value

    resale = amount("finished_newbuild_value", True)
    sqft = amount("planned_sqft", True)
    profit_pct = amount("builder_profit_pct")
    fees = amount("fees")
    asking = lot.get("list_price")
    county = lot.get("county")
    if not isinstance(asking, (int, float)) or isinstance(asking, bool) or not math.isfinite(asking) or asking <= 0:
        missing.append("Property asking price")
    if not county:
        missing.append("Property county / build-cost market")
    if uw.get("pricing_rule") != "PRIMARY_RESIDUAL_BUFFER":
        missing.append("Residual underwriting with sufficient comps (the saved offer uses fallback or unknown assumptions)")
    if fees is not None and fees <= 7500:
        missing.append("Original fee rate: the calculator's $7,500 minimum does not identify that rate")
    if missing:
        return result

    rates = {"builder_profit_pct": profit_pct / 100, "fees_pct": round(fees / resale, 6)}
    original = lana_engine.calculate_residual_land_value(
        list_price=asking, county=county, planned_sqft=sqft, finished_newbuild_value=resale, **rates)
    # This also catches changes in the build-cost table since the stored appraisal.
    keys = ("total_build_cost", "build_cost_psf", "builder_profit", "fees", "max_payable", "offer_price")
    for key in keys:
        stored = amount(key)
        if stored is not None and abs(original[key] - stored) > .02:
            missing.append("Saved assumptions no longer reproduce " + key.replace("_", " "))
    if missing:
        return result
    calculated = lana_engine.calculate_residual_land_value(
        list_price=asking, county=county, planned_sqft=sqft,
        finished_newbuild_value=scenario.agent_resale, **rates)
    if not math.isfinite(calculated["max_payable"]):
        raise HTTPException(422, "These estimates exceed the calculator's supported range.")
    result["max_payable"] = calculated["max_payable"]
    return result
