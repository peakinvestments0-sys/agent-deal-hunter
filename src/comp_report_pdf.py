"""Generate a 2-page 407 Flips Comp Report PDF per property.

Data comes exclusively from what the app already stores on the fixer record
(subject photo/specs, underwriting ARV/rehab, and Get ARV comps with adjusted
prices — plus local cached photos in deal_dir when available). Comp selection,
ARV math, rehab tiers, and offer math are never modified.
"""

from __future__ import annotations

import base64
import datetime
import html
import io
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from PIL import Image


_REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except Exception:
        m = re.search(r"-?\d+(?:\.\d+)?", str(val).replace(",", ""))
        return float(m.group(0)) if m else None


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    return int(round(f)) if f is not None else None


def _fmt_money(val: Any, fallback: str = "—") -> str:
    f = _safe_float(val)
    if f is None or f <= 0:
        return fallback
    return f"${int(round(f)):,}"


def _fmt_signed_money(val: Any) -> str:
    f = _safe_float(val)
    if f is None:
        return ""
    amt = int(round(f))
    if amt == 0:
        return "$0 adj"
    sign = "+" if amt > 0 else "-"
    return f"{sign}${abs(amt):,} adj"


def _fmt_num(val: Any) -> str:
    f = _safe_float(val)
    if f is None:
        return "—"
    if abs(f - round(f)) < 1e-6:
        return f"{int(round(f)):,}"
    return f"{f:g}"


def _fmt_date(raw: Any) -> str:
    if not raw:
        return "—"
    s = str(raw).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d", "%b %d, %Y", "%B %d, %Y"):
        try:
            dt = datetime.datetime.strptime(s[:10], fmt) if len(s) >= 10 and fmt == "%Y-%m-%d" else datetime.datetime.strptime(s, fmt)
            return dt.strftime("%b %d, %Y").replace(" 0", " ")
        except Exception:
            continue
    return s


def _parse_date(raw: Any) -> Optional[datetime.date]:
    if not raw:
        return None
    s = str(raw).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return datetime.datetime.strptime(s[:10], fmt).date()
        except Exception:
            continue
    return None


def _extract_lot_size(fixer: Dict[str, Any], comp_grid: Dict[str, Any]) -> str:
    """Return formatted lot size string if present in fixer, comp_grid, or remarks."""
    for key in ("lot_size", "lot_sqft", "lot_acres"):
        val = fixer.get(key)
        if val:
            if key == "lot_acres":
                f = _safe_float(val)
                if f:
                    return f"{f:.2f} ac lot"
            elif key == "lot_sqft":
                n = _safe_int(val)
                if n and n > 0:
                    return f"{n:,} sq ft lot"
            else:
                return str(val).strip()

    subj = comp_grid.get("subject") if isinstance(comp_grid, dict) else None
    if isinstance(subj, dict) and subj.get("lot_sqft"):
        n = _safe_int(subj["lot_sqft"])
        if n and n > 0:
            return f"{n:,} sq ft lot"

    remarks = str(fixer.get("remarks") or "")
    m_acre = re.search(r"(\d+(?:\.\d+)?)\s*[- ]?\s*acres?\b", remarks, re.IGNORECASE)
    if m_acre:
        return f"{m_acre.group(1)} ac lot"
    m_sqft = re.search(r"(\d{1,3}(?:,\d{3})+)\s*(?:sq\.?\s*ft\.?|sf)\s+lot\b", remarks, re.IGNORECASE)
    if m_sqft:
        return f"{m_sqft.group(1)} sq ft lot"
    return ""


def _image_bytes_to_data_uri(raw_bytes: bytes, max_width: int = 900) -> Optional[str]:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.mode not in ("RGB",):
                img = img.convert("RGB")
            if img.width > max_width:
                ratio = max_width / float(img.width)
                new_h = max(1, int(round(img.height * ratio)))
                img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=82, optimize=True)
            b64 = base64.b64encode(out.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return None


def _load_image_data_uri(
    local_paths: List[Path],
    remote_urls: List[str],
    max_width: int = 900,
) -> Optional[str]:
    for p in local_paths:
        if p and p.is_file():
            try:
                uri = _image_bytes_to_data_uri(p.read_bytes(), max_width=max_width)
                if uri:
                    return uri
            except Exception:
                continue

    for url in remote_urls:
        if not url or not str(url).startswith(("http://", "https://")):
            continue
        try:
            resp = requests.get(url, headers=_REQUEST_HEADERS, timeout=8)
            if resp.status_code == 200 and resp.content:
                uri = _image_bytes_to_data_uri(resp.content, max_width=max_width)
                if uri:
                    return uri
        except Exception:
            continue
    return None


def _find_first_photo_in_dir(directory: Path) -> List[Path]:
    if not directory.is_dir():
        return []
    exts = {".jpg", ".jpeg", ".png", ".webp"}
    files = sorted(
        [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in exts],
        key=lambda p: p.name.lower(),
    )
    return files[:2]


def _load_comp_grid(deal_dir: Optional[str]) -> Dict[str, Any]:
    if not deal_dir:
        return {}
    cg_path = Path(deal_dir) / "comp_grid.json"
    if not cg_path.is_file():
        return {}
    try:
        return json.loads(cg_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _extract_arv_comps(fixer: Dict[str, Any], comp_grid: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return up to 3 ARV comps (excluding As-Is Floor), enriched with comp_grid photo_urls if available."""
    au = fixer.get("arv_underwriting") or {}
    uw = fixer.get("underwriting") or {}
    raw_comps = au.get("comps") or uw.get("comps") or []

    # Map comp_grid arv_comps by normalized address for photo_urls / dom fallback
    cg_map: Dict[str, Dict[str, Any]] = {}
    for c in (comp_grid.get("arv_comps") or []):
        addr = _slugify(c.get("address", ""))
        if addr:
            cg_map[addr] = c

    arv_comps: List[Dict[str, Any]] = []
    for c in raw_comps:
        if not isinstance(c, dict):
            continue
        role = str(c.get("role") or "").lower()
        if "as-is" in role or "as_is" in role or "floor" in role:
            continue
        merged = dict(c)
        slug = _slugify(merged.get("address", ""))
        if slug in cg_map:
            cg_comp = cg_map[slug]
            if not merged.get("photo_urls") and cg_comp.get("photo_urls"):
                merged["photo_urls"] = cg_comp["photo_urls"]
            if merged.get("days_on_market") is None and merged.get("dom") is None:
                if cg_comp.get("days_on_market") is not None:
                    merged["days_on_market"] = cg_comp["days_on_market"]
                elif cg_comp.get("dom") is not None:
                    merged["days_on_market"] = cg_comp["dom"]
        arv_comps.append(merged)

    return arv_comps[:3]


def _compute_comp_window_summary(comps: List[Dict[str, Any]], report_date: datetime.date) -> str:
    if not comps:
        return "No comparable sales loaded"
    dists = [_safe_float(c.get("distance_miles")) for c in comps]
    dists = [d for d in dists if d is not None and d >= 0]
    dates = [_parse_date(c.get("sold_date")) for c in comps]
    dates = [d for d in dates if d is not None]

    parts: List[str] = []
    if dists:
        max_dist = max(dists)
        # Round nicely up to 0.1 mi (or 0.5 mi if <= 0.5)
        if max_dist <= 0.5:
            dist_label = "Within 0.5 mi"
        else:
            dist_label = f"Within {math.ceil(max_dist * 10) / 10:.1f} mi"
        parts.append(dist_label)

    if dates:
        oldest = min(dates)
        days_ago = max(1, (report_date - oldest).days)
        months = max(1, int(math.ceil(days_ago / 30.0)))
        month_word = "month" if months == 1 else "months"
        parts.append(f"past {months} {month_word}")

    return " · ".join(parts) if parts else "Local recent sales"


def build_comp_report_context(
    fixer: Dict[str, Any],
    overrides: Optional[Dict[str, Any]] = None,
    report_date: Optional[datetime.date] = None,
) -> Dict[str, Any]:
    """Assemble all display values and embedded photo URIs for the 2-page PDF."""
    overrides = overrides or {}
    today = report_date or datetime.date.today()
    date_str = today.strftime("%b %d, %Y").replace(" 0", " ")

    au = fixer.get("arv_underwriting") or {}
    uw = fixer.get("underwriting") or {}
    deal_dir = au.get("deal_dir") or ""
    comp_grid = _load_comp_grid(deal_dir)

    street = (overrides.get("address") or fixer.get("address") or "Subject Property").strip()
    city = (fixer.get("city") or "").strip()
    zipcode = (fixer.get("zip") or "").strip()
    city_state_zip = ", ".join(p for p in [city, f"FL {zipcode}".strip() if (city or zipcode) else ""] if p)

    beds = fixer.get("beds") or au.get("beds")
    baths = fixer.get("baths") or au.get("baths")
    sqft = _safe_int(fixer.get("sqft") or au.get("sqft") or uw.get("sqft"))
    year_built = fixer.get("year_built") or au.get("year_built")
    lot_size = _extract_lot_size(fixer, comp_grid)

    spec_tokens: List[str] = []
    if beds not in (None, "", 0, "0"):
        spec_tokens.append(f"{_fmt_num(beds)} bd")
    if baths not in (None, "", 0, "0"):
        spec_tokens.append(f"{_fmt_num(baths)} ba")
    if sqft:
        spec_tokens.append(f"{sqft:,} sq ft")
    if year_built not in (None, "", 0, "0"):
        spec_tokens.append(f"Built {str(year_built).split('.')[0]}")
    if lot_size:
        spec_tokens.append(lot_size)
    specs_line = " · ".join(spec_tokens) if spec_tokens else "Single-family residence"

    # Numbers: honor live modal overrides if provided, else underwriting / arv_underwriting
    arv_val = _safe_float(overrides.get("arv"))
    if not arv_val:
        arv_val = _safe_float(uw.get("arv") or au.get("arv") or fixer.get("effective_arv") or fixer.get("redfin_estimate"))

    repairs_val = _safe_float(overrides.get("repairs"))
    if not repairs_val:
        repairs_val = _safe_float(uw.get("total_rehab") or au.get("total_rehab") or fixer.get("agreed_rehab"))

    rehab_tier = uw.get("rehab_tier") or au.get("rehab_tier") or ""
    rehab_psf = _safe_float(uw.get("rehab_per_sqft") or au.get("rehab_per_sqft"))
    rehab_sub_parts: List[str] = []
    if rehab_tier:
        rehab_sub_parts.append(str(rehab_tier))
    if rehab_psf and rehab_psf > 0:
        rehab_sub_parts.append(f"${int(round(rehab_psf))}/sq ft")
    rehab_subtitle = " · ".join(rehab_sub_parts) if rehab_sub_parts else "Estimated renovation scope"

    comps = _extract_arv_comps(fixer, comp_grid)

    adj_prices = [_safe_float(c.get("adjusted_price")) for c in comps]
    adj_prices = [p for p in adj_prices if p is not None and p > 0]
    if len(adj_prices) >= 2:
        arv_range_str = f"Range {_fmt_money(min(adj_prices))} – {_fmt_money(max(adj_prices))}"
    elif len(adj_prices) == 1:
        arv_range_str = f"Adjusted comp {_fmt_money(adj_prices[0])}"
    else:
        arv_range_str = "Estimated renovated value"

    comp_count = len(comps)
    comp_box_title = f"Based on {comp_count} comp" if comp_count == 1 else f"Based on {comp_count} comps"
    comp_window_str = _compute_comp_window_summary(comps, today)

    # Subject photo: local deal_dir/photos first, then fixer.photo_url
    subject_local: List[Path] = []
    if deal_dir:
        subject_local.extend(_find_first_photo_in_dir(Path(deal_dir) / "photos"))
    subject_remote = [fixer.get("photo_url")] if fixer.get("photo_url") else []
    subject_photo_uri = _load_image_data_uri(subject_local, subject_remote, max_width=900)

    # Comp photos and formatted rows
    formatted_comps: List[Dict[str, Any]] = []
    for idx, comp in enumerate(comps, start=1):
        c_addr = (comp.get("address") or f"Comp {idx}").strip()
        c_slug = _slugify(c_addr)
        c_local: List[Path] = []
        if deal_dir and c_slug:
            c_local.extend(_find_first_photo_in_dir(Path(deal_dir) / "comp_photos" / c_slug))

        c_remote: List[str] = []
        if comp.get("photo_url"):
            c_remote.append(str(comp["photo_url"]))
        if isinstance(comp.get("photo_urls"), list):
            c_remote.extend(str(u) for u in comp["photo_urls"][:2] if u)

        c_photo_uri = _load_image_data_uri(c_local, c_remote, max_width=800)

        c_beds = _fmt_num(comp.get("beds"))
        c_baths = _fmt_num(comp.get("baths"))
        c_dist = _safe_float(comp.get("distance_miles"))
        c_dom = comp.get("days_on_market") if comp.get("days_on_market") is not None else comp.get("dom")
        c_dom_int = _safe_int(c_dom)
        if c_dom_int is not None and c_dom_int >= 0:
            c_dom_str = f"{c_dom_int} day" if c_dom_int == 1 else f"{c_dom_int} days"
            c_dom_table_str = f"{c_dom_int}d"
        else:
            c_dom_str = "—"
            c_dom_table_str = "—"

        formatted_comps.append({
            "index": idx,
            "label": f"Comp {idx}",
            "address": c_addr,
            "price_fmt": _fmt_money(comp.get("price")),
            "adjusted_price_fmt": _fmt_money(comp.get("adjusted_price")),
            "net_adj_fmt": _fmt_signed_money(comp.get("net_adjustment")),
            "sold_date_fmt": _fmt_date(comp.get("sold_date")),
            "sqft_fmt": _fmt_num(comp.get("sqft")),
            "beds_baths": f"{c_beds} / {c_baths}",
            "beds_baths_long": f"{c_beds} bd · {c_baths} ba",
            "year_built": str(comp.get("year_built")).split(".")[0] if comp.get("year_built") else "",
            "distance_fmt": f"{c_dist:.2f} mi" if c_dist is not None else "—",
            "dom_fmt": c_dom_str,
            "dom_table_fmt": c_dom_table_str,
            "photo_uri": c_photo_uri,
        })

    return {
        "date_str": date_str,
        "street": street,
        "city_state_zip": city_state_zip,
        "specs_line": specs_line,
        "subject_photo_uri": subject_photo_uri,
        "subject_list_price_fmt": _fmt_money(fixer.get("list_price")),
        "subject_sqft_fmt": f"{sqft:,}" if sqft else "—",
        "subject_beds_baths": f"{_fmt_num(beds)} / {_fmt_num(baths)}",
        "arv_fmt": _fmt_money(arv_val),
        "arv_range_str": arv_range_str,
        "repairs_fmt": _fmt_money(repairs_val),
        "rehab_subtitle": rehab_subtitle,
        "comp_box_title": comp_box_title,
        "comp_window_str": comp_window_str,
        "comps": formatted_comps,
    }


def _photo_tag(uri: Optional[str], alt: str, css_class: str) -> str:
    if uri:
        return f'<img src="{uri}" alt="{html.escape(alt)}" class="{css_class}" />'
    return (
        f'<div class="{css_class} photo-placeholder">'
        f'<span>Photo unavailable</span>'
        f'</div>'
    )


def render_comp_report_html(ctx: Dict[str, Any]) -> str:
    """Render the 2-page 407 Flips Comp Report HTML ready for Chromium PDF export."""
    e = html.escape
    comps: List[Dict[str, Any]] = ctx["comps"]

    # Page 1: 3 comp photo thumbnails with price labels
    if comps:
        comp_thumbs_html = ""
        for c in comps:
            comp_thumbs_html += f"""
            <div class="comp-thumb-card">
              <div class="comp-thumb-img-wrap">
                {_photo_tag(c['photo_uri'], c['address'], 'comp-thumb-img')}
                <div class="comp-thumb-badge">Comp {c['index']} · {e(c['price_fmt'])}</div>
              </div>
              <div class="comp-thumb-caption">
                <div class="comp-thumb-addr">{e(c['address'])}</div>
                <div class="comp-thumb-sub">Adj. {e(c['adjusted_price_fmt'])} · {e(c['distance_fmt'])}</div>
              </div>
            </div>
            """
    else:
        comp_thumbs_html = '<div class="empty-comps-box">Comparable sales have not been pulled for this property yet.</div>'

    # Page 1: Comp table rows (Subject row first, then comps)
    table_rows_html = f"""
      <tr class="subject-row">
        <td>
          <span class="row-pill subject-pill">Subject</span>
          <span class="row-addr">{e(ctx['street'])}</span>
        </td>
        <td class="num">{e(ctx['subject_list_price_fmt'])}</td>
        <td>Subject</td>
        <td class="num">—</td>
        <td class="num">{e(ctx['subject_sqft_fmt'])}</td>
        <td class="center">{e(ctx['subject_beds_baths'])}</td>
        <td class="num">—</td>
        <td class="num adj-cell">—</td>
      </tr>
    """
    for c in comps:
        table_rows_html += f"""
      <tr>
        <td>
          <span class="row-pill comp-pill">C{c['index']}</span>
          <span class="row-addr">{e(c['address'])}</span>
        </td>
        <td class="num">{e(c['price_fmt'])}</td>
        <td>{e(c['sold_date_fmt'])}</td>
        <td class="num">{e(c['dom_table_fmt'])}</td>
        <td class="num">{e(c['sqft_fmt'])}</td>
        <td class="center">{e(c['beds_baths'])}</td>
        <td class="num">{e(c['distance_fmt'])}</td>
        <td class="num adj-cell">{e(c['adjusted_price_fmt'])}</td>
      </tr>
        """

    # Page 2: Detailed 3 comp photo cards
    if comps:
        page2_cards_html = ""
        for c in comps:
            yr_bit = f" · Built {e(c['year_built'])}" if c.get("year_built") else ""
            net_adj_badge = (
                f'<span class="p2-adj-delta">{e(c["net_adj_fmt"])}</span>'
                if c.get("net_adj_fmt")
                else ""
            )
            page2_cards_html += f"""
            <div class="p2-comp-card">
              <div class="p2-photo-wrap">
                {_photo_tag(c['photo_uri'], c['address'], 'p2-photo')}
                <div class="p2-comp-tag">Comp {c['index']}</div>
              </div>
              <div class="p2-details">
                <div class="p2-top-row">
                  <div>
                    <div class="p2-addr">{e(c['address'])}</div>
                    <div class="p2-specs">{e(c['beds_baths_long'])} · {e(c['sqft_fmt'])} sq ft{yr_bit}</div>
                  </div>
                  <div class="p2-adj-block">
                    <div class="p2-adj-label">Adjusted price</div>
                    <div class="p2-adj-value">{e(c['adjusted_price_fmt'])}</div>
                    {net_adj_badge}
                  </div>
                </div>
                <div class="p2-meta-grid">
                  <div class="p2-meta-item">
                    <div class="p2-meta-label">Sold price</div>
                    <div class="p2-meta-val">{e(c['price_fmt'])}</div>
                  </div>
                  <div class="p2-meta-item">
                    <div class="p2-meta-label">Sold date</div>
                    <div class="p2-meta-val">{e(c['sold_date_fmt'])}</div>
                  </div>
                  <div class="p2-meta-item">
                    <div class="p2-meta-label">Days on market</div>
                    <div class="p2-meta-val">{e(c['dom_fmt'])}</div>
                  </div>
                  <div class="p2-meta-item">
                    <div class="p2-meta-label">Distance</div>
                    <div class="p2-meta-val">{e(c['distance_fmt'])}</div>
                  </div>
                </div>
              </div>
            </div>
            """
    else:
        page2_cards_html = '<div class="empty-comps-box">No comparable sale photos available for this property.</div>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>407 Flips — Comp Report — {e(ctx['street'])}</title>
<style>
  @page {{
    size: Letter;
    margin: 0.42in 0.45in;
  }}
  * {{
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }}
  body {{
    font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif;
    color: #0f172a;
    background: #ffffff;
    font-size: 11px;
    line-height: 1.4;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}
  .page {{
    width: 100%;
  }}
  .page-break {{
    page-break-after: always;
    break-after: page;
  }}

  /* Header */
  .header {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    padding-bottom: 10px;
    border-bottom: 2px solid #0f172a;
    margin-bottom: 16px;
  }}
  .brand {{
    font-size: 20px;
    font-weight: 800;
    letter-spacing: -0.02em;
    color: #0f172a;
  }}
  .brand-accent {{
    color: #0284c7;
  }}
  .header-meta {{
    font-size: 11px;
    font-weight: 600;
    color: #64748b;
  }}

  /* Subject Hero */
  .subject-hero {{
    display: flex;
    gap: 18px;
    align-items: stretch;
    margin-bottom: 16px;
  }}
  .subject-info {{
    flex: 1;
    display: flex;
    flex-direction: column;
    justify-content: center;
  }}
  .subject-kicker {{
    font-size: 9.5px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: #0284c7;
    margin-bottom: 4px;
  }}
  .subject-address {{
    font-size: 21px;
    font-weight: 800;
    color: #0f172a;
    letter-spacing: -0.02em;
    line-height: 1.15;
    margin-bottom: 3px;
  }}
  .subject-city {{
    font-size: 12.5px;
    color: #475569;
    font-weight: 500;
    margin-bottom: 10px;
  }}
  .subject-specs {{
    font-size: 11px;
    font-weight: 600;
    color: #334155;
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 7px;
    padding: 7px 11px;
    display: inline-block;
  }}
  .subject-photo-wrap {{
    width: 245px;
    height: 150px;
    border-radius: 10px;
    overflow: hidden;
    border: 1px solid #e2e8f0;
    flex-shrink: 0;
    background: #f1f5f9;
  }}
  .subject-photo {{
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }}
  .photo-placeholder {{
    width: 100%;
    height: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
    background: #f1f5f9;
    color: #94a3b8;
    font-size: 10.5px;
    font-weight: 600;
  }}

  /* Three Value Boxes */
  .metrics-grid {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 12px;
    margin-bottom: 18px;
  }}
  .metric-box {{
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    padding: 12px 14px;
    background: #f8fafc;
  }}
  .metric-box.primary {{
    background: #f0f9ff;
    border-color: #bae6fd;
  }}
  .metric-label {{
    font-size: 9.5px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: #64748b;
    margin-bottom: 4px;
  }}
  .metric-box.primary .metric-label {{
    color: #0369a1;
  }}
  .metric-value {{
    font-size: 20px;
    font-weight: 800;
    color: #0f172a;
    letter-spacing: -0.02em;
    line-height: 1.15;
    margin-bottom: 3px;
  }}
  .metric-value.compact {{
    font-size: 16px;
    padding-top: 3px;
  }}
  .metric-sub {{
    font-size: 10px;
    color: #475569;
    font-weight: 500;
  }}

  /* Section Title */
  .section-title {{
    font-size: 13px;
    font-weight: 800;
    color: #0f172a;
    margin-bottom: 10px;
    letter-spacing: -0.01em;
  }}

  /* Comp Thumbs Row */
  .comp-thumbs-grid {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 12px;
    margin-bottom: 14px;
  }}
  .comp-thumb-card {{
    border: 1px solid #e2e8f0;
    border-radius: 9px;
    overflow: hidden;
    background: #ffffff;
  }}
  .comp-thumb-img-wrap {{
    position: relative;
    height: 112px;
    background: #f1f5f9;
  }}
  .comp-thumb-img {{
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }}
  .comp-thumb-badge {{
    position: absolute;
    left: 7px;
    bottom: 7px;
    background: rgba(15, 23, 42, 0.86);
    color: #ffffff;
    font-size: 10px;
    font-weight: 700;
    padding: 3px 7px;
    border-radius: 5px;
  }}
  .comp-thumb-caption {{
    padding: 7px 9px;
  }}
  .comp-thumb-addr {{
    font-size: 10.5px;
    font-weight: 700;
    color: #0f172a;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .comp-thumb-sub {{
    font-size: 9.5px;
    color: #64748b;
    margin-top: 1px;
  }}

  /* Comp Table */
  table.comp-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 10.2px;
    margin-bottom: 10px;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
    overflow: hidden;
  }}
  table.comp-table thead th {{
    background: #0f172a;
    color: #ffffff;
    font-weight: 700;
    text-align: left;
    padding: 7px 6px;
    font-size: 9px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    white-space: nowrap;
  }}
  table.comp-table thead th.num {{
    text-align: right;
  }}
  table.comp-table thead th.center {{
    text-align: center;
  }}
  table.comp-table tbody td {{
    padding: 7px 6px;
    border-bottom: 1px solid #e2e8f0;
    color: #1e293b;
    vertical-align: middle;
    white-space: nowrap;
  }}
  table.comp-table tbody tr:last-child td {{
    border-bottom: none;
  }}
  table.comp-table tbody tr.subject-row {{
    background: #f0f9ff;
    font-weight: 600;
  }}
  table.comp-table td.num {{
    text-align: right;
    font-variant-numeric: tabular-nums;
  }}
  table.comp-table td.center {{
    text-align: center;
  }}
  table.comp-table td.adj-cell {{
    font-weight: 700;
    color: #0369a1;
  }}
  .row-pill {{
    display: inline-block;
    font-size: 8.5px;
    font-weight: 700;
    padding: 2px 5px;
    border-radius: 4px;
    margin-right: 5px;
    vertical-align: middle;
    text-transform: uppercase;
  }}
  .subject-pill {{
    background: #0284c7;
    color: #ffffff;
  }}
  .comp-pill {{
    background: #e2e8f0;
    color: #334155;
  }}
  .row-addr {{
    font-weight: 600;
    color: #0f172a;
  }}

  .footnote {{
    font-size: 9.2px;
    color: #64748b;
    font-style: italic;
    margin-top: 4px;
  }}
  .empty-comps-box {{
    padding: 18px;
    text-align: center;
    background: #f8fafc;
    border: 1px dashed #cbd5e1;
    border-radius: 8px;
    color: #64748b;
    font-size: 11px;
    grid-column: 1 / -1;
  }}

  /* Page 2 Cards */
  .p2-subtitle {{
    font-size: 11px;
    color: #475569;
    margin-bottom: 14px;
  }}
  .p2-comp-list {{
    display: flex;
    flex-direction: column;
    gap: 16px;
  }}
  .p2-comp-card {{
    display: flex;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    overflow: hidden;
    background: #ffffff;
    height: 220px;
  }}
  .p2-photo-wrap {{
    position: relative;
    width: 300px;
    height: 100%;
    flex-shrink: 0;
    background: #f1f5f9;
  }}
  .p2-photo {{
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }}
  .p2-comp-tag {{
    position: absolute;
    top: 10px;
    left: 10px;
    background: rgba(15, 23, 42, 0.88);
    color: #ffffff;
    font-size: 10px;
    font-weight: 700;
    padding: 3px 8px;
    border-radius: 5px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }}
  .p2-details {{
    flex: 1;
    padding: 16px 18px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .p2-top-row {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    border-bottom: 1px solid #f1f5f9;
    padding-bottom: 12px;
  }}
  .p2-addr {{
    font-size: 15px;
    font-weight: 800;
    color: #0f172a;
    margin-bottom: 3px;
  }}
  .p2-specs {{
    font-size: 10.5px;
    color: #64748b;
    font-weight: 500;
  }}
  .p2-adj-block {{
    text-align: right;
    flex-shrink: 0;
  }}
  .p2-adj-label {{
    font-size: 9px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: #64748b;
    font-weight: 700;
  }}
  .p2-adj-value {{
    font-size: 17px;
    font-weight: 800;
    color: #0369a1;
    line-height: 1.15;
  }}
  .p2-adj-delta {{
    display: inline-block;
    margin-top: 3px;
    font-size: 9.2px;
    font-weight: 600;
    color: #475569;
    background: #f1f5f9;
    padding: 1px 6px;
    border-radius: 4px;
  }}
  .p2-meta-grid {{
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 12px 18px;
    padding-top: 6px;
  }}
  .p2-meta-label {{
    font-size: 9px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: #94a3b8;
    margin-bottom: 2px;
  }}
  .p2-meta-val {{
    font-size: 12.5px;
    font-weight: 700;
    color: #0f172a;
  }}
  .page-footer {{
    margin-top: 14px;
    padding-top: 8px;
    border-top: 1px solid #e2e8f0;
    display: flex;
    justify-content: space-between;
    font-size: 9px;
    color: #94a3b8;
  }}
</style>
</head>
<body>

  <!-- PAGE 1 -->
  <div class="page page-break">
    <div class="header">
      <div class="brand">407 <span class="brand-accent">Flips</span></div>
      <div class="header-meta">Comp report · {e(ctx['date_str'])}</div>
    </div>

    <div class="subject-hero">
      <div class="subject-info">
        <div class="subject-kicker">Subject Property</div>
        <div class="subject-address">{e(ctx['street'])}</div>
        <div class="subject-city">{e(ctx['city_state_zip'])}</div>
        <div><span class="subject-specs">{e(ctx['specs_line'])}</span></div>
      </div>
      <div class="subject-photo-wrap">
        {_photo_tag(ctx['subject_photo_uri'], ctx['street'], 'subject-photo')}
      </div>
    </div>

    <div class="metrics-grid">
      <div class="metric-box primary">
        <div class="metric-label">After-repair value</div>
        <div class="metric-value">{e(ctx['arv_fmt'])}</div>
        <div class="metric-sub">{e(ctx['arv_range_str'])}</div>
      </div>
      <div class="metric-box">
        <div class="metric-label">Estimated repairs</div>
        <div class="metric-value">{e(ctx['repairs_fmt'])}</div>
        <div class="metric-sub">{e(ctx['rehab_subtitle'])}</div>
      </div>
      <div class="metric-box">
        <div class="metric-label">Comparable basis</div>
        <div class="metric-value compact">{e(ctx['comp_box_title'])}</div>
        <div class="metric-sub">{e(ctx['comp_window_str'])}</div>
      </div>
    </div>

    <div class="section-title">Comparable sales</div>
    <div class="comp-thumbs-grid">
      {comp_thumbs_html}
    </div>

    <table class="comp-table">
      <thead>
        <tr>
          <th>Address</th>
          <th class="num">Price</th>
          <th>Sold date</th>
          <th class="num">DOM</th>
          <th class="num">Sq ft</th>
          <th class="center">Beds / Baths</th>
          <th class="num">Distance</th>
          <th class="num">Adjusted price</th>
        </tr>
      </thead>
      <tbody>
        {table_rows_html}
      </tbody>
    </table>

    <div class="footnote">
      Note: Comp sale prices were adjusted to the subject property for differences in living area, bathrooms, and property features.
    </div>

    <div class="page-footer">
      <span>407 Flips · john@407flips.com · (407) 815-5043 · 407flips.com</span>
      <span>Page 1 of 2</span>
    </div>
  </div>

  <!-- PAGE 2 -->
  <div class="page">
    <div class="header">
      <div class="brand">407 <span class="brand-accent">Flips</span></div>
      <div class="header-meta">Comp report · {e(ctx['date_str'])}</div>
    </div>

    <div class="section-title">Comparable sales photos</div>
    <div class="p2-subtitle">Subject: <strong>{e(ctx['street'])}</strong>{f", {e(ctx['city_state_zip'])}" if ctx['city_state_zip'] else ""} · ARV {e(ctx['arv_fmt'])}</div>

    <div class="p2-comp-list">
      {page2_cards_html}
    </div>

    <div class="footnote" style="margin-top: 12px;">
      Note: Comp sale prices were adjusted to the subject property.
    </div>

    <div class="page-footer">
      <span>407 Flips · john@407flips.com · (407) 815-5043 · 407flips.com</span>
      <span>Page 2 of 2</span>
    </div>
  </div>

</body>
</html>"""


def _render_html_to_pdf_bytes(html_content: str) -> bytes:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(html_content, wait_until="load")
            return page.pdf(
                format="Letter",
                print_background=True,
                prefer_css_page_size=True,
            )
        finally:
            browser.close()


def build_comp_report_filename(fixer: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> str:
    street = ((overrides or {}).get("address") or fixer.get("address") or "Property").strip()
    safe = re.sub(r"[^A-Za-z0-9]+", "_", street).strip("_")[:48] or "Property"
    return f"407_Flips_Comp_Report_{safe}.pdf"


def generate_comp_report_pdf(
    fixer: Dict[str, Any],
    overrides: Optional[Dict[str, Any]] = None,
    report_date: Optional[datetime.date] = None,
) -> bytes:
    """Generate the 2-page Comp Report PDF bytes for a fixer property."""
    ctx = build_comp_report_context(fixer, overrides=overrides, report_date=report_date)
    html_doc = render_comp_report_html(ctx)
    return _render_html_to_pdf_bytes(html_doc)


def build_land_comp_report_filename(lot: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> str:
    street = ((overrides or {}).get("address") or lot.get("address") or "Vacant_Lot").strip()
    safe = re.sub(r"[^A-Za-z0-9]+", "_", street).strip("_")[:48] or "Vacant_Lot"
    return f"407_Flips_Land_Comp_Report_{safe}.pdf"


def render_land_comp_report_html(
    lot: Dict[str, Any],
    overrides: Optional[Dict[str, Any]] = None,
    report_date: Optional[datetime.date] = None,
) -> str:
    """Render a clean 1-page Vacant Land Comp Report HTML (zero internal ceiling/margin leaks)."""
    ov = overrides or {}
    uw = lot.get("underwriting") or {}
    comps_uw = lot.get("comps_underwriting") or {}
    dt = report_date or datetime.date.today()
    date_str = dt.strftime("%b %d, %Y").replace(" 0", " ")

    street = str(ov.get("address") or lot.get("address") or "Vacant Land Parcel").split(",")[0].strip()
    city = str(lot.get("city") or "").strip()
    county = str(lot.get("county") or "").strip()
    zip_code = str(lot.get("zip") or "").strip()
    loc_parts = [p for p in (city, "FL", zip_code) if p]
    location_line = ", ".join(loc_parts[:2]) + (f" {loc_parts[2]}" if len(loc_parts) > 2 else "")
    if county:
        location_line = f"{location_line} ({county.title()} County)" if location_line else f"{county.title()} County, FL"

    offer_val = _safe_float(ov.get("offer_amount") or uw.get("offer_price") or uw.get("target_offer") or 0)
    list_val = _safe_float(lot.get("list_price") or uw.get("list_price") or 0)
    lot_sqft = _safe_int(lot.get("lot_sqft") or 0)
    lot_acres = _safe_float(lot.get("lot_acres") or 0)
    zoning = str(lot.get("zoning") or "Residential").strip()

    raw_comps = uw.get("comps") if isinstance(uw.get("comps"), list) else (
        comps_uw.get("comps") if isinstance(comps_uw.get("comps"), list) else []
    )
    e = html.escape

    rows_html = ""
    if raw_comps:
        for idx, c in enumerate(raw_comps[:8], 1):
            c_addr = str(c.get("address") or c.get("street") or f"Comp {idx}").split(",")[0].strip()
            c_sold = _fmt_money(c.get("sold_price") or c.get("price"))
            c_date = _fmt_date(c.get("sold_date") or c.get("sale_date"))
            c_sqft = _safe_int(c.get("lot_sqft") or c.get("sqft"))
            c_acres = _safe_float(c.get("lot_acres") or c.get("acres"))
            if not c_acres and c_sqft:
                c_acres = c_sqft / 43560.0
            c_dist = _safe_float(c.get("distance_miles") or c.get("distance"))
            c_psf = _safe_float(c.get("price_per_sqft"))
            if not c_psf and c_sqft and _safe_float(c.get("sold_price") or c.get("price")):
                c_psf = float(_safe_float(c.get("sold_price") or c.get("price"))) / float(c_sqft)
            rows_html += (
                "<tr>"
                f"<td><strong>{e(c_addr)}</strong></td>"
                f"<td>{e(c_date)}</td>"
                f"<td style='text-align:right'>{f'{c_dist:.2f} mi' if c_dist is not None else '—'}</td>"
                f"<td style='text-align:right'>{f'{c_sqft:,} sf' if c_sqft else '—'}{f' ({c_acres:.2f} ac)' if c_acres else ''}</td>"
                f"<td style='text-align:right'><strong>{e(c_sold)}</strong></td>"
                f"<td style='text-align:right'>{f'${c_psf:,.2f}' if c_psf else '—'}</td>"
                "</tr>"
            )
    else:
        rows_html = (
            "<tr><td colspan='6' style='text-align:center;color:#64748b;padding:18px;'>"
            "Local infill lot pricing reflects current buildable vacant land activity and new-construction feasibility in the immediate area."
            "</td></tr>"
        )

    size_label = "—"
    if lot_sqft and lot_acres:
        size_label = f"{lot_sqft:,} sq ft ({lot_acres:.2f} ac)"
    elif lot_sqft:
        size_label = f"{lot_sqft:,} sq ft"
    elif lot_acres:
        size_label = f"{lot_acres:.2f} acres"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<style>
  @page {{ size: Letter; margin: 0; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; color: #0f172a; background: #fff; }}
  .page {{ width: 8.5in; min-height: 11in; padding: 0.55in 0.6in; position: relative; display: flex; flex-direction: column; }}
  .header {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 2px solid #0f172a; padding-bottom: 10px; margin-bottom: 18px; }}
  .brand {{ font-size: 22px; font-weight: 800; letter-spacing: -0.5px; color: #0f172a; }}
  .brand-accent {{ color: #0284c7; }}
  .header-meta {{ font-size: 11px; color: #475569; font-weight: 600; }}
  .subject-box {{ background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 10px; padding: 16px 18px; margin-bottom: 18px; }}
  .subject-title {{ font-size: 18px; font-weight: 800; margin: 0 0 4px 0; }}
  .subject-sub {{ font-size: 12px; color: #475569; margin: 0 0 12px 0; }}
  .metrics {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }}
  .metric {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px 12px; }}
  .metric-label {{ font-size: 10px; text-transform: uppercase; letter-spacing: 0.4px; color: #64748b; font-weight: 700; margin-bottom: 4px; }}
  .metric-val {{ font-size: 15px; font-weight: 800; color: #0f172a; }}
  .metric-val.accent {{ color: #0369a1; }}
  .section-title {{ font-size: 13px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.5px; color: #0f172a; margin: 6px 0 10px 0; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 11.5px; }}
  th {{ background: #0f172a; color: #fff; text-align: left; padding: 8px 10px; font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.3px; }}
  td {{ padding: 8px 10px; border-bottom: 1px solid #e2e8f0; }}
  .terms {{ margin-top: 18px; background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 10px; padding: 14px 16px; font-size: 11.5px; line-height: 1.55; }}
  .terms strong {{ color: #0369a1; }}
  .footnote {{ margin-top: 14px; font-size: 10px; color: #64748b; line-height: 1.45; }}
  .page-footer {{ margin-top: auto; padding-top: 12px; border-top: 1px solid #e2e8f0; display: flex; justify-content: space-between; font-size: 10px; color: #64748b; }}
</style>
</head>
<body>
  <div class="page">
    <div class="header">
      <div class="brand">407 <span class="brand-accent">Flips</span></div>
      <div class="header-meta">Vacant Land Comp Report · {e(date_str)}</div>
    </div>

    <div class="subject-box">
      <div class="subject-title">{e(street)}</div>
      <div class="subject-sub">{e(location_line)} · Zoning: {e(zoning)}</div>
      <div class="metrics">
        <div class="metric">
          <div class="metric-label">Cash Offer</div>
          <div class="metric-val accent">{e(_fmt_money(offer_val))}</div>
        </div>
        <div class="metric">
          <div class="metric-label">List Price</div>
          <div class="metric-val">{e(_fmt_money(list_val))}</div>
        </div>
        <div class="metric">
          <div class="metric-label">Lot Size</div>
          <div class="metric-val">{e(size_label)}</div>
        </div>
        <div class="metric">
          <div class="metric-label">Comps Reviewed</div>
          <div class="metric-val">{len(raw_comps)}</div>
        </div>
      </div>
    </div>

    <div class="section-title">Comparable Vacant Land Sales</div>
    <table>
      <thead>
        <tr>
          <th>Address</th>
          <th>Sold Date</th>
          <th style="text-align:right">Distance</th>
          <th style="text-align:right">Lot Size</th>
          <th style="text-align:right">Sold Price</th>
          <th style="text-align:right">$/SqFt</th>
        </tr>
      </thead>
      <tbody>
        {rows_html}
      </tbody>
    </table>

    <div class="terms">
      <strong>Proposed Cash Terms:</strong> {e(_fmt_money(offer_val))} cash as is · $2,500 EMD · 14 day inspection to verify building plans with the city · 30 days or sooner close · Buyer pays standard closing costs · Unrepresented buyer (listing agent keeps full commission) · Offer valid for 3 days.
    </div>

    <div class="footnote">
      Prepared for listing agent review. Comparable vacant land sales reflect recent nearby parcel activity; offer is subject to municipal buildability verification during the 14-day inspection period.
    </div>

    <div class="page-footer">
      <span>407 Flips · john@407flips.com · (407) 815-5043 · 407flips.com</span>
      <span>Page 1 of 1</span>
    </div>
  </div>
</body>
</html>"""


def generate_land_comp_report_pdf(
    lot: Dict[str, Any],
    overrides: Optional[Dict[str, Any]] = None,
    report_date: Optional[datetime.date] = None,
) -> bytes:
    """Generate the 1-page Vacant Land Comp Report PDF bytes for a Lana lot."""
    html_doc = render_land_comp_report_html(lot, overrides=overrides, report_date=report_date)
    return _render_html_to_pdf_bytes(html_doc)
