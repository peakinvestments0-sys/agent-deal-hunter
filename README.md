# 🎯 AGENT DEAL HUNTER
### Florida Realtor Off-Market & Pocket Listing Deal Desk

A purpose-built acquisition engine modeled after the Pinellas County App to hunt off-market deals directly from licensed listing agents.

---

## ⚡ Quick Start
Double-click `run_app.bat` or run:
```bash
python server.py
```
Open your browser to: **`http://localhost:8001`**

Lauren's Redfin Fixers cards include **📞 FIXER CALL HUD** beside Details. Use
Initial Call for the six conversation stages, or Offer Callback for the shorter
four-section follow-up. Jump to any section or outcome without completing a form.
Both modes share repair selections, agent estimates, contacts, and notes.

Call notes autosave to `data/fixer_call_hud.json`, keyed by the existing property
ID. Save failures stay visible and retain the current edits for retry. This file
contains call information and should be included in local data backups. HUD edits
do not update the underwriting calculator, MLS HUD, or outbound queue.
Agent estimates and repair selections are reference only. Offers remain
preliminary unless existing ARV verification is recorded, the current financial
values are complete, and the caller confirms reviewing the underwriting in Numbers.
Changing those values requires a new review. The HUD never sends an offer or starts a call.
The existing `run_app.bat` / `start_app.ps1` startup process checks the running
backend's source fingerprint and both call-notes API methods. It restarts an
outdated project server when the outbound queue is idle, then verifies the new
backend before reporting ready. Running the launcher again reuses a current server.

---

## 🚀 Key Features

Lana’s existing property cards include **📞 LAND CALL HUD**. Initial Call has six
stages; Offer Callback has four. Both share contacts, lot checks, agent estimates,
notes, outcomes, and an optional follow-up date. Each mode remembers its expanded
stage. Notes autosave separately to `data/land_call_hud.json`; include this file in
local backups. A failed save keeps the HUD open with the edits available to retry.

The header reads Lana’s saved new-construction resale and maximum payable amount.
The 20% resale benchmark is a screening guideline only. Agent scenarios reuse the
existing residual calculator only when its saved assumptions can be reproduced.
That calculator has no separate site-cost input: nonzero agent site costs leave
the hypothetical MAO unavailable, with the reason shown beside the comparison.
Verified buildability requires independent review and recorded evidence. Selecting
an outcome saves call information; calls, offers, outreach, and underwriting are
never triggered or updated by this HUD.

Run isolated HUD and regression checks with
`python -m unittest test_land_call_hud test_fixer_call_hud test_mls_hud test_server_runtime -v`.

1. **Propwire CSV Ingestion**:
   - Ingests active listing agents from Propwire exports.
   - De-duplicates listings under unique agent profiles (Phone/Email).
   - Multi-county support (Brevard, Pinellas, Hillsborough, Orange, etc.).

2. **Android SMS Gateway**:
   - Dispatches cellular SMS directly from your Android phone for free.
   - 4 built-in agent outreach templates (Icebreaker, Double Commission, 30-Day Check-in, Backup Cash Offer).

3. **SMTP2GO Email Relay**:
   - Professional HTML offer emails sent directly to the agent's inbox.
   - Built-in commission protection hooks.

4. **"Setup Call" Negotiation Copilot (HUD)**:
   - Instant buy-box calculation (Estimated ARV, Rehab estimate, 15% investor margin, 50–60% target offer range, Formula MAO).
   - Dynamic 5-step call script tailored to the specific property condition and asking price.

5. **1-Click Florida FAR/BAR & LOI Contract Engine (PandaDoc API)**:
   - Pre-fills Buyer Entity (`Peak Investments LLC and/or Assigns`) and Signer (`Johnathan Roberts`).
   - Page 12 automatically preserves the listing agent's brokerage commission.
   - Generates downloadable PDFs or dispatches for e-signature via PandaDoc API with live session links.
