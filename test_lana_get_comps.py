"""Tests for Lana Desk Get Comps (local sold vacant residential land comps + infill filters)."""

import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import server
from src.lana_comps import (
    normalize_sold_land_comp,
    select_best_land_comps,
    underwrite_lot_from_land_comps,
)
from src.lana_engine import lana_engine, passes_infill_filters


class LanaGetCompsTests(unittest.TestCase):
    def _sample_lot(self):
        return {
            "id": "lot_test_rio_grande",
            "address": "1842 S Rio Grande Ave",
            "city": "Orlando",
            "county": "ORANGE",
            "zip": "32805",
            "list_price": 87500.0,
            "lot_sqft": 7000,
            "days_on_market": 85,
            "close_days": 30,
            "qualifies_infill": True,
            "agent_name": "Lisa Foster",
            "agent_phone": "407-435-0217",
            "agent_email": "fostersellsorlando@gmail.com",
            "photo_url": "https://ssl.cdn-redfin.com/photo/118/bigphoto/137/O6446137_1.jpg",
            "status": "QUALIFIED_DRAFT",
            "underwriting": {
                "list_price": 87500.0,
                "offer_price": 52500.0,
                "target_offer": 52500.0,
            },
        }

    def test_infill_filters_40k_floor_half_acre_max_and_triangular_exclusion(self):
        good = {"list_price": 45000, "days_on_market": 75, "lot_sqft": 7500, "remarks": "Cleared residential lot"}
        ok, reasons = passes_infill_filters(good)
        self.assertTrue(ok, reasons)

        # Below $40k floor -> rejected
        low = dict(good, list_price=35000)
        ok, reasons = passes_infill_filters(low)
        self.assertFalse(ok)
        self.assertTrue(any("40,000" in r for r in reasons))

        # Over 0.50 acre (21,780 sqft) -> rejected
        big = dict(good, lot_sqft=25000)
        ok, reasons = passes_infill_filters(big)
        self.assertFalse(ok)
        self.assertTrue(any("0.50 acre" in r for r in reasons))

        # Below 4,000 sqft -> rejected
        tiny = dict(good, lot_sqft=3600)
        ok, reasons = passes_infill_filters(tiny)
        self.assertFalse(ok)

        # Triangular lot -> rejected
        tri = dict(good, remarks="Great triangular corner parcel near downtown")
        ok, reasons = passes_infill_filters(tri)
        self.assertFalse(ok)
        self.assertTrue(any("triangular" in r for r in reasons))

        # Flag lot / retention -> rejected
        flag = dict(good, remarks="Quiet flag lot with wooded rear")
        ok, _ = passes_infill_filters(flag)
        self.assertFalse(ok)

    def test_best_3_land_comps_median_and_offer_cap(self):
        lot = self._sample_lot()  # list_price = 87,500 -> 60% = 52,500
        comps_payload = {
            "subject_address": "1842 S Rio Grande Ave, Orlando, FL 32805",
            "subject_zip": "32805",
            "subject_lat": 28.5222,
            "subject_lng": -81.4012,
            "total_land_comps_found": 5,
            "neighbor_houses_count": 8,
            "has_neighbors": True,
            "best_comps": [
                {"role": "Comp 1", "address": "905 22nd St", "zip": "32805", "price": 75000, "lot_sqft": 6744, "lot_acres": 0.15, "price_per_lot_sqft": 11.12, "sold_date": "2026-10-01", "distance_miles": 0.25},
                {"role": "Comp 2", "address": "25th St", "zip": "32805", "price": 83000, "lot_sqft": 6746, "lot_acres": 0.15, "price_per_lot_sqft": 12.30, "sold_date": "2026-08-15", "distance_miles": 0.35},
                {"role": "Comp 3", "address": "1102 S Rio Grande Ave", "zip": "32805", "price": 90000, "lot_sqft": 7200, "lot_acres": 0.17, "price_per_lot_sqft": 12.50, "sold_date": "2026-07-10", "distance_miles": 0.40},
            ],
        }
        res = underwrite_lot_from_land_comps(lot, comps_payload)
        uw = res["underwriting"]

        # Median of [75000, 83000, 90000] = 83,000
        self.assertEqual(uw["land_comp_value"], 83000.0)
        self.assertEqual(uw["comp_source"], "LOCAL_LAND_COMPS")
        self.assertFalse(res["no_comps_hold"])
        # Max payable = 75% of 83,000 = 62,250 -> rounded to nearest $100 = 62,200 (Python round half-to-even)
        self.assertEqual(uw["max_payable"], round(83000 * 0.75, -2))
        # Offer = min(60% of 87,500 = 52,500, 65% of 83,000 = 54,000) = 52,500
        self.assertEqual(uw["offer_price"], 52500.0)
        self.assertTrue(uw["passes_send_rule"])
        self.assertEqual(uw["neighbor_houses_count"], 8)

    def test_offer_caps_at_65_pct_of_land_comp_when_overpriced(self):
        lot = self._sample_lot()
        lot["list_price"] = 150000.0  # 60% of list = 90,000 (overpriced!)
        comps_payload = {
            "subject_zip": "32805",
            "total_land_comps_found": 3,
            "neighbor_houses_count": 6,
            "has_neighbors": True,
            "best_comps": [
                {"role": "Comp 1", "address": "101 A St", "zip": "32805", "price": 75000, "lot_sqft": 6800, "sold_date": "2026-09-01", "distance_miles": 0.2},
                {"role": "Comp 2", "address": "102 B St", "zip": "32805", "price": 80000, "lot_sqft": 7000, "sold_date": "2026-08-01", "distance_miles": 0.3},
                {"role": "Comp 3", "address": "103 C St", "zip": "32805", "price": 85000, "lot_sqft": 7200, "sold_date": "2026-07-01", "distance_miles": 0.4},
            ],
        }
        res = underwrite_lot_from_land_comps(lot, comps_payload)
        uw = res["underwriting"]
        # Land comp median = 80,000 -> 65% = 52,000 (< 60% of list 90,000)
        self.assertEqual(uw["land_comp_value"], 80000.0)
        self.assertEqual(uw["max_payable"], 60000.0)
        self.assertEqual(uw["offer_price"], 52000.0)
        self.assertTrue(uw["passes_send_rule"])

    def test_fewer_than_3_comps_flags_no_comps_and_holds_lot(self):
        lot = self._sample_lot()
        comps_payload = {
            "subject_zip": "32805",
            "total_land_comps_found": 2,
            "best_comps": [
                {"role": "Comp 1", "address": "905 22nd St", "zip": "32805", "price": 75000, "lot_sqft": 6744, "sold_date": "2026-10-01", "distance_miles": 0.25},
                {"role": "Comp 2", "address": "25th St", "zip": "32805", "price": 83000, "lot_sqft": 6746, "sold_date": "2026-08-15", "distance_miles": 0.35},
            ],
        }
        res = underwrite_lot_from_land_comps(lot, comps_payload)
        uw = res["underwriting"]

        self.assertTrue(res["no_comps_hold"])
        self.assertTrue(uw["no_comps_flag"])
        self.assertEqual(uw["comp_source"], "NO_COMPS_HOLD")
        self.assertEqual(uw["land_comp_value"], 0.0)
        self.assertEqual(uw["max_payable"], 0.0)
        self.assertFalse(uw["passes_send_rule"])
        self.assertIn("no buyers", res["hold_reason"].lower())

    def test_few_neighbors_holds_lot(self):
        lot = self._sample_lot()
        comps_payload = {
            "subject_zip": "32805",
            "total_land_comps_found": 3,
            "neighbor_houses_count": 0,
            "has_neighbors": False,
            "best_comps": [
                {"role": "Comp 1", "address": "101 A St", "zip": "32805", "price": 80000, "lot_sqft": 7000, "sold_date": "2026-09-01", "distance_miles": 0.2},
                {"role": "Comp 2", "address": "102 B St", "zip": "32805", "price": 85000, "lot_sqft": 7000, "sold_date": "2026-08-01", "distance_miles": 0.3},
                {"role": "Comp 3", "address": "103 C St", "zip": "32805", "price": 90000, "lot_sqft": 7000, "sold_date": "2026-07-01", "distance_miles": 0.4},
            ],
        }
        res = underwrite_lot_from_land_comps(lot, comps_payload)
        uw = res["underwriting"]
        self.assertTrue(uw["no_neighbors_flag"])
        self.assertTrue(res["no_comps_hold"])
        self.assertFalse(uw["passes_send_rule"])
        self.assertEqual(uw["pricing_rule"], "HOLD_NO_NEIGHBORS")

    def test_normalize_filters_houses_active_low_price_oversized_and_triangular(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        base = {
            "streetLine": {"value": "905 22nd St"},
            "zip": "32805",
            "uiPropertyType": 5,
            "mlsStatus": "Closed",
            "price": {"value": 75000},
            "lotSize": {"value": 6744},
            "soldDate": "2026-10-01",
            "latLong": {"value": {"latitude": 28.5225, "longitude": -81.4012}},
        }
        # Valid vacant lot
        parsed = normalize_sold_land_comp(base, 28.5222, -81.4012, "32805", "22nd", 7000, now)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["price"], 75000)
        self.assertEqual(parsed["lot_sqft"], 6744)
        self.assertTrue(parsed["same_street"])

        # House (uiPropertyType == 1) -> rejected
        house = dict(base, uiPropertyType=1)
        self.assertIsNone(normalize_sold_land_comp(house, 28.5222, -81.4012, "32805", "22nd", 7000, now))

        # Active listing -> rejected
        active = dict(base, mlsStatus="Active")
        self.assertIsNone(normalize_sold_land_comp(active, 28.5222, -81.4012, "32805", "22nd", 7000, now))

        # Below $30k -> rejected
        cheap = dict(base, price={"value": 15000})
        self.assertIsNone(normalize_sold_land_comp(cheap, 28.5222, -81.4012, "32805", "22nd", 7000, now))

        # Over 0.50 acre (21,780 sqft) -> rejected
        huge = dict(base, lotSize={"value": 30000})
        self.assertIsNone(normalize_sold_land_comp(huge, 28.5222, -81.4012, "32805", "22nd", 7000, now))

        # Triangular remarks -> rejected
        tri = dict(base, listingRemarks="Triangular lot on quiet street")
        self.assertIsNone(normalize_sold_land_comp(tri, 28.5222, -81.4012, "32805", "22nd", 7000, now))

    def test_why_so_low_sms_uses_land_comps_not_build_cost(self):
        lot = self._sample_lot()
        lot["underwriting"] = {
            "land_comp_value": 83000.0,
            "max_payable": 62200.0,
            "offer_price": 52500.0,
        }
        res = lana_engine.evaluate_inbound(lot, "Why is your offer so low?")
        self.assertEqual(res["node"], "LANA_MATH_DROP")
        self.assertIn("$83,000", res["reply_text"])
        self.assertIn("$62,200", res["reply_text"])
        self.assertIn("$52,500", res["reply_text"])
        self.assertNotIn("per sqft", res["reply_text"])

    def test_endpoint_updates_only_target_lot_and_preserves_contact_fields(self):
        target_lot = self._sample_lot()
        other_lot = {
            "id": "lot_other_untouched",
            "address": "999 Other St",
            "list_price": 100000.0,
            "underwriting": {"land_comp_value": 95000.0, "comp_source": "LOCAL_LAND_COMPS"},
        }
        saved_payloads = []
        mock_result = underwrite_lot_from_land_comps(
            target_lot,
            {
                "subject_zip": "32805",
                "subject_lat": 28.5222,
                "subject_lng": -81.4012,
                "total_land_comps_found": 3,
                "neighbor_houses_count": 7,
                "has_neighbors": True,
                "best_comps": [
                    {"role": "Comp 1", "address": "905 22nd St", "zip": "32805", "price": 75000, "lot_sqft": 6744, "sold_date": "2026-10-01", "distance_miles": 0.25},
                    {"role": "Comp 2", "address": "25th St", "zip": "32805", "price": 83000, "lot_sqft": 6746, "sold_date": "2026-08-15", "distance_miles": 0.35},
                    {"role": "Comp 3", "address": "1102 S Rio Grande Ave", "zip": "32805", "price": 90000, "lot_sqft": 7200, "sold_date": "2026-07-10", "distance_miles": 0.40},
                ],
            },
        )

        with (
            patch.object(server, "load_lots", return_value=[target_lot, other_lot]),
            patch.object(server, "save_lots", side_effect=lambda data: saved_payloads.append(data)),
            patch.object(server, "run_lot_comps_underwriting", return_value=mock_result),
        ):
            client = TestClient(server.app)
            resp = client.post("/api/lana/lots/lot_test_rio_grande/get-comps")

        self.assertEqual(resp.status_code, 200)
        lot = resp.json()["lot"]
        self.assertEqual(lot["underwriting"]["land_comp_value"], 83000.0)
        self.assertEqual(lot["agent_phone"], "407-435-0217")
        self.assertEqual(len(saved_payloads), 1)
        self.assertEqual(saved_payloads[0][1]["underwriting"]["land_comp_value"], 95000.0)

    def test_frontend_has_vacant_land_comps_table_and_preserves_buttons(self):
        app_js = (Path(__file__).resolve().parent / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("getLotComps(", app_js)
        self.assertIn("Local Sold Vacant Land Comps", app_js)
        self.assertIn("$/Lot SqFt", app_js)
        self.assertIn("sendLotDoorbell(", app_js)
        self.assertIn("sendLotFormalLoiSms(", app_js)
        self.assertIn("sendLotFormalLoiEmail(", app_js)
        # Final Contract modal uses allLots (not undefined lanaLots) and loadLots()
        self.assertIn("openLotContractModal(", app_js)
        self.assertNotIn("Array.isArray(lanaLots)", app_js)
        self.assertNotIn("loadLanaLots()", app_js)
        # Lana Land Offer + SMS button in UI (email/SMS/PDF never say FAR/BAR)
        self.assertIn("Land Offer + SMS", app_js)
        # Merged SMS button: LOI via Text removed from card bar
        self.assertNotIn("📱 LOI via Text", app_js)
        # Merged opener SMS starts with Hello and uses 30 day close + key terms
        opener = lana_engine.generate_opener_sms(self._sample_lot())
        self.assertTrue(opener.startswith("Hello Lisa, this is Lana."))
        self.assertIn("$2,500 EMD", opener)
        self.assertIn("14 day inspection", opener)
        self.assertIn("30 day close", opener)
        self.assertIn("Your commission is protected.", opener)

    def test_lana_written_offer_email_and_heads_up_sms_distinct_from_pandadoc(self):
        lot = self._sample_lot()
        subj, html = lana_engine.generate_contract_offer_email(
            lot, offer_override=52500, inspection_days=14, closing_timeline="30 days or sooner", acceptance_days=2
        )
        offer_sms = lana_engine.generate_contract_offer_heads_up_sms(lot, offer_override=52500)
        panda_sms = lana_engine.generate_pandadoc_heads_up_sms(lot)

        self.assertNotIn("far/bar", subj.lower())
        self.assertNotIn("farbar", subj.lower())
        self.assertNotIn("far/bar", html.lower())
        self.assertNotIn("farbar", html.lower())
        self.assertIn("$52,500", html)

        self.assertNotIn("far/bar", offer_sms.lower())
        self.assertNotIn("farbar", offer_sms.lower())
        self.assertIn("written offer", offer_sms.lower())
        self.assertIn("for the seller to review", offer_sms.lower())
        self.assertNotIn("pandadoc", offer_sms.lower())
        self.assertIn("pandadoc", panda_sms.lower())
        self.assertNotEqual(offer_sms, panda_sms)

    def test_contract_email_endpoint_handles_lana_lot_and_autosends_offer_sms(self):
        lot = self._sample_lot()
        email_calls = []
        sms_calls = []
        saved_lots = []

        def fake_email(**kwargs):
            email_calls.append(kwargs)
            return {"status": "success", "message": "Email dispatched", "attachments": [a["filename"] for a in kwargs.get("attachments", [])]}

        def fake_sms(**kwargs):
            sms_calls.append(kwargs)
            return {"status": "success", "message": "SMS sent"}

        with (
            patch.object(server, "_find_fixer_for_email", return_value=None),
            patch.object(server, "load_lots", return_value=[lot]),
            patch.object(server, "save_lots", side_effect=lambda data: saved_lots.append(data)),
            patch.object(server, "send_email", side_effect=fake_email),
            patch.object(server, "send_sms", side_effect=fake_sms),
            patch("src.vac14_filler.fill_official_vac14_pdf", return_value=b"%PDF-1.4 vac14 offer") as mock_vac14,
            patch("src.farbar_filler.fill_official_farbar_pdf", side_effect=AssertionError("Lana lot must not use FAR/BAR")),
        ):
            client = TestClient(server.app)
            resp = client.post("/api/contract/farbar/email", json={
                "agent_id": lot["id"],
                "recipient_email": "fostersellsorlando@gmail.com",
                "property_address": lot["address"],
                "purchase_price": 52500,
                "escrow_deposit": 2500,
                "inspection_days": 14,
                "closing_timeline": "30 days or sooner",
                "acceptance_days": 2,
                "city": "Orlando",
                "county": "Orange",
                "zip": "32805",
                "apn": "03-23-29-1234-00-010",
                "seller_name": "Seller LLC",
                "legal_description": "LOT 1 BLK A",
            })

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "success")
        self.assertTrue(body["lot_updated"])
        self.assertTrue(body["sms_auto_sent"])
        self.assertEqual(len(email_calls), 1)
        self.assertEqual(len(email_calls[0]["attachments"]), 1)
        self.assertTrue(email_calls[0]["attachments"][0]["filename"].startswith("Cash_Offer_"))
        self.assertNotIn("farbar", email_calls[0]["attachments"][0]["filename"].lower())
        self.assertNotIn("far/bar", email_calls[0]["subject"].lower())
        self.assertEqual(len(sms_calls), 1)
        self.assertIn("written offer", sms_calls[0]["message"].lower())
        self.assertEqual(saved_lots[0][0]["status"], "OFFER_SENT")
        mock_vac14.assert_called_once()

    def test_vac14_filler_generates_clean_8page_official_pdf_with_safeguards(self):
        import io
        import pypdf
        from src.vac14_filler import fill_official_vac14_pdf

        pdf_bytes = fill_official_vac14_pdf({
            "seller_name": "Seller LLC",
            "buyer_name": "Peak Investments LLC",
            "property_address": "1842 S Rio Grande Ave",
            "city": "Orlando",
            "state": "FL",
            "zip": "32805",
            "county": "Orange",
            "apn": "03-23-29-1234-00-010",
            "legal_description": "RIO GRANDE TERRACE LOT 1 BLK A",
            "purchase_price": 52500,
            "escrow_deposit": 2500,
            "title_company": "TBD",
            "inspection_days": 14,
            "closing_timeline": "30 days or sooner",
            # Self-broker test values must be scrubbed by safeguard
            "agent_name": "John Roberts",
            "brokerage_name": "407 Flips",
            "agent_email": "john@407flips.com",
        })
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 8)
        full_text = "\n".join((p.extract_text() or "") for p in reader.pages)
        self.assertIn("VAC-14xxxx", full_text)
        for forbidden in ["DO NOT COPY", "Kristine", "SkySlope", "See section 23", "Mobile notary"]:
            self.assertNotIn(forbidden.lower(), full_text.lower())
        for expected in [
            "Peak Investments LLC",
            "1842 S Rio Grande Ave, Orlando, FL 32805",
            "52,500.00",
            "2,500.00",
            "50,000.00",
            "TBD",
            "30 days or sooner",
            "1317 Edgewater Drive, Suite 2104, Orlando, FL 32804",
            "(407) 815-5043",
            "john@407flips.com",
        ]:
            self.assertIn(expected, full_text)
        # Page 7 Listing/Buyer Broker block and Section 23 Additional Terms must be completely blank
        p7_text = reader.pages[6].extract_text() or ""
        self.assertNotIn("John Roberts", p7_text)
        self.assertNotIn("407 Flips", p7_text)
        self.assertNotIn("Lisa Foster", p7_text)
        self.assertNotIn("Buyer pays all standard", p7_text)

        # When custom additional_terms are supplied from the modal, they render on Page 7
        pdf_with_terms = fill_official_vac14_pdf({
            "property_address": "1842 S Rio Grande Ave",
            "purchase_price": 52500,
            "additional_terms": "Seller to provide existing boundary survey within 5 days.",
        })
        p7_custom = pypdf.PdfReader(io.BytesIO(pdf_with_terms)).pages[6].extract_text() or ""
        self.assertIn("Seller to provide existing boundary survey within 5 days.", p7_custom)


if __name__ == "__main__":
    unittest.main()
