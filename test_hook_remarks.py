"""Tests proving the simplified 4-step SMS script and roof/AC follow-up awareness."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import server
from src.lauren_engine import (
    extract_disclosed_items,
    lauren_engine,
)


class SimplifiedSmsScriptTests(unittest.TestCase):
    def _assert_clean_sms(self, text: str):
        for bad in ("-", "–", "—", "...", "…"):
            self.assertNotIn(bad, text, f"Forbidden character {bad!r} found in SMS: {text}")

    def test_opener_exact_wording_street_only_first_name_only(self):
        fixer = {
            "id": "fixer_123_main",
            "address": "123 Main St, Orlando, FL 32801",
            "agent_name": "John Roberts",
            "remarks": "",
        }
        hook = lauren_engine.generate_opening_hook(fixer)
        self._assert_clean_sms(hook)
        self.assertEqual(
            hook,
            "Hi John, this is Lauren. I've been looking at your 123 Main St listing "
            "and it could be a good project for us. Anything I should know "
            "that isn't in the listing before I run my numbers?",
        )
        self.assertNotIn("Orlando", hook)
        self.assertNotIn("32801", hook)
        self.assertNotIn("Roberts", hook)

    def test_followup_neither_roof_nor_ac_mentioned(self):
        fixer = {
            "id": "fixer_none",
            "address": "123 Main St, Orlando, FL 32801",
            "agent_name": "Mike Agent",
            "remarks": "Handyman special, needs cosmetic updates.",
            "current_node": "OPENING_HOOK",
            "messages": [],
        }
        res = lauren_engine.evaluate_inbound(fixer, "Needs paint and flooring inside.")
        self.assertEqual(res["node"], "FOLLOW_UP")
        self.assertEqual(
            res["reply_text"],
            "Thanks, appreciate that. How old are the roof and AC, and any other major issues I should factor in?",
        )

    def test_followup_both_roof_and_ac_covered_in_remarks_or_reply(self):
        fixer = {
            "id": "fixer_both",
            "address": "6615 Yucatan Dr",
            "agent_name": "Sarah Smith",
            "remarks": "Roof replaced in 2020, A/C in 2023, water heater in 2019.",
            "current_node": "OPENING_HOOK",
            "messages": [],
        }
        self.assertEqual(extract_disclosed_items(fixer["remarks"]), {"roof", "ac", "water_heater"})
        res = lauren_engine.evaluate_inbound(fixer, "Kitchen and baths are dated.")
        self.assertEqual(res["node"], "FOLLOW_UP")
        self.assertEqual(
            res["reply_text"],
            "Thanks, appreciate that. Any bigger issues like foundation, electrical or plumbing, "
            "or is the rest mostly cosmetic?",
        )

    def test_followup_only_roof_disclosed_asks_only_about_ac(self):
        fixer = {
            "id": "fixer_roof_only",
            "address": "220 Pine Rd",
            "agent_name": "Alex Agent",
            "remarks": "Brand new architectural shingle roof put on in 2023. Needs cosmetic updates.",
            "current_node": "OPENING_HOOK",
            "messages": [],
        }
        res = lauren_engine.evaluate_inbound(fixer, "Everything else is original 1985.")
        self.assertEqual(res["node"], "FOLLOW_UP")
        self.assertEqual(
            res["reply_text"],
            "Thanks, appreciate that. How old is the AC, and any other major issues I should factor in?",
        )

    def test_followup_only_ac_disclosed_asks_only_about_roof(self):
        fixer = {
            "id": "fixer_ac_only",
            "address": "88 Cedar Blvd",
            "agent_name": "Chris Agent",
            "remarks": "New HVAC heat pump installed 2024. Solid block home.",
            "current_node": "OPENING_HOOK",
            "messages": [],
        }
        res = lauren_engine.evaluate_inbound(fixer, "Needs kitchen and bath work.")
        self.assertEqual(res["node"], "FOLLOW_UP")
        self.assertEqual(
            res["reply_text"],
            "Thanks, appreciate that. How old is the roof, and any other major issues I should factor in?",
        )

    def test_spin_hook_endpoint_returns_locked_opener(self):
        fixer = {
            "id": "fixer_spin_test",
            "address": "6615 Yucatan Dr, Orlando, FL 32807",
            "agent_name": "Jama Porter",
            "remarks": "Roof replaced in 2020 and A/C in 2023.",
            "current_node": "OPENING_HOOK",
            "messages": [],
        }
        with patch.object(server, "load_fixers", return_value=[fixer]), patch.object(server, "save_fixers"):
            client = TestClient(server.app)
            resp = client.post("/api/fixers/fixer_spin_test/spin-hook")
        self.assertEqual(resp.status_code, 200)
        hook = resp.json()["opening_hook"]
        self.assertEqual(
            hook,
            "Hi Jama, this is Lauren. I've been looking at your 6615 Yucatan Dr listing "
            "and it could be a good project for us. Anything I should know "
            "that isn't in the listing before I run my numbers?",
        )


if __name__ == "__main__":
    unittest.main()
