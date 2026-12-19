---
name: sms-outreach
description: Run Lauren's locked 4-step SMS sequence, process inbound agent replies through Agent Deal Hunter's deterministic engine, and enforce hard Needs_Human handoff triggers.
---

# SMS Outreach (Lauren Desk)

## Locked 4-Step Sequence (Preserve Verbatim — Do Not Rewrite)

### Step 1 — Opener (`OPENING_HOOK`)
Sent to `Ready_for_Outreach` leads via `POST /api/fixers/{fixer_id}/send-sms` (using the lead's `opening_hook`):
> Hi [first name], this is Lauren. I've been looking at your [address] listing and it could be a good project for us. Anything I should know that isn't in the listing before I run my numbers?

### Step 2 — Follow Up (`FOLLOW_UP` / `VETTING_REPAIRS`)
Generated automatically by `POST /api/fixers/{fixer_id}/inbound` based on what roof/AC details are already disclosed (acknowledging named issues naturally, e.g. `Got it, roof and AC noted.` — and **automatically skipped to Step 3 `PENCIL_OUT`** if the agent already disclosed roof + AC and confirmed the rest is cosmetic):
- Both roof and AC covered:
  > [Ack] Any other major issues like foundation, electrical or plumbing, or is the rest mostly cosmetic?
- Neither roof nor AC covered:
  > [Ack] How old are the roof and AC, and any other major issues I should factor in?
- Roof covered, AC missing:
  > [Ack] How old is the AC, and any other major issues I should factor in?
- AC covered, roof missing:
  > [Ack] How old is the roof, and any other major issues I should factor in?

### Step 3 — Pencil Out (`PENCIL_OUT`)
Generated automatically by `POST /api/fixers/{fixer_id}/inbound` (acknowledging named issues like `Got it, panel noted.`):
- If `agent_email` is on file:
  > [Ack] I'll pencil it out and get my offer over. Is [agent_email] still the best email?
- If `agent_email` is blank:
  > [Ack] I'll pencil it out and get my offer over. What's the best email to send it to?

### Step 4 — Offer / Contract Heads-Up (`OFFER_SENT` / `FARBAR_SENT` / `CONTRACT_SENT`)
Sent immediately after `offer-delivery` dispatches the email (no mid-thread re-introduction):
- **LOI Offer Heads-Up (`OFFER_SENT`):**
  > Just emailed the offer over on [street] at [offer]k cash as is with the comps attached. Let me know what the seller thinks.
- **Direct Contract + Comps Heads-Up (`FARBAR_SENT`):**
  > Just emailed the contract and comps over for [street] at [offer]k cash as is. Let me know what the seller thinks.
- **PandaDoc Final Contract Heads-Up (`CONTRACT_SENT`):**
  > Just sent the contract for [street] over through PandaDoc for signature. Looking forward to getting this one closed with you.

---

## Locked Reply Templates (Returned Verbatim by `/api/fixers/{fixer_id}/inbound`)
- **"Who is this":**
  > It's Lauren, we've been texting about your [street] listing.
- **"Who is John" (ONLY if asked about John):**
  > John's my partner, he handles the buying side. The offer in your email is from him, and he'll get a contract over once the seller accepts.
- **"Are you an agent / represented":**
  > No, we're direct cash buyers and unrepresented, so you can write up the offer for us if the numbers work. Are the sellers flexible on price for a quick close?
- **POF requested (3 short bubbles via `|||`):**
  > Happy to send a POF, takes our bank about 3 days for a fresh one per property. ||| If the seller entertains it I'll request right away and make it contingent on POF. ||| Want me to shoot the offer to [agent_email]?
- **Wholesaler inquiry (2 short bubbles via `|||`):**
  > Nope, we're buyers. Flip, partner, or assign depending on workload. Cash close, commission protected. ||| [Followed by missing 5-majors question or email close question — never ends on dead air]
- **Pushback on the number:**
  - After offer email sent: `Fair, it's based on the repairs needed and the comps in the email. Where would we need to be for the seller to look at it?`
  - Before offer email sent: `Fair, our numbers are based on the repairs needed and local comps. Where would we need to be for the seller to look at it?`
- **"Just send your offer":**
  > Sounds good, I'll get it over to you today. Is [agent_email] the best one?
  *(or `Sounds good, I'll get it over to you today. What's the best email to send it to?` if blank)*
- **Volunteered lower comp number:**
  > That helps, appreciate it. I'll run it with that and get my offer over.
- **Soft No (auto-logs 30-day follow-up):**
  > Appreciate it! We'll keep an eye out and check back in a few weeks. If anything changes on this one or another project pops up, feel free to reach out anytime.

---

## Inbound Reply Procedure
1. **Check Hard Escalation Triggers FIRST (before replying):**
   - **Opt-out** (`stop`, `unsubscribe`, `remove`, `wrong number`, `do not contact`, hostility) → call `POST /api/fixers/{fixer_id}/inbound` so global opt-out logs and status becomes `DEAD`. Send **no** reply.
   - **Call request** (`call me`, `give me a call`, `let's talk on the phone`) → set status `Needs_Human` with reason `"Agent requested phone call"`. Send **no** reply.
   - **Complaint** → set status `Needs_Human` with reason `"Agent complaint"`. Send **no** reply.
   - **Counteroffer** (`seller wants $X`, `can you do $X`, `come up to $X`) → set status `Needs_Human` with reason `"Counteroffer received"`. Send **no** reply.
   - *(Note: **POF requests** and **new email addresses** are NOT `Needs_Human` stops — process them through `/api/fixers/{fixer_id}/inbound`, which auto-saves any new email and returns the locked 3-day bank POF reply verbatim.)*
2. **If agent confirms or provides an email address while in `PENCIL_OUT`:**
   - Save email via `POST /api/fixers/{fixer_id}/email` if new.
   - Hand off immediately to the `offer-delivery` skill.
3. **For all standard replies:**
   - Call `POST /api/fixers/{fixer_id}/inbound` with `{ "message": "<agent text>" }`.
   - Send the exact returned `eval.reply_text` verbatim via `POST /api/fixers/{fixer_id}/send-sms` (respecting the `8:30 AM – 7:30 PM` window and pacing delay).
   - Never rewrite locked copy and never exceed 1–2 sentences.
