---
name: offer-delivery
description: Verify populated ARV, offer price, and agent email, dispatch either the LOI + comp report email OR the direct FAR/BAR contract + comp report email via Agent Deal Hunter, and send the matching verbatim Heads-Up SMS.
---

# Offer Delivery (Lauren Desk — 3 Paths)

## 1. Pre-Flight Verification (Mandatory Before Any Send)
Inspect the fixer record from `GET /api/fixers` and confirm ALL of the following:
- `agent_email` is present and contains `@` (never use a placeholder email).
- `arv_underwriting` is populated with no `error` and non-empty `comps`.
- `underwriting.arv > 0` and `underwriting.offer_price > 0`.

**If ANY item above is missing, blank, `0`, or errored:**
- **STOP immediately.** Do not send an email or SMS.
- Flag the lead `Needs_Human` via `POST /api/fixers/{fixer_id}/status` with the exact missing field as `reason`.
- *(Note: both `POST /api/email/send` and `POST /api/contract/farbar/email` enforce this guardrail on the backend and will block + auto-flag `Needs_Human`.)*

## 2. Choose the Right Offer Path
- **Path A — LOI Offer Email + Comp Report (Default):** Standard soft written offer to test price first.
- **Path B — Direct Contract Email (FAR/BAR PDF + Comp Report):** Use when the agent is receptive/non-combative to a cash offer or prefers a written contract right away (skips LOI).
- **Path C — PandaDoc Final Contract (`POST /api/contract/pandadoc/send`):** **Final execution ONLY** after the agent/seller agrees on terms and asks for the contract to sign. Requires human confirmation before sending.

---

## 3A. Path A — Dispatch LOI Offer Email + Comp Report PDF
Call:
```http
POST http://127.0.0.1:8001/api/email/send
Content-Type: application/json

{
  "agent_id": "<fixer_id>",
  "recipient_email": "<agent_email>",
  "subject": "Offer on <street_address>",
  "html_content": "<Locked Pair 1 LOI email HTML>",
  "metadata": {
    "desk": "LAUREN",
    "template": "loi_offer",
    "fixer_id": "<fixer_id>",
    "offer_amount": <offer_price>
  }
}
```
- The backend automatically attaches the Comp Report PDF, advances the card to `OFFER_SENT`, and returns `offer_heads_up_sms`:
  > Hello [first name], it's Lauren. We just emailed over our offer on [street] at [offer]k cash as is with the comps attached. Let me know what the seller thinks when you get a chance to present it.

## 3B. Path B — Dispatch Direct Contract Email (FAR/BAR PDF + Comp Report PDF)
Call:
```http
POST http://127.0.0.1:8001/api/contract/farbar/email
Content-Type: application/json

{
  "agent_id": "<fixer_id>",
  "contract_type": "farbar",
  "property_address": "<street_address>",
  "recipient_email": "<agent_email>",
  "purchase_price": <offer_price>
}
```
- The backend automatically runs Florida Parcel GIS lookup if needed, attaches both the filled 14-page FAR/BAR PDF and the Comp Report PDF, sends the Locked Pair 2 email, advances the card to `FARBAR_SENT`, and returns `farbar_heads_up_sms`:
  > Hello [first name], it's Lauren. We just emailed over the contract and comps for [street] at [offer]k cash as is. Let me know what the seller thinks once you get a chance to present it.

## 4. Send the Matching Heads-Up SMS
Only after the email endpoint returns `"status": "success"`:
- Send the verbatim `offer_heads_up_sms` (Path A) or `farbar_heads_up_sms` (Path B) via:
  ```http
  POST http://127.0.0.1:8001/api/fixers/{fixer_id}/send-sms
  Content-Type: application/json

  {
    "message": "<returned_heads_up_sms>"
  }
  ```
- `/send-sms` automatically preserves `OFFER_SENT`, `FARBAR_SENT`, and `CONTRACT_SENT` statuses without downgrading them.
