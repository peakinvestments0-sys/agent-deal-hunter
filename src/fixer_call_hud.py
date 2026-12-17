"""Call-only notes, isolated from the fixers file used by underwriting and outreach."""
import json
import math
import os
import tempfile
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src import lauren_engine

router = APIRouter()
NOTES_FILE = Path(lauren_engine.DATA_DIR) / "fixer_call_hud.json"
_lock = threading.RLock()


class Repairs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roof: Literal["Good", "Replace", "Unknown"] = "Unknown"
    hvac: Literal["Good", "Replace", "Unknown"] = "Unknown"
    kitchen: Literal["Good", "Update", "Replace", "Unknown"] = "Unknown"
    bathrooms: Literal["Good", "Update", "Replace", "Unknown"] = "Unknown"
    flooring: Literal["Good", "Replace", "Unknown"] = "Unknown"
    plumbing: Literal["Good", "Replace", "Unknown"] = "Unknown"
    electrical: Literal["Good", "Replace", "Unknown"] = "Unknown"
    structural: Literal["No known issue", "Issue", "Unknown"] = "Unknown"
    water_damage: Literal["None reported", "Reported", "Unknown"] = "Unknown"


class CallNotes(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=10000)
    agent_name: str = ""
    agent_phone: str = ""
    agent_email: str = ""
    repairs: Repairs = Field(default_factory=Repairs)
    condition_notes: str = ""
    seller_situation: str = ""
    occupancy: str = ""
    timeline: str = ""
    previous_offers: str = ""
    price_flexibility: str = ""
    agent_arv: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    agent_repairs: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    outcome: Literal["", "offer_ready", "need_information", "follow_up", "no_deal"] = ""
    next_action: str = ""
    follow_up_date: date | None = None
    general_notes: str = ""
    open_to_fixers: bool = False
    reviewed_snapshot: str = ""


def _property(fixer_id):
    fixer = next((f for f in lauren_engine.load_fixers() if f.get("id") == fixer_id), None)
    if fixer is None:
        raise HTTPException(404, "Fixer listing not found")
    return fixer


def _read():
    if not NOTES_FILE.exists():
        return {}
    records = json.loads(NOTES_FILE.read_text(encoding="utf-8"))
    if not isinstance(records, dict):
        raise ValueError("Invalid call notes file")
    return records


@router.get("/api/fixers/{fixer_id}/call-hud")
def get_call_notes(fixer_id: str):
    fixer = _property(fixer_id)
    with _lock:
        try:
            record = _read().get(fixer_id)
        except (OSError, ValueError):
            raise HTTPException(500, "Call notes could not be read. Existing notes have been preserved.")
    return {"fixer": fixer, "record": record}


class AgentScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_arv: float = Field(gt=0, allow_inf_nan=False)
    agent_repairs: float = Field(ge=0, allow_inf_nan=False)
    underwriting: dict
    underwriting_407flips: dict = Field(default_factory=dict)


@router.post("/api/fixers/{fixer_id}/call-hud/agent-scenario")
def calculate_agent_scenario(fixer_id: str, scenario: AgentScenario):
    """Read-only reuse of Lauren's calculator; never adopt agent estimates."""
    fixer = _property(fixer_id)
    uw = fixer.get("underwriting") or {}
    report = fixer.get("underwriting_407flips") or {}
    if scenario.underwriting != uw or scenario.underwriting_407flips != report:
        raise HTTPException(409, "Underwriting has changed. Reopen the HUD to load the saved assumptions before calculating.")
    breakdown = report.get("mao_breakdown") or {}
    if (
        breakdown
        and breakdown.get("tier1_max_offer_mao") is not None
        and breakdown.get("max_offer_mao") is None
        and uw.get("offer_price") == breakdown.get("tier1_max_offer_mao")
    ):
        raise HTTPException(422, "This MAO uses the 407flips engine, which calculates its own repair scopes and rounding. It cannot reliably accept an agent's total repair estimate without changing that calculator.")

    def amount(key):
        value = uw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(key)
        return value

    try:
        arv = amount("arv")
        if arv <= 0:
            raise ValueError("arv")
        # Stored component amounts are rounded to cents. Recover a rate only if
        # it reproduces those amounts; never substitute calculator defaults.
        rates = {}
        for source, target in [("closing_cost", "closing_cost_pct"),
                               ("carrying_cost", "carrying_cost_pct"),
                               ("agent_commission", "commission_pct")]:
            cost = amount(source)
            rate = round(cost / arv, 6)
            if abs(round(arv * rate, 2) - cost) > 0.011:
                raise ValueError(source)
            rates[target] = rate
        rates["flipper_profit_pct"] = amount("flippers_profit_pct") / 100
        rates["wholesale_fee"] = amount("wholesale_fee")
        original = lauren_engine.calculate_trojan_horse_mao(
            arv=arv, sqft=0, rehab_per_sqft=0, high_ticket_total=amount("total_rehab"), **rates)
        for key in ("offer_price", "total_fees", "flippers_profit"):
            if abs(original[key] - amount(key)) > 0.02:
                raise ValueError(key)
    except (ValueError, TypeError, OverflowError):
        raise HTTPException(422, "The saved underwriting assumptions are missing or do not reproduce this property's MAO. An agent scenario cannot be calculated reliably with the existing calculator.")
    result = lauren_engine.calculate_trojan_horse_mao(
        arv=scenario.agent_arv, sqft=0, rehab_per_sqft=0,
        high_ticket_total=scenario.agent_repairs, **rates)
    if not all(math.isfinite(result[key]) for key in ("arv", "total_rehab", "offer_price")):
        raise HTTPException(422, "These estimates exceed the calculator's supported range.")
    return {"label": "Agent Scenario", "arv": result["arv"],
            "repairs": result["total_rehab"], "cash_mao": result["offer_price"]}


@router.put("/api/fixers/{fixer_id}/call-hud")
def save_call_notes(fixer_id: str, notes: CallNotes):
    fixer = _property(fixer_id)
    record = {
        "property_id": fixer_id,
        "property_address": fixer.get("address", ""),
        "notes": notes.model_dump(mode="json"),
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    # Atomic replacement protects existing notes if a write fails. Never rewrite
    # on_market_fixers.json: the drip worker owns updates to that file too.
    with _lock:
        temp_name = None
        try:
            records = _read()
            records[fixer_id] = record
            NOTES_FILE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=NOTES_FILE.parent,
                                             prefix="fixer-call-", suffix=".tmp", delete=False) as stream:
                temp_name = stream.name
                json.dump(records, stream, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, NOTES_FILE)
        except (OSError, ValueError):
            raise HTTPException(500, "Call notes were not saved. Please retry.")
        finally:
            if temp_name and os.path.exists(temp_name):
                os.unlink(temp_name)
    return {"status": "success", "record": record}
