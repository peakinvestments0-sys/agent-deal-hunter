import os
import io
import textwrap
import time
from typing import Dict, Any
import pypdf
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
MASTER_TEMPLATE_PATH = os.path.join(DATA_DIR, "FARBAR_ASIS_Master_Template.pdf")


def _draw_checkbox_x(can: canvas.Canvas, box_x: float, box_y: float, box_size: float = 8.1) -> None:
    """Center an 'X' squarely inside an 8.1 x 8.1 pt FARBAR checkbox."""
    can.saveState()
    can.setFont("Helvetica-Bold", 9)
    can.drawCentredString(box_x + (box_size / 2.0), box_y + 1.0, "X")
    can.restoreState()


def fill_official_farbar_pdf(data: Dict[str, Any]) -> bytes:
    """
    Fills and overlays deal terms onto the official Florida Realtors / Florida Bar
    'AS IS' Residential Contract For Sale And Purchase (ASIS-7x Rev. 2/26, 13 Pages).
    """
    if not os.path.exists(MASTER_TEMPLATE_PATH):
        raise FileNotFoundError(f"Master FAR/BAR template not found at {MASTER_TEMPLATE_PATH}")

    master_reader = pypdf.PdfReader(MASTER_TEMPLATE_PATH)
    writer = pypdf.PdfWriter()

    # Financial calculations
    price_val = float(data.get("purchase_price") or 0)
    raw_escrow = data.get("escrow_deposit")
    if raw_escrow is not None and float(raw_escrow) > 0:
        escrow_val = float(raw_escrow)
    elif price_val > 0:
        escrow_val = round(price_val * 0.01, 2)
    else:
        escrow_val = 2500.0
    balance_val = max(0, price_val - escrow_val)
    price_fmt = f"{price_val:,.2f}"
    escrow_fmt = f"{escrow_val:,.2f}"
    balance_fmt = f"{balance_val:,.2f}"

    buyer = str(data.get("buyer_name") or "Peak Investments LLC")
    seller = str(data.get("seller_name") or "").strip()
    address = str(data.get("property_address") or "")
    city = str(data.get("city") or "")
    zip_code = str(data.get("zip") or "")
    full_addr = f"{address}, {city}, FL {zip_code}".strip(", ")
    county = str(data.get("county") or "").strip()
    apn = str(data.get("apn") or "").strip()
    legal = str(data.get("legal_description") or "").strip() or (f"Per Tax Parcel ID # {apn}" if apn else "")
    title_co = str(data.get("title_company") or "Title Insights")

    # SOP defaults: Inspection Days = 7, Acceptance = today + 3 days,
    # Close Timeline = verbatim text ("21 days or sooner")
    inspect_days = str(data.get("inspection_days") or 7)
    acceptance_days = int(data.get("acceptance_days") or 3)
    closing_timeline = str(data.get("closing_timeline") or "21 days or sooner").strip() or "21 days or sooner"

    # 2(a)(ii) Deposit timing: blank for listed deals, "7" if off-market (or explicit deposit_days)
    is_off_market = bool(data.get("is_off_market", False))
    raw_deposit_days = data.get("deposit_days")
    if raw_deposit_days is not None and str(raw_deposit_days).strip():
        deposit_days = str(raw_deposit_days).strip()
    elif is_off_market:
        deposit_days = "7"
    else:
        deposit_days = ""

    agent_name = str(data.get("agent_name") or "").strip()
    brokerage_name = str(data.get("brokerage_name") or "").strip()
    # Safeguard: never print buyer / buyer's company in Listing Sales Associate / Listing Broker
    _self_tokens = ("john roberts", "johnathan roberts", "407 flips", "peak investments")
    if any(tok in agent_name.lower() for tok in _self_tokens):
        agent_name = ""
    if any(tok in brokerage_name.lower() for tok in _self_tokens):
        brokerage_name = ""
    buyer_email = str(data.get("buyer_email") or "john@407flips.com")
    buyer_phone = str(data.get("buyer_phone") or "(407) 815-5043")
    buyer_street = str(data.get("buyer_street") or "1317 Edgewater Drive, Suite 2104")
    buyer_city_state_zip = str(data.get("buyer_city_state_zip") or "Orlando, FL 32804")

    acceptance_date_str = time.strftime("%m/%d/%Y", time.localtime(time.time() + acceptance_days * 86400))

    for p_idx in range(len(master_reader.pages)):
        orig_page = master_reader.pages[p_idx]
        packet = io.BytesIO()
        can = canvas.Canvas(packet, pagesize=letter)
        can.setFont("Helvetica-Bold", 9)

        if p_idx == 0:  # Page 1
            # Lines 1-2: Seller & Buyer
            can.drawString(105, 693.5, seller[:50])
            can.drawString(105, 682.0, buyer[:50])

            # Lines 7-9: Property description 1(a)-(c)
            can.drawString(198, 624.5, full_addr[:55])
            can.drawString(144, 613.0, county[:15])
            can.drawString(380, 613.0, apn[:30])
            can.drawString(262, 601.5, legal[:48])

            # Lines 27-28: Purchase price 2 & Initial deposit 2(a)
            can.drawRightString(564, 382.5, price_fmt)
            can.drawRightString(564, 365.0, escrow_fmt)

            # Line 30: 2(a)(ii) Deposit timing - checkbox (ii) + blank for listed, "7" if off-market
            _draw_checkbox_x(can, 298.6, 340.1)
            if deposit_days:
                can.drawCentredString(414, 342.0, deposit_days)

            # Line 33: Escrow Agent Name 2(a)
            can.drawString(194, 307.5, title_co[:48])

            # Line 42: Balance to close 2(e)
            can.drawRightString(564, 201.0, balance_fmt)

            # Line 45: 3(a) Time for acceptance (today + 3 days)
            can.drawString(96, 166.5, acceptance_date_str)

        elif p_idx == 1:  # Page 2
            # Line 53: 4. Closing Date - print Close Timeline verbatim
            can.drawString(274, 729.8, closing_timeline[:38])

            # Line 84: 7. Assignability - "may assign but not be released from liability under this Contract"
            _draw_checkbox_x(can, 133.6, 371.3)

            # Line 88: 8(a) Cash financing
            _draw_checkbox_x(can, 73.1, 313.3)

        elif p_idx == 3:  # Page 4
            # Line 174: 9(c)(ii) Buyer designates Closing Agent & pays Owner's Policy
            _draw_checkbox_x(can, 91.1, 624.2)

            # Line 184: 9(e) Home Warranty - N/A
            _draw_checkbox_x(can, 333.3, 509.3)

            # Line 196: 9(f)(b) Special Assessments - Seller pays in full
            _draw_checkbox_x(can, 91.1, 371.3)

        elif p_idx == 4:  # Page 5
            # Line 261: 12(a) Inspection Period days
            can.drawCentredString(448, 246.3, inspect_days)

        elif p_idx == 11:  # Page 12: Paragraph 20 ADDITIONAL TERMS
            can.setFont("Helvetica-Bold", 8)
            can.drawString(182, 718.2, "1. Buyer to pay all standard buyer & seller closing costs (excl. prorated taxes/liens).")
            can.drawString(74, 706.7, "2. Seller to provide Buyer & Buyer's partners/inspectors reasonable access with 24h notice.")
            can.drawString(74, 695.2, "3. Property sold strictly in AS-IS condition with zero seller repairs, credits, or cleanout.")
            terms = str(data.get("additional_terms") or "").strip()
            if terms:
                extra_lines = []
                for raw_para in terms.splitlines():
                    para = raw_para.strip()
                    if para:
                        extra_lines.extend(textwrap.wrap(para, width=92))
                y_pos = 683.7
                for line_txt in extra_lines[:10]:
                    can.drawString(74, y_pos, line_txt)
                    y_pos -= 11.5

        elif p_idx == 12:  # Page 13: Signatures & Broker Info (unsigned per SOP)
            # Lines 635-638: Buyer & Seller signature/date lines intentionally left blank
            # Lines 640-642: Buyer's address for purposes of notice
            can.drawString(74, 326.8, buyer_street[:45])
            can.drawString(74, 315.3, buyer_city_state_zip[:45])
            can.drawString(74, 303.8, f"{buyer_email} | {buyer_phone}"[:48])

            # Lines 649 & 651: Listing Sales Associate / Listing Broker intentionally left blank
            # so the listing agent fills in their own broker block.

        can.save()
        packet.seek(0)
        overlay_reader = pypdf.PdfReader(packet)
        orig_page.merge_page(overlay_reader.pages[0])
        writer.add_page(orig_page)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
