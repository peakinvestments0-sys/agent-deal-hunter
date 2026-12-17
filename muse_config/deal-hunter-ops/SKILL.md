---
name: deal-hunter-ops
description: Core Agent Deal Hunter API operations for Outreach Muse — pulling Ready_for_Outreach leads, checking inbox replies, reading condition summaries, and updating lead statuses.
---

# Deal Hunter Ops

## 1. Check Sending Window First
- Only send outbound SMS or offer emails between **8:30 AM and 7:30 PM** local time.
- Outside this window, read-only status checks are allowed, but send **zero** messages.

## 2. Pull `Ready_for_Outreach` Queue
```http
GET http://127.0.0.1:8001/api/fixers?status=Ready_for_Outreach
```
For each lead returned, inspect only the JSON fields you need (never load listing photos):
- `id`, `address`, `agent_name`, `agent_phone`, `agent_email`
- `underwriting.arv`, `underwriting.offer_price`, `arv_underwriting`
- `summary_for_outreach` and `red_flags` (pre-generated condition notes from Stage 1 triage)
- `opening_hook`, `suggested_reply`, `current_node`, `status`, `messages`

If `agent_phone` is blank, skip SMS and flag `Needs_Human` (`reason: "Missing agent_phone"`).

## 3. Check Inbound Replies
```http
GET http://127.0.0.1:8001/api/inbox
```
Filter for `is_fixer: true` items with unread replies and hand them to the `sms-outreach` skill.

## 4. Update Lead Status (Handoff or Progression)
```http
POST http://127.0.0.1:8001/api/fixers/{fixer_id}/status
Content-Type: application/json

{
  "status": "Needs_Human",
  "reason": "Short factual reason (e.g. Agent requested phone call / Counteroffer received / Missing offer price)"
}
```

## 5. Logging Contact Updates
- If an agent provides their email address in a reply, save it immediately:
  ```http
  POST http://127.0.0.1:8001/api/fixers/{fixer_id}/email
  { "email": "agent@brokerage.com" }
  ```
- If an agent gives a different direct phone number, save it via:
  ```http
  POST http://127.0.0.1:8001/api/fixers/{fixer_id}/phone
  { "phone": "(407) 555-1234" }
  ```
- Record any recurring agent preference in `MEMORY.md` under `Agent & Lead Exceptions`.
