import os
import re
import json
import time
import random
import requests
from requests.auth import HTTPBasicAuth
from typing import Dict, Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
SMS_SETTINGS_FILE = os.path.join(DATA_DIR, "sms_settings.json")

SUFFIX_REGEX = re.compile(
    r'\b(?:street|st|avenue|ave|boulevard|blvd|road|rd|drive|dr|lane|ln|court|ct|terrace|terr|ter|way|circle|cir|place|pl|parkway|pkwy|highway|hwy|trail|trl|loop|run|path|cove|cv|crossing|xing|pass|trace|trce|alley|aly|bend|bnd)\.?\b',
    re.IGNORECASE
)
DIR_REGEX = re.compile(r'\b(?:n|s|e|w|north|south|east|west|ne|nw|se|sw)\.?\b', re.IGNORECASE)
UNIT_REGEX = re.compile(r'\b(?:apt|ste|suite|unit|#)\s*[\w-]+\b', re.IGNORECASE)

def clean_address_for_sms(addr: str) -> str:
    """
    Cleans physical address for cellular SMS to prevent smartphone OS linkification/underlining.
    Strips postal suffixes (Blvd, St, Ave, Way, Terr, etc.) leaving natural street reference like '123 Sandbox'.
    """
    if not addr or addr in ["the property", "your property", "the listing", "your listing"]:
        return addr or "the listing"
    first_part = addr.split(",")[0].strip()
    clean = UNIT_REGEX.sub("", first_part).strip()
    parts = clean.split()
    if len(parts) > 2 and DIR_REGEX.match(parts[-1]):
        parts = parts[:-1]
    if len(parts) > 1 and SUFFIX_REGEX.match(parts[-1]):
        parts = parts[:-1]
    res = " ".join(parts).strip()
    if res.isupper():
        res = res.title()
    return res or first_part


STREET_SUFFIX_PATTERN = re.compile(
    r'\b(\d+\s+[A-Za-z0-9\s]+?)\s+(?:street|st|avenue|ave|boulevard|blvd|road|rd|drive|dr|lane|ln|court|ct|terrace|terr|ter|way|circle|cir|place|pl|parkway|pkwy|highway|hwy|trail|trl|loop|run|path|cove|cv)\b(?:\s+(?:n|s|e|w|north|south|east|west|ne|nw|se|sw)\b)?(\.?)',
    re.IGNORECASE
)

def strip_hyphens_for_sms(text: str) -> str:
    """
    Zero hyphens and zero underlines rule for cellular SMS.
    1. Zero underlines: Strips HTML tags, Markdown underscores/backticks, and street suffixes that trigger smartphone linkification/underlines.
    2. Zero hyphens: Strips em-dashes, en-dashes, conversational hyphens, and word hyphens ('as is', 'off market', '21 day', '5 minute', etc.).
    """
    if not text:
        return ""

    # 1. Strip HTML tags like <u>, <p>, <span>
    text = re.sub(r'<[^>]+>', '', text)

    # 2. Strip Markdown formatting that could cause underlines or italics (_word_, *word*, `code`)
    text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
    text = text.replace('_', ' ').replace('*', '').replace('`', '').replace('~', '')

    # 3. Strip ellipses (... or …) so SMS stays crisp and human
    text = text.replace('…', ' ')
    text = re.sub(r'\.{2,}', '.', text)

    # 4. Convert specific common hyphenated phrases to natural text (MUST BE BEFORE standalone dash replacement)
    text = re.sub(r'\bas-is\b', 'as is', text, flags=re.IGNORECASE)
    text = re.sub(r'\boff-market\b', 'off market', text, flags=re.IGNORECASE)
    text = re.sub(r'\ball-cash\b', 'cash', text, flags=re.IGNORECASE)
    text = re.sub(r'\bclean-out(s?)\b', r'cleanout\1', text, flags=re.IGNORECASE)
    text = re.sub(r'\bfixer-upper\b', 'fixer upper', text, flags=re.IGNORECASE)
    text = re.sub(r'\bmove-in-ready\b', 'move in ready', text, flags=re.IGNORECASE)
    text = re.sub(r'\bpre-MLS\b', 'pre MLS', text, flags=re.IGNORECASE)

    # Phone numbers with hyphens: '(407) 815-5043' -> '(407) 815 5043', '407-815-5043' -> '407 815 5043'
    text = re.sub(r'(\d{3})-(\d{3})-(\d{4})', r'\1 \2 \3', text)
    text = re.sub(r'(\d{3})-(\d{4})', r'\1 \2', text)

    # Number ranges: '2-3 fixers' -> '2 to 3 fixers'
    text = re.sub(r'(\d+)\s*-\s*(\d+)', r'\1 to \2', text)

    # Hyphenated word-word: '21-day' -> '21 day', '5-minute' -> '5 minute', etc.
    text = re.sub(r'(\w+)-(\w+)', r'\1 \2', text)

    # Em/en dashes and dashes surrounded by spaces: convert to natural commas
    text = text.replace('—', ', ').replace('–', ', ').replace('―', ', ').replace('‒', ' ').replace('−', ' ')
    text = re.sub(r'\s+-\s+', ', ', text)

    # Any remaining hyphens or dashes anywhere in text: convert to space
    text = re.sub(r'[-–—]+', ' ', text)

    # Clean up commas and whitespace (preserve commas inside numbers like $260,000)
    text = re.sub(r'\s+,', ',', text)
    text = re.sub(r',(?!\d|\s)', ', ', text)
    text = re.sub(r'(?:,\s*){2,}', ', ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

sanitize_sms_no_underlines_no_hyphens = strip_hyphens_for_sms


def split_sms_bubbles(message: str) -> list:
    """Split a compound SMS on '|||' into clean, hyphen-free human bubbles."""
    if not message:
        return []
    raw_parts = str(message).split("|||")
    bubbles = []
    for part in raw_parts:
        cleaned = strip_hyphens_for_sms(part)
        if cleaned:
            bubbles.append(cleaned)
    return bubbles

def load_sms_settings() -> Dict[str, Any]:
    defaults = {
        "mode": "cloud",
        "base_url": "https://api.sms-gate.app/3rdparty/v1",
        "username": "",
        "password": "",
        "device_id": "",
        "sim_number": 1,
        "default_template": "Hey {Agent_FirstName}, its Brooke with 407Flips. Was reaching out about any fixer uppers you might have. Got anything coming up?"
    }
    if os.path.exists(SMS_SETTINGS_FILE):
        try:
            with open(SMS_SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                defaults.update(data)
        except Exception:
            pass
    return defaults

def save_sms_settings(settings: Dict[str, Any]):
    with open(SMS_SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)

def clean_phone_e164(phone: str) -> str:
    digits = "".join(filter(str.isdigit, str(phone)))
    if len(digits) == 10:
        return f"+1{digits}"
    elif len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    elif str(phone).startswith("+"):
        return str(phone).strip()
    return f"+1{digits}" if digits else ""

def send_sms(phone: str, message: str, agent_id: str = "", metadata: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    Dispatches SMS through Android SMS Gateway (local Wi Fi IP or cloud relay).
    Guarantees strict zero hyphens rule for cellular SMS.
    """
    settings = load_sms_settings()
    mode = settings.get("mode", "local")
    base_url = settings.get("base_url", "http://192.168.1.100:8080").rstrip("/")
    username = settings.get("username", "admin")
    password = settings.get("password", "")
    sim_number = int(settings.get("sim_number", 1))

    from src.storage import is_globally_opted_out
    if is_globally_opted_out(phone):
        return {
            "status": "suppressed",
            "message": "Recipient phone is globally suppressed across Brooke & Lauren desks due to STOP / opt-out."
        }

    phone_e164 = clean_phone_e164(phone)
    if not phone_e164:
        return {"status": "error", "message": "Invalid recipient phone number."}

    bubbles = split_sms_bubbles(message)
    if not bubbles:
        return {"status": "error", "message": "Empty SMS message."}

    target_url = "https://api.sms-gate.app/3rdparty/v1/messages" if mode == "cloud" else f"{base_url}/3rdparty/v1/messages"
    headers = {"Content-Type": "application/json"}
    auth = HTTPBasicAuth(username, password) if username or password else None

    try:
        from src.storage import data_manager
        last_resp_data = None
        for idx, bubble_text in enumerate(bubbles):
            if idx > 0:
                time.sleep(random.uniform(6.0, 8.0))

            payload = {
                "textMessage": {
                    "text": bubble_text
                },
                "phoneNumbers": [phone_e164],
                "simNumber": sim_number,
                "priority": 100
            }

            resp = requests.post(target_url, json=payload, headers=headers, auth=auth, timeout=12)
            resp_data = resp.json() if resp.status_code in [200, 201, 202] else {"text": resp.text}
            last_resp_data = resp_data

            log_entry = {
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "channel": "SMS",
                "direction": "OUTBOUND",
                "agent_id": agent_id,
                "recipient_phone": phone_e164,
                "message": bubble_text,
                "status": "SENT" if resp.status_code in [200, 201, 202] else "FAILED",
                "status_code": resp.status_code,
                "response": resp_data,
                "metadata": metadata or {}
            }
            data_manager.log_outreach(log_entry)

            if resp.status_code not in [200, 201, 202]:
                return {
                    "status": "error",
                    "message": f"SMS Gateway returned HTTP {resp.status_code} on bubble {idx + 1}/{len(bubbles)}: {resp.text}",
                    "url": target_url,
                    "bubbles_sent": idx,
                }

        if agent_id:
            data_manager.update_agent_state(agent_id, {
                "last_contact_date": time.strftime("%Y-%m-%d %H:%M:%S"),
                "last_contact_channel": "SMS",
                "pipeline_stage": "Contacted"
            })

        return {
            "status": "success",
            "message": "SMS dispatched successfully through your Android Gateway!",
            "phone": phone_e164,
            "bubbles_sent": len(bubbles),
            "bubbles": bubbles,
            "gateway_response": last_resp_data
        }
    except requests.exceptions.RequestException as e:
        return {
            "status": "error",
            "message": f"Could not connect to Android SMS Gateway at {target_url}. Check phone connection or Wi-Fi IP: {str(e)}"
        }

def test_sms_connection() -> Dict[str, Any]:
    settings = load_sms_settings()
    mode = settings.get("mode", "local")
    base_url = settings.get("base_url", "http://192.168.1.100:8080").rstrip("/")
    username = settings.get("username", "admin")
    password = settings.get("password", "")
    target_url = "https://api.sms-gate.app/3rdparty/v1/health" if mode == "cloud" else f"{base_url}/"
    headers = {"Content-Type": "application/json"}
    auth = HTTPBasicAuth(username, password) if username or password else None

    try:
        resp = requests.get(target_url, headers=headers, auth=auth, timeout=6)
        if resp.status_code in [200, 201, 204]:
            return {"status": "success", "message": f"Successfully connected to Android Gateway! (HTTP {resp.status_code})"}
        elif resp.status_code == 401:
            return {"status": "error", "message": "Gateway reached, but Username/Password is incorrect (HTTP 401 Unauthorized)."}
        return {"status": "error", "message": f"Gateway returned HTTP {resp.status_code}"}
    except Exception as e:
        return {"status": "error", "message": f"Connection failed to {target_url}: {str(e)}"}
