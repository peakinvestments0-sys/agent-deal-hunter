# MEMORY — Live Operational State

## App & Endpoints
- **Base URL:** `http://100.95.162.91:8001` *(mini-PC Tailscale address; local on mini-PC is `http://127.0.0.1:8001`)*
- **Shared Inbound Inbox:** `GET /api/inbox`

### Lauren (Fixer Desk) Endpoints
- **Pull Outreach Queue:** `GET /api/fixers?status=Ready_for_Outreach`
- **Pull All Fixers:** `GET /api/fixers`
- **Send Fixer SMS:** `POST /api/fixers/{fixer_id}/send-sms`
- **Process Inbound Reply (Locked Templates):** `POST /api/fixers/{fixer_id}/inbound`
- **Update Fixer Status:** `POST /api/fixers/{fixer_id}/status`
- **Update Agent Email / Phone:** `POST /api/fixers/{fixer_id}/email` | `POST /api/fixers/{fixer_id}/phone`
- **Send LOI + Comp Report Email:** `POST /api/email/send`
- **Send Direct FAR/BAR + Comp Report Email:** `POST /api/contract/farbar/email`

### Lana (Infill Land Desk) Endpoints
- **Pull All Lots:** `GET /api/lana/lots`
- **Send Lana SMS (Opener or Reply):** `POST /api/lana/lots/{lot_id}/send-sms`
- **Process Lana Inbound Reply:** `POST /api/lana/lots/{lot_id}/inbound`
- **Send Lana LOI Email (+ Auto Heads-Up SMS on success):** `POST /api/lana/lots/{lot_id}/send-loi-email`
- **Send Lana LOI via SMS:** `POST /api/lana/lots/{lot_id}/send-loi-sms`
- **Send Direct VAC-14 Contract Email:** `POST /api/contract/farbar/email` *(with `"agent_id": "<lot_id>"`, `"contract_type": "vacant_land"`)*
- **Update Lot Agent Email / Phone:** `POST /api/lana/lots/{lot_id}/email` | `POST /api/lana/lots/{lot_id}/phone`

## Lead Statuses
### Lauren (Fixer Desk)
- `Ready_for_Outreach` — Pre-triaged, comped, ARV & offer populated. **Primary Fixer queue.**
- `OUTREACH_SENT` — Step 1 Opener sent; waiting on agent reply.
- `VETTING_REPAIRS` — Step 2 Follow-Up sent; gathering roof/AC/condition info.
- `PENCIL_OUT` — Step 3 Pencil Out sent; confirming agent email before offer email.
- `OFFER_SENT` / `FARBAR_SENT` / `CONTRACT_SENT` — Offer or contract dispatched; Step 4 Heads-Up SMS sent.
- `30_DAY_FOLLOWUP` — Soft-no logged; revisit after scheduled 30-day check-in date.
- `Needs_Human` — Escalated to John. **Do not text or email.**
- `DEAD` — Opted out or closed. **Do not contact.**

### Lana (Infill Land Desk)
- `QUALIFIED` / `READY` — Underwritten with valid offer price & agent phone. **Primary Land queue.**
- `OUTREACH_SENT` / `LOI_OFFER_SENT` — Direct cash offer opener sent; waiting on agent reply.
- `LOI_SENT` — Written LOI email (with auto heads-up SMS) or SMS LOI dispatched.
- `OBJECTION_FIRM_PRICE` — Price pushback logged; eligible for Friday follow-up sequence.
- `Needs_Human` / `DEAD` — Escalated to John or opted out. **Do not contact.**

## Sending Window & Pacing (Shared Across Both Desks)
- **Allowed Sending Window:** `8:30 AM – 7:30 PM` Eastern (local time)
- **Combined Daily Outbound Cap:** `50` SMS/day total across Lauren + Lana *(adjust as needed)*
- **Delay Between Outbound SMS:** `45 – 90` seconds randomized
- **Daily Routine:**
  1. Check `GET /api/inbox` for new replies first: handle Lauren replies via `sms-outreach` (`is_fixer: true`) and Lana replies (matching `agent_phone` in `GET /api/lana/lots`) via `lana-land-desk`.
  2. Dispatch confirmed offers: Lauren `PENCIL_OUT` leads with confirmed emails via `offer-delivery`, and Lana lots requesting written offers via `lana-land-desk`.
  3. Work new outbound queues within the shared daily cap: `GET /api/fixers?status=Ready_for_Outreach` (Lauren) and qualified/underwritten lots from `GET /api/lana/lots` (Lana).

## Agent & Lead Exceptions
<!-- Append live agent/lead exceptions here (e.g., alternate phone/email, preferred contact time). -->
