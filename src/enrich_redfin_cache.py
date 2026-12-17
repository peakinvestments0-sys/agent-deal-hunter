import asyncio
import os
import re
import json
import time
import requests
from typing import Dict, Any, List
from playwright.async_api import async_playwright

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_FILE = os.path.join(DATA_DIR, "redfin_agent_cache.json")
CHROME_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
REFRESH_URL = "http://127.0.0.1:8001/api/pipeline/refresh"

def load_cache() -> Dict[str, Any]:
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_cache(cache: Dict[str, Any]):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    except Exception as e:
        print(f"[CACHE SAVE ERROR] {e}")

def notify_server_refresh():
    try:
        requests.post(REFRESH_URL, timeout=3)
    except Exception:
        pass

async def enrich_all_missing_redfin(batch_size: int = 0):
    cache = load_cache()
    missing_urls = [u for u, v in cache.items() if not v.get("agent_phone") or not v.get("agent_name") or v.get("agent_name") == "Listing Agent"]
    
    if batch_size > 0:
        missing_urls = missing_urls[:batch_size]
        
    print(f"[REDFIN ENRICHER] Starting Playwright enrichment for {len(missing_urls)} listings...")
    if not missing_urls:
        print("[REDFIN ENRICHER] No missing listings to enrich!")
        notify_server_refresh()
        return 0

    success_count = 0

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            executable_path=CHROME_PATH,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
        page = await context.new_page()
        await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")

        # Prime with first URL to overcome initial challenge if any
        try:
            await page.goto(missing_urls[0], wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(2000)
        except Exception:
            pass

        for idx, url in enumerate(missing_urls, 1):
            t0 = time.time()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=18000)
                await page.wait_for_timeout(900)
                content = await page.content()

                m_name = re.search(r'\\?"listingAgentName\\?"\s*:\s*\\?"([^\\"]+)', content)
                m_phone = re.search(r'\\?"listingAgentNumber\\?"\s*:\s*\\?"([^\\"]+)', content)
                m_bphone = re.search(r'\\?"listingBrokerNumber\\?"\s*:\s*\\?"([^\\"]+)', content)
                m_broker = re.search(r'\\?"brokerName\\?"\s*:\s*\\?"([^\\"]+)', content)

                name = ""
                if m_name:
                    try:
                        name = m_name.group(1).encode().decode('unicode_escape')
                    except Exception:
                        name = m_name.group(1)

                phone = (m_phone.group(1) if m_phone else (m_bphone.group(1) if m_bphone else "")).strip()

                broker = ""
                if m_broker:
                    try:
                        broker = m_broker.group(1).encode().decode('unicode_escape')
                    except Exception:
                        broker = m_broker.group(1)

                bphone = (m_bphone.group(1) if m_bphone else "").strip()

                # Fallback to HTML tags if regex missed
                if not name:
                    m_html_name = re.search(r'data-rf-test-id="agentInfoItem-agentDisplay"[^>]*>.*?Listed by <span>([^<]+)</span>', content, re.DOTALL)
                    if m_html_name:
                        name = m_html_name.group(1).strip()

                # OpenGraph listing photo
                m_img = re.search(r'<meta\s+(?:property=["\']og:image["\']\s+content=["\']([^"\']+)["\']|content=["\']([^"\']+)["\']\s+property=["\']og:image["\'])', content)
                photo_url = (m_img.group(1) or m_img.group(2) or "").strip() if m_img else ""

                if name or phone:
                    cache[url] = {
                        "agent_name": name.strip(),
                        "agent_phone": phone.strip(),
                        "brokerage": broker.strip(),
                        "broker_phone": bphone.strip(),
                        "photo_url": photo_url.strip()
                    }
                    success_count += 1
                    print(f"[{idx}/{len(missing_urls)}] ({time.time()-t0:.1f}s) FOUND: {name} | {phone} | {broker}")
                else:
                    print(f"[{idx}/{len(missing_urls)}] ({time.time()-t0:.1f}s) NO CONTACT ON PAGE: {url}")

                if idx % 5 == 0:
                    save_cache(cache)
                    notify_server_refresh()

            except Exception as e:
                print(f"[{idx}/{len(missing_urls)}] Error fetching {url}: {e}")
                try:
                    await page.close()
                    page = await context.new_page()
                    await page.add_init_script("delete Object.getPrototypeOf(navigator).webdriver")
                except Exception:
                    pass

        save_cache(cache)
        notify_server_refresh()
        await browser.close()

    print(f"[REDFIN ENRICHER] Completed! Successfully enriched {success_count} listings.")
    return success_count

if __name__ == "__main__":
    import sys
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    asyncio.run(enrich_all_missing_redfin(count))
