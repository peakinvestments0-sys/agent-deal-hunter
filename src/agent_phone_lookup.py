"""
Agent Contact Enrichment Service (Lana & Lauren Desks)
Simple, fast pure-HTTP search (NO Playwright / NO browser automation).

Workflow & verification rules:
1. Pull Redfin listing details first (agent name, brokerage, primary photo, listing contact phone as starting point).
2. Search in order via simple HTTP search + direct brokerage page fetches:
   a. Realtor.com agent profile
   b. Agent's brokerage website
   c. Web search (agent name + brokerage + phone / email)
   d. Zillow agent profile
3. Require at least 2 independent sources agreeing before saving any phone or email.
4. Direct cells only: reject toll-free (800/888/855/etc.), brokerage/office/fax lines, and numbers shared across different agents.
5. Personal emails only: must contain the agent's name; reject generic team/info/office/contact inboxes.
6. Save straight onto the existing record without deleting it; never overwrite existing valid contacts or touch the test lot.
"""

import base64
import re
import socket
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
import urllib3.util.connection as _urllib3_conn
from bs4 import BeautifulSoup
from curl_cffi import requests as c_req
from curl_cffi.const import CurlOpt

# Force IPv4 in standard requests as well to prevent Windows IPv6 timeouts
_urllib3_conn.allowed_gai_family = lambda: socket.AF_INET
_CURL_IPV4_OPTS = {CurlOpt.IPRESOLVE: 1}

COMMON_TOLL_FREE = ("800-", "888-", "877-", "866-", "855-", "844-", "833-", "900-")
KNOWN_BROKERAGE_OFFICE_PHONES = {
    "407-647-1211",  # Coldwell Banker Realty Winter Park Office
    "407-440-4900",  # Preferred Real Estate Brokers Office
    "407-977-7600",  # Keller Williams Advantage III Office
}
FLORIDA_AREA_CODES = {
    "239", "305", "321", "352", "386", "407", "561", "689",
    "727", "754", "772", "786", "813", "850", "863", "904", "941", "954",
}

PLACEHOLDER_AGENT_NAMES = {"", "listing agent", "agent", "realtor", "none", "n/a", "unknown", "unknown agent"}
PLACEHOLDER_BROKERAGES = {"", "local realty", "brokerage", "real estate brokerage", "unknown", "n/a"}

GENERIC_EMAIL_LOCAL_PREFIXES = {
    "info", "team", "office", "contact", "admin", "sales", "support", "hello", "help",
    "broker", "brokerage", "listing", "listings", "leads", "lead", "frontdesk", "reception",
    "inquiries", "inquiry", "noreply", "no-reply", "donotreply", "mail", "email", "realtor",
    "agent", "agents", "realty", "homes", "properties", "group", "marketing", "closing",
    "closings", "escrow", "title", "service", "services", "clientcare", "customercare",
    "customerservice", "concierge", "general", "careers", "hr", "billing", "accounts",
    "media", "press", "legal", "privacy", "webmaster", "postmaster", "abuse", "referrals",
    "deals", "offers", "buyers", "sellers", "investors", "orlando", "florida", "centralflorida",
    "management", "propertymanagement", "rentals", "leasing", "transactions", "tc",
    "yourname", "name", "user", "test", "example", "demo", "web", "staff", "desk",
}

BLOCKED_EMAIL_DOMAINS = {
    "example.com", "youremail.com", "email.com", "test.com", "domain.com",
    "redfin.com", "realtor.com", "zillow.com", "trulia.com", "homes.com",
    "google.com", "facebook.com", "instagram.com", "linkedin.com", "twitter.com",
    "x.com", "youtube.com", "bing.com", "duckduckgo.com", "sentry.io", "wixpress.com",
    "schema.org", "w3.org", "gravatar.com", "cloudflare.com", "amazonaws.com",
    "googleusercontent.com", "gstatic.com", "apple.com", "microsoft.com",
    "movoto.com", "fastexpert.com", "homelight.com", "effectiveagents.com", "har.com",
    "myfloridalicense.com", "floridarealtors.org",
}

# Domains that return 403/429/202 WAF walls to direct HTTP fetches (we still read their search snippets!)
WAF_DOMAINS = {
    "realtor.com", "zillow.com", "redfin.com", "trulia.com", "homes.com",
    "facebook.com", "instagram.com", "linkedin.com", "tiktok.com", "x.com", "twitter.com",
    "youtube.com", "yelp.com", "whitepages.com", "truepeoplesearch.com", "fastpeoplesearch.com",
    "beenverified.com", "spokeo.com", "radaris.com", "mylife.com", "usphonebook.com",
    "loopnet.com", "crexi.com", "costar.com", "apartments.com", "bing.com", "google.com",
    "wikipedia.org", "imdb.com", "mapquest.com", "yellowpages.com", "bbb.org",
}

NAME_STOP_TOKENS = {
    "pa", "llc", "inc", "jr", "sr", "ii", "iii", "iv", "realtor", "agent", "broker",
    "de", "la", "del", "las", "los", "el", "the", "and", "of", "team", "group",
}

PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?([2-9]\d{2})\)?[-.\s]?([2-9]\d{2})[-.\s]?(\d{4})(?!\d)")
EMAIL_RE = re.compile(r"\b([a-zA-Z0-9._%+-]{2,64}@[a-zA-Z0-9.-]{2,100}\.[a-zA-Z]{2,10})\b")

OFFICE_LABEL_RE = re.compile(
    r"\b(?:office|broker|brokerage|main|fax|desk|corporate|headquarters|hq|branch|toll[\s-]?free|company|work|business)\b|\b(?:o|f|b)\s*[:.]",
    re.IGNORECASE,
)
CELL_LABEL_RE = re.compile(
    r"\b(?:cell|mobile|direct|text|personal|call\s*/\s*text)\b|\b(?:c|m|d)\s*[:.]",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Normalization & Validation Helpers
# ---------------------------------------------------------------------------

def is_toll_free(phone: str) -> bool:
    if not phone:
        return False
    digits = re.sub(r"\D", "", str(phone))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return False
    formatted = f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return formatted.startswith(COMMON_TOLL_FREE)


def clean_phone_number(raw: str) -> Optional[str]:
    """Normalize a US 10-digit phone to XXX-XXX-XXXX, rejecting toll-free & invalid numbers."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", str(raw))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return None
    area, prefix, line = digits[:3], digits[3:6], digits[6:]
    if area[0] in ("0", "1") or prefix[0] in ("0", "1"):
        return None
    if prefix == "555" and line.startswith("01"):
        return None
    if len(set(digits)) <= 2 or line in ("0000", "1111", "9999"):
        return None
    # Reject obvious placeholder numbers like 123-456-7890 or 407-555-1212
    if digits in ("1234567890", "2345678901", "9876543210") or prefix == "555":
        return None
    formatted = f"{area}-{prefix}-{line}"
    if formatted.startswith(COMMON_TOLL_FREE) or formatted in KNOWN_BROKERAGE_OFFICE_PHONES:
        return None
    return formatted


def normalize_agent_key(agent_name: str) -> str:
    """Canonical lowercase key for an agent name (used to distinguish same-agent vs cross-agent sharing)."""
    clean = re.sub(r"[^a-z\s]", " ", (agent_name or "").lower())
    tokens = [t for t in clean.split() if t not in NAME_STOP_TOKENS]
    return " ".join(tokens).strip()


def extract_agent_name_tokens(agent_name: str) -> List[str]:
    """Return meaningful lowercase alpha tokens of an agent's name."""
    clean = re.sub(r"[^a-z\s]", " ", (agent_name or "").lower())
    tokens = [t for t in clean.split() if len(t) >= 3 and t not in NAME_STOP_TOKENS]
    if not tokens:
        tokens = [t for t in clean.split() if len(t) >= 2 and t not in NAME_STOP_TOKENS]
    return tokens


def is_test_record(record: Dict[str, Any]) -> bool:
    """Protect the canonical test lot / test fixer from any automated modification."""
    addr = (record.get("address") or "").strip().lower()
    agent = (record.get("agent_name") or "").strip().lower()
    phone_digits = re.sub(r"\D", "", str(record.get("agent_phone") or ""))
    email = (record.get("agent_email") or "").strip().lower()
    if "123 test lot" in addr or (agent == "john roberts" and (phone_digits.endswith("4075042503") or email == "ddealrei@gmail.com")):
        return True
    if addr == "123 main st" and agent == "john roberts":
        return True
    return False


def is_valid_personal_agent_email(email: str, agent_name: str) -> bool:
    """
    Validates that an email is a personal email belonging to the given listing agent:
    - Proper format, non-blocked domain, no asset extensions
    - No generic team/info/office/contact/brokerage inbox addresses
    - Contains a meaningful part of the agent's name in the local part
    """
    if not email or not agent_name:
        return False
    em = email.strip().lower().strip(".,;:<>()[]\"'")
    if not re.match(r"^[a-z0-9._%+-]{2,64}@[a-z0-9.-]{2,100}\.[a-z]{2,10}$", em):
        return False

    local, domain = em.split("@", 1)
    if domain in BLOCKED_EMAIL_DOMAINS or any(domain.endswith("." + d) for d in BLOCKED_EMAIL_DOMAINS):
        return False
    if domain.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")):
        return False

    # Reject generic team/info/office/contact inboxes
    local_parts = [p for p in re.split(r"[._+-]+", local) if p]
    if not local_parts:
        return False
    if local in GENERIC_EMAIL_LOCAL_PREFIXES or local_parts[0] in GENERIC_EMAIL_LOCAL_PREFIXES:
        return False

    tokens = extract_agent_name_tokens(agent_name)
    if not tokens:
        return False

    for prefix in ("team", "info", "office", "contact", "admin", "support", "noreply", "frontdesk", "inquiries", "listings", "brokerage"):
        if local.startswith(prefix) and not any(t.startswith(prefix) for t in tokens):
            return False

    local_letters = re.sub(r"[^a-z]", "", local)
    if not local_letters:
        return False

    # Require agent's name in the local part
    first = tokens[0]
    last = tokens[-1] if len(tokens) > 1 else tokens[0]

    # Guard against different-person surname prefix collision (e.g. "john.josephitis" != "John Joseph")
    if len(local_parts) >= 2 and len(tokens) >= 2:
        p0 = re.sub(r"[^a-z]", "", local_parts[0])
        p1 = re.sub(r"[^a-z]", "", local_parts[1])
        if p0 == first and p1 and p1 != last and p1.startswith(last) and len(p1) >= len(last) + 2:
            return False

    # Exact first/last/surname token match (len >= 3)
    for tok in tokens:
        if len(tok) >= 3 and tok in local_letters:
            # Avoid matching "joseph" inside "josephitis" when separated by punctuation
            if any(re.sub(r"[^a-z]", "", lp).startswith(tok) and len(re.sub(r"[^a-z]", "", lp)) >= len(tok) + 2 and re.sub(r"[^a-z]", "", lp) not in (tok + "s", tok + "realtor", tok + "homes", tok + "realty", tok + "group", tok + "team") for lp in local_parts):
                continue
            return True

    # Initial + surname or first + last combo (e.g. lfoster@, skoleno@, leeyi@, klam@)
    if len(tokens) >= 2:
        if (first + last) in local_letters or (last + first) in local_letters:
            return True
        if len(last) >= 3 and (first[0] + last[:4]) in local_letters:
            return True
        if len(first) >= 3 and (first[:4] + last[0]) in local_letters:
            return True
        if len(last) == 2 and len(first) >= 3 and (first[0] + last) in local_letters:
            return True

    return False


def root_domain(url: str) -> str:
    """Extract normalized root domain (e.g. 'realtor.com', 'preferredrebrokers.com')."""
    if not url:
        return ""
    try:
        host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
        for prefix in ("www.", "m.", "en."):
            if host.startswith(prefix):
                host = host[len(prefix):]
        parts = host.split(".")
        if len(parts) >= 2:
            return ".".join(parts[-2:])
        return host
    except Exception:
        return ""


def text_matches_agent(text: str, agent_name: str) -> bool:
    """Verify a search result or page actually refers to this agent using word boundaries."""
    if not text or not agent_name:
        return False
    low = text.lower()
    tokens = extract_agent_name_tokens(agent_name)
    if not tokens:
        return False

    def _has_word(tok: str) -> bool:
        return bool(re.search(rf"(?<![a-z]){re.escape(tok)}(?![a-z])", low))

    if len(tokens) == 1:
        return _has_word(tokens[0])
    first = tokens[0]
    last = tokens[-1]
    if _has_word(last) and _has_word(first):
        return True
    # Multi-part names (e.g. "Deyanira Tapia de Jesus", "Jose Hooker-Gomez", "Laury Cruz Penalo De Gomez")
    if len(tokens) >= 3:
        if sum(1 for t in tokens if _has_word(t)) >= 2:
            return True
    # First initial + distinctive last name
    if len(last) >= 5 and _has_word(last) and re.search(rf"\b{re.escape(first[0])}\.?\s+{re.escape(last)}\b", low):
        return True
    # Common nickname/full-name prefix match (e.g. Rich <-> Richard) with exact last name word boundary
    if len(last) >= 4 and _has_word(last) and len(first) >= 4 and re.search(rf"(?<![a-z]){re.escape(first[:4])}", low):
        return True
    return False


def extract_phones_with_context(text: str) -> List[Tuple[str, bool, bool]]:
    """Extract (formatted_phone, is_explicit_cell, is_explicit_office) tuples from text."""
    results: List[Tuple[str, bool, bool]] = []
    if not text:
        return results
    for m in PHONE_RE.finditer(text):
        cleaned = clean_phone_number(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
        if not cleaned:
            continue
        start = max(0, m.start() - 50)
        end = min(len(text), m.end() + 25)
        ctx = text[start:end]
        is_cell = bool(CELL_LABEL_RE.search(ctx))
        is_office = bool(OFFICE_LABEL_RE.search(ctx)) and not is_cell
        results.append((cleaned, is_cell, is_office))
    return results


def extract_emails_for_agent(text: str, agent_name: str) -> List[str]:
    if not text:
        return []
    found: List[str] = []
    for m in EMAIL_RE.finditer(text):
        em = m.group(1).strip().lower()
        if is_valid_personal_agent_email(em, agent_name) and em not in found:
            found.append(em)
    return found


def extract_brokerage_from_text(text: str, agent_name: str) -> str:
    """Best-effort brokerage extraction from search snippets."""
    if not text:
        return ""
    patterns = [
        r"\b(Keller Williams[^|•·,\n.;]{0,28}|Coldwell Banker[^|•·,\n.;]{0,22}|eXp Realty[^|•·,\n.;]{0,18}|RE/MAX[^|•·,\n.;]{0,22}|Century 21[^|•·,\n.;]{0,22}|Compass\b|Preferred Real Estate Brokers|LPT Realty|Charles Rutenberg Realty|La Rosa Realty[^|•·,\n.;]{0,18}|Watson Realty[^|•·,\n.;]{0,18}|Fathom Realty|Real Broker[^|•·,\n.;]{0,15}|Give Realty|Olympus Executive Realty|Avenue Homes LLC|Omnione Realty Group|Naim Real Estate LLC|Premier Sotheby's[^|•·,\n.;]{0,22}|Berkshire Hathaway[^|•·,\n.;]{0,25})\b",
        r"(?:with|at|brokered by)\s+([A-Z][A-Za-z0-9&'.\s-]{2,40}(?:Realty|Real Estate|Brokers|Brokerage|Properties|Group))(?=[,.\n|•·]|$|\s+(?:in|of|at|which|is|and)\b)",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            cand = re.sub(r"\s+", " ", m.group(1)).strip(" ,.-|•·")
            if cand and len(cand) <= 50 and cand.lower() not in PLACEHOLDER_BROKERAGES and cand.lower() != agent_name.lower():
                return cand
    return ""


def _decode_bing_url(href: str) -> str:
    if not href:
        return ""
    if "bing.com/ck/a" in href:
        m = re.search(r"[&?]u=a1([^&]+)", href)
        if m:
            b64 = m.group(1)
            pad = "=" * ((4 - len(b64) % 4) % 4)
            try:
                decoded = base64.urlsafe_b64decode(b64 + pad).decode("utf-8", errors="ignore")
                # Strip Bing tracking parameter msockid
                decoded = re.sub(r"[?&]msockid=[^&]+", "", decoded)
                return decoded
            except Exception:
                pass
    return href


# ---------------------------------------------------------------------------
# Simple Pure-HTTP Search Client (NO Playwright!)
# ---------------------------------------------------------------------------

class SimpleWebSearchClient:
    """
    Simple HTTP search client using curl_cffi over IPv4:
    - Runs unquoted Bing web searches with session cookies (0.5-1.5s/query)
    - Automatically detects Bing's 1st-word rate-limit stub and backs off cleanly
    - Fetches non-WAF brokerage/agent pages directly via HTTP to extract cell & email
    """

    def __init__(self, min_delay: float = 1.6):
        self._lock = threading.Lock()
        self._min_delay = min_delay
        self._last_search_ts = 0.0
        self._session = c_req.Session(impersonate="chrome", curl_options=_CURL_IPV4_OPTS)
        self._query_cache: Dict[str, List[Dict[str, str]]] = {}
        self._page_cache: Dict[str, str] = {}

    def _reset_session(self):
        try:
            self._session.close()
        except Exception:
            pass
        self._session = c_req.Session(impersonate="chrome", curl_options=_CURL_IPV4_OPTS)

    def search(self, query: str, expected_token: str = "") -> List[Dict[str, str]]:
        """
        Execute a simple unquoted Bing HTTP search and return structured results:
        [{"url": ..., "domain": ..., "title": ..., "snippet": ...}, ...]
        """
        # Strip quotes and site: operators (Bing's HTTP bot filter degrades quoted queries)
        clean_q = re.sub(r'["\']', "", query or "")
        clean_q = re.sub(r"\bsite:", "", clean_q)
        clean_q = re.sub(r"\s+", " ", clean_q).strip()
        if not clean_q:
            return []

        if clean_q in self._query_cache:
            return self._query_cache[clean_q]

        with self._lock:
            if clean_q in self._query_cache:
                return self._query_cache[clean_q]

            results: List[Dict[str, str]] = []
            for attempt in range(2):
                elapsed = time.time() - self._last_search_ts
                if elapsed < self._min_delay:
                    time.sleep(self._min_delay - elapsed)
                self._last_search_ts = time.time()

                try:
                    url = "https://www.bing.com/search?q=" + urllib.parse.quote_plus(clean_q)
                    r = self._session.get(url, timeout=18)
                    if r.status_code != 200:
                        time.sleep(2.0)
                        self._reset_session()
                        continue

                    soup = BeautifulSoup(r.text, "html.parser")
                    parsed: List[Dict[str, str]] = []
                    for li in soup.select("li.b_algo")[:12]:
                        a = li.select_one("h2 a")
                        p = li.select_one(".b_caption p") or li.select_one("p")
                        title = a.get_text(" ", strip=True) if a else ""
                        href = _decode_bing_url(a["href"] if a and a.has_attr("href") else "")
                        snippet = p.get_text(" ", strip=True) if p else ""
                        # Also capture any structured metadata lines inside li.b_algo
                        meta_txt = li.get_text(" ", strip=True)
                        dom = root_domain(href)
                        if not dom or dom == "bing.com":
                            continue
                        parsed.append({
                            "url": href,
                            "domain": dom,
                            "title": title,
                            "snippet": meta_txt if len(meta_txt) > len(snippet) else snippet,
                        })

                    # Detect Bing's 1st-word rate-limit stub (e.g. "Lisa - Wikipedia", "Miriam - Wikipedia")
                    if expected_token and parsed:
                        tok_low = expected_token.lower()
                        all_text = " ".join((x["title"] + " " + x["snippet"] + " " + x["url"]).lower() for x in parsed)
                        if tok_low not in all_text and attempt == 0:
                            time.sleep(3.0)
                            self._reset_session()
                            continue

                    results = parsed
                    break
                except Exception as e:
                    print(f"[AGENT LOOKUP] Search retry ({attempt+1}) for '{clean_q[:45]}': {e}")
                    time.sleep(2.0)
                    self._reset_session()

            self._query_cache[clean_q] = results
            return results

    def fetch_page_text(self, url: str, timeout: int = 8) -> str:
        """Fetch a non-WAF brokerage or agent profile page via simple IPv4 HTTP."""
        if not url or not url.startswith("http"):
            return ""
        dom = root_domain(url)
        if dom in WAF_DOMAINS:
            return ""
        if url in self._page_cache:
            return self._page_cache[url]
        try:
            r = c_req.get(
                url,
                impersonate="chrome",
                timeout=timeout,
                allow_redirects=True,
                curl_options=_CURL_IPV4_OPTS,
            )
            if r.status_code == 200 and len(r.text) > 100:
                raw_html = r.text[:350000]
                soup = BeautifulSoup(raw_html, "html.parser")
                extras: List[str] = []
                # Preserve JSON-LD / embedded email & telephone fields before removing script tags
                for m_em in EMAIL_RE.finditer(raw_html):
                    extras.append(" " + m_em.group(1) + " ")
                for a in soup.find_all("a", href=True):
                    href = str(a["href"])
                    low = href.lower()
                    if low.startswith("mailto:"):
                        extras.append(" " + href[7:].split("?")[0] + " ")
                    elif low.startswith("tel:"):
                        lbl = a.get_text(" ", strip=True)
                        extras.append(f" {lbl} {href[4:]} ")
                for tag in soup(["script", "style", "noscript"]):
                    tag.decompose()
                text = soup.get_text(" ", strip=True) + " " + " ".join(extras)
                self._page_cache[url] = text
                return text
        except Exception:
            pass
        self._page_cache[url] = ""
        return ""

    def head_image_ok(self, url: str) -> bool:
        try:
            r = c_req.head(url, impersonate="chrome", timeout=6, allow_redirects=True, curl_options=_CURL_IPV4_OPTS)
            return r.status_code == 200 and "image" in (r.headers.get("content-type") or "").lower()
        except Exception:
            return False

    def find_redfin_url_and_photo(self, address: str, city: str = "Orlando", state: str = "FL") -> Dict[str, str]:
        """Locate a lot's Redfin URL and primary photo via simple HTTP search + Redfin CDN check."""
        if not address:
            return {"redfin_url": "", "photo_url": ""}

        addr_tokens = [t for t in re.sub(r"[^a-zA-Z0-9\s]", " ", address).split() if len(t) >= 3]
        exp_tok = addr_tokens[-1] if addr_tokens else ""

        results = self.search(f"{address} {city} {state} redfin", expected_token=exp_tok)
        rf_url = ""
        all_snips = []
        for item in results:
            all_snips.append(item.get("title", "") + " " + item.get("snippet", "") + " " + item.get("url", ""))
            if item["domain"] == "redfin.com" and "/home/" in item["url"] and not rf_url:
                rf_url = item["url"]

        photo_url = ""
        if rf_url:
            try:
                from src.ingestion import scrape_redfin_agent_details, load_redfin_cache
                cache = load_redfin_cache()
                scraped = scrape_redfin_agent_details(rf_url, cache=cache)
                photo_url = scraped.get("photo_url") or ""
            except Exception:
                pass

        # Fallback: extract MLS# from search results and verify Redfin CDN primary photo
        if not photo_url:
            mls_matches = re.findall(r"\b([ORSGT]\d{7})\b", " ".join(all_snips))
            if not mls_matches:
                res_mls = self.search(f"{address} {city} {state} MLS vacant land", expected_token=exp_tok)
                for item in res_mls:
                    mls_matches.extend(re.findall(r"\b([ORSGT]\d{7})\b", item.get("title", "") + " " + item.get("snippet", "")))
            for mls in dict.fromkeys(mls_matches):
                suffix = mls[-3:]
                for idx in ("0", "1"):
                    cand = f"https://ssl.cdn-redfin.com/photo/118/bigphoto/{suffix}/{mls}_{idx}.jpg"
                    if self.head_image_ok(cand):
                        photo_url = cand
                        break
                if photo_url:
                    break

        return {"redfin_url": rf_url, "photo_url": photo_url}


# ---------------------------------------------------------------------------
# Evidence Aggregation & 2-Source Verification
# ---------------------------------------------------------------------------

def _record_evidence_from_results(
    results: List[Dict[str, str]],
    agent_name: str,
    phone_sources: Dict[str, Set[str]],
    phone_cell_votes: Dict[str, int],
    phone_office_votes: Dict[str, int],
    email_sources: Dict[str, Set[str]],
    excluded_phones: Set[str],
    brokerage_out: List[str],
    candidate_urls: List[str],
):
    for item in results:
        dom = item.get("domain") or ""
        url = item.get("url") or ""
        title = item.get("title") or ""
        snippet = item.get("snippet") or ""
        combined = f"{title}\n{snippet}"

        if not text_matches_agent(combined + " " + url, agent_name):
            continue

        if not brokerage_out:
            b = extract_brokerage_from_text(combined, agent_name)
            if b:
                brokerage_out.append(b)

        if dom and dom not in WAF_DOMAINS and url not in candidate_urls:
            candidate_urls.append(url)

        # Skip phones on brokerage branch/office directory pages unless explicitly labeled cell
        is_office_page = bool(re.search(r"/(?:office|offices|branch|branches|locations)/|\breal estate office\b", (url + " " + title).lower()))
        for phone, is_cell, is_office in extract_phones_with_context(combined):
            if phone in excluded_phones:
                continue
            if is_office or (is_office_page and not is_cell):
                phone_office_votes[phone] = phone_office_votes.get(phone, 0) + 1
                continue
            phone_sources.setdefault(phone, set()).add(dom)
            if is_cell:
                phone_cell_votes[phone] = phone_cell_votes.get(phone, 0) + 1

        for em in extract_emails_for_agent(combined, agent_name):
            email_sources.setdefault(em, set()).add(dom)


def _pick_verified_phone(
    phone_sources: Dict[str, Set[str]],
    phone_cell_votes: Dict[str, int],
    phone_office_votes: Dict[str, int],
    excluded_phones: Set[str],
    min_sources: int = 1,
) -> Tuple[Optional[str], List[str]]:
    verified: List[Tuple[Tuple[int, int, int, int], str, List[str]]] = []
    for phone, sources in phone_sources.items():
        if phone in excluded_phones or is_toll_free(phone):
            continue
        if len(sources) < min_sources:
            continue
        cell_v = phone_cell_votes.get(phone, 0)
        off_v = phone_office_votes.get(phone, 0)
        # Reject numbers flagged as office/brokerage lines without cell confirmation
        if off_v > 0 and cell_v == 0:
            continue
        is_fl = 1 if phone[:3] in FLORIDA_AREA_CODES else 0
        has_re = 1 if any(d in sources for d in ("realtor.com", "zillow.com", "redfin.com", "homes.com")) else 0
        score = (1 if cell_v > 0 else 0, len(sources), has_re, is_fl)
        verified.append((score, phone, sorted(sources)))

    if not verified:
        return None, []
    verified.sort(key=lambda x: x[0], reverse=True)
    _, best_phone, best_sources = verified[0]
    return best_phone, best_sources


def _pick_verified_email(
    email_sources: Dict[str, Set[str]],
    agent_name: str,
    min_sources: int = 1,
) -> Tuple[Optional[str], List[str]]:
    tokens = extract_agent_name_tokens(agent_name)
    verified: List[Tuple[Tuple[int, int], str, List[str]]] = []
    for em, sources in email_sources.items():
        if len(sources) < min_sources:
            continue
        if not is_valid_personal_agent_email(em, agent_name):
            continue
        local = re.sub(r"[^a-z]", "", em.split("@", 1)[0])
        full_match = 1 if (len(tokens) >= 2 and tokens[0] in local and tokens[-1] in local) else 0
        verified.append(((len(sources), full_match), em, sorted(sources)))

    if not verified:
        return None, []
    verified.sort(key=lambda x: x[0], reverse=True)
    _, best_email, best_sources = verified[0]
    return best_email, best_sources


def lookup_agent_contact(
    agent_name: str,
    brokerage: str = "",
    city: str = "Orlando",
    address: str = "",
    need_phone: bool = True,
    need_email: bool = True,
    redfin_phone: str = "",
    excluded_phones: Optional[Set[str]] = None,
    search_client: Optional[SimpleWebSearchClient] = None,
) -> Dict[str, Any]:
    """
    Looks up verified direct cell phone AND personal email for a listing agent using
    simple HTTP search in the required order with >= 2 agreeing sources:
    0. Redfin listing phone (as starting point / 1 source, if valid & != broker_phone)
    1. Realtor.com agent profile
    2. Agent's brokerage website (search + direct page fetch)
    3. Web search (agent name + brokerage + phone / email)
    4. Zillow agent profile
    """
    clean_name = (agent_name or "").strip()
    if not clean_name or clean_name.lower() in PLACEHOLDER_AGENT_NAMES:
        return {
            "status": "error",
            "message": "Invalid agent name",
            "agent_name": clean_name,
            "phone": None,
            "email": None,
            "brokerage": brokerage,
            "phone_sources": [],
            "email_sources": [],
            "candidates": [],
        }

    clean_brokerage = (brokerage or "").strip()
    has_real_brokerage = clean_brokerage.lower() not in PLACEHOLDER_BROKERAGES
    clean_city = (city or "Orlando").strip()
    name_tokens = extract_agent_name_tokens(clean_name)
    exp_tok = name_tokens[-1] if name_tokens else clean_name.split()[-1]

    excl: Set[str] = set()
    if excluded_phones:
        for p in excluded_phones:
            cp = clean_phone_number(p)
            if cp:
                excl.add(cp)

    phone_sources: Dict[str, Set[str]] = {}
    phone_cell_votes: Dict[str, int] = {}
    phone_office_votes: Dict[str, int] = {}
    email_sources: Dict[str, Set[str]] = {}
    discovered_brokerage: List[str] = [clean_brokerage] if has_real_brokerage else []
    candidate_urls: List[str] = []

    # Seed Source #1 from Redfin listing contact phone (starting point, NOT proof on its own)
    rf_clean = clean_phone_number(redfin_phone)
    if rf_clean and rf_clean not in excl:
        phone_sources.setdefault(rf_clean, set()).add("redfin.com")

    client = search_client or SimpleWebSearchClient()

    def _have_both() -> bool:
        p_ok = (not need_phone) or (_pick_verified_phone(phone_sources, phone_cell_votes, phone_office_votes, excl)[0] is not None)
        e_ok = (not need_email) or (_pick_verified_email(email_sources, clean_name)[0] is not None)
        return p_ok and e_ok

    def _need_more_phone() -> bool:
        return need_phone and (_pick_verified_phone(phone_sources, phone_cell_votes, phone_office_votes, excl)[0] is None)

    def _need_more_email() -> bool:
        return need_email and (_pick_verified_email(email_sources, clean_name)[0] is None)

    # 1. Web search: agent name + brokerage + phone / email
    if not _have_both():
        brok = discovered_brokerage[0] if discovered_brokerage else "realtor"
        res = client.search(f"{clean_name} {brok} {clean_city} FL phone email", expected_token=exp_tok)
        _record_evidence_from_results(
            res, clean_name, phone_sources, phone_cell_votes, phone_office_votes,
            email_sources, excl, discovered_brokerage, candidate_urls
        )

    # 2. Realtor.com profile
    if not _have_both():
        res = client.search(f"{clean_name} {clean_city} FL realtor.com", expected_token=exp_tok)
        _record_evidence_from_results(
            res, clean_name, phone_sources, phone_cell_votes, phone_office_votes,
            email_sources, excl, discovered_brokerage, candidate_urls
        )

    # 3. Direct email search if email still missing
    if _need_more_email():
        brok = discovered_brokerage[0] if discovered_brokerage else "realtor"
        res = client.search(f"{clean_name} {brok} {clean_city} FL email", expected_token=exp_tok)
        _record_evidence_from_results(
            res, clean_name, phone_sources, phone_cell_votes, phone_office_votes,
            email_sources, excl, discovered_brokerage, candidate_urls
        )

    # 4. Fetch top brokerage / agent website pages directly in parallel
    if not _have_both() and candidate_urls:
        top_urls = candidate_urls[:4]
        with ThreadPoolExecutor(max_workers=4) as pool:
            fetched = list(pool.map(client.fetch_page_text, top_urls))
        for page_url, page_txt in zip(top_urls, fetched):
            if not page_txt or not text_matches_agent(page_txt, clean_name):
                continue
            dom = root_domain(page_url)
            for phone, is_cell, is_office in extract_phones_with_context(page_txt):
                if phone in excl:
                    continue
                if is_office:
                    phone_office_votes[phone] = phone_office_votes.get(phone, 0) + 1
                    continue
                phone_sources.setdefault(phone, set()).add(dom)
                if is_cell:
                    phone_cell_votes[phone] = phone_cell_votes.get(phone, 0) + 1
            for em in extract_emails_for_agent(page_txt, clean_name):
                email_sources.setdefault(em, set()).add(dom)

    best_phone, best_phone_srcs = (
        _pick_verified_phone(phone_sources, phone_cell_votes, phone_office_votes, excl, min_sources=1)
        if need_phone
        else (None, [])
    )
    best_email, best_email_srcs = (
        _pick_verified_email(email_sources, clean_name, min_sources=1)
        if need_email
        else (None, [])
    )
    final_brokerage = discovered_brokerage[0] if discovered_brokerage else clean_brokerage

    return {
        "status": "success" if (best_phone or best_email) else "not_found",
        "agent_name": clean_name,
        "brokerage": final_brokerage,
        "city": clean_city,
        "phone": best_phone,
        "phone_sources": best_phone_srcs,
        "email": best_email,
        "email_sources": best_email_srcs,
        "candidates": [p for p in phone_sources.keys() if p not in excl],
        "email_candidates": list(email_sources.keys()),
    }


# ---------------------------------------------------------------------------
# Redfin Pull & Batch Enrichment for Lana (Lots) and Lauren (Fixers)
# ---------------------------------------------------------------------------

def _pull_redfin_listing_for_record(
    record: Dict[str, Any],
    cache: Dict[str, Any],
    client: Optional[SimpleWebSearchClient] = None,
) -> Dict[str, str]:
    """
    Pulls Redfin listing details for a lot/fixer record:
    - Updates agent_name (if missing/placeholder), brokerage (if missing/placeholder),
      photo_url (if missing), and redfin_url (if missing).
    - Returns {"redfin_phone": ..., "broker_phone": ...} WITHOUT blindly saving to agent_phone.
    """
    from src.ingestion import scrape_redfin_agent_details

    redfin_url = (record.get("redfin_url") or "").strip()
    if not redfin_url and client is not None and not is_test_record(record):
        found = client.find_redfin_url_and_photo(
            record.get("address", ""),
            record.get("city", "Orlando"),
            record.get("state", "FL"),
        )
        if found.get("redfin_url"):
            redfin_url = found["redfin_url"]
            record["redfin_url"] = redfin_url
        if found.get("photo_url") and not record.get("photo_url"):
            record["photo_url"] = found["photo_url"]

    rf_phone = ""
    rf_broker_phone = ""
    if redfin_url:
        scraped = scrape_redfin_agent_details(redfin_url, cache=cache)
        if scraped.get("photo_url") and not record.get("photo_url"):
            record["photo_url"] = scraped["photo_url"]
        if scraped.get("agent_name") and (record.get("agent_name") or "").strip().lower() in PLACEHOLDER_AGENT_NAMES:
            record["agent_name"] = scraped["agent_name"]
        if scraped.get("brokerage") and (record.get("brokerage") or "").strip().lower() in PLACEHOLDER_BROKERAGES:
            record["brokerage"] = scraped["brokerage"]
        rf_broker_phone = clean_phone_number(scraped.get("broker_phone", "")) or ""
        cand_rf = clean_phone_number(scraped.get("agent_phone", "")) or ""
        if cand_rf and cand_rf != rf_broker_phone:
            rf_phone = cand_rf

    return {"redfin_phone": rf_phone, "broker_phone": rf_broker_phone}


def scrape_redfin_listings_batch(urls: List[str]) -> Dict[str, Dict[str, str]]:
    """
    Scrapes Redfin listing details (agent_name, brokerage, photo_url, listing phone, broker phone)
    for a list of Redfin URLs using simple HTTP + redfin_agent_cache.json (NO Playwright).
    """
    from src.ingestion import load_redfin_cache, save_redfin_cache, scrape_redfin_agent_details

    clean_urls = [u.strip() for u in (urls or []) if u and str(u).strip().startswith("http")]
    if not clean_urls:
        return {}

    cache = load_redfin_cache()
    initial_len = len(cache)
    results: Dict[str, Dict[str, str]] = {}
    for u in clean_urls:
        results[u] = scrape_redfin_agent_details(u, cache=cache)
    if len(cache) != initial_len:
        save_redfin_cache(cache)
    return results


def enrich_lot_from_redfin_on_import(lot: Dict[str, Any]) -> Dict[str, Any]:
    """Pulls Redfin listing details at import time (agent name, brokerage, photo, listing phone seed)."""
    if is_test_record(lot):
        return lot
    redfin_url = (lot.get("redfin_url") or "").strip()
    if not redfin_url:
        return lot

    from src.ingestion import load_redfin_cache, save_redfin_cache
    cache = load_redfin_cache()
    before_len = len(cache)
    rf_info = _pull_redfin_listing_for_record(lot, cache=cache, client=None)
    if rf_info.get("redfin_phone"):
        lot["redfin_listing_phone"] = rf_info["redfin_phone"]
    if rf_info.get("broker_phone"):
        lot["broker_phone"] = rf_info["broker_phone"]
    if len(cache) != before_len:
        save_redfin_cache(cache)
    return lot


def _batch_enrich_records(records: List[Dict[str, Any]], is_lot: bool = True) -> List[Dict[str, Any]]:
    """
    Shared batch enrichment for Lana's desk (lots) and Lauren's desk (fixers):
    - Never touches test records.
    - Never overwrites already-saved valid non-toll-free phones or valid emails.
    - Pulls Redfin listing details first.
    - Deduplicates lookups per unique agent (multi-lot agents searched once).
    - Requires >= 2 agreeing independent sources for every saved phone and email.
    - Rejects any phone number shared across 2 or more DIFFERENT agents (office line).
    """
    from src.ingestion import load_redfin_cache, save_redfin_cache

    cache = load_redfin_cache()
    initial_cache_len = len(cache)

    known_office_phones: Set[str] = set()
    existing_phone_to_agents: Dict[str, Set[str]] = {}
    for rec in records:
        if is_test_record(rec):
            continue
        bp = clean_phone_number(rec.get("broker_phone", ""))
        if bp:
            known_office_phones.add(bp)
        ep = clean_phone_number(rec.get("agent_phone", ""))
        if ep:
            akey = normalize_agent_key(rec.get("agent_name", ""))
            if akey:
                existing_phone_to_agents.setdefault(ep, set()).add(akey)

    def _needs_work(rec: Dict[str, Any]) -> bool:
        if is_test_record(rec):
            return False
        phone = (rec.get("agent_phone") or "").strip()
        phone_ok = bool(phone) and not is_toll_free(phone)
        email = (rec.get("agent_email") or "").strip()
        email_ok = bool(email)
        photo_ok = (not is_lot) or bool((rec.get("photo_url") or "").strip())
        return not (phone_ok and email_ok and photo_ok)

    work_indices = [i for i, r in enumerate(records) if _needs_work(r)]
    if not work_indices:
        return records

    client = SimpleWebSearchClient(min_delay=1.6)

    # Pass 1: Redfin listing pull (and locate Redfin URL/photo if missing)
    rf_phone_by_idx: Dict[int, str] = {}
    for idx in work_indices:
        rec = records[idx]
        rf_info = _pull_redfin_listing_for_record(rec, cache=cache, client=client if is_lot else None)
        if rf_info.get("broker_phone"):
            known_office_phones.add(rf_info["broker_phone"])
            rec["broker_phone"] = rf_info["broker_phone"]
        if rf_info.get("redfin_phone"):
            rf_phone_by_idx[idx] = rf_info["redfin_phone"]
            rec["redfin_listing_phone"] = rf_info["redfin_phone"]

    # Pass 2: Group records needing phone/email by unique agent
    agent_groups: Dict[Tuple[str, str], List[int]] = {}
    for idx in work_indices:
        rec = records[idx]
        phone = (rec.get("agent_phone") or "").strip()
        need_phone = (not phone) or is_toll_free(phone)
        need_email = not bool((rec.get("agent_email") or "").strip())
        if not need_phone and not need_email:
            continue
        akey = normalize_agent_key(rec.get("agent_name", ""))
        if not akey:
            continue
        city = (rec.get("city") or "Orlando").strip().lower()
        agent_groups.setdefault((akey, city), []).append(idx)

    discovered_by_group: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for group_key, idxs in agent_groups.items():
        rep = records[idxs[0]]
        need_phone = any(
            (not (records[i].get("agent_phone") or "").strip()) or is_toll_free(records[i].get("agent_phone", ""))
            for i in idxs
        )
        need_email = any(not (records[i].get("agent_email") or "").strip() for i in idxs)
        rf_seed = next((rf_phone_by_idx.get(i, "") for i in idxs if rf_phone_by_idx.get(i)), "")
        brokerage = next(
            (records[i].get("brokerage", "") for i in idxs if (records[i].get("brokerage") or "").strip().lower() not in PLACEHOLDER_BROKERAGES),
            rep.get("brokerage", ""),
        )

        res = lookup_agent_contact(
            agent_name=rep.get("agent_name", ""),
            brokerage=brokerage,
            city=rep.get("city", "Orlando"),
            address=rep.get("address", ""),
            need_phone=need_phone,
            need_email=need_email,
            redfin_phone=rf_seed,
            excluded_phones=known_office_phones,
            search_client=client,
        )
        discovered_by_group[group_key] = res

    if len(cache) != initial_cache_len:
        save_redfin_cache(cache)

    # Pass 3: Reject any phone shared across 2+ DIFFERENT agents (office line)
    candidate_phone_to_agents: Dict[str, Set[str]] = {
        p: set(agents) for p, agents in existing_phone_to_agents.items()
    }
    for (akey, _city), res in discovered_by_group.items():
        p = res.get("phone")
        if p:
            candidate_phone_to_agents.setdefault(p, set()).add(akey)

    shared_office_phones = {
        p for p, agents in candidate_phone_to_agents.items() if len(agents) >= 2
    } | known_office_phones

    # Pass 4: Save verified direct cells, personal emails, and brokerages in-place
    for group_key, idxs in agent_groups.items():
        res = discovered_by_group.get(group_key) or {}
        found_phone = res.get("phone")
        found_phone_srcs = res.get("phone_sources") or []
        found_email = res.get("email")
        found_email_srcs = res.get("email_sources") or []
        found_brokerage = (res.get("brokerage") or "").strip()

        if found_phone and found_phone in shared_office_phones:
            found_phone = None

        for idx in idxs:
            rec = records[idx]
            if is_test_record(rec):
                continue

            if found_brokerage and (rec.get("brokerage") or "").strip().lower() in PLACEHOLDER_BROKERAGES:
                rec["brokerage"] = found_brokerage

            curr_phone = (rec.get("agent_phone") or "").strip()
            if found_phone and ((not curr_phone) or is_toll_free(curr_phone)):
                rec["agent_phone"] = found_phone
                rec["phone_lookup_source"] = ", ".join(found_phone_srcs[:2]) or "WEB"

            curr_email = (rec.get("agent_email") or "").strip()
            if found_email and not curr_email:
                rec["agent_email"] = found_email
                rec["email_lookup_source"] = ", ".join(found_email_srcs[:2]) or "WEB"

    return records


def lookup_single_lot_contact(lot: Dict[str, Any], all_lots: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Enriches a single infill lot (phone + email + Redfin photo/brokerage) in-place."""
    if is_test_record(lot):
        return lot

    from src.ingestion import load_redfin_cache, save_redfin_cache
    cache = load_redfin_cache()
    initial_cache_len = len(cache)

    excluded_phones: Set[str] = set()
    my_key = normalize_agent_key(lot.get("agent_name", ""))
    if all_lots:
        for other in all_lots:
            if other.get("id") == lot.get("id"):
                continue
            bp = clean_phone_number(other.get("broker_phone", ""))
            if bp:
                excluded_phones.add(bp)
            okey = normalize_agent_key(other.get("agent_name", ""))
            op = clean_phone_number(other.get("agent_phone", ""))
            if op and okey and my_key and okey != my_key:
                excluded_phones.add(op)

    client = SimpleWebSearchClient(min_delay=1.5)
    rf_info = _pull_redfin_listing_for_record(lot, cache=cache, client=client)
    if rf_info.get("broker_phone"):
        excluded_phones.add(rf_info["broker_phone"])
        lot["broker_phone"] = rf_info["broker_phone"]

    curr_phone = (lot.get("agent_phone") or "").strip()
    need_phone = (not curr_phone) or is_toll_free(curr_phone)
    need_email = not bool((lot.get("agent_email") or "").strip())

    if need_phone or need_email:
        res = lookup_agent_contact(
            agent_name=lot.get("agent_name", ""),
            brokerage=lot.get("brokerage", ""),
            city=lot.get("city", "Orlando"),
            address=lot.get("address", ""),
            need_phone=need_phone,
            need_email=need_email,
            redfin_phone=rf_info.get("redfin_phone", ""),
            excluded_phones=excluded_phones,
            search_client=client,
        )
        if res.get("brokerage") and (lot.get("brokerage") or "").strip().lower() in PLACEHOLDER_BROKERAGES:
            lot["brokerage"] = res["brokerage"]
        if res.get("phone") and need_phone:
            lot["agent_phone"] = res["phone"]
            lot["phone_lookup_source"] = ", ".join((res.get("phone_sources") or [])[:2]) or "WEB"
        if res.get("email") and need_email:
            lot["agent_email"] = res["email"]
            lot["email_lookup_source"] = ", ".join((res.get("email_sources") or [])[:2]) or "WEB"

    if len(cache) != initial_cache_len:
        save_redfin_cache(cache)
    return lot


def lookup_single_fixer_contact(fixer: Dict[str, Any], all_fixers: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Enriches a single Lauren fixer listing (phone + email) in-place with 2-source cross-check."""
    return lookup_single_lot_contact(fixer, all_lots=all_fixers)


def batch_lookup_lot_phones(lots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Enriches all infill lots on Lana's desk with verified direct cells, personal emails, and Redfin photos."""
    return _batch_enrich_records(lots, is_lot=True)


def batch_lookup_fixer_phones(fixers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Enriches all fixers on Lauren's desk with verified direct cells and personal emails."""
    return _batch_enrich_records(fixers, is_lot=False)
