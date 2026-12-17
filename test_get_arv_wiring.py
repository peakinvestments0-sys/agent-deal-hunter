"""Tests for wiring florida_real_estate_underwriter into Agent Deal Hunter."""

import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import server
from src.underwriter_bridge import build_full_address


class GetArvWiringTests(unittest.TestCase):
    def test_build_full_address(self):
        self.assertEqual(
            build_full_address(
                {"address": "6615 Yucatan Dr", "city": "Orlando", "zip": "32807"}
            ),
            "6615 Yucatan Dr, Orlando, FL 32807",
        )
        self.assertEqual(
            build_full_address(
                {"address": "6615 Yucatan Dr, Orlando, FL 32807", "city": "Orlando", "zip": "32807"}
            ),
            "6615 Yucatan Dr, Orlando, FL 32807",
        )

    def test_get_arv_endpoint_cleans_up_all_writeback_fields_and_comps(self):
        # Start with stale desk underwriting values to verify every field is overwritten
        sample_fixer = {
            "id": "fixer_test_1",
            "address": "6615 Yucatan Dr",
            "city": "Orlando",
            "zip": "32807",
            "beds": "4",
            "baths": "2",
            "sqft": 1589,
            "year_built": "1955",
            "underwriting": {
                "arv": 373750.0,
                "sqft": 1589.0,
                "rehab_per_sqft": 40.0,
                "sqft_rehab_cost": 63560.0,
                "high_ticket_total": 9999.0,
                "total_rehab": 73559.0,
                "rehab_pct_of_arv": 19.7,
                "closing_cost": 7475.0,
                "carrying_cost": 7475.0,
                "agent_commission": 18687.5,
                "total_fees": 33637.5,
                "flippers_profit": 56062.5,
                "offer_price": 210000.0,
                "discount_from_arv_pct": 43.8,
            },
        }
        saved_payloads = []
        mock_result = {
            "subject_address": "6615 Yucatan Dr, Orlando, FL 32807",
            "sqft": 1589,
            "arv": 360000,
            "unadjusted_arv": 355000,
            "median_adjusted_arv": 360000,
            "as_is_floor": 265000,
            "arv_below_as_is_flag": False,
            "sanity_warnings": [],
            "rehab_tier": "Cosmetic",
            "rehab_per_sqft": 35,
            "sqft_rehab_cost": 55615,
            "high_ticket_total": 0,
            "total_rehab": 55600,
            "completed_capex": ["roof (2020)", "hvac (2023)", "water_heater (2019)", "windows (2022)"],
            "closing_cost": 7200,
            "carrying_cost": 7200,
            "agent_commission": 18000,
            "non_profit_fees": 32400,
            "flippers_profit": 54000,
            "total_fees": 86400,
            "mao": 218000,
            "lowball_cash_offer": 152500,
            "offer_1_clean_cash": 152500,
            "offer_2_inspection_target": 218000,
            "offer_3_novation_terms": 277000,
            "one_line_justification": "Median of 3 sold comps -> $360,000 ARV; Cosmetic rehab ($35/sf); MAO $218,000",
            "comps": [
                {
                    "role": "ARV Comp 1",
                    "address": "6035 Sage Dr",
                    "sold_date": "2026-09-10",
                    "distance_miles": 0.48,
                    "beds": 4,
                    "baths": 2.0,
                    "sqft": 1358,
                    "year_built": 1952,
                    "price": 365000,
                    "price_per_sqft": 268.78,
                    "net_adjustment": 11550,
                    "adjusted_price": 376550,
                    "is_as_is": False,
                    "finish_level": "renovated",
                    "photo_verified": True,
                    "url": "https://www.redfin.com/FL/Orlando/6035-Sage-Dr-32807/home/46871627",
                }
            ],
            "updated_at": "2026-11-29 10:50:00",
        }

        with (
            patch.object(server, "load_fixers", return_value=[sample_fixer]),
            patch.object(server, "save_fixers", side_effect=lambda data: saved_payloads.append(data)),
            patch.object(server, "run_underwriter_for_fixer", return_value=mock_result),
        ):
            client = TestClient(server.app)
            resp = client.post("/api/fixers/fixer_test_1/get-arv")

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "success")
        fixer = body["fixer"]
        uw = fixer["underwriting"]

        # Verify ALL write-back fields match the new ARV (no stale desk values)
        self.assertEqual(fixer["effective_arv"], 360000)
        self.assertEqual(uw["arv"], 360000.0)
        self.assertEqual(uw["rehab_tier"], "Cosmetic")
        self.assertEqual(uw["rehab_per_sqft"], 35.0)
        self.assertEqual(uw["sqft_rehab_cost"], 55615.0)
        self.assertEqual(uw["high_ticket_total"], 0.0)
        self.assertEqual(uw["total_rehab"], 55600.0)
        self.assertEqual(uw["closing_cost"], 7200.0)
        self.assertEqual(uw["carrying_cost"], 7200.0)
        self.assertEqual(uw["agent_commission"], 18000.0)
        self.assertEqual(uw["total_fees"], 32400.0)
        self.assertEqual(uw["total_fees_pct"], 9.0)
        self.assertEqual(uw["flippers_profit"], 54000.0)
        self.assertEqual(uw["flippers_profit_pct"], 15.0)
        self.assertEqual(uw["offer_price"], 218000.0)
        self.assertEqual(uw["rehab_pct_of_arv"], 15.4)
        self.assertEqual(uw["discount_from_arv_pct"], 39.4)
        self.assertFalse(uw["arv_below_as_is_flag"])
        self.assertEqual(len(saved_payloads), 1)

    def test_get_arv_flags_sanity_warning_when_arv_below_as_is(self):
        sample_fixer = {"id": "fixer_flag_1", "address": "123 Test St", "city": "Orlando", "zip": "32807", "underwriting": {}}
        mock_result = {
            "subject_address": "123 Test St, Orlando, FL 32807",
            "sqft": 1500,
            "arv": 310000,
            "as_is_floor": 340000,
            "arv_below_as_is_flag": True,
            "sanity_warnings": ["SANITY CHECK FLAGGED: Median Adjusted ARV ($310,000) is below As-Is Floor comp ($340,000)."],
            "rehab_tier": "Partial",
            "rehab_per_sqft": 55,
            "sqft_rehab_cost": 82500,
            "high_ticket_total": 0,
            "total_rehab": 82500,
            "closing_cost": 6200,
            "carrying_cost": 6200,
            "agent_commission": 15500,
            "non_profit_fees": 27900,
            "flippers_profit": 46500,
            "total_fees": 74400,
            "mao": 153100,
            "lowball_cash_offer": 107000,
            "offer_1_clean_cash": 107000,
            "offer_2_inspection_target": 153000,
            "offer_3_novation_terms": 235000,
            "one_line_justification": "FLAGGED (ARV $310,000 < As-Is Floor $340,000)",
            "comps": [],
            "updated_at": "2026-11-29 10:51:00",
        }
        with (
            patch.object(server, "load_fixers", return_value=[sample_fixer]),
            patch.object(server, "save_fixers"),
            patch.object(server, "run_underwriter_for_fixer", return_value=mock_result),
        ):
            client = TestClient(server.app)
            resp = client.post("/api/fixers/fixer_flag_1/get-arv")
        self.assertEqual(resp.status_code, 200)
        fixer = resp.json()["fixer"]
        self.assertTrue(fixer["underwriting"]["arv_below_as_is_flag"])
        self.assertTrue(fixer["underwriting_contradiction_flag"])
        self.assertTrue(any("SANITY CHECK FLAGGED" in d for d in fixer["contradiction_details"]))

    def test_get_arv_returns_404_for_missing_fixer(self):
        with patch.object(server, "load_fixers", return_value=[]):
            client = TestClient(server.app)
            resp = client.post("/api/fixers/nonexistent_id/get-arv")
        self.assertEqual(resp.status_code, 404)

    def test_frontend_has_get_arv_sanity_banner_and_preserves_existing_buttons(self):
        app_js = (Path(__file__).resolve().parent / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("getFixerArv(", app_js)
        self.assertIn("Get ARV", app_js)
        self.assertIn("ARV Sanity Check Flagged", app_js)
        self.assertIn("sendFixerStandingLoi(", app_js)
        self.assertIn("openEmailModal(", app_js)


if __name__ == "__main__":
    unittest.main()
