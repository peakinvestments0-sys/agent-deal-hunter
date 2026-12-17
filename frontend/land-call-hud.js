/* Lana's call workspace. Reads saved lots; writes only separate call records. */
(() => {
  'use strict';
  const drafts = new Map();
  let active = null, opening = false;
  const items = [
    ['zoning', 'Residential zoning', ['Unknown', 'Confirmed', 'Needs Verification']],
    ['buildability', 'Single-family buildability', ['Needs Verification', 'Verified', 'Known Issue']],
    ['water', 'Water', ['Unknown', 'Available', 'Well Required']],
    ['sewer', 'Sewer', ['Unknown', 'Available', 'Septic Required']],
    ['access', 'Legal road access', ['Unknown', 'Confirmed', 'Issue']],
    ['flood', 'Flood zone', ['Unknown', 'Reviewed', 'Concern']],
    ['wetlands', 'Wetlands', ['Unknown', 'Reviewed', 'Concern']],
    ['survey', 'Survey', ['Unknown', 'Available', 'Not Available']],
    ['clearing', 'Clearing', ['Unknown', 'Minimal', 'Significant']],
    ['hoa', 'HOA restrictions', ['Unknown', 'None Known', 'Restrictions']],
  ];
  const outcomes = [
    ['offer_ready', '🟢 OFFER READY', "Sounds good. I'll put the offer together and send it over."],
    ['need_information', '🟡 NEED INFORMATION', 'Alright, let me confirm a few things about the lot and get back with you.'],
    ['follow_up', '🔵 FOLLOW UP', 'Fair enough. Mind if I check back if the lot is still available?'],
    ['no_deal', '⚪ NO DEAL', 'Gotcha. If anything changes or you come across another buildable lot, keep me in mind.'],
  ];
  const esc = value => escapeHtml(value == null ? '' : String(value));
  const numeric = value => typeof value !== 'boolean' && value !== null && value !== '' && value !== undefined && Number.isFinite(Number(value));
  const money = value => numeric(value) && Number(value) >= 0
    ? Number(value).toLocaleString('en-US', {style: 'currency', currency: 'USD', minimumFractionDigits: Number.isInteger(Number(value)) ? 0 : 2, maximumFractionDigits: 2}) : 'Unknown';
  const positiveMoney = value => numeric(value) && Number(value) > 0 ? money(value) : 'Unknown';
  const known = value => value != null && String(value).trim() && !/^(unknown|n\/?a|listing agent)$/i.test(String(value).trim()) ? String(value).trim() : '';
  const say = text => `<p class="lc-script">${esc(text)}</p>`;
  const q = text => `<p class="lc-question">${esc(text)}</p>`;
  const optional = (title, text) => `<details class="lc-response"><summary>${esc(title)}</summary>${say(text)}</details>`;
  const endpoint = state => `/api/lana/lots/${encodeURIComponent(state.lot.id)}/call-hud`;

  function financials() {
    const uw = active.lot.underwriting || {};
    const resale = numeric(uw.finished_newbuild_value) && Number(uw.finished_newbuild_value) > 0 ? Number(uw.finished_newbuild_value) : null;
    const complete = ['finished_newbuild_value', 'planned_sqft', 'total_build_cost', 'builder_profit', 'fees', 'max_payable', 'offer_price']
      .every(key => numeric(uw[key]) && Number(uw[key]) >= 0)
      && resale > 0 && Number(uw.planned_sqft) > 0 && Number(uw.offer_price) > 0
      && Number(uw.offer_price) <= Number(uw.max_payable) && uw.pricing_rule === 'PRIMARY_RESIDUAL_BUFFER';
    return {uw, resale, benchmark: resale === null ? null : resale * .20, complete};
  }

  function buildability() {
    const n = active.notes;
    if (n.checklist.buildability === 'Known Issue' || n.checklist.access === 'Issue') return '🔴 KNOWN ISSUE';
    if (n.checklist.buildability === 'Verified' && n.independent_review && n.verification_notes.trim()) return '🟢 VERIFIED BUILDABLE';
    return '🟡 NEEDS VERIFICATION';
  }

  function field(key, label, type = 'text') {
    const value = active.invalid[key] ?? active.notes[key] ?? '';
    const attributes = `id="lc_${key}" data-field="${key}"`;
    return `<label class="lc-field" for="lc_${key}">${esc(label)}${type === 'textarea'
      ? `<textarea ${attributes} rows="2" maxlength="10000">${esc(value)}</textarea>`
      : `<input ${attributes} type="${type}" value="${esc(value)}" ${type === 'number' ? `min="${key === 'agent_resale' ? '.01' : '0'}" max="1000000000000" step="any" inputmode="decimal"` : 'maxlength="10000"'}>`}</label>`;
  }

  function reference() {
    const lot = active.lot;
    // Only trim a real address; never turn a parcel identifier into a street.
    const address = (known(lot.street_name) || known(lot.address)).split(',')[0].trim();
    if (address && !/^(vacant\b|land$|lot\b|parcel\b|unknown$)/i.test(address) && /[a-z]/i.test(address)) {
      const street = address.replace(/^\d+[A-Za-z]?(?:-\d+[A-Za-z]?)?(?:\s+\d+\/\d+)?\s+/, '').trim();
      if (street) return 'that lot on ' + street;
    }
    if (known(lot.parcel_id)) return 'parcel ' + known(lot.parcel_id);
    if (known(lot.city)) return 'that lot in ' + known(lot.city);
    if (known(lot.county)) return 'that lot in ' + known(lot.county) + ' County';
    return 'your lot listing';
  }

  function dom() {
    const raw = active.lot.days_on_market ?? active.lot.dom;
    if (!numeric(raw) || Number(raw) < 0 || !Number.isInteger(Number(raw))) return null;
    return Number(raw);
  }

  function domLabel() {
    const days = dom();
    return days === null ? 'Days on market: Unknown' : `${days} days on market${days >= 90 ? ' · 90+ days' : days >= 60 ? ' · 60–89 days' : days >= 30 ? ' · 30–59 days' : ''}`;
  }

  function lotQuestions() {
    const canVerify = active.notes.independent_review && active.notes.verification_notes.trim() && active.notes.checklist.access !== 'Issue';
    return q("What can you tell me about that lot that isn't in the listing?")
      + [['Buildability', 'Is it ready for someone to build on, or are there some things that need to be worked out?'],
        ['Utilities', 'Is water and sewer available, or would it need a well and septic?'],
        ['Access', 'Does it have legal road access?'],
        ['Site condition', 'Any wetlands, flood-zone issues, or problems clearing the property?'],
        ['Restrictions', 'Any setbacks, easements, HOA restrictions, or other issues that could affect building?'],
        ['Survey', 'Does the seller have a survey or any previous site work done?']].map(([label, text]) => optional(label, text)).join('')
      + '<div class="lc-repairs">' + items.map(([key, label, options]) => `<label class="lc-field">${label}<select data-checklist="${key}" aria-label="${label}">${options.map(value => `<option value="${esc(value)}" ${active.notes.checklist[key] === value ? 'selected' : ''} ${key === 'buildability' && value === 'Verified' && !canVerify ? 'disabled' : ''}>${value}</option>`).join('')}</select></label>`).join('') + '</div>'
      + '<p class="lc-muted">Agent statements do not verify buildability. Checklist selections never change underwriting.</p>'
      + field('lot_notes', 'Lot notes', 'textarea')
      + '<details class="lc-response"><summary>Buildability concerns / independent review</summary>'
      + field('buildability_concerns', 'Buildability concerns', 'textarea') + field('utility_notes', 'Utility details', 'textarea')
      + '<p class="lc-muted">Review zoning and permitted use, minimum dimensions, setbacks, legal access, utility availability and capacity, septic feasibility, flood and wetlands constraints, easements, and local restrictions as applicable.</p>'
      + field('verification_notes', 'Independent review evidence / sources and date', 'textarea')
      + `<label class="lc-check"><input type="checkbox" data-review ${active.notes.independent_review ? 'checked' : ''}> I independently reviewed the applicable building constraints; this is more than the agent’s statement.</label>`
      + '<p class="lc-muted">Record evidence and confirm independent review to enable Verified. Then select Verified in the checklist. This indicator is informational.</p></details>';
  }

  function seller() {
    return q("What's got the owner looking to sell?") + `<p class="lc-dom">${esc(domLabel())}</p>`
      + ['Have you had much interest in the lot?', 'Have there been any offers?', "What's been the biggest thing holding it back?",
        'Are they trying to sell pretty quickly, or are they in no hurry?', 'How flexible do you think they are on the asking price?']
        .map((text, index) => optional(['Interest', 'Previous offers', 'Holding it back', 'Timing', 'Price flexibility'][index], text)).join('')
      + (dom() !== null && dom() > 60 ? optional('Cash offer', "Do you think the seller is getting to the point where they'd consider a cash offer to get it sold?") : '')
      + '<p class="lc-muted">Time on market alone does not establish seller motivation.</p><div class="lc-fields">'
      + [['seller_motivation', 'Seller motivation'], ['previous_offers', 'Previous offers'], ['seller_timing', 'Seller timing'], ['price_flexibility', 'Price flexibility']]
        .map(([key, label]) => field(key, label)).join('') + '</div>';
  }

  function comparison() {
    const f = financials(), n = active.notes;
    const estimate = key => key in active.invalid ? null : n[key];
    return `<table class="lc-comparison"><thead><tr><th></th><th>Our Underwriting</th><th>Agent Scenario<br><span>HYPOTHETICAL / UNVERIFIED</span></th></tr></thead><tbody>`
      + [['New-home resale', positiveMoney(f.resale), positiveMoney(estimate('agent_resale'))],
        ['Site costs', money(f.uw.site_costs ?? f.uw.site_preparation_costs), money(estimate('agent_site_costs'))],
        ['Land value', money(f.uw.land_comp_value ?? active.lot.land_comp_value ?? active.landComparison?.value), money(estimate('agent_land_value'))],
        ['20% benchmark', money(f.benchmark), numeric(estimate('agent_resale')) ? money(n.agent_resale * .20) : 'Unknown'],
        ['Maximum payable', money(f.uw.max_payable), money(active.scenario?.max_payable)]]
        .map(([label, ours, theirs]) => `<tr><th>${label}</th><td>${esc(ours)}</td><td>${esc(theirs)}</td></tr>`).join('') + '</tbody></table>';
  }

  function numbers() {
    return q('What do you think that lot is realistically worth to somebody looking to build on it?')
      + optional('Builder interest', 'Have any builders looked at it?')
      + optional('Land comps', 'What are similar buildable lots actually selling for around there?')
      + optional('Finished home', 'Do you have an idea what a new house would sell for on that lot?')
      + '<div class="lc-fields">' + field('agent_land_value', 'Agent-estimated land value', 'number')
      + field('agent_resale', 'Agent-estimated new-home resale', 'number') + field('agent_site_costs', 'Agent-estimated site costs', 'number')
      + field('price_flexibility', 'Agent opinion on seller price flexibility') + '</div>'
      + '<button type="button" class="lc-calculate" data-action="calculate-agent">Calculate Using Agent Estimates</button>'
      + '<div id="lcComparison">' + comparison() + '</div><p class="lc-muted" id="lcScenarioStatus" role="status" aria-live="polite">'
      + esc(active.scenarioStatus || 'Optional comparison. Agent estimates stay separate from our underwriting. The existing calculator has no separate site-cost input.') + '</p>'
      + (active.landComparison ? `<p class="lc-muted">Existing comps: ${esc(active.landComparison.source)} · ${esc(active.landComparison.count)} vacant sales. This area median is not a valuation of this specific lot.</p>` : '')
      + '<p class="lc-muted">20% Land Benchmark = estimated new-construction resale × 0.20. A screening guideline only: it is not an offer, a guarantee of builder demand, or necessarily a builder’s price. Lana’s existing residual formula remains primary. Land-value opinions never replace construction-resale economics.</p>';
  }

  function offer(callback = false) {
    const f = financials();
    if (!numeric(f.uw.offer_price) || Number(f.uw.offer_price) <= 0) return q('Let me finish running the numbers before I give you an offer.')
      + '<p class="lc-target">Preliminary · No valid target offer is saved. Review Lana’s existing calculator.</p>';
    // Round speech only; never round the displayed exact target or change MAO.
    const spoken = money(Math.max(1000, Math.round(Number(f.uw.offer_price) / 1000) * 1000));
    return `<p class="lc-target">${f.complete ? 'Saved target offer' : 'Preliminary target offer'} · ${money(f.uw.offer_price)}</p>`
      + q(callback ? `Looking at everything, I'm coming in around ${spoken}.`
        : `Well, looking at what it would take to build on it, I'd probably need to be somewhere around ${spoken}.`)
      + say(callback ? 'Is that something you think the seller would consider?' : "Think there's a conversation to be had there?")
      + (!f.complete ? '<p class="lc-muted">Underwriting is incomplete or uses fallback assumptions. Confirm the lot and numbers before a written offer.</p>' : '');
  }

  function responses() {
    return [["That's too low", "Yeah, I figured we might be a little ways apart. Where do you think we'd need to be to have a shot?"],
      ['How did you get that number?', "By the time we account for the lot, site work, construction costs, and what the finished house would sell for, that's where our numbers land."],
      ["Seller won't accept it", 'I understand. Would you be willing to present it if I put it in writing?'],
      ["Won't present it", 'What number do you think the seller would seriously consider?'],
      ['Seller might consider it', 'Alright, let me put the offer together and send it over.']]
      .map(([label, script]) => optional('Agent: ' + label, script)).join('');
  }

  function nextAction() {
    const selected = outcomes.find(([key]) => key === active.notes.outcome);
    return q(selected ? selected[2] : 'Choose the next step below, whenever you are ready.')
      + field('next_action', 'Next action / missing information / brief notes', 'textarea')
      + field('follow_up_date', 'Follow-up date (optional)', 'date')
      + optional('Future land opportunities', "By the way, if you come across another buildable lot before it hits the market, keep me in mind.");
  }

  function stages() {
    const name = known(active.notes.agent_name);
    const hello = name ? `Hey ${name.split(/\s+/)[0]},` : 'Hey,';
    if (active.mode === 'callback') return [
      ['Reconnect', () => q(`${hello} it's John. We talked earlier about ${reference()}. I went through the numbers. You got a minute?`)],
      ['Present the Number', () => offer(true)], ['Handle the Response', responses], ['Next Action', nextAction],
    ];
    return [
      ['Connect', () => say(`${hello} this is John. I'm calling about ${reference().replace(/^that lot/, 'your lot')}. Is that still available?`) + q("What's the story on that one?")],
      ['The Lot', lotQuestions], ['Seller', seller], ['Numbers', numbers], ['Offer', () => offer() + responses()], ['Next Step', nextAction],
    ];
  }

  function ensureModal() {
    if (document.getElementById('landCallHud')) return;
    const link = document.createElement('link');
    link.rel = 'stylesheet'; link.href = '/land-call-hud.css?v=20261029-1'; document.head.appendChild(link);
    const modal = document.createElement('div');
    modal.id = 'landCallHud'; modal.hidden = true;
    modal.setAttribute('role', 'dialog'); modal.setAttribute('aria-modal', 'true'); modal.setAttribute('aria-labelledby', 'lcTitle');
    modal.innerHTML = `<div class="lc-window">
      <header class="lc-top"><div><h2 id="lcTitle">Lana’s <span>Land Call HUD</span></h2><p id="lcAddress"></p><p id="lcContact"></p></div><button type="button" data-action="close" aria-label="Close Land Call HUD">✕</button></header>
      <div class="lc-financials" id="lcFinancials"></div>
      <nav class="lc-modes" aria-label="Land call mode"><button type="button" data-mode="initial">🟣 INITIAL CALL</button><button type="button" data-mode="callback">🟢 OFFER CALLBACK</button><button type="button" data-action="numbers">Numbers ↗</button></nav>
      <div class="lc-scroll"><div class="lc-layout"><main id="lcStages"></main><aside>
        <details class="lc-notes" open><summary>Shared call notes</summary><div id="lcSharedNotes"></div></details>
        <details class="lc-notes"><summary>Property / MLS information</summary><div id="lcPropertyInfo"></div></details>
        <details class="lc-notes"><summary>Existing property notes</summary><div id="lcExistingNotes"></div></details>
        <details class="lc-notes"><summary>Agent contact for this call</summary><div id="lcContactFields"></div></details>
      </aside></div></div>
      <footer><div class="lc-outcomes" aria-label="Land call outcome"></div><div class="lc-save"><span id="lcSaveStatus" role="status" aria-live="polite"></span><button type="button" data-action="save">Save notes</button><button type="button" data-action="close">Save & close</button></div></footer>
    </div>`;
    document.body.appendChild(modal);
    modal.addEventListener('input', handleInput);
    modal.addEventListener('change', event => { if (event.target.matches('select,input[type="checkbox"],input[type="date"]')) handleInput(event); });
    modal.addEventListener('click', async event => {
      const button = event.target.closest('button');
      if (!button || !active) return;
      if (button.dataset.mode) { active.mode = button.dataset.mode; render(); }
      else if (button.dataset.stage !== undefined) {
        const index = Number(button.dataset.stage);
        active.notes.stages[active.mode] = active.notes.stages[active.mode] === index ? -1 : index;
        changed(); renderStages(); document.getElementById(`lcStageButton${index}`)?.focus();
      } else if (button.dataset.outcome) {
        active.notes.outcome = button.dataset.outcome;
        active.notes.stages[active.mode] = stages().length - 1;
        changed(); renderStages(); renderOutcomes();
        document.querySelector(`#landCallHud [data-outcome="${active.notes.outcome}"]`)?.focus();
      } else if (button.dataset.action === 'numbers') {
        active.mode = 'initial'; active.notes.stages.initial = 3; changed(); render();
      } else if (button.dataset.action === 'calculate-agent') await calculateScenario();
      else if (button.dataset.action === 'save') await save(active);
      else if (button.dataset.action === 'close') await close();
    });
    modal.addEventListener('keydown', event => {
      if (modal.hidden) return;
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      if (event.key !== 'Tab') return;
      const focusable = [...modal.querySelectorAll('button,input,textarea,select,summary,a[href]')].filter(el => el.getClientRects().length && !el.disabled);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    });
    window.addEventListener('beforeunload', event => {
      if ([...drafts.values()].some(state => state.dirty)) { event.preventDefault(); event.returnValue = ''; }
    });
  }

  function setStatus(state, text) {
    state.status = text;
    if (active === state) document.getElementById('lcSaveStatus').textContent = text;
  }

  function changed() {
    const state = active;
    state.dirty = true; state.revision++;
    setStatus(state, 'Unsaved changes'); clearTimeout(state.timer);
    state.timer = setTimeout(() => save(state), 600);
  }

  function refreshVerification() {
    if (!active.notes.independent_review || !active.notes.verification_notes.trim() || active.notes.checklist.access === 'Issue') {
      if (active.notes.checklist.buildability === 'Verified') active.notes.checklist.buildability = 'Needs Verification';
    }
    const select = document.querySelector('#landCallHud [data-checklist="buildability"]');
    if (select) {
      select.value = active.notes.checklist.buildability;
      select.querySelector('option[value="Verified"]').disabled = !active.notes.independent_review || !active.notes.verification_notes.trim() || active.notes.checklist.access === 'Issue';
    }
    renderFinancials();
  }

  function handleInput(event) {
    const input = event.target;
    if (!active) return;
    const key = input.dataset.field;
    if (key) {
      if (!input.checkValidity()) {
        active.invalid[key] = input.value; changed(); setStatus(active, 'Not saved — check the highlighted field');
      } else {
        delete active.invalid[key];
        active.notes[key] = input.type === 'number' ? (input.value === '' ? null : Number(input.value))
          : input.type === 'date' ? input.value || null : input.value;
        changed();
      }
      if (key.startsWith('agent_') && ['agent_resale', 'agent_land_value', 'agent_site_costs'].includes(key)) {
        active.scenario = null; active.scenarioToken++;
        active.scenarioStatus = 'Estimates changed. Calculate again to compare the maximum payable.';
        renderScenario();
      }
      if (key === 'verification_notes') refreshVerification();
      if (['agent_name', 'agent_phone', 'agent_email'].includes(key)) renderContact();
    } else if (input.dataset.checklist) {
      active.notes.checklist[input.dataset.checklist] = input.value;
      refreshVerification(); changed();
    } else if (input.hasAttribute('data-review')) {
      active.notes.independent_review = input.checked; refreshVerification(); changed();
    } else if (input.hasAttribute('data-future')) { active.notes.open_to_land = input.checked; changed(); }
  }

  function renderScenario() {
    const table = document.getElementById('lcComparison');
    if (table) table.innerHTML = comparison();
    const status = document.getElementById('lcScenarioStatus');
    if (status) status.textContent = active.scenarioStatus || '';
    const button = document.querySelector('#landCallHud [data-action="calculate-agent"]');
    if (button) button.disabled = active.calculating;
  }

  async function calculateScenario() {
    const state = active;
    if (state.calculating) return;
    if (['agent_resale', 'agent_site_costs', 'agent_land_value'].some(key => key in state.invalid)) {
      state.scenarioStatus = 'Check the highlighted agent estimate.'; renderScenario(); return;
    }
    const token = ++state.scenarioToken;
    state.scenario = null; state.calculating = true; state.scenarioStatus = 'Comparing with Lana’s existing residual calculator…'; renderScenario();
    try {
      const response = await fetch(endpoint(state) + '/agent-scenario', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({agent_resale: state.notes.agent_resale, agent_site_costs: state.notes.agent_site_costs,
          agent_land_value: state.notes.agent_land_value, underwriting: state.lot.underwriting || {}})});
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Scenario could not be calculated.');
      if (token !== state.scenarioToken) return;
      state.scenario = result;
      state.scenarioStatus = result.missing_inputs?.length ? 'MAO unavailable: ' + result.missing_inputs.join('; ') + '.'
        : 'HYPOTHETICAL / UNVERIFIED — same residual calculator and saved assumptions. Our underwriting is unchanged.';
    } catch (error) { if (token === state.scenarioToken) state.scenarioStatus = error.message; }
    finally { state.calculating = false; if (active === state) renderScenario(); }
  }

  async function save(state) {
    clearTimeout(state.timer);
    if (Object.keys(state.invalid).length) { setStatus(state, 'Not saved — check the highlighted field'); return false; }
    if (state.saving) { const ok = await state.saving; return ok && state.dirty ? save(state) : ok; }
    if (!state.dirty) return true;
    const revision = state.revision, payload = JSON.stringify(state.notes);
    setStatus(state, 'Saving…');
    state.saving = (async () => {
      try {
        const response = await fetch(endpoint(state), {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: payload});
        if (!response.ok) throw new Error('Save failed');
        const result = await response.json();
        if (result.status !== 'success' || result.record?.property_id !== state.lot.id) throw new Error('Save failed');
        if (revision === state.revision) { state.dirty = false; setStatus(state, 'Saved to this lot'); }
        else setStatus(state, 'Unsaved changes');
        return true;
      } catch (_) { setStatus(state, 'Not saved — your edits are still here. Retry Save notes.'); return false; }
    })();
    const ok = await state.saving; state.saving = null;
    return ok && state.dirty ? save(state) : ok;
  }

  async function close() {
    const state = active;
    if (!state || !await save(state) || active !== state) return;
    document.getElementById('landCallHud').hidden = true;
    document.body.style.overflow = state.previousOverflow;
    active = null; state.opener?.focus();
  }

  function renderFinancials() {
    const f = financials();
    document.getElementById('lcFinancials').innerHTML = [
      ['Asking price', positiveMoney(active.lot.list_price)], ['Estimated new-construction resale', positiveMoney(f.resale)],
      ['20% land benchmark', money(f.benchmark)], ['Lana’s actual maximum payable', money(f.uw.max_payable)],
    ].map(([label, value]) => `<div><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('')
      + `<p class="lc-verification"><span id="lcBuildability">${esc(buildability())}</span> · ${esc(domLabel())} · Target offer: ${positiveMoney(f.uw.offer_price)}${f.complete ? '' : ' · Preliminary'}</p>`;
  }

  function renderStages() {
    const index = active.notes.stages[active.mode];
    document.getElementById('lcStages').innerHTML = stages().map(([title, content], i) => `<section class="lc-stage">
      <button type="button" class="lc-stage-heading" id="lcStageButton${i}" data-stage="${i}" aria-expanded="${index === i}" aria-controls="lcStageBody${i}"><span>${i + 1}</span>${esc(title)}<b>${index === i ? '−' : '+'}</b></button>
      <div class="lc-stage-body" id="lcStageBody${i}" ${index === i ? '' : 'hidden'}>${index === i ? '<p class="lc-you-say">You say</p>' + content() : ''}</div></section>`).join('');
    document.getElementById(`lcStageButton${index}`)?.scrollIntoView({block: 'nearest'});
    if (active.mode === 'initial' && index === 3) renderScenario();
  }

  function renderOutcomes() {
    document.querySelector('#landCallHud .lc-outcomes').innerHTML = outcomes.map(([key, label]) => `<button type="button" data-outcome="${key}" aria-pressed="${active.notes.outcome === key}">${esc(label)}</button>`).join('');
  }

  function renderContact() {
    document.getElementById('lcContact').textContent = ['agent_name', 'agent_phone', 'agent_email']
      .map((key, i) => ['Agent: ', 'Phone: ', 'Email: '][i] + (known(active.notes[key]) || 'Unknown')).join(' · ');
  }

  function render() {
    const lot = active.lot;
    document.getElementById('lcAddress').textContent = known(lot.address) || 'Address: Unknown';
    renderContact(); renderFinancials();
    document.querySelectorAll('#landCallHud [data-mode]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.mode === active.mode)));
    document.getElementById('lcSharedNotes').innerHTML = field('general_notes', 'Call notes / future land opportunities', 'textarea')
      + `<label class="lc-check"><input type="checkbox" data-future ${active.notes.open_to_land ? 'checked' : ''}> Agent open to future land opportunities</label>`;
    const size = numeric(lot.lot_acres) && Number(lot.lot_acres) > 0 ? `${Number(lot.lot_acres)} acres` : '';
    const sqft = numeric(lot.lot_sqft) && Number(lot.lot_sqft) > 0 ? `${Number(lot.lot_sqft).toLocaleString('en-US')} sqft` : '';
    document.getElementById('lcPropertyInfo').innerHTML = [['City', known(lot.city)], ['County', known(lot.county)],
      ['Parcel ID', known(lot.parcel_id)], ['Lot size', [size, sqft].filter(Boolean).join(' · ')], ['Days on market', dom()],
      ['MLS number', known(lot.mls_number ?? lot.mls_id)]].map(([label, value]) => `<p><strong>${label}:</strong> ${esc(value === null || value === '' ? 'Unknown' : value)}</p>`).join('');
    document.getElementById('lcExistingNotes').innerHTML = [lot.notes, lot.remarks, lot.buildability_notes].filter(Boolean).map(note => `<p>${esc(note)}</p>`).join('') || '<p>Unknown</p>';
    document.getElementById('lcContactFields').innerHTML = field('agent_name', 'Agent name') + field('agent_phone', 'Agent phone', 'tel') + field('agent_email', 'Agent email', 'email');
    renderStages(); renderOutcomes(); setStatus(active, active.status);
  }

  window.openLandCallHud = async (lotId, opener = document.activeElement) => {
    if (opening || active) return;
    opening = true;
    if (opener) opener.disabled = true;
    try {
      const response = await fetch(`/api/lana/lots/${encodeURIComponent(lotId)}/call-hud`);
      if (!response.ok) throw new Error('Could not load land call notes. Confirm the app server is up to date and retry.');
      const data = await response.json();
      if (data.lot?.id !== lotId) throw new Error('The selected lot could not be loaded.');
      ensureModal();
      let state = drafts.get(lotId);
      if (!state || !state.dirty) {
        const saved = data.record?.notes || {};
        const notes = {agent_name: known(data.lot.agent_name), agent_phone: known(data.lot.agent_phone), agent_email: known(data.lot.agent_email),
          lot_notes: '', buildability_concerns: '', utility_notes: '', independent_review: false, verification_notes: '',
          seller_motivation: '', previous_offers: '', seller_timing: '', price_flexibility: '', agent_land_value: null, agent_resale: null,
          agent_site_costs: null, outcome: '', follow_up_date: null, next_action: '', general_notes: '', open_to_land: false, ...saved,
          stages: {initial: 0, callback: 0, ...saved.stages},
          checklist: Object.fromEntries(items.map(([key, , options]) => [key, saved.checklist?.[key] || options[0]]))};
        state = {notes, invalid: {}, dirty: false, revision: 0, scenarioToken: 0,
          status: data.record ? 'Saved to this lot' : 'No call notes saved yet'};
        drafts.set(lotId, state);
      }
      Object.assign(state, {lot: data.lot, landComparison: data.land_comparison, mode: 'initial', opener, previousOverflow: document.body.style.overflow});
      active = state; document.body.style.overflow = 'hidden'; document.getElementById('landCallHud').hidden = false;
      render(); document.querySelector('#landCallHud [data-action="close"]').focus();
    } catch (error) { alert(error.message); }
    finally { opening = false; if (opener) opener.disabled = false; }
  };
})();
