import os
import re
import json
import time
import shutil
from typing import Dict, List, Any, Optional
from pydantic import BaseModel

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Response, Request
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from contextlib import asynccontextmanager

from src.storage import data_manager
from src.deal_calculator import calculate_buy_box, generate_setup_call_hud
from src.sms_gateway import load_sms_settings, save_sms_settings, send_sms, test_sms_connection
from src.email_sender import load_email_settings, save_email_settings, send_email, test_smtp_connection
from src.comp_report_pdf import (
    generate_comp_report_pdf,
    build_comp_report_filename,
    generate_land_comp_report_pdf,
    build_land_comp_report_filename,
)
from src.pandadoc_client import (
    load_pandadoc_settings, save_pandadoc_settings, 
    generate_loi_html, generate_farbar_html, generate_contract_pdf_bytes, 
    dispatch_pandadoc_contract, test_pandadoc_connection
)
from src.bot_engine import (
    load_bot_settings, save_bot_settings, bot_engine,
    test_gemini_connection, load_golden_replies, save_golden_reply,
    delete_golden_reply, STANDARD_TRAINING_SCENARIOS, polish_reply_with_gemini
)
from src.scheduler import cadence_scheduler
from src.drip_engine import drip_engine
from src.desk_reset import clear_desk, desk_reset_lock
from src.lauren_engine import (
    load_fixers, save_fixers, calculate_trojan_horse_mao,
    lauren_engine
)
from src.lana_engine import (
    load_lots, save_lots, calculate_residual_land_value,
    lana_engine, load_build_costs, passes_infill_filters,
    check_lana_sms_for_leak,
)
from src.lana_comps import run_lot_comps_underwriting
from src.sdf_parser import (
    load_land_comps, parse_all_sdf_in_dir, ingest_sdf_file_to_hub,
    get_area_comp_benchmarks
)
from src.florida_underwriter_engine import underwrite_407flips_deal
from src.underwriter_bridge import run_underwriter_for_fixer
from src.intake_pipeline import (
    add_saved_search,
    enqueue_intake_batch,
    get_intake_status,
    load_saved_searches,
    pop_next_rotation_searches,
    remove_saved_search,
    update_schedule_settings,
    validate_fixer_for_offer_dispatch,
)
from src.fixer_call_hud import router as fixer_call_hud_router
from src.land_call_hud import router as land_call_hud_router
from src.server_runtime import capture_runtime

@asynccontextmanager
async def lifespan(app: FastAPI):
    start_cloudflare_tunnel_proxy()
    cadence_scheduler.start()
    yield
    cadence_scheduler.stop()

app = FastAPI(title="Agent Deal Hunter", version="1.0.0", lifespan=lifespan)
app.include_router(fixer_call_hud_router)
app.include_router(land_call_hud_router)
SERVER_RUNTIME = capture_runtime()


@app.get("/api/runtime")
def get_server_runtime():
    return SERVER_RUNTIME

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_no_cache_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.endswith(".js") or path.endswith(".html") or path == "/" or path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")
DATA_DIR = os.path.join(BASE_DIR, "data")

# --- Request Models ---
class UpdateStatusRequest(BaseModel):
    pipeline_stage: Optional[str] = None
    notes: Optional[str] = None
    custom_phone: Optional[str] = None
    custom_email: Optional[str] = None

class EditAgentRequest(BaseModel):
    full_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    brokerage: Optional[str] = None
    pipeline_stage: Optional[str] = None
    notes: Optional[str] = None
    primary_address: Optional[str] = None
    primary_city: Optional[str] = None
    primary_price: Optional[float] = None
    hud_notes: Optional[Dict[str, Dict[str, Any]]] = None

class CreateAgentRequest(BaseModel):
    full_name: str
    phone: str
    email: str
    brokerage: str = "Florida Test Realty"
    county: str = "BREVARD"
    address: str = "123 Sandbox Way"
    city: str = "Melbourne"
    listing_price: float = 275000.0
    beds: int = 3
    baths: float = 2.0
    sqft: int = 1600
    year_built: int = 1995
    days_on_market: int = 14
    notes: str = "Sandbox test agent"

class TestSmsRequest(BaseModel):
    phone: str
    message: Optional[str] = "Test SMS from Agent Deal Hunter Android Gateway"

class SimulateInboundRequest(BaseModel):
    phone: str
    message: str

class TestEmailRequest(BaseModel):
    recipient_email: str
    subject: Optional[str] = "SMTP2GO Relay Test - Agent Deal Hunter"
    message: Optional[str] = "This is a live test email verifying your SMTP2GO configuration with Agent Deal Hunter."

class TestPandadocRequest(BaseModel):
    mode: Optional[str] = None
    key: Optional[str] = None

class PocketDealRequest(BaseModel):
    address: str
    city: str
    condition_notes: str = ""
    occupancy: str = "Vacant"
    asking_price: float = 0.0
    timeline: str = "ASAP"
    target_offer: float = 0.0
    notes: str = ""

class CalculateDealRequest(BaseModel):
    agent_name: str
    property_address: str
    listing_price: float = 0.0
    estimated_value: float = 0.0
    sqft: int = 1500
    year_built: int = 1980
    condition: str = "average"
    occupancy: str = "Vacant"
    timeline: str = "ASAP"

class Underwrite407FlipsRequest(BaseModel):
    address: str
    listing_price: Optional[float] = 0.0
    arv: Optional[float] = 0.0
    sqft: Optional[int] = 1500
    year_built: Optional[int] = 1980
    beds: Optional[int] = 3
    baths: Optional[int] = 2
    condition: Optional[str] = "average"
    condition_notes: Optional[str] = ""
    wholesale_fee: Optional[float] = 0.0
    agent_name: Optional[str] = "Listing Agent"
    fixer_id: Optional[str] = None
    rehab_cost: Optional[float] = None
    rehab_per_sqft: Optional[float] = None
    rehab_tier: Optional[str] = None
    completed_capex: Optional[List[str]] = None

class SendSmsRequest(BaseModel):
    agent_id: str
    phone: str
    message: str
    metadata: Optional[Dict[str, Any]] = None

class SendEmailRequest(BaseModel):
    agent_id: str
    recipient_email: str
    subject: str
    html_content: str
    metadata: Optional[Dict[str, Any]] = None

class IngestFixerRequest(BaseModel):
    address: str
    city: Optional[str] = "Melbourne"
    county: Optional[str] = "BREVARD"
    zip: Optional[str] = ""
    list_price: Optional[float] = 0.0
    redfin_estimate: Optional[float] = 0.0
    zestimate: Optional[float] = 0.0
    dom: Optional[int] = 1
    sqft: Optional[float] = 1200.0
    beds: Optional[str] = ""
    baths: Optional[str] = ""
    year_built: Optional[str] = ""
    photo_url: Optional[str] = ""
    redfin_url: Optional[str] = ""
    remarks: Optional[str] = ""
    agent_name: Optional[str] = "Listing Agent"
    agent_phone: Optional[str] = ""
    agent_email: Optional[str] = ""
    brokerage: Optional[str] = ""
    photo_urls: Optional[List[str]] = None
    summary_for_outreach: Optional[str] = ""
    red_flags: Optional[List[str]] = None
    status: Optional[str] = None

class IngestBulkFixersRequest(BaseModel):
    listings: List[Dict[str, Any]]
    auto_pipeline: Optional[bool] = False
    source: Optional[str] = "extension"

class UpdateFixerStatusRequest(BaseModel):
    status: str
    reason: Optional[str] = None

class AddSavedSearchRequest(BaseModel):
    label: str
    url: str
    city: Optional[str] = ""

class UpdateIntakeScheduleRequest(BaseModel):
    enabled: Optional[bool] = None
    frequency: Optional[str] = None
    run_times: Optional[List[str]] = None
    rotation_mode: Optional[str] = None
    spacing_minutes: Optional[int] = None
    buy_box: Optional[Dict[str, Any]] = None

class CalculateFixerMaoRequest(BaseModel):
    arv: float
    sqft: float
    rehab_per_sqft: Optional[float] = 35.0
    rehab_tier: Optional[str] = None
    high_ticket_total: Optional[float] = 0.0
    closing_cost_pct: Optional[float] = 0.02
    carrying_cost_pct: Optional[float] = 0.02
    commission_pct: Optional[float] = 0.05
    flipper_profit_pct: Optional[float] = 0.15
    wholesale_fee: Optional[float] = 10000.0

class FixerInboundRequest(BaseModel):
    message: str

class SendFixerSmsRequest(BaseModel):
    message: Optional[str] = None

class UpdateFixerPhoneRequest(BaseModel):
    phone: str

class PushPhoneRequest(BaseModel):
    phone: str
    agent_name: Optional[str] = None
    address: Optional[str] = None
    fixer_id: Optional[str] = None

class IngestLotRequest(BaseModel):
    address: str
    city: Optional[str] = "Orlando"
    county: Optional[str] = "ORANGE"
    zip: Optional[str] = ""
    parcel_id: Optional[str] = ""
    list_price: Optional[float] = 110000.0
    lot_acres: Optional[float] = 0.20
    lot_sqft: Optional[float] = 8712.0
    days_on_market: Optional[int] = 70
    zoning: Optional[str] = "Residential"
    agent_name: Optional[str] = "Listing Agent"
    agent_phone: Optional[str] = ""
    agent_email: Optional[str] = ""
    brokerage: Optional[str] = "Local Realty"
    remarks: Optional[str] = ""
    redfin_url: Optional[str] = ""
    photo_url: Optional[str] = ""
    neighborhood_code: Optional[str] = None
    market_area: Optional[str] = None
    planned_sqft: Optional[float] = 2000.0

class UnderwriteLotRequest(BaseModel):
    land_comp_value: Optional[float] = None
    max_payable_pct: Optional[float] = 75.0
    offer_comp_pct: Optional[float] = 65.0
    list_cap_pct: Optional[float] = 60.0
    planned_sqft: Optional[float] = 2000.0
    finished_newbuild_value: Optional[float] = None
    builder_profit_pct: Optional[float] = 0.18
    fees_pct: Optional[float] = 0.04

class SendLotLoiEmailRequest(BaseModel):
    recipient_email: Optional[str] = None
    custom_offer: Optional[float] = None
    close_days: Optional[int] = 21

class SendLotSmsRequest(BaseModel):
    phone: Optional[str] = None
    message: Optional[str] = None
    close_days: Optional[int] = 21

class LotInboundRequest(BaseModel):
    message: str

class UpdateLotPhoneRequest(BaseModel):
    phone: str

class UpdateLotEmailRequest(BaseModel):
    email: str

class ConsolidateAgentLotsRequest(BaseModel):
    agent_name: str
    close_days: Optional[int] = 21

class RunSdfParserRequest(BaseModel):
    directory_or_file: Optional[str] = None
    county: Optional[str] = None

class ApproveBotRequest(BaseModel):
    agent_id: str
    custom_message: Optional[str] = None
    approved_text: Optional[str] = None

class TestGeminiRequest(BaseModel):
    api_key: str
    model: Optional[str] = "gemini-3.5-flash-lite"

class TestGenerateRequest(BaseModel):
    node: str
    inbound_message: str
    template_reply: str

class SetTierRequest(BaseModel):
    agent_id: str
    tier: str

class SendFollowupRequest(BaseModel):
    agent_id: str

class ContractPayload(BaseModel):
    agent_id: str = ""
    contract_type: str = "farbar"  # "farbar" or "loi"
    mode: Optional[str] = None
    property_address: str
    city: str = ""
    zip: str = ""
    county: str = ""
    apn: str = ""
    legal_description: str = ""
    seller_name: str = ""
    buyer_name: str = "Peak Investments LLC"
    buyer_signer_name: str = "Johnathan Roberts"
    recipient_email: str = ""
    agent_name: str = ""
    brokerage_name: str = ""
    purchase_price: float = 0.0
    escrow_deposit: float = 2500.0
    inspection_days: int = 7
    closing_days: Optional[int] = 21
    closing_timeline: str = "21 days or sooner"
    acceptance_days: int = 3
    title_company: str = "Title Insights"
    is_off_market: bool = False
    deposit_days: Optional[str] = None
    additional_terms: Optional[str] = None

class StartDripRequest(BaseModel):
    desk: Optional[str] = "BROOKE"  # "BROOKE", "LAUREN", "ALL"
    min_delay: Optional[int] = 60
    max_delay: Optional[int] = 120
    county: Optional[str] = None
    limit: Optional[int] = None

# --- API Endpoints ---

@app.get("/api/stats")
def get_stats():
    agents = data_manager.get_all_agents()
    total_listings = sum(a["listing_count"] for a in agents)
    total_volume = sum(a["total_volume"] for a in agents)
    whales = sum(1 for a in agents if "Whale" in a.get("tier", ""))
    awaiting_reply = sum(1 for a in agents if a.get("pipeline_stage") == "Contacted")
    in_discussion = sum(1 for a in agents if a.get("pipeline_stage") in ["Warm / In Discussion", "Pocket Deal Review"])
    contracts_out = sum(1 for a in agents if a.get("pipeline_stage") == "Contract Sent")
    cadence_due_count = sum(1 for a in agents if a.get("cadence_due"))
    stale_dom_count = sum(1 for a in agents if a.get("is_stale_dom"))
    unread_replies_count = sum(a.get("unread_replies", 0) for a in agents)
    counties = data_manager.get_counties()

    bot_summary = data_manager.get_bot_pipeline_summary()

    resp = {
        "total_agents": len(agents),
        "total_listings": total_listings,
        "total_volume": round(total_volume, 2),
        "whales": whales,
        "awaiting_reply": awaiting_reply,
        "in_discussion": in_discussion,
        "contracts_out": contracts_out,
        "cadence_due_count": cadence_due_count,
        "stale_dom_count": stale_dom_count,
        "unread_replies_count": unread_replies_count,
        "counties_count": len(counties)
    }
    resp.update(bot_summary)
    return resp

@app.post("/api/sms/inbound")
@app.post("/api/webhooks/android-sms-gateway")
async def handle_inbound_sms_webhook(request: Request):
    """
    Webhook endpoint for Android SMS Gateway to forward incoming SMS messages.
    Supports both nested event format (capcom6/android-sms-gateway) and flat JSON.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}

    phone = (
        body.get("phoneNumber") or body.get("phone") or body.get("sender") or
        payload.get("phoneNumber") or payload.get("phone") or payload.get("sender") or ""
    )

    message = (
        body.get("message") or body.get("text") or body.get("body") or
        payload.get("message") or payload.get("text") or payload.get("body") or ""
    )

    event_type = body.get("event", "")
    # If it's a delivery or send status event, ignore gracefully
    if event_type and event_type not in ("sms:received", "mms:downloaded", ""):
        return {"status": "ignored", "reason": f"Event {event_type} ignored"}

    if not phone or not message:
        return {"status": "ignored", "reason": "No phone or text detected in webhook"}

    # 0. Strict allowlist: drop short codes (< 10 digits) and unknown/personal senders
    # so personal texts & 2FA codes are NEVER stored in Agent Deal Hunter.
    digits_only = re.sub(r"\D", "", str(phone))
    if len(digits_only) < 10:
        return {"status": "ignored", "reason": "Short code dropped"}

    clean_in_phone = digits_only[-10:]

    matched_agent = None
    try:
        matched_agent = data_manager.find_agent_by_phone(clean_in_phone)
    except Exception as e:
        print(f"[Brooke Inbound Lookup Error] {e}")

    fixers = []
    matched_fixer = None
    try:
        fixers = load_fixers()
        for f in fixers:
            f_phone = re.sub(r"\D", "", f.get("agent_phone") or "")[-10:]
            if f_phone and f_phone == clean_in_phone:
                matched_fixer = f
                break
    except Exception as e:
        print(f"[Lauren Inbound Lookup Error] {e}")

    lots = []
    matched_lot = None
    try:
        lots = load_lots()
        for l in lots:
            l_phone = re.sub(r"\D", "", l.get("agent_phone") or "")[-10:]
            if l_phone and l_phone == clean_in_phone:
                matched_lot = l
                break
    except Exception as e:
        print(f"[Lana Inbound Lookup Error] {e}")

    if not matched_agent and not matched_fixer and not matched_lot:
        return {"status": "ignored", "reason": "Unknown sender dropped (not on Brooke, Lauren, or Lana desk)"}

    # 1. Log matched agent/fixer/lot message to global inbox
    entry = data_manager.record_inbound_sms(phone=phone, message=message, raw_payload=body)

    # 2. Route to Lauren's Redfin fixer if matched
    if matched_fixer:
        try:
            matched_fixer.setdefault("messages", []).append({
                "direction": "INBOUND",
                "sender": matched_fixer.get("agent_name", "Agent"),
                "text": message,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
            })
            matched_fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
            eval_res = lauren_engine.evaluate_inbound(matched_fixer, message)
            if eval_res and eval_res.get("reply_text"):
                matched_fixer["suggested_reply"] = eval_res.get("reply_text")
            save_fixers(fixers)
        except Exception as e:
            print(f"[Lauren Inbound Router Error] {e}")

    # 3. Route to Lana's infill lot if matched
    if matched_lot:
        try:
            matched_lot.setdefault("messages", []).append({
                "direction": "INBOUND",
                "sender": matched_lot.get("agent_name", "Agent"),
                "text": message,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
            })
            matched_lot["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
            eval_res = lana_engine.evaluate_inbound(matched_lot, message)
            if eval_res and eval_res.get("reply_text"):
                matched_lot["suggested_reply"] = eval_res.get("reply_text")
                matched_lot["current_node"] = eval_res.get("node")
                matched_lot["status"] = eval_res.get("status", matched_lot.get("status"))
            save_lots(lots)
        except Exception as e:
            print(f"[Lana Inbound Router Error] {e}")

    return {"status": "success", "entry": entry}

@app.get("/api/inbox")
def get_inbox_messages():
    inbound = data_manager.get_outreach_history(direction="INBOUND")
    unread = sum(a.get("unread_replies", 0) for a in data_manager.get_all_agents())
    fixers = load_fixers()
    lots = load_lots()
    enriched = []
    for m in inbound:
        item = dict(m)
        matched_any_desk = False
        aid = m.get("agent_id")
        if aid:
            ag = data_manager.get_agent(aid)
            if ag:
                matched_any_desk = True
                item["last_bot_suggestion"] = ag.get("last_bot_suggestion") or ""
                item["last_bot_node"] = ag.get("last_bot_node") or ""
                item["is_gold_deal"] = ag.get("is_gold_deal") or False
                item["tier"] = ag.get("tier") or ""

        digits_only = re.sub(r"\D", "", m.get("sender_phone") or "")
        sender_clean = digits_only[-10:] if len(digits_only) >= 10 else ""
        if sender_clean:
            for f in fixers:
                f_ph = re.sub(r"\D", "", f.get("agent_phone") or "")[-10:]
                if f_ph and f_ph == sender_clean:
                    matched_any_desk = True
                    item["is_fixer"] = True
                    item["fixer_id"] = f.get("id", "")
                    item["fixer_address"] = f.get("address", "")
                    item["last_bot_suggestion"] = f.get("suggested_reply", "")
                    item["last_bot_node"] = f.get("current_node", "")
                    break

            for l in lots:
                l_ph = re.sub(r"\D", "", l.get("agent_phone") or "")[-10:]
                if l_ph and l_ph == sender_clean:
                    matched_any_desk = True
                    item["is_lana"] = True
                    item["lot_id"] = l.get("id", "")
                    item["lot_address"] = l.get("address", "")
                    if not item.get("last_bot_suggestion"):
                        item["last_bot_suggestion"] = l.get("suggested_reply", "")
                    if not item.get("last_bot_node"):
                        item["last_bot_node"] = l.get("current_node", "")
                    break

        if matched_any_desk:
            enriched.append(item)
    return {
        "messages": enriched,
        "unread_count": unread
    }

@app.post("/api/inbox/read/{agent_id}")
def mark_inbox_read_endpoint(agent_id: str):
    data_manager.mark_inbox_read(agent_id)
    return {"status": "success"}

class DeleteInboxPayload(BaseModel):
    id: Optional[str] = None
    timestamp: Optional[str] = None
    sender_phone: Optional[str] = None
    message: Optional[str] = None

@app.post("/api/inbox/delete")
def delete_inbox_message_endpoint(payload: DeleteInboxPayload):
    deleted = data_manager.delete_outreach_message(
        message_id=payload.id,
        timestamp=payload.timestamp,
        sender_phone=payload.sender_phone,
        message_text=payload.message
    )
    if deleted:
        return {"status": "success", "message": "Message deleted successfully"}
    return {"status": "error", "message": "Message not found"}

@app.post("/api/inbox/clear-spam")
def clear_inbox_spam_endpoint():
    count = data_manager.clear_spam_inbound()
    return {"status": "success", "deleted_count": count, "message": f"Successfully deleted {count} spam/unmatched message{'s' if count != 1 else ''}"}

class OptOutPayload(BaseModel):
    phone: str
    source_desk: Optional[str] = "MANUAL"
    reason: Optional[str] = "Manual suppression"

@app.get("/api/opt-outs")
def get_global_opt_outs_endpoint():
    from src.storage import load_global_opt_outs
    return {"status": "success", "opt_outs": load_global_opt_outs()}

@app.post("/api/opt-outs")
def add_global_opt_out_endpoint(payload: OptOutPayload):
    from src.storage import add_global_opt_out
    res = add_global_opt_out(payload.phone, source_desk=payload.source_desk or "MANUAL", reason=payload.reason or "Manual suppression")
    return {"status": "success" if res else "already_exists", "phone": payload.phone}

@app.delete("/api/opt-outs/{phone}")
def remove_global_opt_out_endpoint(phone: str):
    from src.storage import remove_global_opt_out
    res = remove_global_opt_out(phone)
    return {"status": "success" if res else "not_found", "phone": phone}

@app.post("/api/agent/{agent_id}/reset-history")
def reset_agent_history_endpoint(agent_id: str):
    data_manager.reset_agent_history(agent_id)
    return {"status": "success", "message": "History and state reset successfully"}

@app.post("/api/agent/{agent_id}/toggle-autopilot")
def toggle_agent_autopilot_endpoint(agent_id: str):
    agent = data_manager.get_agent(agent_id)
    if not agent:
        return {"status": "error", "message": "Agent not found"}
    new_val = not agent.get("test_autopilot", False)
    data_manager.update_agent_state(agent_id, {"test_autopilot": new_val})
    return {"status": "success", "test_autopilot": new_val}

@app.get("/api/counties")
def get_counties():
    return data_manager.get_counties()

@app.get("/api/agents")
def get_agents(county: Optional[str] = "ALL", stage: Optional[str] = "ALL", 
               tier: Optional[str] = "ALL", search: Optional[str] = None):
    return data_manager.get_all_agents(county=county, stage=stage, tier=tier, search=search)

@app.get("/api/agent/{agent_id}")
def get_agent(agent_id: str):
    agent = data_manager.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    outreach = data_manager.get_outreach_history(agent_id)
    return {
        "agent": agent,
        "outreach": outreach
    }

@app.post("/api/agent/{agent_id}/status")
def update_agent_status(agent_id: str, req: UpdateStatusRequest):
    updates = {k: v for k, v in req.dict().items() if v is not None}
    updated = data_manager.update_agent_state(agent_id, updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Agent not found")
    return {"status": "success", "agent": updated}

@app.post("/api/agent/{agent_id}/edit")
def edit_agent_endpoint(agent_id: str, req: EditAgentRequest):
    updates = {k: v for k, v in req.dict().items() if v is not None}
    updated = data_manager.edit_agent(agent_id, updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Agent not found")
    return {"status": "success", "agent": updated}

@app.put("/api/agent/{agent_id}")
def put_agent_endpoint(agent_id: str, req: EditAgentRequest):
    return edit_agent_endpoint(agent_id, req)

@app.post("/api/pipeline/refresh")
def refresh_pipeline_endpoint():
    data_manager.refresh()
    total = len(data_manager.cached_agents)
    with_phone = sum(1 for a in data_manager.cached_agents.values() if a.get("phone"))
    return {"status": "success", "total_agents": total, "with_phone": with_phone}


def clear_selected_desk(desk: str):
    if desk == "BROOKE" and cadence_scheduler._is_running_now:
        raise HTTPException(status_code=409, detail="Follow-ups are still running. Please retry when they finish.")
    try:
        return clear_desk(desk)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Could not clear the desk. Check the server log before retrying.") from exc


@app.post("/api/agents/clear")
def clear_all_agents_endpoint():
    return clear_selected_desk("BROOKE")

@app.post("/api/agent/create")
def create_agent_endpoint(req: CreateAgentRequest):
    new_agent = data_manager.create_custom_agent(req.dict())
    return {"status": "success", "agent": new_agent}

@app.delete("/api/agent/{agent_id}")
def delete_agent_endpoint(agent_id: str):
    if agent_id.lower().startswith("test") or agent_id.lower() == "test_agent" or "test" in agent_id.lower():
        raise HTTPException(status_code=400, detail="Test Agent is protected and cannot be deleted.")
    success = data_manager.delete_agent(agent_id)
    if not success:
        raise HTTPException(status_code=404, detail="Agent not found")
    return {"status": "success", "message": f"Agent {agent_id} deleted."}

@app.post("/api/agent/{agent_id}/pocket-deal")
def add_pocket_deal(agent_id: str, req: PocketDealRequest):
    deal_entry = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "address": req.address,
        "city": req.city,
        "condition_notes": req.condition_notes,
        "occupancy": req.occupancy,
        "asking_price": req.asking_price,
        "timeline": req.timeline,
        "target_offer": req.target_offer,
        "notes": req.notes,
        "status": "Under Review"
    }
    data_manager.add_pocket_deal(agent_id, deal_entry)
    return {"status": "success", "deal": deal_entry}

@app.post("/api/deal/calculate")
def calculate_deal(req: CalculateDealRequest):
    buy_box = calculate_buy_box(
        listing_price=req.listing_price,
        estimated_value=req.estimated_value,
        sqft=req.sqft,
        year_built=req.year_built,
        condition=req.condition
    )
    hud = generate_setup_call_hud(
        agent_name=req.agent_name,
        property_address=req.property_address,
        asking_price=req.listing_price,
        buy_box=buy_box,
        condition_notes=req.condition,
        occupancy=req.occupancy,
        timeline=req.timeline,
        has_financial_inputs=req.listing_price > 0 or req.estimated_value > 0
    )
    return {
        "buy_box": buy_box,
        "hud": hud
    }

@app.post("/api/underwrite/407flips")
def underwrite_407flips_deal_endpoint(req: Underwrite407FlipsRequest):
    """
    407flips Master Underwriting API Endpoint — aligned with Get ARV & 407-Flips-Calculator.
    Uses effective_arv and underwriting rehab (9% fees, 15% profit, triggers as ammo only).
    """
    arv_val = req.arv or 0.0
    rehab_cost = req.rehab_cost
    rehab_per_sqft = req.rehab_per_sqft
    rehab_tier = req.rehab_tier
    cond_notes = req.condition_notes or ""
    completed_capex = req.completed_capex
    comps = None

    if req.fixer_id:
        fixers = load_fixers()
        fixer = next((f for f in fixers if f.get("id") == req.fixer_id), None)
        if fixer:
            uw = fixer.get("underwriting") or {}
            arv_uw = fixer.get("arv_underwriting") or {}
            if not arv_val:
                arv_val = float(fixer.get("effective_arv") or uw.get("arv") or arv_uw.get("arv") or fixer.get("redfin_estimate") or 0.0)
            if rehab_cost is None and uw.get("total_rehab") is not None:
                rehab_cost = float(uw["total_rehab"])
            elif rehab_cost is None and arv_uw.get("total_rehab") is not None:
                rehab_cost = float(arv_uw["total_rehab"])
            if rehab_per_sqft is None:
                rehab_per_sqft = uw.get("rehab_per_sqft") or arv_uw.get("rehab_per_sqft")
            if rehab_tier is None:
                rehab_tier = uw.get("rehab_tier") or arv_uw.get("rehab_tier")
            if not cond_notes:
                cond_notes = fixer.get("remarks") or ""
            if completed_capex is None:
                completed_capex = uw.get("completed_capex") or arv_uw.get("completed_capex")
            comps = uw.get("comps") or arv_uw.get("comps")

    res = underwrite_407flips_deal(
        address=req.address,
        listing_price=req.listing_price or 0.0,
        arv=arv_val,
        sqft=req.sqft or 1500,
        year_built=req.year_built or 1980,
        beds=req.beds or 3,
        baths=req.baths or 2,
        condition=req.condition or "average",
        condition_notes=cond_notes,
        wholesale_fee=req.wholesale_fee if req.wholesale_fee is not None else 0.0,
        agent_name=req.agent_name or "Listing Agent",
        comps=comps,
        rehab_cost=rehab_cost,
        rehab_per_sqft=rehab_per_sqft,
        rehab_tier=rehab_tier,
        completed_capex=completed_capex,
    )
    return {"status": "success", "report": res}

@app.post("/api/fixers/{fixer_id}/underwrite-407flips")
def underwrite_fixer_407flips_endpoint(fixer_id: str, req: Optional[Underwrite407FlipsRequest] = None):
    """
    Lauren Desk 1-Click 407flips Underwriting:
    Pulls fixer effective_arv, underwriting rehab, and remarks from Lauren's Desk,
    runs aligned 4-Point triggers (ammo only) & 9%+15% MAO, and stores the report on the fixer card.
    """
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found on Lauren Desk")

    uw_existing = fixer.get("underwriting") or {}
    arv_uw = fixer.get("arv_underwriting") or {}

    address = (req.address if req and req.address else fixer.get("address", ""))
    listing_price = (req.listing_price if req and req.listing_price else (fixer.get("list_price") or 0.0))
    arv = (
        req.arv
        if req and req.arv
        else (fixer.get("effective_arv") or uw_existing.get("arv") or arv_uw.get("arv") or fixer.get("redfin_estimate") or listing_price or 250000.0)
    )
    sqft = int(req.sqft if req and req.sqft else (fixer.get("sqft") or 1400))

    raw_yb = req.year_built if req and req.year_built else fixer.get("year_built", 1980)
    try:
        clean_yb = int(re.sub(r'[^0-9]', '', str(raw_yb))[:4]) if raw_yb else 1980
    except Exception:
        clean_yb = 1980

    beds = int(req.beds if req and req.beds else (re.sub(r'[^0-9]', '', str(fixer.get("beds", "3"))) or 3))
    baths = int(req.baths if req and req.baths else (re.sub(r'[^0-9]', '', str(fixer.get("baths", "2"))) or 2))
    cond_notes = (req.condition_notes if req and req.condition_notes else fixer.get("remarks", ""))
    ws_fee = (req.wholesale_fee if req and req.wholesale_fee is not None else 0.0)

    rehab_cost = req.rehab_cost if req and req.rehab_cost is not None else (
        uw_existing.get("total_rehab") if uw_existing.get("total_rehab") is not None else arv_uw.get("total_rehab")
    )
    rehab_per_sqft = req.rehab_per_sqft if req and req.rehab_per_sqft is not None else (
        uw_existing.get("rehab_per_sqft") if uw_existing.get("rehab_per_sqft") is not None else arv_uw.get("rehab_per_sqft")
    )
    rehab_tier = req.rehab_tier if req and req.rehab_tier else (
        uw_existing.get("rehab_tier") or arv_uw.get("rehab_tier")
    )
    completed_capex = req.completed_capex if req and req.completed_capex is not None else (
        uw_existing.get("completed_capex") or arv_uw.get("completed_capex")
    )

    report = underwrite_407flips_deal(
        address=address,
        listing_price=float(listing_price),
        arv=float(arv),
        sqft=sqft,
        year_built=clean_yb,
        beds=beds,
        baths=baths,
        condition="average",
        condition_notes=cond_notes,
        wholesale_fee=float(ws_fee),
        agent_name=fixer.get("agent_name", "Listing Agent"),
        comps=uw_existing.get("comps") or arv_uw.get("comps"),
        rehab_cost=float(rehab_cost) if rehab_cost is not None else None,
        rehab_per_sqft=float(rehab_per_sqft) if rehab_per_sqft is not None else None,
        rehab_tier=rehab_tier,
        completed_capex=completed_capex,
    )

    mb = report["mao_breakdown"]
    fixer["underwriting_407flips"] = report
    fixer["effective_arv"] = mb["arv"]
    if "underwriting" not in fixer or not isinstance(fixer["underwriting"], dict):
        fixer["underwriting"] = {}
    uw = fixer["underwriting"]
    uw["arv"] = mb["arv"]
    uw["sqft"] = float(sqft)
    uw["rehab_tier"] = mb["rehab_tier"]
    uw["rehab_per_sqft"] = mb["rehab_per_sqft"]
    uw["total_rehab"] = mb["rehab_cost"]
    uw["closing_cost"] = mb["closing_cost_2pct"]
    uw["carrying_cost"] = mb["carrying_cost_2pct"]
    uw["agent_commission"] = mb["agent_commission_5pct"]
    uw["total_fees"] = mb["total_fees_9pct"]
    uw["total_fees_pct"] = 9.0
    uw["flippers_profit"] = mb["flipper_profit_15pct"]
    uw["flippers_profit_pct"] = 15.0
    uw["dispo_target"] = mb["dispo_price"]
    uw["wholesale_fee"] = 0.0
    uw["offer_price"] = mb["max_offer_mao"]
    uw["clean_cash_offer"] = report["three_tier_offers"]["offer_1_clean_cash"]["amount"]
    uw["inspection_offer"] = report["three_tier_offers"]["offer_2_inspection_contingency"]["amount"]
    uw["terms_offer"] = report["three_tier_offers"]["offer_3_terms_novation"]["amount"]
    fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_fixers(fixers)

    return {"status": "success", "fixer": fixer, "report": report}

@app.post("/api/fixers/{fixer_id}/get-arv")
def get_fixer_arv_endpoint(fixer_id: str):
    """
    Run the external florida_real_estate_underwriter pipeline for a fixer's address
    and persist ARV, rehab tier & $/sqft, MAO, one-line justification, and comp table.
    """
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found on Lauren Desk")

    try:
        result = run_underwriter_for_fixer(fixer)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Underwriter failed: {exc}")

    fixer["arv_underwriting"] = result
    fixer["effective_arv"] = result["arv"]
    if not fixer.get("year_built") and result.get("year_built"):
        fixer["year_built"] = result["year_built"]
    if not fixer.get("remarks") and result.get("remarks_used"):
        fixer["remarks"] = result["remarks_used"]

    if "underwriting" not in fixer or not isinstance(fixer["underwriting"], dict):
        fixer["underwriting"] = {}
    uw = fixer["underwriting"]

    arv_val = float(result["arv"])
    sqft_val = float(result.get("sqft") or fixer.get("sqft") or 0)
    total_rehab_val = float(result["total_rehab"])
    sqft_rehab_val = float(result.get("sqft_rehab_cost", total_rehab_val))
    high_ticket_val = float(result.get("high_ticket_total", 0.0))
    closing_val = float(result.get("closing_cost", round(arv_val * 0.02, 2)))
    carrying_val = float(result.get("carrying_cost", round(arv_val * 0.02, 2)))
    commission_val = float(result.get("agent_commission", round(arv_val * 0.05, 2)))
    fees_9pct_val = float(result.get("non_profit_fees", closing_val + carrying_val + commission_val))
    profit_val = float(result.get("flippers_profit", round(arv_val * 0.15, 2)))
    mao_val = float(result["mao"])

    uw["arv"] = arv_val
    uw["sqft"] = sqft_val
    uw["rehab_tier"] = result["rehab_tier"]
    uw["rehab_per_sqft"] = float(result["rehab_per_sqft"])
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
    uw["lowball_cash_offer"] = result["lowball_cash_offer"]
    uw["clean_cash_offer"] = result["offer_1_clean_cash"]
    uw["inspection_offer"] = result["offer_2_inspection_target"]
    uw["terms_offer"] = result["offer_3_novation_terms"]
    uw["completed_capex"] = list(result.get("completed_capex") or [])
    uw["one_line_justification"] = result["one_line_justification"]
    uw["comps"] = result["comps"]
    uw["math_explanation"] = result["one_line_justification"]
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
    save_fixers(fixers)

    return {"status": "success", "fixer": fixer, "arv_underwriting": result}

# --- SMS Gateway Endpoints ---
@app.get("/api/sms/settings")
def get_sms_cfg():
    return load_sms_settings()

@app.post("/api/sms/settings")
def set_sms_cfg(settings: Dict[str, Any]):
    save_sms_settings(settings)
    return {"status": "success", "settings": settings}

@app.post("/api/sms/test")
def test_sms_cfg():
    return test_sms_connection()

@app.post("/api/sms/test-send")
def test_send_sms_endpoint(req: TestSmsRequest):
    return send_sms(phone=req.phone, message=req.message or "Test SMS from Agent Deal Hunter Android Gateway", agent_id="test_outbound")

@app.post("/api/sms/simulate-inbound")
def simulate_inbound_sms(req: SimulateInboundRequest):
    result = data_manager.record_inbound_sms(phone=req.phone, message=req.message, raw_payload={"simulated": True})
    agent = data_manager.find_agent_by_phone(req.phone)

    clean_in_phone = re.sub(r"\D", "", req.phone)[-10:]
    fixers = load_fixers()
    matched_fixer = next((f for f in fixers if re.sub(r"\D", "", f.get("agent_phone") or "")[-10:] == clean_in_phone), None) if clean_in_phone else None
    if matched_fixer:
        eval_res = lauren_engine.evaluate_inbound(matched_fixer, req.message)
        matched_fixer.setdefault("messages", []).append({
            "direction": "INBOUND",
            "sender": matched_fixer.get("agent_name", "Agent"),
            "text": req.message,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
        })
        matched_fixer["suggested_reply"] = eval_res.get("reply_text")
        save_fixers(fixers)

    lots = load_lots()
    matched_lot = next((l for l in lots if re.sub(r"\D", "", l.get("agent_phone") or "")[-10:] == clean_in_phone), None) if clean_in_phone else None
    if matched_lot:
        eval_res = lana_engine.evaluate_inbound(matched_lot, req.message)
        matched_lot.setdefault("messages", []).append({
            "direction": "INBOUND",
            "sender": matched_lot.get("agent_name", "Agent"),
            "text": req.message,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
        })
        matched_lot["suggested_reply"] = eval_res.get("reply_text")
        matched_lot["current_node"] = eval_res.get("node")
        matched_lot["status"] = eval_res.get("status", matched_lot.get("status"))
        save_lots(lots)

    return {
        "status": "success",
        "message": f"Inbound SMS simulated from {req.phone}!",
        "matched": bool(agent or matched_fixer or matched_lot),
        "agent": agent,
        "matched_fixer": matched_fixer,
        "matched_lot": matched_lot,
        "log": result.get("log"),
        "bot_result": result.get("bot_result")
    }

@app.post("/api/sms/send")
def send_sms_endpoint(req: SendSmsRequest):
    return send_sms(phone=req.phone, message=req.message, agent_id=req.agent_id, metadata=req.metadata)

# --- Bot & Underdog Model Endpoints ---
@app.get("/api/bot/settings")
def get_bot_cfg():
    return load_bot_settings()

@app.post("/api/bot/settings")
def set_bot_cfg(settings: Dict[str, Any]):
    save_bot_settings(settings)
    return {"status": "success", "settings": load_bot_settings()}

@app.get("/api/bot/summary")
def get_bot_summary_endpoint():
    return data_manager.get_bot_pipeline_summary()

@app.post("/api/bot/approve")
def approve_bot_suggestion_endpoint(req: ApproveBotRequest):
    approved_text = req.approved_text or req.custom_message
    return data_manager.approve_bot_suggestion(req.agent_id, approved_text)

@app.post("/api/bot/test-gemini")
def test_gemini_endpoint(req: TestGeminiRequest):
    return test_gemini_connection(req.api_key, req.model or "gemini-3.5-flash-lite")

@app.get("/api/bot/training")
def get_training_replies_endpoint():
    goldens = load_golden_replies()
    return {
        "count": len(goldens),
        "examples": goldens
    }

@app.post("/api/bot/training/add")
def add_training_reply_endpoint(entry: Dict[str, Any]):
    save_golden_reply(entry)
    return {"status": "success", "count": len(load_golden_replies())}

@app.get("/api/bot/training/scenarios")
def get_training_scenarios_endpoint():
    return {
        "scenarios": STANDARD_TRAINING_SCENARIOS
    }

@app.delete("/api/bot/training/{example_id}")
def delete_training_reply_endpoint(example_id: str):
    success = delete_golden_reply(example_id)
    return {"status": "success" if success else "error", "count": len(load_golden_replies())}

@app.post("/api/bot/training/test-generation")
def test_generation_endpoint(req: TestGenerateRequest):
    mock_agent = {"full_name": "Test Realtor", "first_name": "Realtor"}
    enhanced = polish_reply_with_gemini(req.node, req.template_reply, mock_agent, req.inbound_message)
    return {
        "status": "success",
        "node": req.node,
        "input": req.inbound_message,
        "base_script": req.template_reply,
        "generated_reply": enhanced
    }

@app.post("/api/bot/set-tier")
def set_agent_tier_endpoint(req: SetTierRequest):
    updated = data_manager.set_agent_tier(req.agent_id, req.tier)
    if not updated:
        raise HTTPException(status_code=404, detail="Agent not found")
    return {"status": "success", "agent": updated}

@app.get("/api/campaigns/due")
def get_due_campaigns_endpoint():
    return data_manager.get_due_campaigns()

@app.post("/api/campaigns/send-followup")
def send_campaign_followup_endpoint(req: SendFollowupRequest):
    return data_manager.send_campaign_followup(req.agent_id)

# --- Automated Cadence Scheduler Endpoints ---
@app.get("/api/scheduler/status")
def get_scheduler_status_endpoint():
    return cadence_scheduler.get_status()

@app.post("/api/scheduler/run-now")
def run_scheduler_now_endpoint():
    return cadence_scheduler.trigger_run_now()

@app.post("/api/scheduler/toggle")
def toggle_scheduler_endpoint(req: Dict[str, Any]):
    enabled = req.get("enabled", True)
    settings = load_bot_settings()
    settings["auto_cadence_followup_enabled"] = enabled
    save_bot_settings(settings)
    return {"status": "success", "enabled": enabled}

# --- Auto-Drip Outbound Queue Endpoints (Load & Go) ---
@app.post("/api/drip/start")
def start_drip_endpoint(req: StartDripRequest):
    with desk_reset_lock:
        return drip_engine.start_drip(
            desk=req.desk or "BROOKE",
            min_delay=req.min_delay or 60,
            max_delay=req.max_delay or 120,
            county=req.county,
            limit=req.limit
        )

@app.post("/api/drip/pause")
def pause_drip_endpoint():
    return drip_engine.pause_drip()

@app.post("/api/drip/stop")
def stop_drip_endpoint():
    return drip_engine.stop_drip()

@app.get("/api/drip/status")
def get_drip_status_endpoint():
    return drip_engine.get_status()

@app.get("/api/drip/log")
def get_drip_log_endpoint():
    from src.storage import load_json
    log_file = os.path.join(DATA_DIR, "drip_queue_log.json")
    return load_json(log_file, [])

# --- SMTP2GO Email Endpoints ---
@app.get("/api/email/settings")
def get_email_cfg():
    return load_email_settings()

@app.post("/api/email/settings")
def set_email_cfg(settings: Dict[str, Any]):
    save_email_settings(settings)
    return {"status": "success", "settings": settings}

@app.post("/api/email/test")
def test_email_cfg():
    return test_smtp_connection()

@app.post("/api/email/test-send")
def test_send_email_endpoint(req: TestEmailRequest):
    html = f"""
    <div style="font-family: Arial, sans-serif; padding: 20px; color: #1e293b; max-width: 600px; border: 1px solid #e2e8f0; border-radius: 12px;">
        <h2 style="color: #4f46e5; margin-top: 0;">✓ SMTP2GO Relay Working</h2>
        <p>This is a live test message dispatched from <strong>Agent Deal Hunter</strong>.</p>
        <div style="background: #f8fafc; padding: 14px; border-radius: 8px; border-left: 4px solid #4f46e5; margin: 16px 0;">
            <p style="margin: 0; font-size: 14px; color: #334155;"><strong>Message:</strong> {req.message}</p>
        </div>
        <p style="font-size: 11px; color: #64748b; margin-bottom: 0;">Dispatched via SMTP2GO at {time.strftime('%Y-%m-%d %H:%M:%S')}</p>
    </div>
    """
    return send_email(
        recipient_email=req.recipient_email,
        subject=req.subject or "SMTP2GO Relay Test - Agent Deal Hunter",
        html_body=html,
        agent_id="test_email"
    )

def _find_fixer_for_email(agent_id: str, metadata: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    fixers = load_fixers()
    if agent_id:
        for f in fixers:
            if f.get("id") == agent_id:
                return f
    addr = str((metadata or {}).get("address") or "").strip().lower()
    if addr:
        for f in fixers:
            if str(f.get("address") or "").strip().lower() == addr:
                return f
    return None

@app.get("/api/lauren/fixers/{fixer_id}/comp-report.pdf")
def get_fixer_comp_report_pdf(fixer_id: str):
    fixer = _find_fixer_for_email(fixer_id)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer not found")
    pdf_bytes = generate_comp_report_pdf(fixer)
    filename = build_comp_report_filename(fixer)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )

@app.post("/api/email/send")
def send_email_endpoint(req: SendEmailRequest):
    meta = dict(req.metadata or {})
    subj_lower = (req.subject or "").lower()
    is_loi = (meta.get("template") == "loi_offer") or ("loi" in subj_lower) or subj_lower.startswith("offer on ")
    attachments = None
    matched_fixer = None

    if is_loi:
        matched_fixer = _find_fixer_for_email(req.agent_id, meta)
        if matched_fixer:
            # Hard backend guardrail: never dispatch an offer email if ARV/offer is blank, 0, or unverified.
            guard_ok, guard_reason = validate_fixer_for_offer_dispatch(matched_fixer)
            if not guard_ok:
                fixers = load_fixers()
                for f in fixers:
                    if f.get("id") == matched_fixer.get("id"):
                        f["status"] = "Needs_Human"
                        f["needs_human_reason"] = f"Offer email blocked: {guard_reason}"
                        f["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        break
                save_fixers(fixers)
                return {
                    "status": "error",
                    "blocked": True,
                    "fixer_id": matched_fixer.get("id"),
                    "fixer_status": "Needs_Human",
                    "message": f"Offer email blocked by guardrail: {guard_reason} Lead flagged Needs_Human.",
                }
            pdf_bytes = generate_comp_report_pdf(matched_fixer, overrides=meta)
            filename = build_comp_report_filename(matched_fixer, overrides=meta)
            attachments = [{
                "filename": filename,
                "content": pdf_bytes,
                "mime_type": "application/pdf",
            }]
            # Auto-generate locked Johnathan Roberts LOI email on the backend for Lauren LOI dispatches
            # so Muse/API callers never improvise bullet-point copy or sign as Lauren.
            if not meta.get("custom_html"):
                locked_subj, locked_html = lauren_engine.generate_loi_offer_email(
                    matched_fixer,
                    offer_override=meta.get("offer_amount"),
                )
                req_subject = locked_subj
                req_html = locked_html
            else:
                req_subject = req.subject
                req_html = req.html_content
        else:
            req_subject = req.subject
            req_html = req.html_content
    else:
        req_subject = req.subject
        req_html = req.html_content

    kwargs = {
        "recipient_email": req.recipient_email,
        "subject": req_subject,
        "html_body": req_html,
        "agent_id": req.agent_id,
        "metadata": meta,
    }
    if attachments:
        kwargs["attachments"] = attachments
    result = send_email(**kwargs)

    # After LOI email succeeds for a fixer, load Step 4 Offer Heads-Up text into the SMS box
    # and advance the card to Stage 4 (OFFER_SENT) without auto-sending any SMS.
    if is_loi and matched_fixer and isinstance(result, dict) and result.get("status") == "success":
        fixers = load_fixers()
        target_fixer = next((f for f in fixers if f.get("id") == matched_fixer.get("id")), None)
        if target_fixer:
            offer_override = meta.get("offer_amount")
            heads_up_sms = lauren_engine.generate_offer_heads_up_sms(target_fixer, offer_override=offer_override)
            target_fixer["suggested_reply"] = heads_up_sms
            target_fixer["current_node"] = "OFFER_SENT"
            target_fixer["status"] = "OFFER_SENT"
            target_fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save_fixers(fixers)
            result = dict(result)
            result["fixer_updated"] = True
            result["fixer_id"] = target_fixer.get("id")
            result["offer_heads_up_sms"] = heads_up_sms

    return result

# --- PandaDoc Endpoints ---
@app.get("/api/pandadoc/settings")
def get_pandadoc_cfg():
    return load_pandadoc_settings()

@app.post("/api/pandadoc/settings")
def set_pandadoc_cfg(settings: Dict[str, Any]):
    save_pandadoc_settings(settings)
    return {"status": "success", "settings": settings}

@app.post("/api/pandadoc/test")
def test_pandadoc_cfg(req: Optional[TestPandadocRequest] = None):
    mode = req.mode if req else None
    key = req.key if req else None
    return test_pandadoc_connection(mode_override=mode, key_override=key)

@app.get("/api/property/parcel-lookup")
def property_parcel_lookup_endpoint(
    address: str,
    city: str = "",
    zip: str = "",
    fixer_id: str = "",
    agent_id: str = "",
):
    from src.fl_parcel_lookup import lookup_florida_parcel

    result = lookup_florida_parcel(address, city, zip)

    # Persist/cache verified parcel data onto fixer or agent record when an ID is supplied
    if result.get("verified"):
        try:
            if fixer_id:
                fixers = load_fixers()
                fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
                if fixer is not None:
                    if result.get("apn"):
                        fixer["apn"] = result["apn"]
                    if result.get("seller_name"):
                        fixer["seller_name"] = result["seller_name"]
                    if result.get("legal_description"):
                        fixer["legal_description"] = result["legal_description"]
                    if result.get("county"):
                        fixer["county"] = result["county"]
                    if result.get("phy_zip") and not re.match(r"^3[2-4]\d{3}$", str(fixer.get("zip") or "").strip()):
                        fixer["zip"] = result["phy_zip"]
                    fixer["parcel_verified"] = True
                    save_fixers(fixers)
            elif agent_id:
                agent = data_manager.get_agent(agent_id)
                if agent is not None:
                    if result.get("county"):
                        agent["county"] = result["county"]
                    listings = agent.get("listings") or []
                    if listings:
                        if result.get("apn"):
                            listings[0]["apn"] = result["apn"]
                        if result.get("seller_name"):
                            listings[0]["owner_name"] = result["seller_name"]
                        if result.get("legal_description"):
                            listings[0]["legal_description"] = result["legal_description"]
                        listings[0]["parcel_verified"] = True
                    data_manager.save_agent(agent)
        except Exception as cache_err:
            print(f"[WARN] Parcel cache persist skipped: {cache_err}")

    return result


@app.post("/api/contract/pdf")
async def download_contract_pdf(payload: ContractPayload):
    try:
        safe_addr = re.sub(r'[^a-zA-Z0-9_-]', '_', payload.property_address)
        if payload.contract_type == "loi":
            html = generate_loi_html(payload.dict(), for_pandadoc=False)
            filename = f"LOI_{safe_addr}.pdf"
            pdf_bytes = await generate_contract_pdf_bytes(html)
        else:
            contract_dict = payload.dict()
            matched_lot = None
            if payload.agent_id:
                matched_lot = next((l for l in load_lots() if l.get("id") == payload.agent_id), None)
            if payload.contract_type == "vacant_land" or matched_lot is not None:
                from src.vac14_filler import fill_official_vac14_pdf
                if matched_lot and not contract_dict.get("agent_phone"):
                    contract_dict["agent_phone"] = matched_lot.get("agent_phone") or ""
                if not contract_dict.get("title_company") or contract_dict.get("title_company") == "Title Insights":
                    contract_dict["title_company"] = "TBD"
                filename = f"VAC14_Offer_{safe_addr}.pdf"
                pdf_bytes = fill_official_vac14_pdf(contract_dict)
            else:
                from src.farbar_filler import fill_official_farbar_pdf
                filename = f"FARBAR_ASIS_{safe_addr}.pdf"
                pdf_bytes = fill_official_farbar_pdf(contract_dict)

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'}
        )
    except Exception as e:
        import traceback
        print(f"[ERROR] /api/contract/pdf failed: {repr(e)}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"PDF rendering failed: {repr(e)}")

@app.post("/api/contract/farbar/email")
def send_farbar_email_with_comps_endpoint(payload: ContractPayload):
    """
    Locked Pair 2 — Emails the pre-filled 14-page Florida FAR/BAR As-Is PDF +
    Comp Report PDF directly via SMTP2GO, enforces the ARV/offer guardrail,
    auto-fills Florida Parcel GIS data if missing, and loads the Pair 2 heads-up SMS.
    """
    from src.farbar_filler import fill_official_farbar_pdf
    from src.fl_parcel_lookup import lookup_florida_parcel

    contract_dict = payload.dict()
    matched_fixer = _find_fixer_for_email(payload.agent_id, {"address": payload.property_address})

    recipient_email = (payload.recipient_email or (matched_fixer.get("agent_email") if matched_fixer else "") or "").strip()
    if not recipient_email or "@" not in recipient_email:
        return {"status": "error", "message": "Valid recipient agent email is required."}

    if matched_fixer:
        guard_ok, guard_reason = validate_fixer_for_offer_dispatch(matched_fixer)
        if not guard_ok:
            fixers = load_fixers()
            for f in fixers:
                if f.get("id") == matched_fixer.get("id"):
                    f["status"] = "Needs_Human"
                    f["needs_human_reason"] = f"Contract email blocked: {guard_reason}"
                    f["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    break
            save_fixers(fixers)
            return {
                "status": "error",
                "blocked": True,
                "fixer_id": matched_fixer.get("id"),
                "fixer_status": "Needs_Human",
                "message": f"Contract email blocked by guardrail: {guard_reason} Lead flagged Needs_Human.",
            }

        # Populate missing offer/address/agent fields from fixer record if called directly by Muse
        uw = matched_fixer.get("underwriting") or {}
        if not contract_dict.get("purchase_price") or float(contract_dict["purchase_price"]) <= 0:
            contract_dict["purchase_price"] = float(uw.get("offer_price") or uw.get("dispo_target") or 0)
        if not contract_dict.get("escrow_deposit") or float(contract_dict["escrow_deposit"]) <= 0:
            contract_dict["escrow_deposit"] = round(float(contract_dict["purchase_price"]) * 0.01, 2)
        if not contract_dict.get("property_address"):
            contract_dict["property_address"] = matched_fixer.get("address") or ""
        if not contract_dict.get("city"):
            contract_dict["city"] = matched_fixer.get("city") or ""
        if not contract_dict.get("county"):
            contract_dict["county"] = matched_fixer.get("county") or ""
        if not contract_dict.get("zip"):
            contract_dict["zip"] = matched_fixer.get("zip") or ""
        if not contract_dict.get("agent_name") or contract_dict.get("agent_name") == "Listing Agent":
            contract_dict["agent_name"] = matched_fixer.get("agent_name") or "Listing Agent"
        if not contract_dict.get("brokerage_name") or contract_dict.get("brokerage_name") == "Listing Brokerage":
            contract_dict["brokerage_name"] = matched_fixer.get("brokerage") or "Listing Brokerage"
        if not contract_dict.get("seller_name"):
            contract_dict["seller_name"] = matched_fixer.get("seller_name") or ""
        if not contract_dict.get("apn"):
            contract_dict["apn"] = matched_fixer.get("apn") or ""
        if not contract_dict.get("legal_description"):
            contract_dict["legal_description"] = matched_fixer.get("legal_description") or ""

        # Auto-run FL Parcel GIS lookup if key legal fields are still blank
        if not (contract_dict.get("apn") and contract_dict.get("seller_name") and contract_dict.get("legal_description")):
            try:
                gis = lookup_florida_parcel(
                    contract_dict.get("property_address", ""),
                    contract_dict.get("city", ""),
                    contract_dict.get("zip", ""),
                )
                if gis.get("verified"):
                    if not contract_dict.get("apn") and gis.get("apn"):
                        contract_dict["apn"] = gis["apn"]
                    if not contract_dict.get("seller_name") and gis.get("seller_name"):
                        contract_dict["seller_name"] = gis["seller_name"]
                    if not contract_dict.get("legal_description") and gis.get("legal_description"):
                        contract_dict["legal_description"] = gis["legal_description"]
                    if (not contract_dict.get("county") or str(contract_dict["county"]).upper() == "FL") and gis.get("county"):
                        contract_dict["county"] = gis["county"]
                    if gis.get("phy_zip") and not re.match(r"^3[2-4]\d{3}$", str(contract_dict.get("zip") or "").strip()):
                        contract_dict["zip"] = gis["phy_zip"]
            except Exception as gis_err:
                print(f"[WARN] Auto parcel lookup during FAR/BAR email skipped: {gis_err}")

    if not contract_dict.get("purchase_price") or float(contract_dict["purchase_price"]) <= 0:
        return {"status": "error", "message": "Purchase price must be greater than zero."}

    offer_amount = float(contract_dict["purchase_price"])
    insp_days = int(contract_dict.get("inspection_days") or 7)
    close_timeline = str(contract_dict.get("closing_timeline") or "21 days or sooner").strip() or "21 days or sooner"
    acc_days = int(contract_dict.get("acceptance_days") or 3)

    # 1. Check if this dispatch is for a Lana vacant lot (when not a Lauren fixer)
    matched_lot = None
    if not matched_fixer and payload.agent_id:
        _all_lots = load_lots()
        matched_lot = next((l for l in _all_lots if l.get("id") == payload.agent_id), None)

    # 2. Generate filled offer PDF (VAC-14 Vacant Land Contract for Lana lots; ASIS-7x FAR/BAR for Lauren fixers)
    safe_addr = re.sub(r"[^a-zA-Z0-9_-]", "_", str(contract_dict.get("property_address") or "Property"))
    if matched_lot:
        from src.vac14_filler import fill_official_vac14_pdf
        if not contract_dict.get("agent_phone"):
            contract_dict["agent_phone"] = matched_lot.get("agent_phone") or ""
        if not contract_dict.get("title_company") or contract_dict.get("title_company") == "Title Insights":
            contract_dict["title_company"] = "TBD"
        vac14_pdf_bytes = fill_official_vac14_pdf(contract_dict)
        attachments = [{
            "filename": f"Cash_Offer_{safe_addr}.pdf",
            "content": vac14_pdf_bytes,
            "mime_type": "application/pdf",
        }]
        meta = {
            "desk": "LANA",
            "template": "lot_written_offer",
            "address": contract_dict.get("property_address") or "",
            "offer_amount": offer_amount,
            "inspection_days": insp_days,
            "closing_timeline": close_timeline,
            "acceptance_days": acc_days,
        }
        subject, html_body = lana_engine.generate_contract_offer_email(
            matched_lot,
            offer_override=offer_amount,
            inspection_days=insp_days,
            closing_timeline=close_timeline,
            acceptance_days=acc_days,
        )
    else:
        farbar_pdf_bytes = fill_official_farbar_pdf(contract_dict)
        attachments = [{
            "filename": f"FARBAR_ASIS_{safe_addr}.pdf",
            "content": farbar_pdf_bytes,
            "mime_type": "application/pdf",
        }]

        # Generate and attach Comp Report PDF + build Locked Pair 2 Email (Lauren)
        email_ctx = matched_fixer or {
            "agent_name": contract_dict.get("agent_name") or "Listing Agent",
            "address": contract_dict.get("property_address") or "Property",
            "underwriting": {"offer_price": offer_amount, "arv": 0, "total_rehab": 0},
        }
        meta = {
            "desk": "LAUREN",
            "template": "farbar_offer",
            "address": contract_dict.get("property_address") or "",
            "offer_amount": offer_amount,
            "inspection_days": insp_days,
            "closing_timeline": close_timeline,
            "acceptance_days": acc_days,
        }
        if matched_fixer:
            comp_pdf_bytes = generate_comp_report_pdf(matched_fixer, overrides=meta)
            comp_filename = build_comp_report_filename(matched_fixer, overrides=meta)
            attachments.append({
                "filename": comp_filename,
                "content": comp_pdf_bytes,
                "mime_type": "application/pdf",
            })

        subject, html_body = lauren_engine.generate_farbar_offer_email(
            email_ctx,
            offer_override=offer_amount,
            inspection_days=insp_days,
            closing_timeline=close_timeline,
            acceptance_days=acc_days,
        )

    result = send_email(
        recipient_email=recipient_email,
        subject=subject,
        html_body=html_body,
        agent_id=payload.agent_id or (matched_fixer.get("id") if matched_fixer else ""),
        metadata=meta,
        attachments=attachments,
    )

    # 3. On success, cache parcel data, advance status, and dispatch/load heads-up SMS
    if matched_fixer and isinstance(result, dict) and result.get("status") == "success":
        fixers = load_fixers()
        target_fixer = next((f for f in fixers if f.get("id") == matched_fixer.get("id")), None)
        if target_fixer:
            if contract_dict.get("apn"):
                target_fixer["apn"] = contract_dict["apn"]
            if contract_dict.get("seller_name"):
                target_fixer["seller_name"] = contract_dict["seller_name"]
            if contract_dict.get("legal_description"):
                target_fixer["legal_description"] = contract_dict["legal_description"]
            if contract_dict.get("county"):
                target_fixer["county"] = contract_dict["county"]
            heads_up_sms = lauren_engine.generate_farbar_heads_up_sms(target_fixer, offer_override=offer_amount)
            phone = (target_fixer.get("agent_phone") or "").strip()
            sms_sent = False
            if phone:
                sms_res = send_sms(
                    phone=phone,
                    message=heads_up_sms,
                    agent_id=target_fixer.get("id"),
                    metadata={"desk": "LAUREN", "trigger": "farbar_heads_up"},
                )
                sms_sent = isinstance(sms_res, dict) and sms_res.get("status") == "success"
                target_fixer.setdefault("messages", []).append({
                    "direction": "OUTBOUND",
                    "sender": "Lauren",
                    "text": heads_up_sms,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
            target_fixer["suggested_reply"] = heads_up_sms
            target_fixer["current_node"] = "FARBAR_SENT"
            target_fixer["status"] = "FARBAR_SENT"
            target_fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save_fixers(fixers)
            result = dict(result)
            result["fixer_updated"] = True
            result["fixer_id"] = target_fixer.get("id")
            result["farbar_heads_up_sms"] = heads_up_sms
            result["sms_auto_sent"] = sms_sent
    elif matched_lot and isinstance(result, dict) and result.get("status") == "success":
        lots = load_lots()
        target_lot = next((l for l in lots if l.get("id") == matched_lot.get("id")), None)
        if target_lot:
            if contract_dict.get("apn"):
                target_lot["parcel_id"] = contract_dict["apn"]
                target_lot["apn"] = contract_dict["apn"]
            if contract_dict.get("seller_name"):
                target_lot["seller_name"] = contract_dict["seller_name"]
            if contract_dict.get("legal_description"):
                target_lot["legal_description"] = contract_dict["legal_description"]
            if contract_dict.get("county"):
                target_lot["county"] = contract_dict["county"]

            heads_up_sms = lana_engine.generate_contract_offer_heads_up_sms(target_lot, offer_override=offer_amount)
            phone = (target_lot.get("agent_phone") or "").strip()
            sms_sent = False
            if phone:
                sms_res = send_sms(
                    phone=phone,
                    message=heads_up_sms,
                    agent_id=target_lot.get("id"),
                    metadata={"desk": "LANA", "trigger": "written_offer_heads_up"},
                )
                sms_sent = isinstance(sms_res, dict) and sms_res.get("status") == "success"
                target_lot.setdefault("messages", []).append({
                    "direction": "OUTBOUND",
                    "sender": "Lana",
                    "text": heads_up_sms,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
            target_lot["status"] = "OFFER_SENT"
            target_lot["last_outbound_date"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save_lots(lots)
            result = dict(result)
            result["lot_updated"] = True
            result["lot_id"] = target_lot.get("id")
            result["offer_heads_up_sms"] = heads_up_sms
            result["sms_auto_sent"] = sms_sent

    return result


@app.post("/api/contract/pandadoc/send")
async def send_pandadoc_contract_endpoint(payload: ContractPayload):
    if payload.contract_type == "loi":
        return {
            "status": "error",
            "message": "LOIs do not require PandaDoc. Please dispatch your LOI directly to the agent via Cellular SMS or Email."
        }
    contract_dict = payload.dict()
    effective_contract_type = payload.contract_type
    matched_fixer_pre = _find_fixer_for_email(payload.agent_id, {"address": payload.property_address})
    if not matched_fixer_pre and payload.agent_id:
        matched_lot_pre = next((l for l in load_lots() if l.get("id") == payload.agent_id), None)
        if matched_lot_pre:
            effective_contract_type = "vacant_land"
            if not contract_dict.get("agent_phone"):
                contract_dict["agent_phone"] = matched_lot_pre.get("agent_phone") or ""
            if not contract_dict.get("title_company") or contract_dict.get("title_company") == "Title Insights":
                contract_dict["title_company"] = "TBD"
    result = await dispatch_pandadoc_contract(contract_dict, contract_type=effective_contract_type)
    if isinstance(result, dict) and result.get("status") == "success":
        matched_fixer = _find_fixer_for_email(payload.agent_id, {"address": payload.property_address})
        if matched_fixer:
            fixers = load_fixers()
            target_fixer = next((f for f in fixers if f.get("id") == matched_fixer.get("id")), None)
            if target_fixer:
                heads_up_sms = lauren_engine.generate_pandadoc_heads_up_sms(target_fixer)
                target_fixer["suggested_reply"] = heads_up_sms
                target_fixer["current_node"] = "CONTRACT_SENT"
                target_fixer["status"] = "CONTRACT_SENT"
                target_fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
                save_fixers(fixers)
                result = dict(result)
                result["fixer_updated"] = True
                result["fixer_id"] = target_fixer.get("id")
                result["pandadoc_heads_up_sms"] = heads_up_sms
        else:
            # Check if this PandaDoc dispatch is for a Lana vacant lot
            lots = load_lots()
            target_lot = next((l for l in lots if l.get("id") == payload.agent_id), None)
            if target_lot:
                heads_up_sms = lana_engine.generate_pandadoc_heads_up_sms(target_lot)
                phone = (target_lot.get("agent_phone") or "").strip()
                sms_res = None
                if phone:
                    sms_res = send_sms(phone=phone, message=heads_up_sms, agent_id=target_lot.get("id"), metadata={"desk": "LANA", "trigger": "pandadoc_heads_up"})
                    target_lot.setdefault("messages", []).append({
                        "direction": "OUTBOUND",
                        "sender": "Lana",
                        "text": heads_up_sms,
                        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
                    })
                target_lot["status"] = "CONTRACT_SENT"
                target_lot["last_outbound_date"] = time.strftime("%Y-%m-%d %H:%M:%S")
                save_lots(lots)
                result = dict(result)
                result["lot_updated"] = True
                result["lot_id"] = target_lot.get("id")
                result["pandadoc_heads_up_sms"] = heads_up_sms
                result["sms_res"] = sms_res
    return result

@app.get("/api/outreach/history")
def get_outreach_log():
    return data_manager.get_outreach_history()

@app.post("/api/upload-csv")
async def upload_csv_file(file: UploadFile = File(...)):
    if not file.filename.endswith(".csv"):
        return {"status": "error", "message": "Only CSV files are supported"}
    dest_path = os.path.join(DATA_DIR, file.filename)
    with open(dest_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    data_manager.refresh()
    total_agents = len(data_manager.get_all_agents())
    return {
        "status": "success", 
        "message": f"Successfully loaded and enriched {file.filename}! Pipeline now has {total_agents} active agents ready for outreach.",
        "total_agents": total_agents
    }

# --- Lauren's On-Market Fixer Desk Endpoints ---

@app.get("/api/fixers")
def get_fixers_endpoint(status: Optional[str] = None):
    fixers = load_fixers()
    if status and status.strip():
        target = status.strip().lower()
        return [f for f in fixers if str(f.get("status") or "").strip().lower() == target]
    return fixers

@app.post("/api/fixers/{fixer_id}/status")
def update_fixer_status_endpoint(fixer_id: str, req: UpdateFixerStatusRequest):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")
    fixer["status"] = req.status.strip()
    if req.reason is not None:
        fixer["needs_human_reason"] = req.reason.strip()
    fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_fixers(fixers)
    return {"status": "success", "fixer": fixer}

@app.post("/api/fixers/ingest")
def ingest_fixer_endpoint(req: IngestFixerRequest):
    fixers = load_fixers()
    payload = req.dict()
    fixer_state = lauren_engine.get_initial_fixer_state(payload)
    opening_hook = lauren_engine.generate_opening_hook(fixer_state)
    fixer_state["opening_hook"] = opening_hook
    fixer_state["suggested_reply"] = opening_hook
    if payload.get("photo_urls"):
        fixer_state["photo_urls"] = [u for u in payload["photo_urls"] if isinstance(u, str) and u.startswith("http")][:8]
    fixer_state["summary_for_outreach"] = str(payload.get("summary_for_outreach") or "").strip()
    fixer_state["red_flags"] = list(payload.get("red_flags") or [])
    if payload.get("status"):
        fixer_state["status"] = str(payload["status"]).strip()

    # Prepend or update existing
    fixers = [f for f in fixers if f.get("address", "").lower() != req.address.lower()]
    fixers.insert(0, fixer_state)
    save_fixers(fixers)
    return {"status": "success", "fixer": fixer_state, "count": len(fixers)}

@app.post("/api/fixers/ingest-bulk")
def ingest_bulk_fixers_endpoint(req: IngestBulkFixersRequest):
    if req.auto_pipeline:
        started = enqueue_intake_batch(req.listings, source=req.source or "extension")
        return {
            "status": "queued" if started else "busy",
            "message": (
                f"Queued {len(req.listings)} listings for Stage 1 Fixer Triage -> Stage 2 Auto-Underwriting."
                if started
                else "An intake pipeline batch is already running. Try again once it completes."
            ),
            "queued_count": len(req.listings) if started else 0,
            "intake_status": get_intake_status(),
        }

    fixers = load_fixers()
    existing_addrs = {f.get("address", "").lower() for f in fixers}
    added_count = 0

    for item in req.listings:
        addr = (item.get("address") or "").strip()
        if not addr:
            continue
        fixer_state = lauren_engine.get_initial_fixer_state(item)
        opening_hook = lauren_engine.generate_opening_hook(fixer_state)
        fixer_state["opening_hook"] = opening_hook
        fixer_state["suggested_reply"] = opening_hook
        if isinstance(item.get("photo_urls"), list):
            fixer_state["photo_urls"] = [u for u in item["photo_urls"] if isinstance(u, str) and u.startswith("http")][:8]
        fixer_state["summary_for_outreach"] = str(item.get("summary_for_outreach") or "").strip()
        fixer_state["red_flags"] = list(item.get("red_flags") or [])
        if item.get("status"):
            fixer_state["status"] = str(item["status"]).strip()

        if addr.lower() in existing_addrs:
            fixers = [f if f.get("address", "").lower() != addr.lower() else fixer_state for f in fixers]
        else:
            fixers.insert(0, fixer_state)
            existing_addrs.add(addr.lower())
            added_count += 1

    save_fixers(fixers)
    data_manager.refresh()
    return {
        "status": "success",
        "message": f"Successfully ingested {len(req.listings)} fixer listings into Lauren's Desk!",
        "total_fixers": len(fixers),
        "newly_added": added_count
    }

# --- Intake Saved Searches & City Auto-Rotation Endpoints ---

@app.get("/api/intake/saved-searches")
def get_saved_searches_endpoint():
    return load_saved_searches()

@app.post("/api/intake/saved-searches")
def add_saved_search_endpoint(req: AddSavedSearchRequest):
    try:
        cfg = add_saved_search(label=req.label, url=req.url, city=req.city or "")
        return {"status": "success", "config": cfg}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

@app.delete("/api/intake/saved-searches/{search_id}")
def delete_saved_search_endpoint(search_id: str):
    cfg = remove_saved_search(search_id)
    return {"status": "success", "config": cfg}

@app.post("/api/intake/schedule")
def update_intake_schedule_endpoint(req: UpdateIntakeScheduleRequest):
    cfg = update_schedule_settings(req.dict(exclude_none=True))
    return {"status": "success", "config": cfg}

@app.post("/api/intake/next-city")
def pop_next_city_endpoint(advance: bool = True):
    return pop_next_rotation_searches(advance=advance)

@app.get("/api/intake/status")
def get_intake_status_endpoint():
    return get_intake_status()

@app.post("/api/fixers/calculate-mao")
def calculate_fixer_mao_endpoint(req: CalculateFixerMaoRequest):
    return calculate_trojan_horse_mao(
        arv=req.arv,
        sqft=req.sqft,
        rehab_per_sqft=req.rehab_per_sqft if req.rehab_per_sqft is not None else 35.0,
        high_ticket_total=req.high_ticket_total or 0.0,
        closing_cost_pct=req.closing_cost_pct if req.closing_cost_pct is not None else 0.02,
        carrying_cost_pct=req.carrying_cost_pct if req.carrying_cost_pct is not None else 0.02,
        commission_pct=req.commission_pct if req.commission_pct is not None else 0.05,
        flipper_profit_pct=req.flipper_profit_pct if req.flipper_profit_pct is not None else 0.15,
        wholesale_fee=req.wholesale_fee if req.wholesale_fee is not None else 10000.0
    )

@app.post("/api/fixers/{fixer_id}/apply-calculator")
def apply_calculator_to_fixer_endpoint(fixer_id: str, req: CalculateFixerMaoRequest):
    """
    Runs John's 407-Flips-Calculator math and persists the adjusted underwriting
    (ARV, rehab tier/rate, high ticket, Dispo Price/MAO, wholesale fee, contract Offer Price)
    onto the fixer card (typically run after offer/LOI to adjust numbers for the contract).
    """
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")

    rehab_rate = req.rehab_per_sqft if req.rehab_per_sqft is not None else 35.0
    ws_fee = req.wholesale_fee if req.wholesale_fee is not None else 10000.0
    calc = calculate_trojan_horse_mao(
        arv=req.arv,
        sqft=req.sqft,
        rehab_per_sqft=rehab_rate,
        high_ticket_total=req.high_ticket_total or 0.0,
        closing_cost_pct=req.closing_cost_pct if req.closing_cost_pct is not None else 0.02,
        carrying_cost_pct=req.carrying_cost_pct if req.carrying_cost_pct is not None else 0.02,
        commission_pct=req.commission_pct if req.commission_pct is not None else 0.05,
        flipper_profit_pct=req.flipper_profit_pct if req.flipper_profit_pct is not None else 0.15,
        wholesale_fee=ws_fee,
    )
    if "error" in calc:
        raise HTTPException(status_code=400, detail=calc["error"])

    existing_uw = fixer.get("underwriting") or {}
    for preserve_key in ("comps", "completed_capex", "one_line_justification", "arv_below_as_is_flag", "sanity_warnings"):
        if preserve_key in existing_uw:
            calc[preserve_key] = existing_uw[preserve_key]
    if req.rehab_tier:
        calc["rehab_tier"] = req.rehab_tier

    mao_val = calc["dispo_target"]
    calc["clean_cash_offer"] = float(int((mao_val * 0.96 + 50.0) // 100) * 100)
    calc["inspection_offer"] = mao_val
    calc["terms_offer"] = float(int((req.arv * 0.68 + 50.0) // 100) * 100)

    fixer["effective_arv"] = calc["arv"]
    fixer["sqft"] = calc["sqft"]
    fixer["underwriting"] = calc
    fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_fixers(fixers)
    return {"status": "success", "calc": calc, "fixer": fixer}

@app.post("/api/fixers/{fixer_id}/send-sms")
def send_fixer_sms_endpoint(fixer_id: str, req: SendFixerSmsRequest):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")
    phone = fixer.get("agent_phone")
    if not phone:
        return {"status": "error", "message": "No phone number available for listing agent"}
    
    msg = req.message or fixer.get("suggested_reply") or fixer.get("opening_hook")
    res = send_sms(phone=phone, message=msg, agent_id=fixer_id)
    
    if "messages" not in fixer: fixer["messages"] = []
    sent_bubbles = (res.get("bubbles") if isinstance(res, dict) and res.get("bubbles") else [msg])
    for b_text in sent_bubbles:
        fixer["messages"].append({
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "direction": "OUTBOUND",
            "sender": "Lauren",
            "text": b_text
        })
    if fixer.get("status") not in ("OFFER_SENT", "FARBAR_SENT", "CONTRACT_SENT", "Needs_Human"):
        fixer["status"] = "OUTREACH_SENT"
    fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_fixers(fixers)
    return {"status": "success", "res": res, "fixer": fixer}

@app.post("/api/fixers/{fixer_id}/spin-hook")
def spin_fixer_hook_endpoint(fixer_id: str):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")
    new_hook = lauren_engine.generate_opening_hook(fixer)
    fixer["opening_hook"] = new_hook
    outbound_count = len([m for m in fixer.get("messages", []) if m.get("direction") == "OUTBOUND"])
    if outbound_count == 0 or fixer.get("current_node") == "OPENING_HOOK":
        fixer["suggested_reply"] = new_hook
    save_fixers(fixers)
    return {"status": "success", "opening_hook": new_hook, "suggested_reply": fixer.get("suggested_reply")}

@app.post("/api/fixers/{fixer_id}/inbound")
def evaluate_fixer_inbound_endpoint(fixer_id: str, req: FixerInboundRequest):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")
    
    if "messages" not in fixer: fixer["messages"] = []
    last_in = next((m for m in reversed(fixer["messages"]) if m.get("direction") == "INBOUND"), None)
    already_evaluated = bool(
        last_in
        and (last_in.get("text") or "").strip() == (req.message or "").strip()
        and (fixer.get("suggested_reply") is not None)
    )
    if already_evaluated:
        eval_res = {
            "action": "SUGGEST",
            "reply_text": fixer.get("suggested_reply") or "",
            "node": fixer.get("current_node") or "OPENING_HOOK",
            "reason": "Returned already-evaluated webhook reply (idempotent).",
        }
        return {"status": "success", "eval": eval_res, "fixer": fixer}

    fixer["messages"].append({
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "direction": "INBOUND",
        "sender": fixer.get("agent_name", "Agent"),
        "text": req.message
    })
    
    eval_res = lauren_engine.evaluate_inbound(fixer, req.message)
    fixer["suggested_reply"] = eval_res.get("reply_text")
    fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_fixers(fixers)
    return {"status": "success", "eval": eval_res, "fixer": fixer}

@app.post("/api/fixers/{fixer_id}/send-standing-loi")
def send_fixer_standing_loi_endpoint(fixer_id: str):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")

    phone = fixer.get("agent_phone")
    if not phone:
        return {"status": "error", "message": "No phone number available for listing agent"}

    sms_text = lauren_engine.generate_loi_sms(fixer)
    sms_res = send_sms(phone=phone, message=sms_text, agent_id=fixer_id)
    if "messages" not in fixer: fixer["messages"] = []
    fixer["messages"].append({
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "direction": "OUTBOUND",
        "sender": "Lauren",
        "text": sms_text
    })

    if fixer.get("status") not in ("OFFER_SENT", "FARBAR_SENT", "CONTRACT_SENT", "Needs_Human"):
        fixer["status"] = "OUTREACH_SENT"
    fixer["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_fixers(fixers)
    return {"status": "success", "sms_text": sms_text, "sms_res": sms_res, "fixer": fixer}

@app.post("/api/fixers/{fixer_id}/reset-flow")
def reset_fixer_flow_endpoint(fixer_id: str):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")
    fixer["current_node"] = "OPENING_HOOK"
    fixer["agent_repair_estimate"] = None
    fixer["agent_arv_estimate"] = None
    fixer["standing_loi_sent"] = False
    fixer["status"] = "NEW"
    fixer["suggested_reply"] = fixer.get("opening_hook")
    fixer["messages"] = []
    save_fixers(fixers)
    return {"status": "success", "fixer": fixer}

@app.post("/api/fixers/{fixer_id}/phone")
def update_fixer_phone_endpoint(fixer_id: str, req: UpdateFixerPhoneRequest):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")
    fixer["agent_phone"] = req.phone.strip()
    save_fixers(fixers)
    return {"status": "success", "fixer": fixer}

@app.post("/api/fixers/{fixer_id}/email")
def update_fixer_email_endpoint(fixer_id: str, req: UpdateLotEmailRequest):
    fixers = load_fixers()
    fixer = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not fixer:
        raise HTTPException(status_code=404, detail="Fixer listing not found")
    fixer["agent_email"] = req.email.strip()
    save_fixers(fixers)
    return {"status": "success", "fixer": fixer}

@app.post("/api/fixers/push-phone")
def push_phone_endpoint(req: PushPhoneRequest):
    fixers = load_fixers()
    clean_phone = req.phone.strip()
    matched = []
    
    agent_query = (req.agent_name or "").lower().strip()
    # Remove honorifics/commas/noise from query like "PA", "LLC", "Realtor"
    agent_tokens = [t for t in re.sub(r'[^a-zA-Z0-9\s]', ' ', agent_query).split() if t not in ["pa", "llc", "inc", "realtor", "agent", "phone", "fl", "florida"]]
    
    for f in fixers:
        match = False
        f_agent = (f.get("agent_name") or "").lower()
        f_addr = (f.get("address") or "").lower()
        
        if req.fixer_id and f.get("id") == req.fixer_id:
            match = True
        elif req.address and req.address.lower() in f_addr:
            match = True
        elif agent_tokens and all(token in f_agent for token in agent_tokens):
            match = True
        elif agent_tokens and any(token in f_agent for token in agent_tokens if len(token) >= 4):
            match = True
            
        if match:
            f["agent_phone"] = clean_phone
            f["phone_lookup_source"] = "GOOGLE_SEARCH_EXTENSION"
            matched.append(f)
            
    if matched:
        save_fixers(fixers)
        return {
            "status": "success",
            "message": f"Attached {clean_phone} to {len(matched)} listing(s) ({matched[0].get('agent_name')})",
            "matched_count": len(matched),
            "phone": clean_phone
        }

    # Also check Brooke's Realtor Network agents
    for aid, a in data_manager.cached_agents.items():
        a_name = (a.get("full_name") or "").lower()
        if agent_tokens and all(token in a_name for token in agent_tokens):
            data_manager.edit_agent(aid, {"phone": clean_phone, "phone_lookup_source": "GOOGLE_SEARCH_EXTENSION"})
            return {
                "status": "success",
                "message": f"Attached {clean_phone} to {a.get('full_name')} (Brooke's Realtor Network)",
                "matched_count": 1,
                "phone": clean_phone
            }

    return {"status": "not_found", "message": f"Could not find matching fixer card or agent for '{req.agent_name}'"}

@app.delete("/api/fixers")
@app.post("/api/fixers/clear")
def clear_all_fixers_endpoint():
    return clear_selected_desk("LAUREN")

@app.delete("/api/fixers/{fixer_id}")
def delete_fixer_endpoint(fixer_id: str):
    from src.desk_reset import is_locked_test_record
    fixers = load_fixers()
    target = next((f for f in fixers if f.get("id") == fixer_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Fixer not found")
    if is_locked_test_record(target):
        raise HTTPException(status_code=403, detail=f"{target.get('address') or fixer_id} is a locked test property and cannot be deleted.")
    fixers = [f for f in fixers if f.get("id") != fixer_id]
    save_fixers(fixers)
    return {"status": "success", "message": f"Fixer {fixer_id} removed"}

# -------------------------------------------------------------
# Lana Desk Endpoints (On-Market Infill Land Specialist)
# -------------------------------------------------------------

@app.get("/api/lana/lots")
def get_lana_lots_endpoint(county: Optional[str] = None):
    lots = load_lots()
    if county and county != "ALL":
        lots = [l for l in lots if (l.get("county") or "").upper() == county.upper()]
    
    total_count = len(lots)
    qualified_count = len([l for l in lots if l.get("qualifies_infill")])
    lois_sent_count = len([l for l in lots if l.get("loi_sent") or l.get("status") in ["LOI_OFFER_SENT", "STANDING_LOI_SENT"]])
    engaged_count = len([l for l in lots if len([m for m in l.get("messages", []) if m.get("direction") == "INBOUND"]) > 0])
    target_offer_vol = sum(float(l.get("underwriting", {}).get("target_offer") or 0.0) for l in lots)
    
    return {
        "status": "success",
        "lots": lots,
        "metrics": {
            "total_count": total_count,
            "qualified_count": qualified_count,
            "lois_sent_count": lois_sent_count,
            "engaged_count": engaged_count,
            "target_offer_volume": round(target_offer_vol, 2)
        }
    }

@app.post("/api/lana/lots")
def ingest_lana_lot_endpoint(req: IngestLotRequest):
    lots = load_lots()
    clean_addr = req.address.strip().lower()
    existing = next((l for l in lots if (l.get("address") or "").strip().lower() == clean_addr), None)
    if existing:
        # Update missing URLs/photo without deleting or overwriting existing contact info
        updated = False
        if req.redfin_url and not (existing.get("redfin_url") or "").strip():
            existing["redfin_url"] = req.redfin_url.strip()
            updated = True
        if req.photo_url and not (existing.get("photo_url") or "").strip():
            existing["photo_url"] = req.photo_url.strip()
            updated = True
        if updated:
            save_lots(lots)
        return {"status": "exists", "lot": existing, "message": "Lot already exists on Lana's desk"}

    lot_state = lana_engine.get_initial_lot_state(req.dict())
    # Pull Redfin listing details at import if redfin_url is present and photo/brokerage/agent is missing
    if lot_state.get("redfin_url") and (
        not lot_state.get("photo_url")
        or lot_state.get("agent_name") in ("", "Listing Agent")
        or lot_state.get("brokerage") in ("", "Local Realty")
    ):
        try:
            from src.agent_phone_lookup import scrape_redfin_listings_batch
            scraped = scrape_redfin_listings_batch([lot_state["redfin_url"]]).get(lot_state["redfin_url"]) or {}
            if scraped.get("photo_url") and not lot_state.get("photo_url"):
                lot_state["photo_url"] = scraped["photo_url"]
            if scraped.get("agent_name") and lot_state.get("agent_name") in ("", "Listing Agent"):
                lot_state["agent_name"] = scraped["agent_name"]
            if scraped.get("brokerage") and lot_state.get("brokerage") in ("", "Local Realty"):
                lot_state["brokerage"] = scraped["brokerage"]
        except Exception:
            pass

    lots.insert(0, lot_state)
    save_lots(lots)
    return {"status": "success", "lot": lot_state, "total_lots": len(lots)}

@app.post("/api/lana/lots/upload-csv")
async def upload_lana_lots_csv_endpoint(request: Request, file: Optional[UploadFile] = File(None)):
    lots = load_lots()
    text = ""
    if file:
        content = await file.read()
        text = content.decode("utf-8", errors="ignore")
    else:
        content_type = request.headers.get("content-type", "")
        if "multipart/form-data" in content_type:
            try:
                form = await request.form()
                upload = form.get("file")
                if upload and hasattr(upload, "read"):
                    c = await upload.read()
                    text = c.decode("utf-8", errors="ignore")
            except Exception:
                pass
        if not text:
            raw_body = await request.body()
            text = raw_body.decode("utf-8", errors="ignore")

    if not text.strip():
        return {"status": "error", "message": "CSV content is empty."}

    import csv, io
    reader = csv.DictReader(io.StringIO(text))
    added = 0
    updated = 0
    filtered_out = 0
    newly_added_lots = []

    for row in reader:
        addr = (
            row.get("address")
            or row.get("Property Address")
            or row.get("Street Address")
            or row.get("ADDRESS")
            or row.get("Address")
            or ""
        ).strip()
        if not addr:
            continue

        clean_addr = addr.lower()
        existing_lot = next((l for l in lots if (l.get("address") or "").strip().lower() == clean_addr), None)

        prc_raw = str(
            row.get("price")
            or row.get("list_price")
            or row.get("LIST_PRICE")
            or row.get("Price")
            or row.get("PRICE")
            or 100000
        ).replace("$", "").replace(",", "").strip()
        try:
            prc = float(prc_raw)
        except Exception:
            prc = 100000.0

        dom_raw = str(
            row.get("days_on_market")
            or row.get("DAYS ON MARKET")
            or row.get("Days on Market")
            or row.get("dom")
            or row.get("DOM")
            or 70
        ).replace(",", "").strip()
        try:
            dom = int(dom_raw)
        except Exception:
            dom = 70

        lot_size_raw = str(
            row.get("LOT SIZE")
            or row.get("Lot Size")
            or row.get("lot_acres")
            or row.get("acres")
            or row.get("Acres")
            or row.get("lot_sqft")
            or ""
        ).replace(",", "").strip()
        lot_acres = 0.20
        lot_sqft = 8712.0
        try:
            val = float(lot_size_raw)
            if val > 100:
                lot_sqft = val
                lot_acres = round(val / 43560.0, 3)
            elif val > 0:
                lot_acres = val
                lot_sqft = round(val * 43560.0)
        except Exception:
            lot_acres = 0.20
            lot_sqft = 8712.0

        city = (
            row.get("city")
            or row.get("City")
            or row.get("CITY")
            or "Orlando"
        ).strip().title()

        county_raw = (
            row.get("county")
            or row.get("County")
            or row.get("COUNTY")
            or row.get("LOCATION")
            or row.get("Location")
            or "ORANGE"
        ).strip().upper()

        # Map common FL / metro cities if county_raw is a subdivision/neighborhood
        CITY_COUNTY_FALLBACK = {
            "orlando": "ORANGE", "winter park": "ORANGE", "apopka": "ORANGE",
            "windermere": "ORANGE", "winter garden": "ORANGE", "maitland": "ORANGE",
            "ocoee": "ORANGE", "oakland": "ORANGE", "gotha": "ORANGE",
            "christmas": "ORANGE", "tangerine": "ORANGE", "zellwood": "ORANGE",
            "sanford": "SEMINOLE", "lake mary": "SEMINOLE", "altamonte springs": "SEMINOLE",
            "longwood": "SEMINOLE", "oviedo": "SEMINOLE", "casselberry": "SEMINOLE",
            "winter springs": "SEMINOLE", "geneva": "SEMINOLE", "chuluota": "SEMINOLE",
            "kissimmee": "OSCEOLA", "saint cloud": "OSCEOLA", "st cloud": "OSCEOLA",
            "celebration": "OSCEOLA", "poinciana": "OSCEOLA",
            "palm bay": "BREVARD", "melbourne": "BREVARD", "titusville": "BREVARD",
            "cocoa": "BREVARD", "rockledge": "BREVARD",
            "tampa": "HILLSBOROUGH", "brandon": "HILLSBOROUGH", "riverview": "HILLSBOROUGH",
            "st petersburg": "PINELLAS", "clearwater": "PINELLAS", "largo": "PINELLAS",
            "jacksonville": "DUVAL", "daytona beach": "VOLUSIA", "deltona": "VOLUSIA",
            "deland": "VOLUSIA", "lakeland": "POLK", "winter haven": "POLK",
            "atlanta": "FULTON", "dallas": "DALLAS", "houston": "HARRIS"
        }
        from src.sdf_parser import COUNTY_TO_DOR_CODE
        known_counties = set(COUNTY_TO_DOR_CODE.keys()) | {"DALLAS", "TARRANT", "COLLIN", "HARRIS", "FORT BEND", "FULTON", "DEKALB", "COBB", "GWINNETT"}
        if county_raw in known_counties:
            county = county_raw
        elif city.lower() in CITY_COUNTY_FALLBACK:
            county = CITY_COUNTY_FALLBACK[city.lower()]
        else:
            county = county_raw

        zip_code = (
            row.get("zip")
            or row.get("Zip")
            or row.get("ZIP")
            or row.get("ZIP OR POSTAL CODE")
            or row.get("Zip/Postal Code")
            or ""
        ).strip()

        agent_name = (
            row.get("agent_name")
            or row.get("Agent")
            or row.get("Listing Agent")
            or row.get("AGENT")
            or "Listing Agent"
        ).strip()

        agent_phone = (
            row.get("agent_phone")
            or row.get("Phone")
            or row.get("Agent Phone")
            or row.get("PHONE")
            or ""
        ).strip()

        agent_email = (
            row.get("agent_email")
            or row.get("Email")
            or row.get("Agent Email")
            or row.get("EMAIL")
            or ""
        ).strip()

        remarks = (
            row.get("remarks")
            or row.get("Description")
            or row.get("DESCRIPTION")
            or row.get("public_remarks")
            or ""
        ).strip()

        redfin_url = (
            row.get("URL (SEE https://www.redfin.com/buy-a-home/comparative-market-analysis FOR INFO ON PRICING)")
            or row.get("url")
            or row.get("URL")
            or row.get("redfin_url")
            or row.get("Redfin URL")
            or row.get("Listing URL")
            or ""
        ).strip()
        if not redfin_url:
            for k, v in row.items():
                if k and "url" in k.lower() and v and str(v).startswith("http"):
                    redfin_url = str(v).strip()
                    break

        photo_url = (row.get("photo_url") or row.get("image_url") or "").strip()

        lot_data = {
            "address": addr,
            "city": city,
            "county": county,
            "zip": zip_code,
            "list_price": prc,
            "days_on_market": dom,
            "lot_acres": lot_acres,
            "lot_sqft": lot_sqft,
            "agent_name": agent_name,
            "agent_phone": agent_phone,
            "agent_email": agent_email,
            "remarks": remarks,
            "redfin_url": redfin_url,
            "photo_url": photo_url
        }

        passes, filter_reasons = passes_infill_filters(lot_data)
        if not passes:
            filtered_out += 1
            continue

        if existing_lot is not None:
            # Backfill missing URLs/photo/qualification on re-ingest without wiping saved contacts
            changed = False
            if redfin_url and not (existing_lot.get("redfin_url") or "").strip():
                existing_lot["redfin_url"] = redfin_url
                changed = True
            if photo_url and not (existing_lot.get("photo_url") or "").strip():
                existing_lot["photo_url"] = photo_url
                changed = True
            if not existing_lot.get("qualifies_infill"):
                existing_lot["qualifies_infill"] = True
                existing_lot["filter_notes"] = []
                if existing_lot.get("status") == "FLAGGED_REVIEW":
                    existing_lot["status"] = "QUALIFIED_DRAFT"
                changed = True
            if changed:
                updated += 1
            continue

        new_lot = lana_engine.get_initial_lot_state(lot_data)
        lots.append(new_lot)
        newly_added_lots.append(new_lot)
        added += 1

    # Pull Redfin listing details (agent name, brokerage, primary photo) for newly imported lots missing them
    if newly_added_lots:
        try:
            from src.agent_phone_lookup import scrape_redfin_listings_batch
            urls = [l["redfin_url"] for l in newly_added_lots if l.get("redfin_url") and (not l.get("photo_url") or l.get("brokerage") in ("", "Local Realty") or l.get("agent_name") in ("", "Listing Agent"))]
            if urls:
                scraped_map = scrape_redfin_listings_batch(urls)
                for l in newly_added_lots:
                    sc = scraped_map.get(l.get("redfin_url", "")) or {}
                    if sc.get("photo_url") and not l.get("photo_url"):
                        l["photo_url"] = sc["photo_url"]
                    if sc.get("agent_name") and l.get("agent_name") in ("", "Listing Agent"):
                        l["agent_name"] = sc["agent_name"]
                    if sc.get("brokerage") and l.get("brokerage") in ("", "Local Realty"):
                        l["brokerage"] = sc["brokerage"]
        except Exception:
            pass

    save_lots(lots)
    return {
        "status": "success",
        "added_count": added,
        "updated_count": updated,
        "ingested": added,
        "filtered_out": filtered_out,
        "total_lots": len(lots),
        "message": f"Successfully ingested {added} infill lots ({updated} updated, {filtered_out} filtered out)."
    }

@app.get("/api/lana/lots/{lot_id}")
def get_lana_lot_endpoint(lot_id: str):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")
    return {"status": "success", "lot": lot}

@app.post("/api/lana/lots/{lot_id}/underwrite")
def underwrite_lana_lot_endpoint(lot_id: str, req: UnderwriteLotRequest):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")

    list_price = float(lot.get("list_price") or 100000.0)
    if req.land_comp_value is not None and req.land_comp_value > 0:
        existing_uw = dict(lot.get("underwriting") or {})
        land_val = round(float(req.land_comp_value), 2)
        max_pay_pct = float(req.max_payable_pct if req.max_payable_pct is not None else 75.0)
        offer_comp_pct = float(req.offer_comp_pct if req.offer_comp_pct is not None else 65.0)
        list_cap_pct = float(req.list_cap_pct if req.list_cap_pct is not None else 60.0)

        max_payable = round(land_val * (max_pay_pct / 100.0), -2)
        offer_list_cap = round(list_price * (list_cap_pct / 100.0), -2)
        offer_comp = round(land_val * (offer_comp_pct / 100.0), -2)
        offer_price = float(max(10000.0, min(offer_list_cap, offer_comp)))
        discount_pct = round((1.0 - (offer_price / list_price)) * 100.0, 1) if list_price > 0 else 40.0
        spread_dollars = round(list_price - offer_price, 2)
        required_min_spread = min(40000.0, list_price * 0.35) if list_price < 100000 else 40000.0
        passes_spread_gate = spread_dollars >= required_min_spread
        passes_send_rule = (offer_price <= max_payable) and passes_spread_gate
        pass_label = "PASSES" if passes_send_rule else "DOES NOT PASS SPREAD/MAX GATE"

        existing_uw.update({
            "list_price": round(list_price, 2),
            "land_comp_value": land_val,
            "finished_newbuild_value": land_val,
            "max_payable_pct": max_pay_pct,
            "offer_comp_pct": offer_comp_pct,
            "list_cap_pct": list_cap_pct,
            "max_payable": max_payable,
            "offer_price": offer_price,
            "target_offer": offer_price,
            "discount_pct": discount_pct,
            "variance": round(max_payable - offer_price, 2),
            "spread_dollars": spread_dollars,
            "passes_spread_gate": passes_spread_gate,
            "spread_deficit": round(max(0.0, offer_price - max_payable), 2),
            "passes_send_rule": passes_send_rule,
            "can_send_loi": passes_send_rule,
            "no_comps_flag": False,
            "pricing_rule": "LOCAL_LAND_COMPS_MANUAL",
            "comp_source": existing_uw.get("comp_source") or "LOCAL_LAND_COMPS",
            "math_explanation": (
                f"Sold vacant lot value: ${land_val:,.0f}. "
                f"Max Payable ({max_pay_pct:.0f}%): ${max_payable:,.0f}. "
                f"Opening Offer (min of {list_cap_pct:.0f}% list ${offer_list_cap:,.0f}, "
                f"{offer_comp_pct:.0f}% comp ${offer_comp:,.0f}): ${offer_price:,.0f} ({pass_label})."
            ),
        })
        lot["underwriting"] = existing_uw
        lot["no_comps_hold"] = False
        lot["hold_reason"] = None
        if lot.get("status") == "HOLD_NO_COMPS":
            lot["status"] = "QUALIFIED_DRAFT"
        save_lots(lots)
        return {"status": "success", "underwriting": existing_uw, "lot": lot}

    uw = calculate_residual_land_value(
        list_price=list_price,
        county=lot.get("county", "ORANGE"),
        neighborhood_code=lot.get("neighborhood_code"),
        market_area=lot.get("market_area"),
        planned_sqft=float(req.planned_sqft or 2000.0),
        finished_newbuild_value=req.finished_newbuild_value,
        builder_profit_pct=float(req.builder_profit_pct or 0.18),
        fees_pct=float(req.fees_pct or 0.04)
    )
    lot["underwriting"] = uw
    lot["planned_sqft"] = req.planned_sqft
    save_lots(lots)
    return {"status": "success", "underwriting": uw, "lot": lot}

@app.post("/api/lana/lots/{lot_id}/get-comps")
def get_lana_lot_comps_endpoint(lot_id: str):
    """
    Fetch local sold new-build comps around a single Lana lot (same ZIP & nearby streets,
    last 12 months), take the median of the best 3 as finished new home value, re-run
    residual underwriting (keeping 60% offer, existing planned sqft/build cost, 18% profit,
    4% fees), and persist the result & comp table back onto that lot record only.
    If fewer than 3 comps exist, flags the lot as no comps / probably no buyers and holds it.
    """
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found on Lana Desk")

    try:
        result = run_lot_comps_underwriting(lot)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Get Comps failed: {exc}")

    uw = result["underwriting"]
    lot["underwriting"] = uw
    if uw.get("planned_sqft") is not None:
        lot["planned_sqft"] = uw["planned_sqft"]
    lot["comps_underwriting"] = {
        "land_comp_value": uw.get("land_comp_value", 0.0),
        "finished_newbuild_value": uw.get("finished_newbuild_value", 0.0),
        "max_payable": uw["max_payable"],
        "offer_price": uw["offer_price"],
        "passes_send_rule": uw["passes_send_rule"],
        "comp_source": uw["comp_source"],
        "comp_source_label": uw["comp_source_label"],
        "comps": uw["comps"],
        "comps_count": uw["comps_count"],
        "total_land_comps_found": uw.get("total_land_comps_found", 0),
        "total_newbuild_comps_found": uw.get("total_newbuild_comps_found", 0),
        "neighbor_houses_count": uw.get("neighbor_houses_count"),
        "has_neighbors": uw.get("has_neighbors"),
        "no_neighbors_flag": uw.get("no_neighbors_flag", False),
        "no_comps_flag": uw["no_comps_flag"],
        "hold_reason": uw["hold_reason"],
        "math_explanation": uw["math_explanation"],
        "updated_at": result["updated_at"],
    }
    if result.get("subject_lat") is not None and result.get("subject_lng") is not None:
        lot["lat"] = result["subject_lat"]
        lot["lng"] = result["subject_lng"]

    if result["no_comps_hold"]:
        lot["no_comps_hold"] = True
        lot["hold_reason"] = result["hold_reason"]
        lot["status"] = "HOLD_NO_COMPS"
    else:
        lot["no_comps_hold"] = False
        lot["hold_reason"] = None
        if lot.get("status") == "HOLD_NO_COMPS":
            lot["status"] = "QUALIFIED_DRAFT" if lot.get("qualifies_infill", True) else "FLAGGED_REVIEW"

    save_lots(lots)
    return {"status": "success", "lot": lot, "underwriting": uw, "comps_underwriting": lot["comps_underwriting"]}

@app.post("/api/lana/lots/{lot_id}/send-sms")
def send_lana_sms_endpoint(lot_id: str, req: SendLotSmsRequest):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")
    
    phone = (lot.get("agent_phone") or "").strip()
    if not phone:
        raise HTTPException(status_code=400, detail="No agent phone on file for this lot")
    
    msg_to_send = req.message or lot.get("suggested_reply") or lana_engine.generate_opener_sms(lot)
    is_safe, leak_reason = check_lana_sms_for_leak(msg_to_send)
    if not is_safe:
        raise HTTPException(status_code=400, detail=leak_reason)
    sms_res = send_sms(phone=phone, message=msg_to_send, agent_id=lot_id, metadata={"desk": "LANA"})
    
    sent_bubbles = (sms_res.get("bubbles") if isinstance(sms_res, dict) and sms_res.get("bubbles") else [msg_to_send])
    for b_text in sent_bubbles:
        lot.setdefault("messages", []).append({
            "direction": "OUTBOUND",
            "sender": "Lana",
            "text": b_text,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
        })
    lot["last_outbound_date"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if lot.get("status") != "Needs_Human":
        if "offer" in msg_to_send.lower() or "loi" in msg_to_send.lower():
            lot["status"] = "LOI_OFFER_SENT"
            lot["loi_sent"] = True
        else:
            lot["status"] = "OUTREACH_SENT"
    
    save_lots(lots)
    return {"status": "success", "sms_res": sms_res, "lot": lot}

@app.post("/api/lana/lots/{lot_id}/send-loi-email")
def send_lana_loi_email_endpoint(lot_id: str, req: SendLotLoiEmailRequest):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")
    
    agent_email = (req.recipient_email or lot.get("agent_email") or "").strip()
    if not agent_email or "@" not in agent_email:
        raise HTTPException(status_code=400, detail="No valid agent email on file for LOI dispatch")
    
    uw = lot.get("underwriting") or {}
    offer_val = float(req.custom_offer or uw.get("offer_price") or uw.get("target_offer") or (lot.get("list_price", 100000.0) * 0.60))
    close_days = int(req.close_days or lot.get("close_days") or 30)

    subject, html = lana_engine.generate_loi_email(
        lot,
        offer_override=offer_val,
        close_days=close_days,
        inspection_days=14,
        acceptance_days=3,
    )
    comps_uw = lot.get("comps_underwriting") or {}
    lot_comps = (uw.get("comps") if isinstance(uw.get("comps"), list) else []) or (
        comps_uw.get("comps") if isinstance(comps_uw.get("comps"), list) else []
    )
    land_attachments = None
    if len(lot_comps) > 0:
        land_pdf_bytes = generate_land_comp_report_pdf(lot, overrides={"offer_amount": offer_val})
        land_pdf_name = build_land_comp_report_filename(lot, overrides={"offer_amount": offer_val})
        land_attachments = [{
            "filename": land_pdf_name,
            "content": land_pdf_bytes,
            "mime_type": "application/pdf",
        }]
    email_res = send_email(
        recipient_email=agent_email,
        subject=subject,
        html_body=html,
        agent_id=lot_id,
        attachments=land_attachments,
        metadata={
            "desk": "LANA",
            "template": "lana_loi_offer",
            "address": lot.get("address", ""),
            "offer_amount": offer_val,
            "close_days": close_days,
            "inspection_days": 14,
            "acceptance_days": 3,
            "emd": 2500,
            "comps_attached": len(lot_comps) > 0,
        },
    )

    if not isinstance(email_res, dict) or email_res.get("status") != "success":
        return {
            "status": "error",
            "message": (email_res.get("message") if isinstance(email_res, dict) else "Failed to send LOI email."),
            "email_res": email_res,
            "sms_res": None,
            "lot": lot,
        }

    # Only fire heads-up SMS after SMTP2GO confirms the email succeeded
    phone = (lot.get("agent_phone") or "").strip()
    sms_res = None
    heads_up_sms = lana_engine.generate_loi_heads_up_sms(lot, offer_override=offer_val)
    if phone:
        sms_res = send_sms(phone=phone, message=heads_up_sms, agent_id=lot_id, metadata={"desk": "LANA", "trigger": "loi_heads_up"})
        sent_bubbles = (sms_res.get("bubbles") if isinstance(sms_res, dict) and sms_res.get("bubbles") else [heads_up_sms])
        for b_text in sent_bubbles:
            lot.setdefault("messages", []).append({
                "direction": "OUTBOUND",
                "sender": "Lana",
                "text": b_text,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
            })

    lot["loi_sent"] = True
    lot["status"] = "LOI_SENT"
    lot["last_outbound_date"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_lots(lots)

    return {
        "status": "success",
        "email_res": email_res,
        "sms_res": sms_res,
        "loi_heads_up_sms": heads_up_sms,
        "lot": lot,
    }

@app.post("/api/lana/lots/{lot_id}/send-loi-sms")
def send_lana_loi_sms_endpoint(lot_id: str, req: SendLotSmsRequest):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")
    
    phone = (req.phone or lot.get("agent_phone") or "").strip()
    if not phone:
        raise HTTPException(status_code=400, detail="No agent phone on file for LOI SMS dispatch")
        
    close_days = req.close_days or int(lot.get("close_days") or 30)
    loi_text = req.message or lana_engine.generate_loi_sms(lot, close_days=close_days)
    is_safe, leak_reason = check_lana_sms_for_leak(loi_text)
    if not is_safe:
        raise HTTPException(status_code=400, detail=leak_reason)
    sms_res = send_sms(phone=phone, message=loi_text, agent_id=lot_id, metadata={"desk": "LANA", "action": "LOI_SMS"})
    
    lot.setdefault("messages", []).append({
        "direction": "OUTBOUND",
        "sender": "Lana",
        "text": loi_text,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
    })
    
    lot["loi_sent"] = True
    lot["status"] = "LOI_SENT"
    lot["last_outbound_date"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_lots(lots)
    
    return {"status": "success", "sms_res": sms_res, "lot": lot}

@app.post("/api/lana/lots/{lot_id}/inbound")
def evaluate_lana_inbound_endpoint(lot_id: str, req: LotInboundRequest):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")
    
    lot.setdefault("messages", [])
    last_in = next((m for m in reversed(lot["messages"]) if m.get("direction") == "INBOUND"), None)
    already_evaluated = bool(
        last_in
        and (last_in.get("text") or "").strip() == (req.message or "").strip()
        and (lot.get("suggested_reply") is not None)
    )
    if already_evaluated:
        eval_res = {
            "node": lot.get("current_node") or "DRAFT_PENDING_REVIEW",
            "status": lot.get("status") or "QUALIFIED",
            "reply_text": lot.get("suggested_reply") or "",
            "suggested_reply": lot.get("suggested_reply") or "",
            "action": "CACHED_WEBHOOK_EVAL",
        }
        return {"status": "success", "eval_result": eval_res, "lot": lot}

    lot["messages"].append({
        "direction": "INBOUND",
        "sender": lot.get("agent_name", "Agent"),
        "text": req.message,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
    })
    
    eval_res = lana_engine.evaluate_inbound(lot, req.message)
    lot["suggested_reply"] = eval_res.get("reply_text")
    lot["current_node"] = eval_res.get("node")
    lot["status"] = eval_res.get("status", lot.get("status"))
    if eval_res.get("needs_human_reason"):
        lot["needs_human_reason"] = eval_res.get("needs_human_reason")
    lot["last_interaction"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_lots(lots)
    return {"status": "success", "eval_result": eval_res, "lot": lot}

@app.post("/api/lana/lots/{lot_id}/phone")
def update_lana_lot_phone_endpoint(lot_id: str, req: UpdateLotPhoneRequest):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")
    lot["agent_phone"] = req.phone.strip()
    save_lots(lots)
    return {"status": "success", "lot": lot}

@app.post("/api/lana/lots/{lot_id}/email")
def update_lana_lot_email_endpoint(lot_id: str, req: UpdateLotEmailRequest):
    lots = load_lots()
    lot = next((l for l in lots if l.get("id") == lot_id), None)
    if not lot:
        raise HTTPException(status_code=404, detail="Lot not found")
    lot["agent_email"] = req.email.strip()
    save_lots(lots)
    return {"status": "success", "lot": lot}

@app.delete("/api/lana/lots/{lot_id}")
def delete_lana_lot_endpoint(lot_id: str):
    from src.desk_reset import is_locked_test_record
    lots = load_lots()
    target = next((l for l in lots if l.get("id") == lot_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Lot not found")
    if is_locked_test_record(target):
        raise HTTPException(status_code=403, detail=f"{target.get('address') or lot_id} is a locked test property and cannot be deleted.")
    lots = [l for l in lots if l.get("id") != lot_id]
    save_lots(lots)
    return {"status": "success", "message": f"Lot {lot_id} removed"}

@app.delete("/api/lana/lots")
@app.post("/api/lana/lots/clear")
def clear_all_lana_lots_endpoint():
    return clear_selected_desk("LANA")

@app.post("/api/lana/run-friday-sequence")
def run_lana_friday_sequence_endpoint():
    lots = load_lots()
    eligible = [l for l in lots if l.get("agent_phone") and l.get("status") in ["QUALIFIED", "LOI_OFFER_SENT", "OBJECTION_FIRM_PRICE", "OUTREACH_SENT"]]
    drafts = []
    for l in eligible:
        msg = lana_engine.generate_friday_followup_sms(l)
        drafts.append({
            "lot_id": l.get("id"),
            "agent_name": l.get("agent_name"),
            "phone": l.get("agent_phone"),
            "address": l.get("address"),
            "message": msg
        })
    return {"status": "success", "eligible_count": len(eligible), "drafts": drafts}

@app.post("/api/lana/consolidate-agent")
def consolidate_agent_lots_endpoint(req: ConsolidateAgentLotsRequest):
    lots = load_lots()
    agent_query = req.agent_name.strip().lower()
    matched = [l for l in lots if agent_query in (l.get("agent_name") or "").lower()]
    if not matched:
        return {"status": "not_found", "message": f"No lots found for agent '{req.agent_name}'"}
    
    consolidated_msg = lana_engine.generate_consolidated_agent_sms(
        agent_name=matched[0].get("agent_name", req.agent_name),
        lots=matched,
        close_days=req.close_days or 14
    )
    return {
        "status": "success",
        "agent_name": matched[0].get("agent_name"),
        "lot_count": len(matched),
        "consolidated_message": consolidated_msg,
        "lots": matched
    }

@app.post("/api/lana/run-sdf-parser")
def run_sdf_parser_endpoint(req: RunSdfParserRequest):
    target = req.directory_or_file or DEFAULT_DOWNLOADS_DIR
    if os.path.isdir(target):
        res = parse_all_sdf_in_dir(target)
    elif os.path.isfile(target):
        res = ingest_sdf_file_to_hub(target, county_name=req.county)
    else:
        raise HTTPException(status_code=400, detail=f"Target path not found: {target}")
    return {"status": "success", "result": res}

@app.get("/api/lana/comps")
def get_lana_comps_endpoint():
    comps = load_land_comps()
    return {"status": "success", "counties": list(comps.keys()), "data": comps}

@app.get("/api/lana/build-costs")
def get_lana_build_costs_endpoint():
    costs = load_build_costs()
    return {"status": "success", "build_costs": costs}

# Mount static frontend
if os.path.exists(FRONTEND_DIR):
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")

def start_cloudflare_tunnel_proxy():
    """
    Runs a lightweight HTTP forwarder on port 8765 to receive traffic from Cloudflared
    (which routes realtor.407rescreen.com -> 127.0.0.1:8765) and proxy it to port 8001.
    """
    import http.server
    import urllib.request
    import threading

    class TunnelProxyHandler(http.server.BaseHTTPRequestHandler):
        def forward(self, method):
            length = int(self.headers.get('Content-Length', 0))
            data = self.rfile.read(length) if length > 0 else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in ('host', 'content-length')}
            headers['Host'] = '127.0.0.1:8001'
            try:
                req = urllib.request.Request('http://127.0.0.1:8001' + self.path, data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=15) as resp:
                    self.send_response(resp.status)
                    for k, v in resp.headers.items():
                        if k.lower() not in ('transfer-encoding', 'content-length'):
                            self.send_header(k, v)
                    content = resp.read()
                    self.send_header('Content-Length', str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
            except urllib.error.HTTPError as e:
                self.send_response(e.code)
                self.end_headers()
                self.wfile.write(e.read())
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(e).encode())

        def do_POST(self): self.forward("POST")
        def do_GET(self): self.forward("GET")
        def do_DELETE(self): self.forward("DELETE")
        def log_message(self, format, *args): pass

    try:
        proxy_server = http.server.ThreadingHTTPServer(('127.0.0.1', 8765), TunnelProxyHandler)
        t = threading.Thread(target=proxy_server.serve_forever, daemon=True)
        t.start()
        print("[*] Cloudflare Tunnel forwarder active on http://127.0.0.1:8765 (realtor.407rescreen.com -> :8001)")
    except Exception as e:
        print(f"[!] Could not bind tunnel proxy on 8765: {e}")

if __name__ == "__main__":
    import uvicorn
    import threading
    import webbrowser
    import subprocess

    def launch_chrome():
        time.sleep(1.2)
        url = "http://127.0.0.1:8001"
        chrome_paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")
        ]
        for cp in chrome_paths:
            if os.path.exists(cp):
                try:
                    subprocess.Popen([cp, url])
                    return
                except Exception:
                    pass
        webbrowser.open(url)

    if not os.environ.get("AGENT_DEAL_HUNTER_BROWSER_OPENED"):
        os.environ["AGENT_DEAL_HUNTER_BROWSER_OPENED"] = "1"
        threading.Thread(target=launch_chrome, daemon=True).start()

    print("\nStarting AGENT DEAL HUNTER on http://0.0.0.0:8001 ...")
    uvicorn.run("server:app", host="0.0.0.0", port=8001, reload=True)
