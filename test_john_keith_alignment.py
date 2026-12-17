"""
End-to-end verification suite covering all 18 checks from the John & Keith alignment brief.
Tests backend endpoints, Lauren engine wording/flow, 407 Report alignment, Florida 4-point
trigger matching, Call HUD + Agent Scenario, LOI SMS, LOI Email, Remarks highlighter,
Florida DOR Comps visibility, 407 Calculator modal, and Yucatan agreed-numbers preservation.
"""

import copy
import json
import re
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

import server
from src import fixer_call_hud as hud, lauren_engine as le
from src.lauren_engine import lauren_engine
from src.florida_underwriter_engine import underwrite_407flips_deal

ROOT = Path(__file__).resolve().parent


class JohnKeithAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.real_fixers = json.loads((ROOT / "data/on_market_fixers.json").read_text(encoding="utf-8"))
        self.test_123 = copy.deepcopy(next(f for f in self.real_fixers if "123 Main St" in f.get("address", "")))
        self.yucatan = copy.deepcopy(next(f for f in self.real_fixers if "6615 Yucatan Dr" in f.get("address", "")))

    def _assert_clean_sms(self, text: str):
        for bad in ("—", "–", "-", "...", "…", "~"):
            self.assertNotIn(bad, text, f"Forbidden token {bad!r} in SMS: {text}")

    # Check 1: Opener on 123 Main St and Yucatan
    def test_01_hook_template_123_main_and_yucatan(self):
        with patch.object(server, "load_fixers", return_value=[copy.deepcopy(self.test_123)]), patch.object(server, "save_fixers"):
            client = TestClient(server.app)
            resp = client.post(f"/api/fixers/{self.test_123['id']}/spin-hook")
        self.assertEqual(resp.status_code, 200)
        hook = resp.json()["opening_hook"]
        self._assert_clean_sms(hook)
        self.assertEqual(
            hook,
            "Hi John, this is Lauren. I've been looking at your 123 Main St listing "
            "and it could be a good project for us. Anything I should know "
            "that isn't in the listing before I run my numbers?",
        )
        self.assertNotIn("Orlando", hook)
        self.assertNotIn("32801", hook)

        yuc_hook = lauren_engine.generate_opening_hook(copy.deepcopy(self.yucatan))
        self._assert_clean_sms(yuc_hook)
        self.assertEqual(
            yuc_hook,
            "Hi Jama, this is Lauren. I've been looking at your 6615 Yucatan Dr listing "
            "and it could be a good project for us. Anything I should know "
            "that isn't in the listing before I run my numbers?",
        )
        self.assertNotIn("john", yuc_hook.lower())

    # Check 2: Simplified 4-step SMS flow + reply templates
    def test_02_simplified_sms_flow_and_replies(self):
        fixer = copy.deepcopy(self.test_123)
        fixer["current_node"] = "OPENING_HOOK"
        fixer["messages"] = []
        fixer["agent_email"] = "john@407flips.com"

        # Step 1 -> Step 2 (neither roof nor AC covered)
        r2 = lauren_engine.evaluate_inbound(fixer, "Needs kitchen, baths, and floors updated, mostly dated inside.")
        self.assertEqual(r2["node"], "FOLLOW_UP")
        self.assertEqual(
            r2["reply_text"],
            "Thanks, appreciate that. How old are the roof and AC, and any other major issues I should factor in?",
        )

        # Step 2 -> Step 3 (Pencil out + confirm actual email)
        r3 = lauren_engine.evaluate_inbound(fixer, "Roof is 15 years old, AC is 10 years old, nothing else major.")
        self.assertEqual(r3["node"], "PENCIL_OUT")
        self.assertEqual(
            r3["reply_text"],
            "Thanks for the info, I'll pencil it out with what I have and get back to you with my offer. "
            "Is john@407flips.com the best email to send it to?",
        )

        # Step 3 fallback when no email on record
        f_no_email = copy.deepcopy(fixer)
        f_no_email["agent_email"] = ""
        f_no_email["current_node"] = "FOLLOW_UP"
        r3_no_email = lauren_engine.evaluate_inbound(f_no_email, "Roof is original.")
        self.assertEqual(
            r3_no_email["reply_text"],
            "Thanks for the info, I'll pencil it out with what I have and get back to you with my offer. "
            "What's the best email to send it to?",
        )

        # Reply: Just send your offer
        f_send = copy.deepcopy(self.test_123)
        f_send["current_node"] = "OPENING_HOOK"
        f_send["agent_email"] = "agent@example.com"
        r_send = lauren_engine.evaluate_inbound(f_send, "Just send your offer.")
        self.assertEqual(
            r_send["reply_text"],
            "Sounds good, I'll get it over to you today. Is agent@example.com the best one?",
        )

        # Reply: Who is this (no mention of John)
        r_who = lauren_engine.evaluate_inbound(copy.deepcopy(self.test_123), "Who is this?")
        self.assertEqual(r_who["reply_text"], "It's Lauren, we've been texting about your 123 Main St listing.")
        self.assertNotIn("john", r_who["reply_text"].lower())

        # Reply: Who is John (only when agent explicitly asks)
        r_john = lauren_engine.evaluate_inbound(copy.deepcopy(self.test_123), "Wait who is John?")
        self.assertEqual(
            r_john["reply_text"],
            "John's my partner, he handles the buying side. The offer in your email is from him, "
            "and he'll get a contract over once the seller accepts.",
        )

        # Step 4: Offer heads-up SMS loaded after LOI email succeeds (never auto-sent)
        sent_sms = []
        fixer_for_email = copy.deepcopy(self.test_123)
        fixer_for_email["underwriting"]["offer_price"] = 130000.0
        with (
            patch.object(server, "load_fixers", return_value=[fixer_for_email]),
            patch.object(server, "save_fixers"),
            patch.object(server, "send_email", return_value={"status": "success", "message": "Sent"}),
            patch.object(server, "send_sms", side_effect=lambda **kw: (sent_sms.append(kw), {"status": "success"})[1]),
        ):
            client = TestClient(server.app)
            resp = client.post("/api/email/send", json={
                "agent_id": fixer_for_email["id"],
                "recipient_email": "john@407flips.com",
                "subject": "Offer on 123 Main St",
                "html_content": "<p>Test</p>",
                "metadata": {"template": "loi_offer", "address": fixer_for_email["address"], "offer_amount": 130000},
            })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(sent_sms), 0, "LOI email must NOT auto-send SMS")
        self.assertTrue(resp.json().get("fixer_updated"))
        expected_heads_up = (
            "Hi John, just emailed my offer with the comps attached so you can see how I got there. "
            "It's 130k cash as is, 1% EMD, 7 day inspection, I pay closing, and you keep both sides of the commission. "
            "Can you present it to the seller?"
        )
        self.assertEqual(fixer_for_email["suggested_reply"], expected_heads_up)
        self.assertEqual(fixer_for_email["current_node"], "OFFER_SENT")

    # Check 3 & 5: Standing LOI email is gone; Send LOI SMS sends ONLY locked-in short SMS
    def test_03_05_standing_loi_email_deleted_and_loi_sms_locked(self):
        server_src = (ROOT / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("Official Cash Offer & Standing LOI", server_src)
        self.assertNotIn("offer stands 30 days", server_src)
        self.assertNotIn("Full LOI is in your email", server_src)

        fixer = copy.deepcopy(self.test_123)
        fixer["underwriting"]["arv"] = 210000.0
        fixer["underwriting"]["total_rehab"] = 60000.0
        fixer["underwriting"]["rehab_per_sqft"] = 40.0
        fixer["underwriting"]["offer_price"] = 99600.0

        sent_sms = []
        sent_email = []
        with (
            patch.object(server, "load_fixers", return_value=[fixer]),
            patch.object(server, "save_fixers"),
            patch.object(server, "send_sms", side_effect=lambda **kw: (sent_sms.append(kw), {"status": "success"})[1]),
            patch.object(server, "send_email", side_effect=lambda **kw: (sent_email.append(kw), {"status": "success"})[1]),
        ):
            client = TestClient(server.app)
            resp = client.post(f"/api/fixers/{fixer['id']}/send-standing-loi")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(sent_email), 0, "Standing LOI button must NEVER send an email")
        self.assertEqual(len(sent_sms), 1)
        expected_sms = (
            "Hi John, ran the numbers on 123 Main St. Comps 210k renovated, Medium Rehab 60k, "
            "puts me at 99.6k cash as is. 1% EMD, 7 day inspection, 21 day close, 2 day expiry, I pay closing. "
            "You keep both sides, full commission. Can you present it? John, 407 Flips"
        )
        self.assertEqual(sent_sms[0]["message"], expected_sms)
        self.assertEqual(resp.json()["sms_text"], expected_sms)

    # Check 8, 9, 10, 11: 407 Report on 123 Main St & Yucatan + Three Offer Cards + LOI terms
    def test_08_09_10_11_407_report_alignment_and_triggers(self):
        client = TestClient(server.app)
        with patch.object(server, "load_fixers", return_value=[copy.deepcopy(self.test_123), copy.deepcopy(self.yucatan)]):
            r_123 = client.post("/api/underwrite/407flips", json={
                "fixer_id": self.test_123["id"],
                "address": self.test_123["address"],
                "listing_price": self.test_123["list_price"],
                "arv": self.test_123["effective_arv"],
                "sqft": int(self.test_123["sqft"]),
                "year_built": int(self.test_123["year_built"]),
                "condition_notes": self.test_123.get("remarks", ""),
            })
            self.assertEqual(r_123.status_code, 200)
            rep_123 = r_123.json()["report"]
            mb = rep_123["mao_breakdown"]
            self.assertEqual(mb["arv"], 250000.0)
            self.assertEqual(mb["rehab_cost"], 60000.0)
            self.assertEqual(mb["total_fees_9pct"], 22500.0)
            self.assertEqual(mb["flipper_profit_15pct"], 37500.0)
            self.assertEqual(mb["max_offer_mao"], 130000.0)
            self.assertNotIn("two_tier_rehab", rep_123)
            self.assertNotIn("flipper_profit_14pct", mb)
            self.assertNotIn("tier1_flip_rehab", mb)
            self.assertNotIn("tier2_rental_rehab", mb)

            # Offer cards (Check 10 & 11)
            offers = rep_123["three_tier_offers"]
            self.assertEqual(offers["offer_1_clean_cash"]["amount"], 124800.0)
            self.assertEqual(offers["offer_2_inspection_contingency"]["amount"], 130000.0)
            self.assertEqual(offers["offer_3_terms_novation"]["amount"], 170000.0)
            self.assertIn("1% non-refundable EMD", offers["offer_1_clean_cash"]["terms"])
            self.assertNotIn("2,500", offers["offer_1_clean_cash"]["terms"])
            self.assertIn("1% EMD", offers["offer_2_inspection_contingency"]["terms"])
            self.assertIn("7-day inspection", offers["offer_2_inspection_contingency"]["terms"])
            self.assertIn("21 days or sooner", offers["offer_2_inspection_contingency"]["terms"])
            self.assertIn("2-day expiry", offers["offer_2_inspection_contingency"]["terms"])

            # Yucatan triggers (Check 9): roof 2020 + AC 2023 -> NO roof or HVAC trigger; plumbing fires
            r_yuc = client.post("/api/underwrite/407flips", json={
                "fixer_id": self.yucatan["id"],
                "address": self.yucatan["address"],
                "listing_price": self.yucatan["list_price"],
                "arv": self.yucatan["effective_arv"],
                "sqft": int(self.yucatan["sqft"]),
                "year_built": int(self.yucatan["year_built"]),
                "condition_notes": self.yucatan["remarks"],
            })
            self.assertEqual(r_yuc.status_code, 200)
            rep_yuc = r_yuc.json()["report"]
            trigger_ids = [t["trigger_id"] for t in rep_yuc["insurance_trigger_matrix"]["triggers"]]
            self.assertNotIn("TRIGGER_ROOF", trigger_ids)
            self.assertNotIn("TRIGGER_HVAC", trigger_ids)
            self.assertIn("TRIGGER_PLUMBING_CAST_IRON", trigger_ids)
            # Trigger dollars must NOT be added to rehab (matches live Yucatan card rehab & MAO)
            expected_yuc_rehab = float(self.yucatan["underwriting"]["total_rehab"])
            expected_yuc_mao = float(self.yucatan["underwriting"]["offer_price"])
            self.assertEqual(rep_yuc["mao_breakdown"]["rehab_cost"], expected_yuc_rehab)
            self.assertAlmostEqual(rep_yuc["mao_breakdown"]["max_offer_mao"], expected_yuc_mao, delta=5.0)

    # Check 15: Call HUD Agent Scenario on 123 Main St -> ARV 200k, repairs 20k => $132,000
    def test_15_call_hud_agent_scenario_123_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixers_path = Path(tmp) / "fixers.json"
            fixer_copy = copy.deepcopy(self.test_123)
            # Even AFTER running the 407 Report on 123 Main St, Agent Scenario must still work!
            fixer_copy["underwriting_407flips"] = underwrite_407flips_deal(
                address=fixer_copy["address"],
                listing_price=fixer_copy["list_price"],
                arv=250000.0,
                sqft=1500,
                year_built=1980,
                rehab_cost=60000.0,
                rehab_per_sqft=40.0,
            )
            fixers_path.write_text(json.dumps([fixer_copy]), encoding="utf-8")
            with patch.object(le, "FIXERS_DATA_FILE", str(fixers_path)):
                client = TestClient(server.app)
                resp = client.post(
                    f"/api/fixers/{fixer_copy['id']}/call-hud/agent-scenario",
                    json={
                        "agent_arv": 200000,
                        "agent_repairs": 20000,
                        "underwriting": fixer_copy["underwriting"],
                        "underwriting_407flips": fixer_copy["underwriting_407flips"],
                    },
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json()["cash_mao"], 132000.0)

    # Check 16, 17, 18: Pushback on the number & Volunteered lower comp (note only, never overwrites ARV)
    def test_16_17_18_pushback_and_lower_comp_note_only(self):
        yuc = copy.deepcopy(self.yucatan)
        yuc["current_node"] = "OPENING_HOOK"
        yuc["messages"] = []
        yuc["effective_arv"] = 368500.0
        yuc["underwriting"] = {
            "arv": 368500.0,
            "sqft": 1589.0,
            "rehab_per_sqft": 45.0,
            "sqft_rehab_cost": 71505.0,
            "high_ticket_total": 15995.0,
            "total_rehab": 87500.0,
            "wholesale_fee": 0.0,
            "offer_price": 192560.0,
        }

        # 1. Yucatan has roof + AC in remarks -> Follow Up Version A (no roof/AC asked)
        r1 = lauren_engine.evaluate_inbound(yuc, "Kitchen and bathrooms outdated, needs cosmetics.")
        self.assertEqual(r1["node"], "FOLLOW_UP")
        self.assertEqual(
            r1["reply_text"],
            "Thanks, appreciate that. Any bigger issues like foundation, electrical or plumbing, "
            "or is the rest mostly cosmetic?",
        )

        # 2. Pushback on the number -> locked pushback template
        r2 = lauren_engine.evaluate_inbound(yuc, "My client is not going any lower he already turned down two lowballs today")
        self.assertEqual(
            r2["reply_text"],
            "Fair, but it's based on repairs plus my margin, comps are in the email. "
            "Where would we need to be for the seller to look at it?",
        )

        # 3. Agent volunteers a LOWER comp number (350k < 368.5k) -> note only, NEVER overwrites ARV or offer!
        r3 = lauren_engine.evaluate_inbound(yuc, "From what I see comps are around 350k in this pocket.")
        self.assertEqual(
            r3["reply_text"],
            "That helps, appreciate it. I'll run it with that and get my offer over.",
        )
        self.assertEqual(yuc["agent_volunteered_comp"], 350000.0)
        self.assertIn("350,000", yuc.get("comp_notes", ""))
        self.assertEqual(yuc["effective_arv"], 368500.0, "Must NOT auto-overwrite effective_arv")
        self.assertEqual(yuc["underwriting"]["arv"], 368500.0, "Must NOT auto-overwrite underwriting ARV")
        self.assertEqual(yuc["underwriting"]["offer_price"], 192560.0, "Must NOT auto-recalculate offer")

        # 4. Higher comp (420k > 368.5k) must NOT trigger lower-comp template
        yuc_high = copy.deepcopy(yuc)
        yuc_high["current_node"] = "FOLLOW_UP"
        r_high = lauren_engine.evaluate_inbound(yuc_high, "Comps are easily 420k fixed up.")
        self.assertNotIn("I'll run it with that", r_high["reply_text"])
        self.assertEqual(r_high["node"], "PENCIL_OUT")

        # Live on_market_fixers.json Yucatan record stays untouched (not overwritten by evaluation)
        self.assertGreater(self.yucatan["underwriting"]["arv"], 0)
        self.assertGreater(self.yucatan["underwriting"]["total_rehab"], 0)
        self.assertGreater(self.yucatan["underwriting"]["offer_price"], 0)

    # Browser checks: 4, 6, 7 (LOI Email), 12 (Remarks AC bug), 13 (DOR button), 14 (Calculator modal), 15 (Call HUD)
    def test_browser_ui_checks_4_6_7_12_13_14_15(self):
        html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
        html = re.sub(r'<script src="[^"]+"[^>]*></script>', "", html)
        html = html.replace("tailwind.config =", "window.tailwind = {}; tailwind.config =")

        fixers_data = [copy.deepcopy(self.test_123), copy.deepcopy(self.yucatan)]
        errors = []

        with tempfile.TemporaryDirectory() as tmp:
            fixers_file = Path(tmp) / "fixers.json"
            fixers_file.write_text(json.dumps(fixers_data), encoding="utf-8")
            notes_file = Path(tmp) / "calls.json"
            with (
                patch.object(le, "FIXERS_DATA_FILE", str(fixers_file)),
                patch.object(hud, "NOTES_FILE", notes_file),
            ):
                client = TestClient(server.app)
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    page.on("dialog", lambda d: d.accept())

                    def route_local(route):
                        req = route.request
                        path = urlparse(req.url).path
                        if path == "/":
                            route.fulfill(status=200, content_type="text/html", body=html)
                        elif path == "/fixer-call-hud.css":
                            route.fulfill(status=200, content_type="text/css", body=(ROOT / "frontend/fixer-call-hud.css").read_text())
                        elif path.startswith("/api/"):
                            resp = client.request(req.method, path, content=req.post_data, headers={"Content-Type": "application/json"})
                            route.fulfill(status=resp.status_code, content_type="application/json", body=resp.content)
                        else:
                            route.fulfill(status=404, body="")

                    page.route("**/*", route_local)
                    page.goto("http://dealhunter.test/", wait_until="load")
                    page.add_style_tag(content=".hidden { display: none !important; }")
                    page.add_script_tag(content=(ROOT / "frontend/app.js").read_text(encoding="utf-8"))
                    page.add_script_tag(content=(ROOT / "frontend/fixer-call-hud.js").read_text(encoding="utf-8"))

                    # Check 13: Florida DOR Comps button hidden on Lauren, visible on Lana
                    page.evaluate("switchDesk('LAUREN')")
                    expect(page.locator("#btnFloridaDorComps")).to_be_hidden()
                    page.evaluate("switchDesk('LANA')")
                    expect(page.locator("#btnFloridaDorComps")).to_be_visible()
                    page.evaluate("switchDesk('LAUREN')")
                    expect(page.locator("#btnFloridaDorComps")).to_be_hidden()

                    # Populate fixers and render
                    page.evaluate("(f) => { allFixers = f; renderFixers(f); }", fixers_data)

                    # Check 4, 6, 7: Send Email Offer LOI (new subject, Lauren intro line, first name only, bold ONLY in terms list & signature)
                    page.evaluate(f"openEmailModal('{self.test_123['id']}')")
                    subj = page.locator("#emailSubjectInput").input_value()
                    body = page.locator("#emailBodyText").input_value()
                    self.assertEqual(subj, "Offer on 123 Main St")
                    self.assertNotIn("cash offer", subj.lower())
                    self.assertNotIn("407 flips", subj.lower())
                    self.assertIn("<p>Hi John,</p>", body)
                    self.assertIn(
                        "<p>Lauren works with me, she was texting with you about 123 Main St. Here is my offer on it.</p>",
                        body,
                    )
                    self.assertTrue(
                        body.index("<p>Hi John,</p>")
                        < body.index("Lauren works with me, she was texting with you about 123 Main St. Here is my offer on it.")
                        < body.index("I have reviewed the property")
                    )
                    self.assertNotIn("Hi John Roberts", body)
                    self.assertIn("1%", body)
                    self.assertIn("5 days", body)
                    self.assertIn("3 days", body)
                    self.assertIn("Sellers preferred timeline", body)
                    self.assertIn("No buyer's agent, you keep both sides, full commission", body)
                    self.assertIn("(407) 815-5043", body)
                    self.assertNotIn("407 Flips co.", body)
                    self.assertIn("Please present this offer to the seller. Once accepted, I'll send a contract over.", body)
                    # Check bold tags ONLY appear inside <ul>...</ul> and <strong>Johnathan Roberts</strong>
                    body_without_ul = re.sub(r"<ul>.*?</ul>", "", body, flags=re.DOTALL)
                    strongs_outside_ul = re.findall(r"<(?:strong|b)>(.*?)</(?:strong|b)>", body_without_ul, flags=re.IGNORECASE)
                    self.assertEqual(strongs_outside_ul, ["Johnathan Roberts"], f"Unexpected bold tags outside terms list: {strongs_outside_ul}")
                    page.evaluate("closeModal('emailModal')")

                    # Check 12: Remarks highlighter does NOT highlight "ac" inside "replaced", "back", or "acre"
                    hl_yuc = page.evaluate("(r) => highlightListingRemarks(r)", self.yucatan["remarks"])
                    self.assertNotRegex(hl_yuc, r"repl<span[^>]*>ac</span>ed", f"Highlighted 'ac' inside replaced: {hl_yuc}")
                    self.assertNotRegex(hl_yuc, r"b<span[^>]*>ac</span>k", f"Highlighted 'ac' inside back: {hl_yuc}")
                    self.assertNotRegex(hl_yuc, r"<span[^>]*>ac</span>re", f"Highlighted 'ac' inside acre: {hl_yuc}")
                    self.assertIn(">roof replaced in 2020</span>", hl_yuc)
                    self.assertIn(">A/C in 2023</span>", hl_yuc)
                    hl_ac_ctx = page.evaluate("highlightListingRemarks('Has a new AC and also not working AC unit out back.')")
                    self.assertIn(">new AC</span>", hl_ac_ctx)
                    self.assertIn(">not working AC</span>", hl_ac_ctx)
                    self.assertNotRegex(hl_ac_ctx, r"b<span[^>]*>ac</span>k")

                    # Check 14: 407 Calculator button, sheet tiers, $10,000 default wholesale fee -> changeable to $0, apply for contract
                    page.evaluate(f"open407CalculatorModal('{self.test_123['id']}')")
                    expect(page.locator("#calc407Modal")).to_be_visible()
                    self.assertEqual(page.locator("#calc407WholesaleFee").input_value(), "10000")
                    # Sheet tiers present (0, 25, 30, 35, 40, 45, 50, 55, 60, 65, 75, 125, 150, 175)
                    tier_vals = page.locator("#calc407RehabTier option").evaluate_all("opts => opts.map(o => Number(o.value))")
                    self.assertEqual(tier_vals, [0, 25, 30, 35, 40, 45, 50, 55, 60, 65, 75, 125, 150, 175])
                    # On 123 Main St: ARV 250k, 1500 sqft, $40/sqft = $60k rehab -> Dispo/MAO $130,000, Offer w/ $10k ws fee = $120,000
                    expect(page.locator("#calc407OutMao")).to_have_text("$130,000")
                    expect(page.locator("#calc407OutOffer")).to_have_text("$120,000")
                    # Change wholesale fee to $0 -> Offer = $130,000, MAO stays $130,000
                    page.evaluate("setCalc407WholesaleFee(0)")
                    expect(page.locator("#calc407OutMao")).to_have_text("$130,000")
                    expect(page.locator("#calc407OutOffer")).to_have_text("$130,000")
                    # Adjust ARV to 260k and wholesale fee to 10k and apply for contract
                    page.locator("#calc407Arv").fill("260000")
                    page.evaluate("setCalc407WholesaleFee(10000)")
                    # 260k - 60k - 23.4k (9%) - 39k (15%) = 137,600 MAO; - 10k ws = 127,600 contract offer
                    expect(page.locator("#calc407OutMao")).to_have_text("$137,600")
                    expect(page.locator("#calc407OutOffer")).to_have_text("$127,600")
                    page.locator("#btnApply407Calc").click()
                    expect(page.locator("#calc407Modal")).to_be_hidden()
                    saved_fixers = json.loads(fixers_file.read_text(encoding="utf-8"))
                    saved_123 = next(f for f in saved_fixers if f["id"] == self.test_123["id"])
                    self.assertEqual(saved_123["underwriting"]["dispo_target"], 137600.0)
                    self.assertEqual(saved_123["underwriting"]["wholesale_fee"], 10000.0)
                    self.assertEqual(saved_123["underwriting"]["offer_price"], 127600.0)

                    # Check 15 (UI): Call HUD shows 15% profit margin (not 14%) even after 407 Report
                    page.evaluate(f"""(f) => {{
                        f.underwriting_407flips = {{
                            mao_breakdown: {{
                                arv: 250000, max_offer_mao: 130000, flipper_profit_15pct: 37500,
                                closing_cost_2pct: 5000, carrying_cost_2pct: 5000, agent_commission_5pct: 12500
                            }}
                        }};
                        allFixers = [f];
                    }}""", copy.deepcopy(self.test_123))
                    page.evaluate(f"openFixerCallHud('{self.test_123['id']}')")
                    expect(page.locator("#fixerCallHud")).to_be_visible()
                    expect(page.locator("#fcFinancials")).to_contain_text("$250,000")
                    expect(page.locator("#fcFinancials")).to_contain_text("$60,000")
                    expect(page.locator("#fcFinancials")).to_contain_text("$130,000")
                    page.locator("#fcStageButton4").click()
                    expect(page.locator("#fcStageBody4")).to_contain_text("15% profit margin")
                    expect(page.locator("#fcStageBody4")).not_to_contain_text("14% profit margin")

                    self.assertEqual(errors, [], f"Browser page errors: {errors}")
                    browser.close()


if __name__ == "__main__":
    unittest.main()
