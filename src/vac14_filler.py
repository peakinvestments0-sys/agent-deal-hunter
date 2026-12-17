import io
import os
import textwrap
import time
from typing import Dict, Any
import pypdf
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
VAC14_TEMPLATE_PATH = os.path.join(DATA_DIR, "VAC14_Master_Template.pdf")


def _draw_checkbox_x(can: canvas.Canvas, box_x: float, box_y: float, box_size: float = 8.0) -> None:
    """Center an 'X' squarely inside a VAC-14 checkbox."""
    can.saveState()
    can.setFont("Helvetica-Bold", 8.5)
    can.drawCentredString(box_x + (box_size / 2.0), box_y + 0.8, "X")
    can.restoreState()


def fill_official_vac14_pdf(data: Dict[str, Any]) -> bytes:
    """
    Fills and overlays vacant land deal terms onto the official Florida Realtors
    Vacant Land Contract (VAC-14xxxx Rev 3/25 ©2025, 8 Pages).
    Used exclusively for Lana's Infill Vacant Land Desk.
    """
    if not os.path.exists(VAC14_TEMPLATE_PATH):
        raise FileNotFoundError(f"Master VAC-14 template not found at {VAC14_TEMPLATE_PATH}")

    master_reader = pypdf.PdfReader(VAC14_TEMPLATE_PATH)
    writer = pypdf.PdfWriter()

    # Financial calculations
    price_val = float(data.get("purchase_price") or 0)
    raw_escrow = data.get("escrow_deposit")
    if raw_escrow is not None and float(raw_escrow) > 0:
        escrow_val = float(raw_escrow)
    else:
        escrow_val = 2500.0
    balance_val = max(0.0, price_val - escrow_val)
    price_fmt = f"{price_val:,.2f}"
    escrow_fmt = f"{escrow_val:,.2f}"
    balance_fmt = f"{balance_val:,.2f}"

    buyer = str(data.get("buyer_name") or "Peak Investments LLC").strip() or "Peak Investments LLC"
    seller = str(data.get("seller_name") or "").strip()
    address = str(data.get("property_address") or "").strip()
    city = str(data.get("city") or "").strip()
    state = str(data.get("state") or "FL").strip() or "FL"
    zip_code = str(data.get("zip") or "").strip()
    full_addr = f"{address}, {city}, {state} {zip_code}".strip(", ")
    county = str(data.get("county") or "").strip()
    apn = str(data.get("apn") or "").strip()
    legal = str(data.get("legal_description") or "").strip() or (f"Per Tax Parcel ID # {apn}" if apn else "")
    title_co = str(data.get("title_company") or "TBD").strip() or "TBD"

    # Lana Vacant Land defaults: 14-day Due Diligence, 30 days or sooner close, 3-day acceptance, 3-day EMD
    inspect_days = str(data.get("inspection_days") or 14).strip() or "14"
    acceptance_days = int(data.get("acceptance_days") or 3)
    closing_timeline = str(data.get("closing_timeline") or "30 days or sooner").strip() or "30 days or sooner"
    deposit_days = str(data.get("deposit_days") or "3").strip()

    buyer_email = str(data.get("buyer_email") or "john@407flips.com").strip()
    buyer_phone = str(data.get("buyer_phone") or "(407) 815-5043").strip()
    buyer_street = str(data.get("buyer_street") or "1317 Edgewater Drive, Suite 2104").strip()
    buyer_city_state_zip = str(data.get("buyer_city_state_zip") or "Orlando, FL 32804").strip()
    buyer_notice_addr = f"{buyer_street}, {buyer_city_state_zip}".strip(", ")
    additional_terms = str(data.get("additional_terms") or "").strip()

    acceptance_date_str = time.strftime("%m/%d/%Y", time.localtime(time.time() + acceptance_days * 86400))

    for p_idx in range(len(master_reader.pages)):
        orig_page = master_reader.pages[p_idx]
        packet = io.BytesIO()
        can = canvas.Canvas(packet, pagesize=letter)
        can.setFont("Helvetica-Bold", 9)

        if p_idx == 0:  # Page 1
            # Line 1: Seller, Line 2: Buyer
            if seller:
                can.drawString(228, 707.5, seller[:52])
            can.drawString(138, 695.5, buyer[:60])

            # Line 5: Property Address
            can.drawString(118, 661.5, full_addr[:72])

            # Line 6: Legal Description (wrap onto Line 7 if > 78 chars)
            if legal:
                can.drawString(160, 650.0, legal[:74])
                if len(legal) > 74:
                    can.drawString(68, 638.5, legal[74:162])

            # Line 11: County + Real Property ID No.
            if county:
                can.drawString(216, 592.5, county[:16])
            if apn:
                can.drawString(468, 592.5, apn[:22])

            # Line 14: Purchase Price (right-aligned)
            can.drawRightString(564, 552.0, price_fmt)

            # Line 16: Escrow Agent's Name
            can.drawString(182, 529.0, title_co[:46])

            # Line 23: 2(a) Initial Deposit checkbox + days
            _draw_checkbox_x(can, 86.2, 441.2)
            if deposit_days:
                can.drawCentredString(289, 442.5, deposit_days)

            # Line 24: Initial Deposit dollar amount (right-aligned)
            can.drawRightString(564, 431.0, escrow_fmt)

            # Line 31: 2(e) Balance to close (right-aligned)
            can.drawRightString(564, 350.5, balance_fmt)

            # Line 39: 3. Time for Acceptance (today + 3 days)
            can.drawString(236, 246.5, acceptance_date_str)

            # Line 43: 4. Closing Date
            can.drawString(268, 194.5, closing_timeline[:22])

        elif p_idx == 1:  # Page 2
            # Line 56: 6(a) Buyer will pay cash with no financing contingency
            _draw_checkbox_x(can, 88.2, 691.5)

            # Line 94: 8. Assignability - "may assign but not be released from liability under this Contract"
            _draw_checkbox_x(can, 114.2, 260.5)

            # Line 95: 9. Title - "statutory warranty deed"
            _draw_checkbox_x(can, 466.2, 243.0)

            # Line 103: 9(a) Title Evidence - Buyer's expense (Buyer designates closing agent & pays Owner's Policy)
            _draw_checkbox_x(can, 201.8, 139.5)

            # Line 107: 9(a)(1) a title insurance commitment
            _draw_checkbox_x(can, 103.8, 105.0)

        elif p_idx == 2:  # Page 3
            # Line 138: 9(a)(1) Due Diligence Period checkbox + days (default 14)
            _draw_checkbox_x(can, 104.2, 392.5)
            can.drawCentredString(430, 393.8, inspect_days)

        elif p_idx == 3:  # Page 4
            # Line 216: 10(d) Special Assessment by Public Body - Seller pays in full at closing
            _draw_checkbox_x(can, 145.0, 139.5)

        elif p_idx == 6:  # Page 7
            # Seller's/Buyer's Sales Associate & Brokerage lines stay blank.
            # Section 23 Additional Terms stays blank unless user typed custom terms in the Dispatch modal.
            if additional_terms:
                can.setFont("Helvetica-Bold", 8.5)
                wrapped_lines = []
                for raw_para in additional_terms.splitlines():
                    para = raw_para.strip()
                    if not para:
                        continue
                    width = 82 if not wrapped_lines else 106
                    chunks = textwrap.wrap(para, width=width)
                    if not wrapped_lines and len(chunks) > 1:
                        # Re-wrap remainder at full line width (106 chars)
                        first = chunks[0]
                        rest = " ".join(chunks[1:])
                        wrapped_lines.append(first)
                        wrapped_lines.extend(textwrap.wrap(rest, width=106))
                    else:
                        wrapped_lines.extend(chunks)
                y_pos = 468.8
                for idx_line, line_txt in enumerate(wrapped_lines[:16]):
                    x_pos = 165 if idx_line == 0 else 60
                    can.drawString(x_pos, y_pos, line_txt)
                    y_pos -= 11.5

        elif p_idx == 7:  # Page 8
            # Signature lines intentionally left blank for unsigned pre-agreement offers.
            # Print name on Line 382 left blank or Buyer entity? Leave signature/date blank; print Buyer notice block cleanly.
            can.setFont("Helvetica-Bold", 8.8)
            can.drawString(110, 516.8, buyer[:55])
            # Line 386: Buyer's address for purpose of notice -> Address
            can.drawString(98, 454.8, buyer_notice_addr[:78])
            # Line 387: Phone & Email
            can.drawString(92, 439.3, buyer_phone[:26])
            can.drawString(404, 439.3, buyer_email[:32])

        can.save()
        packet.seek(0)
        overlay_reader = pypdf.PdfReader(packet)
        if len(overlay_reader.pages) > 0:
            orig_page.merge_page(overlay_reader.pages[0])
        writer.add_page(orig_page)

    output_stream = io.BytesIO()
    writer.write(output_stream)
    return output_stream.getvalue()
