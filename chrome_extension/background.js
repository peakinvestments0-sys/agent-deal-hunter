// Keep the desk open while scanning or importing, even when Chrome loses focus.
let deskWindowId = null;

async function openDesk(tab) {
  if (!Number.isInteger(tab?.id)) throw new Error('No source tab is available.');
  const url = `${chrome.runtime.getURL('popup.html')}?tabId=${tab.id}`;
  if (deskWindowId !== null) {
    try {
      const existing = await chrome.windows.get(deskWindowId, { populate: true });
      await chrome.tabs.update(existing.tabs[0].id, { url });
      await chrome.windows.update(deskWindowId, { focused: true });
      return;
    } catch {
      deskWindowId = null;
    }
  }
  try {
    const desk = await chrome.windows.create({ url, type: 'popup', width: 430, height: 780, focused: true });
    deskWindowId = desk.id;
  } catch {
    // A regular extension tab is a fallback if Chrome cannot create a window.
    await chrome.tabs.create({ url });
  }
}

chrome.action.onClicked.addListener(tab => {
  openDesk(tab).catch(error => {
    console.error('Could not open Agent Deal Hunter:', error);
    chrome.action.setBadgeText({ text: '!' });
    chrome.action.setTitle({ title: `Could not open the desk: ${error.message}` });
  });
});

// ---------------------------------------------------------------------------
// City-by-City Auto-Rotation Scheduler (chrome.alarms)
// Reuses the exact Chrome Extension Redfin flow inside your logged-in Chrome session.
// ---------------------------------------------------------------------------
const API_BASE = 'http://localhost:8001';
const ALARM_PREFIX = 'dealhunter_rot_';
const HEARTBEAT_ALARM = 'dealhunter_heartbeat';
let _rotationRunning = false;

function _todayYYYYMMDD() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function _nowMinutesOfDay() {
  const d = new Date();
  return d.getHours() * 60 + d.getMinutes();
}

function _hhmmToMinutes(hhmm) {
  const parts = String(hhmm || '07:30').split(':');
  const h = parseInt(parts[0], 10);
  const m = parseInt(parts[1], 10);
  return (isNaN(h) ? 7 : h) * 60 + (isNaN(m) ? 30 : m);
}

function _extractPhotoUrlsFromHtml(html, maxCount = 8) {
  const urls = [];
  const seen = new Set();
  const normalized = String(html || '').replace(/\\\//g, '/');
  const re = /https:\/\/ssl\.cdn-redfin\.com\/photo\/(\d+)\/(\w+)\/(\d+)\/(?:genMid\.|genBcs\.|islphoto\.)?([A-Za-z0-9-]+_\d+(?:_\d+)?)\.(?:jpg|webp)/g;
  let m;
  while ((m = re.exec(normalized)) !== null && urls.length < maxCount) {
    const key = `${m[1]}:${m[4]}`;
    if (seen.has(key)) continue;
    seen.add(key);
    urls.push(`https://ssl.cdn-redfin.com/photo/${m[1]}/bigphoto/${m[3]}/${m[4]}.jpg`);
  }
  return urls;
}

async function _enrichListingFromSession(l) {
  if (!l || !l.redfin_url || typeof fetch !== 'function') return l;
  try {
    const resp = await fetch(l.redfin_url);
    if (!resp.ok) return l;
    const html = await resp.text();
    // Normalize single/double-escaped quotes inside reactServerState so JSON regexes always match
    const flat = html.replace(/\\+"/g, '"').replace(/\\\//g, '/');

    // 0. Structured JSON-LD extraction (most reliable for price, beds, baths, sqft, yearBuilt, remarks)
    const ldMatches = html.match(/<script[^>]*type=["']application\/ld\+json["'][^>]*>([\s\S]*?)<\/script>/gi) || [];
    for (const tag of ldMatches) {
      try {
        const rawJson = tag.replace(/<script[^>]*>/i, '').replace(/<\/script>/i, '').trim();
        const parsed = JSON.parse(rawJson);
        const items = Array.isArray(parsed) ? parsed : [parsed];
        for (const item of items) {
          if (!item || typeof item !== 'object') continue;
          const entity = (item.mainEntity && typeof item.mainEntity === 'object') ? item.mainEntity : item;
          const offers = item.offers || entity.offers;
          if ((!l.list_price || l.list_price === 0) && offers) {
            const p = parseFloat(String(offers.price || offers.lowPrice || '').replace(/[^0-9.]/g, ''));
            if (!isNaN(p) && p > 10000) l.list_price = p;
          }
          if (!l.beds && entity.numberOfBedrooms != null) l.beds = String(entity.numberOfBedrooms);
          if (!l.baths && entity.numberOfBathroomsTotal != null) l.baths = String(entity.numberOfBathroomsTotal);
          if ((!l.sqft || l.sqft === 1200) && entity.floorSize && entity.floorSize.value) {
            const sq = parseInt(String(entity.floorSize.value).replace(/[^0-9]/g, ''), 10);
            if (!isNaN(sq) && sq > 200 && sq < 50000) l.sqft = sq;
          }
          if (!l.year_built && entity.yearBuilt != null) {
            const yb = typeof entity.yearBuilt === 'object' ? entity.yearBuilt.value : entity.yearBuilt;
            if (yb) l.year_built = String(yb);
          }
          if (!l.remarks && typeof entity.description === 'string' && entity.description.trim().length > 15) {
            l.remarks = entity.description.trim();
          }
        }
      } catch {}
    }

    const mName = flat.match(/"listingAgentName"\s*:\s*"([^"]+)"/i);
    if (mName && mName[1]) l.agent_name = mName[1].trim();
    const mPhone = flat.match(/"listingAgentNumber"\s*:\s*"([^"]+)"/i) ||
                   flat.match(/"listingBrokerNumber"\s*:\s*"([^"]+)"/i);
    if (mPhone && mPhone[1]) l.agent_phone = mPhone[1].trim();
    const mEmail = flat.match(/"listingAgentEmail"\s*:\s*"([^"]+)"/i);
    if (mEmail && mEmail[1]) l.agent_email = mEmail[1].trim();
    const mBroker = flat.match(/"brokerName"\s*:\s*"([^"]+)"/i);
    if (mBroker && mBroker[1]) l.brokerage = mBroker[1].trim();

    if (!l.list_price || l.list_price === 0) {
      const mPrice = flat.match(/"price"\s*:\s*\{\s*"value"\s*:\s*(\d+)/i) ||
                     flat.match(/"listingPrice"\s*:\s*(\d+)/i) ||
                     flat.match(/"price"\s*:\s*"?(\d{5,8})"?/i) ||
                     html.match(/data-rf-test-id=["']abp-price["'][^>]*>[\s\S]*?\$([0-9,]+)/i) ||
                     html.match(/class=["'][^"']*statsValue[^"']*["']>\$([0-9,]+)/i);
      if (mPrice && mPrice[1]) {
        const p = parseFloat(mPrice[1].replace(/,/g, ''));
        if (!isNaN(p) && p > 10000) l.list_price = p;
      }
    }
    const mEst = flat.match(/"redfinEstimate"\s*:\s*\{\s*"value"\s*:\s*(\d+)/i) ||
                 flat.match(/"predictedValue"\s*:\s*(\d+)/i) ||
                 flat.match(/"avmPrice"\s*:\s*(\d+)/i) ||
                 html.match(/data-rf-test-id=["']avm-price["'][^>]*>[\s\S]*?\$([0-9,]+)/i);
    if (mEst && mEst[1]) {
      const est = parseFloat(mEst[1].replace(/,/g, ''));
      if (!isNaN(est) && est > 10000) l.redfin_estimate = est;
    } else if (l.list_price > 0) {
      l.redfin_estimate = Math.round(l.list_price * 1.25);
    }

    if (!l.sqft || l.sqft === 1200) {
      const mSqft = flat.match(/"sqFt"\s*:\s*\{\s*"value"\s*:\s*(\d+)/i) ||
                    flat.match(/"(?:sqft|squareFeet)"\s*:\s*(\d+)/i) ||
                    html.match(/data-rf-test-id=["']abp-sqFt["'][^>]*>[\s\S]*?([0-9,]+)/i) ||
                    html.match(/([0-9,]+)\s*Sq\.?\s*Ft/i);
      if (mSqft && mSqft[1]) {
        const sq = parseInt(mSqft[1].replace(/,/g, ''), 10);
        if (sq > 200 && sq < 50000) l.sqft = sq;
      }
    }
    if (!l.beds) {
      const mBeds = flat.match(/"(?:beds|numBeds|numberOfBedrooms)"\s*:\s*(?:\{\s*"value"\s*:\s*)?(\d+)/i) ||
                    html.match(/data-rf-test-id=["']abp-beds["'][^>]*>[\s\S]*?(\d+)/i) ||
                    html.match(/(\d+)\s*beds?/i);
      if (mBeds && mBeds[1]) l.beds = mBeds[1];
    }
    if (!l.baths) {
      const mBaths = flat.match(/"(?:baths|numBaths|numberOfBathroomsTotal)"\s*:\s*(?:\{\s*"value"\s*:\s*)?([\d.]+)/i) ||
                     html.match(/data-rf-test-id=["']abp-baths["'][^>]*>[\s\S]*?([\d.]+)/i) ||
                     html.match(/([\d.]+)\s*baths?/i);
      if (mBaths && mBaths[1]) l.baths = mBaths[1];
    }
    if (!l.year_built) {
      const mYr = flat.match(/"yearBuilt"\s*:\s*(?:\{\s*"value"\s*:\s*)?(\d{4})/i) ||
                  html.match(/Built in (\d{4})/i);
      if (mYr && mYr[1]) l.year_built = mYr[1];
    }

    if (!l.remarks) {
      const mRemarks = flat.match(/"remarks"\s*:\s*\{\s*"value"\s*:\s*"([^"]{15,})"/i) ||
                       flat.match(/"publicRemarks"\s*:\s*"([^"]{15,})"/i) ||
                       flat.match(/"marketingRemarks"\s*:\s*"([^"]{15,})"/i) ||
                       html.match(/<meta\s+(?:property|name)=["'](?:og:)?description["']\s+content=["']([^"']+)["']/i);
      if (mRemarks && mRemarks[1]) {
        l.remarks = mRemarks[1].replace(/\\n/g, ' ').trim();
      }
    }

    const torMatch = flat.match(/"timeOnRedfin"\s*:\s*\{\s*"value"\s*:\s*(\d+)/i) ||
                     flat.match(/"timeOnRedfin"\s*:\s*(\d+)/i);
    if (torMatch && torMatch[1]) {
      const ms = parseInt(torMatch[1], 10);
      l.dom = ms > 86400000 ? Math.max(1, Math.round(ms / 86400000)) : 1;
    } else {
      const mDom = html.match(/(\d+)\s*(?:days?|d)\s+on\s+(?:redfin|market)/i);
      if (mDom && mDom[1]) l.dom = parseInt(mDom[1], 10);
    }

    const photos = _extractPhotoUrlsFromHtml(html, 8);
    if (photos.length) {
      l.photo_urls = photos;
      if (!l.photo_url) l.photo_url = photos[0];
    }
  } catch (err) {
    console.warn('[AutoRotation] Failed to enrich listing:', l.redfin_url, err);
  }
  return l;
}

function _waitForTabComplete(tabId, timeoutMs = 15000) {
  return new Promise(resolve => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      chrome.tabs?.onUpdated?.removeListener(onUpdated);
      resolve();
    };
    const timer = setTimeout(finish, timeoutMs);
    function onUpdated(id, info) {
      if (id === tabId && info.status === 'complete') {
        clearTimeout(timer);
        setTimeout(finish, 1800);
      }
    }
    chrome.tabs?.onUpdated?.addListener(onUpdated);
  });
}

async function _scanSavedSearchUrl(searchEntry, sourceTag) {
  const tab = await chrome.tabs.create({ url: searchEntry.url, active: false });
  try {
    await _waitForTabComplete(tab.id, 15000);
    let response;
    try {
      response = await chrome.tabs.sendMessage(tab.id, { action: 'SCRAPE_REDFIN' });
    } catch {
      await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['content.js'] });
      response = await chrome.tabs.sendMessage(tab.id, { action: 'SCRAPE_REDFIN' });
    }
    const rawListings = (response && response.success && Array.isArray(response.listings)) ? response.listings : [];
    const enriched = [];
    for (let i = 0; i < rawListings.length; i += 3) {
      const batch = rawListings.slice(i, i + 3);
      const res = await Promise.all(batch.map(_enrichListingFromSession));
      enriched.push(...res);
    }
    if (enriched.length > 0 && typeof fetch === 'function') {
      await fetch(`${API_BASE}/api/fixers/ingest-bulk`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          listings: enriched,
          auto_pipeline: true,
          source: `${sourceTag}:${searchEntry.label || searchEntry.city || 'city'}`,
        }),
      });
    }
    return { label: searchEntry.label, scanned: enriched.length };
  } finally {
    try {
      if (tab?.id && chrome.tabs?.remove) await chrome.tabs.remove(tab.id);
    } catch {}
  }
}

async function syncRotationAlarms() {
  if (!chrome.alarms || typeof fetch !== 'function') {
    return { ok: false, error: 'chrome.alarms API unavailable (reload extension in chrome://extensions)' };
  }
  try {
    const existing = await chrome.alarms.getAll();
    for (const a of existing) {
      if (a.name.startsWith(ALARM_PREFIX) || a.name === HEARTBEAT_ALARM) {
        await chrome.alarms.clear(a.name);
      }
    }
    const resp = await fetch(`${API_BASE}/api/intake/saved-searches`);
    if (!resp.ok) return { ok: false, error: `Backend returned HTTP ${resp.status}` };
    const cfg = await resp.json();
    if (!cfg || !cfg.enabled || !Array.isArray(cfg.searches) || cfg.searches.length === 0) {
      return { ok: true, armed: false, times: [] };
    }

    const times = Array.isArray(cfg.run_times) && cfg.run_times.length ? cfg.run_times : ['07:30'];
    const activeTimes = cfg.frequency === 'twice' ? times.slice(0, 2) : times.slice(0, 1);

    // 1-minute heartbeat alarm checks local HH:MM against activeTimes reliably in MV3
    await chrome.alarms.create(HEARTBEAT_ALARM, { delayInMinutes: 0.25, periodInMinutes: 1 });
    return { ok: true, armed: true, times: activeTimes };
  } catch (err) {
    console.warn('[AutoRotation] Alarm sync failed:', err);
    return { ok: false, error: String(err) };
  }
}

async function _checkScheduleAndRunIfDue() {
  if (_rotationRunning || typeof fetch !== 'function') return;
  try {
    const resp = await fetch(`${API_BASE}/api/intake/saved-searches`);
    if (!resp.ok) return;
    const cfg = await resp.json();
    if (!cfg || !cfg.enabled || !Array.isArray(cfg.searches) || cfg.searches.length === 0) return;

    const times = Array.isArray(cfg.run_times) && cfg.run_times.length ? cfg.run_times : ['07:30'];
    const activeTimes = cfg.frequency === 'twice' ? times.slice(0, 2) : times.slice(0, 1);
    const today = _todayYYYYMMDD();
    const nowMin = _nowMinutesOfDay();

    // Check if any configured slot is due now (within 0..15 min window) and hasn't already run today for that slot
    const lastRuns = cfg.searches.map(s => String(s.last_run_at || '')).filter(Boolean);
    for (const hhmm of activeTimes) {
      const slotMin = _hhmmToMinutes(hhmm);
      if (nowMin >= slotMin && nowMin <= slotMin + 15) {
        const alreadyRanInWindow = lastRuns.some(ts => {
          if (!ts.startsWith(today)) return false;
          const timePart = ts.split(' ')[1] || '';
          const runMin = _hhmmToMinutes(timePart.slice(0, 5));
          return runMin >= slotMin && runMin <= slotMin + 15;
        });
        if (!alreadyRanInWindow) {
          console.log(`[AutoRotation] Schedule slot ${hhmm} is due — launching runRotationSlot...`);
          await runRotationSlot(false);
          return;
        }
      }
    }
  } catch (err) {
    console.warn('[AutoRotation] Heartbeat check error:', err);
  }
}

async function runRotationSlot(manual = false) {
  if (typeof fetch !== 'function') return { status: 'error', message: 'fetch unavailable' };
  if (_rotationRunning) return { status: 'busy', message: 'Rotation already running.' };
  _rotationRunning = true;
  try {
    const resp = await fetch(`${API_BASE}/api/intake/next-city?advance=true`, { method: 'POST' });
    if (!resp.ok) return { status: 'error', message: 'Could not query saved searches.' };
    const plan = await resp.json();
    const searches = Array.isArray(plan.searches) ? plan.searches : [];
    if (!searches.length) return { status: 'empty', message: 'No saved city searches configured.' };

    const sourceTag = manual ? 'extension_rotation_manual' : 'extension_rotation_alarm';
    const results = [];
    for (let i = 0; i < searches.length; i++) {
      results.push(await _scanSavedSearchUrl(searches[i], sourceTag));
      if (i < searches.length - 1 && plan.spacing_minutes > 0) {
        const waitMs = Math.min(plan.spacing_minutes, 15) * 60 * 1000;
        await new Promise(r => setTimeout(r, waitMs));
      }
    }
    return { status: 'success', results };
  } finally {
    _rotationRunning = false;
  }
}

chrome.alarms?.onAlarm?.addListener(alarm => {
  if (alarm?.name === HEARTBEAT_ALARM || alarm?.name?.startsWith(ALARM_PREFIX)) {
    _checkScheduleAndRunIfDue().catch(err => console.error('[AutoRotation] Scheduled run failed:', err));
  }
});

chrome.runtime?.onInstalled?.addListener(() => {
  syncRotationAlarms();
});

chrome.runtime?.onStartup?.addListener(() => {
  syncRotationAlarms();
});

chrome.runtime?.onMessage?.addListener((msg, _sender, sendResponse) => {
  if (msg?.action === 'SYNC_ROTATION_ALARMS') {
    syncRotationAlarms().then(res => sendResponse(res)).catch(e => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg?.action === 'RUN_ROTATION_NOW') {
    runRotationSlot(true).then(res => sendResponse(res)).catch(e => sendResponse({ status: 'error', message: String(e) }));
    return true;
  }
});
