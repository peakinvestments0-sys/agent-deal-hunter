import email
import io
import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from pypdf import PdfReader

import server
from src.comp_report_pdf import (
    build_comp_report_context,
    build_comp_report_filename,
    generate_comp_report_pdf,
)
from src.email_sender import send_email


ROOT = Path(__file__).resolve().parent


def _load_fixer(fixer_id: str):
    fixers = json.loads((ROOT / "data" / "on_market_fixers.json").read_text(encoding="utf-8"))
    return next(f for f in fixers if f["id"] == fixer_id)


class TestCompReportAndLoi(unittest.TestCase):
    def test_pdf_with_three_arv_comps(self):
        yucatan = _load_fixer("fixer_1795881564_6615_Yucatan_Dr")
        pdf_bytes = generate_comp_report_pdf(yucatan)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 2)

        p1 = reader.pages[0].extract_text()
        p2 = reader.pages[1].extract_text()

        # Page 1 checks
        self.assertIn("407 Flips", p1)
        self.assertIn("Comp report", p1)
        self.assertIn("6615 Yucatan Dr", p1)
        self.assertIn("Orlando, FL 32807", p1)
        self.assertIn("$368,500", p1)
        self.assertIn("$55,600", p1)
        self.assertIn("Based on 3 comps", p1)
        self.assertIn("14 Japonica Dr", p1)
        self.assertIn("136 Lynbrook Dr", p1)
        self.assertIn("415 Mercado Ave", p1)
        self.assertIn("$302,000", p1)
        self.assertIn("$368,450", p1)
        self.assertIn("$371,650", p1)
        self.assertIn("adjusted to the subject", p1.lower())
        self.assertIn("DOM", p1)
        self.assertIn("108d", p1)
        self.assertIn("25d", p1)
        self.assertIn("14d", p1)

        # Page 2 checks
        self.assertIn("14 Japonica Dr", p2)
        self.assertIn("136 Lynbrook Dr", p2)
        self.assertIn("415 Mercado Ave", p2)
        self.assertIn("Days on market", p2.replace("DAYS ON MARKET", "Days on market"))
        self.assertIn("108 days", p2)
        self.assertIn("25 days", p2)
        self.assertIn("14 days", p2)

    def test_pdf_graceful_without_comps_or_photo(self):
        main_st = _load_fixer("fixer_1796068102_123_Main_St")
        pdf_bytes = generate_comp_report_pdf(main_st)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 2)
        p1 = reader.pages[0].extract_text()
        self.assertIn("123 Main St", p1)
        self.assertIn("$250,000", p1)
        self.assertIn("$60,000", p1)

    def test_send_email_mime_with_pdf_attachment(self):
        captured = {}

        class FakeSMTP:
            def __init__(self, host, port, timeout=12):
                pass
            def ehlo(self):
                pass
            def starttls(self):
                pass
            def login(self, user, pwd):
                pass
            def sendmail(self, sender, recipients, raw_msg):
                captured["sender"] = sender
                captured["recipients"] = recipients
                captured["raw_msg"] = raw_msg
            def quit(self):
                pass

        fake_settings = {
            "smtp_server": "mail.smtp2go.com",
            "smtp_port": 587,
            "smtp_user": "407flips.com",
            "smtp_password": "secret",
            "sender_name": "John Roberts | 407 Flips",
            "sender_email": "john@407flips.com",
            "reply_to": "john@407flips.com",
        }

        with patch("src.email_sender.load_email_settings", return_value=fake_settings), \
             patch("src.email_sender.smtplib.SMTP", FakeSMTP), \
             patch("src.storage.data_manager.log_outreach"), \
             patch("src.storage.data_manager.update_agent_state"):
            res = send_email(
                recipient_email="john@407flips.com",
                subject="Official Cash LOI Proposal - 6615 Yucatan Dr",
                html_body="<p>Hello</p>",
                agent_id="fixer_1795881564_6615_Yucatan_Dr",
                attachments=[{
                    "filename": "407_Flips_Comp_Report_6615_Yucatan_Dr.pdf",
                    "content": b"%PDF-1.4 test",
                    "mime_type": "application/pdf",
                }],
            )

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["attachments"], ["407_Flips_Comp_Report_6615_Yucatan_Dr.pdf"])

        parsed = email.message_from_string(captured["raw_msg"])
        self.assertEqual(parsed.get_content_type(), "multipart/mixed")
        parts = list(parsed.walk())
        content_types = [p.get_content_type() for p in parts]
        self.assertIn("multipart/alternative", content_types)
        self.assertIn("text/plain", content_types)
        self.assertIn("text/html", content_types)
        self.assertIn("application/pdf", content_types)
        pdf_part = next(p for p in parts if p.get_content_type() == "application/pdf")
        self.assertEqual(pdf_part.get_filename(), "407_Flips_Comp_Report_6615_Yucatan_Dr.pdf")
        self.assertEqual(pdf_part.get_payload(decode=True), b"%PDF-1.4 test")

    def test_api_email_send_attaches_pdf_for_loi_only(self):
        client = TestClient(server.app)
        calls = []

        def fake_send(**kwargs):
            calls.append(kwargs)
            return {"status": "success", "message": "ok", "attachments": [a["filename"] for a in kwargs.get("attachments", [])]}

        with patch.object(server, "send_email", side_effect=fake_send):
            # LOI email -> attaches PDF
            resp_loi = client.post("/api/email/send", json={
                "agent_id": "fixer_1795881564_6615_Yucatan_Dr",
                "recipient_email": "john@407flips.com",
                "subject": "Official Cash LOI Proposal - 6615 Yucatan Dr",
                "html_content": "<p>LOI body</p>",
                "metadata": {"template": "loi_offer", "address": "6615 Yucatan Dr"},
            })
            self.assertEqual(resp_loi.status_code, 200)
            self.assertEqual(len(calls), 1)
            self.assertIn("attachments", calls[0])
            self.assertEqual(len(calls[0]["attachments"]), 1)
            self.assertEqual(
                calls[0]["attachments"][0]["filename"],
                "407_Flips_Comp_Report_6615_Yucatan_Dr.pdf",
            )
            self.assertTrue(calls[0]["attachments"][0]["content"].startswith(b"%PDF"))

            # Non-LOI email -> no attachment
            resp_other = client.post("/api/email/send", json={
                "agent_id": "fixer_1795881564_6615_Yucatan_Dr",
                "recipient_email": "john@407flips.com",
                "subject": "Off-Market Fixers & Upcoming Listings in Orlando",
                "html_content": "<p>Inquiry</p>",
                "metadata": {"template": "pocket_hunt"},
            })
            self.assertEqual(resp_other.status_code, 200)
            self.assertEqual(len(calls), 2)
            self.assertNotIn("attachments", calls[1])

    def test_loi_template_wording_and_signature(self):
        app_js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        start = app_js.index("const LAUREN_EMAIL_TEMPLATES = {")
        end = app_js.index("};", start)
        loi_block = app_js[start:end]

        self.assertIn("Hello {Agent_FirstName},", loi_block)
        self.assertIn("you keep both sides and the full commission", loi_block)
        self.assertIn("{Inspection_Days} day inspection", loi_block)
        self.assertIn("{Closing_Timeline}", loi_block)
        self.assertIn("{Acceptance_Days} days", loi_block)
        self.assertNotIn("407 Flips co.", loi_block)
        self.assertNotIn("—", loi_block)
        self.assertNotIn("–", loi_block)
        # Signature order: Johnathan Roberts -> john@407flips.com -> (407) 815-5043 -> 407flips.com
        idx_name = loi_block.index("Johnathan Roberts")
        idx_email = loi_block.index("john@407flips.com")
        idx_phone = loi_block.index("(407) 815-5043")
        idx_site = loi_block.index("407flips.com", idx_phone)
        self.assertTrue(idx_name < idx_email < idx_phone < idx_site)

    def test_dom_parsing_and_pdf_blank_handling(self):
        import sys
        from datetime import datetime, timezone
        from src.underwriter_bridge import _get_underwriter_root

        root_str = str(_get_underwriter_root())
        if root_str not in sys.path:
            sys.path.insert(0, root_str)
        from agents.comping.fetcher import compute_dom_from_history

        def _ms(ymd: str) -> int:
            return int(datetime.strptime(ymd, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)

        # Single clean cycle + earlier unrelated sale
        events_clean = [
            {"eventDate": _ms("2026-10-05"), "eventDescription": "Sold (Public Records)"},
            {"eventDate": _ms("2026-09-28"), "eventDescription": "Sold (MLS)"},
            {"eventDate": _ms("2026-09-04"), "eventDescription": "Contingent"},
            {"eventDate": _ms("2026-08-26"), "eventDescription": "Price Changed"},
            {"eventDate": _ms("2026-08-21"), "eventDescription": "Listed"},
            {"eventDate": _ms("2026-03-20"), "eventDescription": "Sold (MLS)"},
            {"eventDate": _ms("2026-02-01"), "eventDescription": "Listed"},
        ]
        self.assertEqual(compute_dom_from_history(events_clean, "2026-09-28"), 14)

        # Multi-segment relisted cycle
        events_relist = [
            {"eventDate": _ms("2026-10-20"), "eventDescription": "Sold (MLS)"},
            {"eventDate": _ms("2026-09-19"), "eventDescription": "Contingent"},
            {"eventDate": _ms("2026-08-29"), "eventDescription": "Relisted"},
            {"eventDate": _ms("2026-04-16"), "eventDescription": "Pending"},
            {"eventDate": _ms("2026-04-12"), "eventDescription": "Listed"},
        ]
        self.assertEqual(compute_dom_from_history(events_relist, "2026-10-20"), 25)

        # Off-market sale with no Listed event -> None
        events_off_market = [
            {"eventDate": _ms("2026-09-15"), "eventDescription": "Sold (Public Records)"},
        ]
        self.assertIsNone(compute_dom_from_history(events_off_market, "2026-09-15"))

        # PDF context: one comp with DOM, one comp with None DOM
        sample_fixer = {
            "address": "100 Test Ln",
            "city": "Orlando",
            "zip": "32807",
            "beds": 3,
            "baths": 2,
            "sqft": 1400,
            "list_price": 250000,
            "underwriting": {"arv": 350000, "total_rehab": 45000},
            "arv_underwriting": {
                "comps": [
                    {
                        "role": "ARV Comp 1",
                        "address": "101 Oak St",
                        "price": 345000,
                        "adjusted_price": 348000,
                        "sold_date": "2026-09-28",
                        "sqft": 1380,
                        "beds": 3,
                        "baths": 2,
                        "distance_miles": 0.3,
                        "days_on_market": 14,
                    },
                    {
                        "role": "ARV Comp 2",
                        "address": "102 Pine St",
                        "price": 355000,
                        "adjusted_price": 352000,
                        "sold_date": "2026-09-15",
                        "sqft": 1420,
                        "beds": 3,
                        "baths": 2,
                        "distance_miles": 0.4,
                        "days_on_market": None,
                    },
                ]
            },
        }
        ctx = build_comp_report_context(sample_fixer)
        self.assertEqual(ctx["comps"][0]["dom_fmt"], "14 days")
        self.assertEqual(ctx["comps"][0]["dom_table_fmt"], "14d")
        self.assertEqual(ctx["comps"][1]["dom_fmt"], "—")
        self.assertEqual(ctx["comps"][1]["dom_table_fmt"], "—")


if __name__ == "__main__":
    unittest.main()
