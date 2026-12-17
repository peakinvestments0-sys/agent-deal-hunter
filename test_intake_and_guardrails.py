"""Verification tests for Stage 1 -> Stage 2 intake pipeline, LOI email guardrail, city rotation, and muse_config."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import server
from src import intake_pipeline


class TestIntakePipelineAndGuardrails(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.fixers_file = self.tmp / "on_market_fixers.json"
        self.saved_file = self.tmp / "saved_searches.json"
        self.rejected_file = self.tmp / "rejected_fixers.json"
        self.fixers_file.write_text("[]", encoding="utf-8")

        self._patches = [
            patch("src.lauren_engine.FIXERS_DATA_FILE", str(self.fixers_file)),
            patch("src.intake_pipeline.SAVED_SEARCHES_FILE", str(self.saved_file)),
            patch("src.intake_pipeline.REJECTED_FIXERS_FILE", str(self.rejected_file)),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.tmpdir.cleanup()

    def test_saved_search_rotation_rejects_userfeed_and_rotates_cities(self):
        with self.assertRaises(ValueError):
            intake_pipeline.add_saved_search("Feed", "https://www.redfin.com/#userFeed")

        intake_pipeline.add_saved_search(
            "Orlando", "https://www.redfin.com/city/13655/FL/Orlando/filter/property-type=house,fixer=true", "Orlando"
        )
        intake_pipeline.add_saved_search(
            "Tampa", "https://www.redfin.com/city/18142/FL/Tampa/filter/property-type=house,fixer=true", "Tampa"
        )
        intake_pipeline.update_schedule_settings({
            "enabled": True,
            "frequency": "twice",
            "run_times": ["07:30", "13:30"],
            "rotation_mode": "next_city",
        })

        slot1 = intake_pipeline.pop_next_rotation_searches(advance=True)
        self.assertEqual([s["label"] for s in slot1["searches"]], ["Orlando"])

        slot2 = intake_pipeline.pop_next_rotation_searches(advance=True)
        self.assertEqual([s["label"] for s in slot2["searches"]], ["Tampa"])

        slot3 = intake_pipeline.pop_next_rotation_searches(advance=True)
        self.assertEqual([s["label"] for s in slot3["searches"]], ["Orlando"])

    def test_two_stage_pipeline_drops_turnkey_and_promotes_verified_fixer(self):
        listings = [
            {
                "address": "101 Turnkey Ln",
                "city": "Orlando",
                "zip": "32801",
                "list_price": 320000,
                "dom": 12,
                "sqft": 1500,
                "redfin_url": "https://www.redfin.com/FL/Orlando/101-Turnkey-Ln-32801/home/1",
                "photo_urls": ["https://ssl.cdn-redfin.com/photo/1/bigphoto/1/1_1.jpg"],
                "agent_name": "Jane Agent",
                "agent_phone": "4075551111",
                "agent_email": "jane@example.com",
            },
            {
                "address": "202 Fixer Dr",
                "city": "Orlando",
                "zip": "32807",
                "list_price": 210000,
                "dom": 25,
                "sqft": 1400,
                "redfin_url": "https://www.redfin.com/FL/Orlando/202-Fixer-Dr-32807/home/2",
                "photo_urls": ["https://ssl.cdn-redfin.com/photo/1/bigphoto/2/2_1.jpg"],
                "agent_name": "Bob Listing",
                "agent_phone": "4075552222",
                "agent_email": "bob@example.com",
            },
            {
                "address": "303 Broken Url Ct",
                "city": "Orlando",
                "zip": "32807",
                "list_price": 190000,
                "dom": 40,
                "sqft": 1300,
                "redfin_url": "",
                "agent_name": "Sam Seller",
                "agent_phone": "4075553333",
            },
        ]

        def fake_triage(fixer, max_photos=8):
            addr = fixer["address"]
            if "Turnkey" in addr:
                return {
                    "is_fixer_upper": False,
                    "rehab_level": "turnkey",
                    "confidence_score": 92,
                    "red_flags": [],
                    "summary_for_outreach": "Fully renovated retail home.",
                }
            if "Broken" in addr:
                raise RuntimeError("Missing direct listing URL; Bing fallback disabled.")
            return {
                "is_fixer_upper": True,
                "rehab_level": "heavy",
                "confidence_score": 91,
                "red_flags": ["aged shingle roof", "original 1970s kitchen"],
                "summary_for_outreach": "Dated 1970s interior with worn roof and original kitchen.",
            }

        def fake_underwrite(fixer, max_photos=8, reuse_bundle=True):
            self.assertEqual(max_photos, 8)
            self.assertTrue(reuse_bundle)
            return {
                "subject_address": fixer["address"],
                "arv": 340000,
                "sqft": 1400,
                "year_built": 1974,
                "rehab_tier": "Heavy",
                "rehab_per_sqft": 55,
                "sqft_rehab_cost": 77000,
                "high_ticket_total": 0,
                "total_rehab": 77000,
                "closing_cost": 6800,
                "carrying_cost": 6800,
                "agent_commission": 17000,
                "non_profit_fees": 30600,
                "flippers_profit": 51000,
                "mao": 181400,
                "lowball_cash_offer": 171400,
                "offer_1_clean_cash": 174100,
                "offer_2_inspection_target": 181400,
                "offer_3_novation_terms": 231200,
                "one_line_justification": "Median of 3 renovated comps -> $340,000 ARV",
                "comps": [
                    {"address": "Comp 1", "price": 340000, "role": "ARV Comp 1", "is_as_is": False},
                    {"address": "Comp 2", "price": 345000, "role": "ARV Comp 2", "is_as_is": False},
                ],
                "completed_capex": [],
                "arv_below_as_is_flag": False,
                "sanity_warnings": [],
            }

        with patch("src.intake_pipeline.run_triage_for_fixer", side_effect=fake_triage) as m_triage, \
             patch("src.intake_pipeline.run_underwriter_for_fixer", side_effect=fake_underwrite) as m_uw:
            summary = intake_pipeline.process_fixer_batch(listings, source="test")

        self.assertEqual(summary["dropped_not_fixer"], 1)
        self.assertEqual(summary["ready_for_outreach"], 1)
        self.assertEqual(summary["needs_human"], 1)
        self.assertEqual(m_triage.call_count, 3)
        self.assertEqual(m_uw.call_count, 1)  # Stage 2 ONLY ran on the 1 passing fixer

        fixers = json.loads(self.fixers_file.read_text(encoding="utf-8"))
        by_addr = {f["address"]: f for f in fixers}
        self.assertNotIn("101 Turnkey Ln", by_addr)
        self.assertEqual(by_addr["202 Fixer Dr"]["status"], "Ready_for_Outreach")
        self.assertEqual(by_addr["202 Fixer Dr"]["summary_for_outreach"], "Dated 1970s interior with worn roof and original kitchen.")
        self.assertEqual(by_addr["202 Fixer Dr"]["red_flags"], ["aged shingle roof", "original 1970s kitchen"])
        self.assertEqual(by_addr["303 Broken Url Ct"]["status"], "Needs_Human")

        # Re-running the exact same batch should dedupe all 3 with zero API calls
        with patch("src.intake_pipeline.run_triage_for_fixer") as m_triage2, \
             patch("src.intake_pipeline.run_underwriter_for_fixer") as m_uw2:
            summary2 = intake_pipeline.process_fixer_batch(listings, source="test_repeat")
        self.assertEqual(summary2["skipped_duplicate"], 3)
        self.assertEqual(m_triage2.call_count, 0)
        self.assertEqual(m_uw2.call_count, 0)

    def test_email_guardrail_blocks_blank_zero_or_errored_arv_and_sets_needs_human(self):
        client = TestClient(server.app)

        # Ingest a fixer and zero out its ARV / offer price
        ingest_resp = client.post("/api/fixers/ingest", json={
            "address": "404 Uncomped Ave",
            "city": "Orlando",
            "list_price": 200000,
            "sqft": 1400,
            "agent_name": "Test Agent",
            "agent_phone": "4075554444",
            "agent_email": "agent@example.com",
        })
        self.assertEqual(ingest_resp.status_code, 200)
        fixer_id = ingest_resp.json()["fixer"]["id"]

        # Simulate blank/0 offer_price and errored arv_underwriting
        fixers = json.loads(self.fixers_file.read_text(encoding="utf-8"))
        fixers[0]["underwriting"]["arv"] = 0
        fixers[0]["underwriting"]["offer_price"] = 0
        fixers[0]["underwriting"]["dispo_target"] = 0
        self.fixers_file.write_text(json.dumps(fixers, indent=2), encoding="utf-8")

        with patch("server.send_email") as m_send:
            resp = client.post("/api/email/send", json={
                "agent_id": fixer_id,
                "recipient_email": "agent@example.com",
                "subject": "Offer on 404 Uncomped Ave",
                "html_content": "<p>Test LOI</p>",
                "metadata": {"template": "loi_offer", "fixer_id": fixer_id},
            })
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get("blocked"))
        self.assertEqual(body.get("fixer_status"), "Needs_Human")
        self.assertEqual(m_send.call_count, 0)

        # Confirm status persisted on disk and ?status=Needs_Human filter works
        nh_list = client.get("/api/fixers?status=Needs_Human").json()
        self.assertEqual(len(nh_list), 1)
        self.assertEqual(nh_list[0]["id"], fixer_id)

    def test_guardrail_blocks_single_comp_and_offer_above_list_price(self):
        # 1. Single ARV comp outlier -> blocked
        one_comp_fixer = {
            "status": "Ready_for_Outreach",
            "list_price": 250000,
            "underwriting": {"arv": 350000, "offer_price": 180000},
            "arv_underwriting": {"arv": 350000, "mao": 180000, "comps": [{"address": "Solo Comp", "is_as_is": False}]},
        }
        ok1, reason1 = intake_pipeline.validate_fixer_for_offer_dispatch(one_comp_fixer, require_comps=True)
        self.assertFalse(ok1)
        self.assertIn("minimum 2", reason1)

        # 2. Offer price > list price -> blocked even with 2+ comps
        over_list_fixer = {
            "status": "Ready_for_Outreach",
            "list_price": 179900,
            "underwriting": {"arv": 736500, "offer_price": 427741},
            "arv_underwriting": {
                "arv": 736500,
                "mao": 427741,
                "comps": [{"address": "C1", "is_as_is": False}, {"address": "C2", "is_as_is": False}],
            },
        }
        ok2, reason2 = intake_pipeline.validate_fixer_for_offer_dispatch(over_list_fixer, require_comps=True)
        self.assertFalse(ok2)
        self.assertIn("exceeds list price", reason2)

    def test_muse_config_files_exist_and_soul_under_400_words(self):
        root = Path(r"c:\Projects\Apps\Agent-Deal-Hunter\muse_config")
        expected = [
            root / "SOUL.md",
            root / "MEMORY.md",
            root / "deal-hunter-ops" / "SKILL.md",
            root / "sms-outreach" / "SKILL.md",
            root / "offer-delivery" / "SKILL.md",
        ]
        for path in expected:
            self.assertTrue(path.exists(), f"Missing {path}")
            self.assertGreater(len(path.read_text(encoding="utf-8").strip()), 50)

        soul_words = len((root / "SOUL.md").read_text(encoding="utf-8").split())
        self.assertLess(soul_words, 400, f"SOUL.md has {soul_words} words (must be < 400)")


if __name__ == "__main__":
    unittest.main()
