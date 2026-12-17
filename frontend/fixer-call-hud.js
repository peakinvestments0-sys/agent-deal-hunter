/* Lauren's call workspace. Reads underwriting; writes only the call-notes API. */
(() => {
  'use strict';
  const drafts = new Map();
  let active = null;
  let opening = false;
  const repairItems = [
    ['roof', 'Roof', ['Good', 'Replace', 'Unknown']],
    ['hvac', 'HVAC', ['Good', 'Replace', 'Unknown']],
    ['kitchen', 'Kitchen', ['Good', 'Update', 'Replace', 'Unknown']],
    ['bathrooms', 'Bathrooms', ['Good', 'Update', 'Replace', 'Unknown']],
    ['flooring', 'Flooring', ['Good', 'Replace', 'Unknown']],
    ['plumbing', 'Plumbing', ['Good', 'Replace', 'Unknown']],
    ['electrical', 'Electrical', ['Good', 'Replace', 'Unknown']],
    ['structural', 'Structural', ['No known issue', 'Issue', 'Unknown']],
    ['water_damage', 'Water damage', ['None reported', 'Reported', 'Unknown']],
  ];
  const outcomes = [
    ['offer_ready', '🟢 Offer Ready', "Sounds good. I'll put the offer together and send it over."],
    ['need_information', '🟡 Need More Information', 'Alright, let me get those details and finish running my numbers.'],
    ['follow_up', '🔵 Follow Up', 'Fair enough. Mind if I check back with you if the property is still available?'],
    ['no_deal', '⚪ No Deal', 'Gotcha. Well, if something changes or you come across another fixer that needs work, keep me in mind.'],
  ];
  const esc = value => escapeHtml(value == null ? '' : String(value));
  const numeric = value => value !== null && value !== '' && value !== undefined && Number.isFinite(Number(value));
  const money = value => numeric(value) && Number(value) >= 0
    ? Number(value).toLocaleString('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 0}) : 'Unknown';
  const positiveMoney = value => numeric(value) && Number(value) > 0 ? money(value) : 'Unknown';
  const q = text => `<p class="fc-question">${esc(text)}</p>`;
  const say = text => `<p class="fc-script">${esc(text)}</p>`;
  const optional = (title, text) => `<details class="fc-response"><summary>${esc(title)}</summary>${say(text)}</details>`;

  function financials(fixer) {
    const uw = fixer.underwriting || {};
    const report = fixer.underwriting_407flips || {};
    const breakdown = report.mao_breakdown || {};
    const reportMao = numeric(breakdown.max_offer_mao) ? breakdown.max_offer_mao : breakdown.tier1_max_offer_mao;
    const reportApplies = numeric(uw.offer_price) && numeric(reportMao)
      && Number(uw.offer_price) === Number(reportMao);
    // Support both the aligned 15%-profit 407 Report and legacy 14%-profit reports.
    const arv = reportApplies ? breakdown.arv : uw.arv;
    const reportProfit = numeric(breakdown.flipper_profit_15pct)
      ? breakdown.flipper_profit_15pct
      : breakdown.flipper_profit_14pct;
    const profit = reportApplies ? reportProfit : uw.flippers_profit;
    let margin = reportApplies ? null : uw.flippers_profit_pct;
    if (!numeric(margin) && numeric(profit) && Number(arv) > 0) margin = Number(profit) / Number(arv) * 100;
    const verification = uw.arv_verification || fixer.arv_verification;
    const status = uw.arv_verification_status || fixer.arv_verification_status || verification?.status;
    const missingPhotos = status === 'MISSING_COMP_PHOTOS' || verification?.comp_photos_reviewed === false;
    const verified = !missingPhotos && (status === 'ARV_VERIFIED' || status === 'VERIFIED')
      && verification?.sold_comps_reviewed !== false && verification?.renovation_quality_reviewed !== false;
    const label = missingPhotos ? '🔴 MISSING COMP PHOTOS' : verified ? '🟢 ARV VERIFIED' : '🟡 ARV NEEDS REVIEW';
    const fees = reportApplies
      ? [breakdown.closing_cost_2pct, breakdown.carrying_cost_2pct, breakdown.agent_commission_5pct] : [uw.total_fees];
    const complete = [arv, uw.total_rehab, uw.offer_price, margin, ...fees].every(numeric)
      && Number(arv) > 0 && Number(uw.total_rehab) >= 0 && Number(uw.offer_price) > 0
      && Number(margin) >= 0 && fees.every(value => Number(value) >= 0);
    return {arv, repairs: uw.total_rehab, offer: uw.offer_price, margin, verified, label, complete,
      snapshot: JSON.stringify([arv, uw.total_rehab, uw.offer_price, margin, fees, uw.wholesale_fee,
        uw.closing_cost, uw.carrying_cost, uw.agent_commission, verification, status])};
  }

  function reviewed(state) {
    const f = financials(state.fixer);
    return f.verified && f.complete && state.notes.reviewed_snapshot === f.snapshot;
  }

  function field(key, label, type = 'text') {
    const value = active.invalid?.[key] ?? active.notes[key] ?? '';
    const attributes = `id="fc_${key}" data-field="${key}"`;
    return `<label class="fc-field" for="fc_${key}">${esc(label)}${type === 'textarea'
      ? `<textarea ${attributes} rows="2" maxlength="10000">${esc(value)}</textarea>`
      : `<input ${attributes} type="${type}" value="${esc(value)}" ${type === 'number' ? 'min="0" step="any" inputmode="decimal"' : ''} ${type === 'text' ? 'maxlength="10000"' : ''}>`}</label>`;
  }

  function offerConversation(callback) {
    const f = financials(active.fixer);
    const valid = numeric(f.offer) && Number(f.offer) > 0;
    if (!valid) return q("Let me finish running my numbers before I give you an offer.")
      + '<p class="fc-muted">No valid Cash MAO is available. Use the existing property calculator.</p>';
    const spokenOffer = money(Math.round(Number(f.offer) / 1000) * 1000);
    if (!reviewed(active)) return '<p class="fc-target">Preliminary target · ' + money(f.offer) + '</p>'
      + q("I'm still checking the comps and repair budget. My preliminary target is around " + spokenOffer + '. Is that in a range worth looking at?')
      + '<p class="fc-muted">Review sold comps, their listing photos and renovation quality, then confirm the underwriting in Numbers before presenting a final offer.</p>';
    return '<p class="fc-target fc-reviewed">Reviewed offer · ' + money(f.offer) + '</p>'
      + q("With the work it needs, I'm coming in around " + spokenOffer + ". Think there's any chance the seller would consider that?");
  }

  function responses(callback) {
    const f = financials(active.fixer);
    const margin = numeric(f.margin) ? `about a ${Number(Number(f.margin).toFixed(2))}% profit margin` : 'the profit we need to leave in it';
    return optional('Too low', 'Yeah, I figured we might be pretty far apart. What kind of number do you think would actually get their attention?')
      + optional('Agent rejects offer', 'I understand. Would you be willing to present it if I put it in writing?')
      + optional('Agent declines to present it', 'What number do you think the seller would seriously consider?')
      + optional('How did you get there?', `Well, between the repairs, closing costs, commissions, and leaving ourselves ${margin}, that's where the numbers are coming in.`)
      + (callback
        ? optional('Seller might consider it', "Sounds good. I'll put it in writing and send it over.") + optional("Seller won't consider it", 'Gotcha. I understand. If anything changes, keep me in mind.')
        : optional("You can send it, but they'll never take it", "That's alright. I'm happy to put it in writing and let them take a look. What's the best email to send the offer over?")
          + optional('That might work', 'Alright, let me put the offer together and send it over.'));
  }

  function condition() {
    return q('What kind of work does that house need?')
      + '<details class="fc-response"><summary>Optional condition questions</summary><div class="fc-prompts">'
      + [['Roof', "How's the roof looking? Do you know how old it is?"], ['AC / HVAC', 'What about the AC? Is it working?'],
        ['Interior', 'Is it mostly cosmetic, or does it need to be completely redone?'],
        ['Plumbing & electrical', 'Do you know if the plumbing and electrical have been updated?'],
        ['Major problems', 'Any foundation problems, water damage, or other major issues?'],
        ['Contractor estimate', 'Has anybody had a contractor look at it or gotten an estimate on the repairs?']]
        .map(([title, text]) => `<p><strong>${title}</strong> ${esc(text)}</p>`).join('')
      + say("Anything else I should know about it that isn't in the listing?") + '</div></details>'
      + '<div class="fc-repairs">' + repairItems.map(([key, label, options]) => `<label class="fc-field">${label}<select data-repair="${key}" aria-label="${label} condition">${options.map(value => `<option ${active.notes.repairs[key] === value ? 'selected' : ''}>${value}</option>`).join('')}</select></label>`).join('') + '</div>'
      + '<p class="fc-muted">Call notes only. Repair selections do not change the calculator or MAO.</p>'
      + field('condition_notes', 'Additional condition notes', 'textarea');
  }

  function numbers() {
    const f = financials(active.fixer);
    return q("Let me ask you something. You're familiar with that area. What do you think that house would sell for completely fixed up?")
      + say('And what do you think it would take to get it there?')
      + '<div class="fc-fields">' + field('agent_arv', 'Agent-estimated ARV', 'number') + field('agent_repairs', 'Agent-estimated repairs', 'number') + '</div>'
      + '<button type="button" class="fc-calculate" data-action="calculate-agent">Calculate Using Agent Estimates</button>'
      + `<table class="fc-comparison"><thead><tr><th></th><th>Our Underwriting</th><th>Agent Scenario</th></tr></thead><tbody>
        <tr><th>ARV</th><td>${positiveMoney(f.arv)}</td><td id="fcAgentArv">${money(active.notes.agent_arv)}</td></tr>
        <tr><th>Repairs</th><td>${money(f.repairs)}</td><td id="fcAgentRepairs">${money(active.notes.agent_repairs)}</td></tr>
        <tr><th>Cash MAO</th><td>${positiveMoney(f.offer)}</td><td id="fcAgentMao">${active.scenario ? money(active.scenario.cash_mao) : '—'}</td></tr></tbody></table>`
      + `<p class="fc-muted" id="fcScenarioStatus" role="status" aria-live="polite">${esc(active.scenarioStatus || 'Enter both agent estimates. Cash MAO updates automatically.')}</p>`
      + field('price_flexibility', "Seller's Price Flexibility")
      + `<p class="fc-verification">${f.label}</p><p class="fc-muted">ARV review includes relevant sold comps, each comp's listing photos, renovation quality, and the subject's expected finish. An agent estimate does not verify ARV.</p>`
      + `<label class="fc-check"><input type="checkbox" data-review ${active.notes.reviewed_snapshot === f.snapshot ? 'checked' : ''}> I reviewed this property's ARV, repair budget, costs, and offer in the existing calculator.</label>`
      + (!f.verified ? '<p class="fc-muted">No completed ARV verification is recorded. This target remains preliminary.</p>' : '');
  }

  function nextAction() {
    const selected = outcomes.find(([key]) => key === active.notes.outcome);
    return q(selected ? selected[2] : 'Choose the next step below, whenever you are ready.')
      + (active.notes.outcome === 'offer_ready' && !reviewed(active) ? '<p class="fc-target">Finish reviewing the underwriting before sending a written offer. The displayed target is preliminary.</p>' : '')
      + field('next_action', active.notes.outcome === 'need_information' ? 'What information is missing?' : 'Next action / follow-up notes', 'textarea')
      + field('follow_up_date', 'Follow-up date (optional)', 'date')
      + '<details class="fc-response"><summary>Quick exit / another fixer</summary>'
      + say("By the way, if you ever come across another property that needs work before it hits the market, I'd definitely be interested.") + '</details>';
  }

  function stages() {
    const name = active.notes.agent_name || active.fixer.agent_name;
    const hello = name && name !== 'Listing Agent' ? `Hey ${name.split(' ')[0]},` : 'Hey,';
    const street = (active.fixer.address || '').split(',')[0] || 'the property';
    const streetName = street.replace(/^\s*\d+[A-Za-z]?(?:-\d+[A-Za-z]?)?(?:\s+\d+\/\d+)?\s+/, '').trim() || 'the property';
    if (active.mode === 'callback') return [
      ['Reconnect', () => q(`${hello} it's John. We talked earlier about ${street}. I went through the numbers, and I wanted to run something by you.`)],
      ['Present the Number', () => offerConversation(true)],
      ['Handle the Response', () => responses(true)],
      ['Next Action', nextAction],
    ];
    return [
      ['Connect', () => say(`${hello} this is John. I'm calling about your listing on ${streetName}. Is that still available?`)
        + q("What's the story on that one?") + '<p class="fc-muted">Let the agent talk. Move on when you are ready.</p>'],
      ['Condition', condition],
      ['Seller', () => q("What's got the seller looking to sell?")
        + '<details class="fc-response"><summary>Optional seller questions</summary>'
        + ["Are they trying to get it sold pretty quickly, or are they in no hurry?",
          'Is anybody living there now, or is it vacant?', 'Have they had any offers on it yet?',
          'If yes, what happened with those?'].map(say).join('') + '</details>'
        + say('How realistic do you think the seller is on the price?')
        + '<div class="fc-fields">' + [['seller_situation', 'Seller situation'], ['occupancy', 'Occupancy'], ['timeline', 'Timeline'], ['previous_offers', 'Previous offers'], ['price_flexibility', 'Price flexibility']].map(([key, label]) => field(key, label)).join('') + '</div>'],
      ['Numbers', numbers],
      ['Offer', () => offerConversation(false) + responses(false)],
      ['Next Step', nextAction],
    ];
  }

  function ensureModal() {
    if (document.getElementById('fixerCallHud')) return;
    const link = document.createElement('link');
    link.rel = 'stylesheet'; link.href = '/fixer-call-hud.css?v=20261029-agent-scenario-3'; document.head.appendChild(link);
    const modal = document.createElement('div');
    modal.id = 'fixerCallHud'; modal.hidden = true;
    modal.setAttribute('role', 'dialog'); modal.setAttribute('aria-modal', 'true'); modal.setAttribute('aria-labelledby', 'fcTitle');
    modal.innerHTML = `<div class="fc-window">
      <header class="fc-top"><div><h2 id="fcTitle">Lauren's <span>Fixer Call HUD</span></h2><p id="fcAddress"></p><p id="fcContact"></p></div><button type="button" data-action="close" aria-label="Close Fixer Call HUD">✕</button></header>
      <div class="fc-financials" id="fcFinancials"></div>
      <nav class="fc-modes" aria-label="Call mode"><button type="button" data-mode="initial">🟣 INITIAL CALL</button><button type="button" data-mode="callback">🟢 OFFER CALLBACK</button><button type="button" data-action="numbers">Numbers / review ↗</button></nav>
      <div class="fc-scroll"><div class="fc-layout"><main id="fcStages"></main><aside>
        <details class="fc-notes" open><summary>Shared call notes</summary><div id="fcSharedNotes"></div></details>
        <details class="fc-notes"><summary>Existing property notes</summary><div id="fcExistingNotes"></div></details>
        <details class="fc-notes"><summary>Agent contact for this call</summary><div id="fcContactFields"></div></details>
      </aside></div></div>
      <footer><div class="fc-outcomes" aria-label="Call outcome"></div><div class="fc-save"><span id="fcSaveStatus" role="status" aria-live="polite"></span><button type="button" data-action="save">Save notes</button><button type="button" data-action="close">Save & close</button></div></footer>
    </div>`;
    document.body.appendChild(modal);
    modal.addEventListener('input', handleInput);
    modal.addEventListener('change', event => { if (event.target.matches('select,input[type="checkbox"],input[type="date"]')) handleInput(event); });
    modal.addEventListener('click', async event => {
      const button = event.target.closest('button');
      if (!button || !active) return;
      if (button.dataset.mode) { switchMode(button.dataset.mode); render(); }
      else if (button.dataset.stage !== undefined) { const next = Number(button.dataset.stage); active.stage = active.stage === next ? -1 : next; renderStages(); }
      else if (button.dataset.outcome) {
        active.notes.outcome = button.dataset.outcome; changed(); active.stage = stages().length - 1; renderStages(); renderOutcomes();
      } else if (button.dataset.action === 'numbers') { switchMode('initial'); active.stage = 3; render(); }
      else if (button.dataset.action === 'calculate-agent') await calculateAgentScenario();
      else if (button.dataset.action === 'save') await save(active);
      else if (button.dataset.action === 'close') await close();
    });
    modal.addEventListener('keydown', event => {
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

  function switchMode(mode) {
    active.stagesByMode[active.mode] = active.stage;
    active.mode = mode;
    active.stage = active.stagesByMode[mode];
  }

  function setStatus(state, text) {
    state.status = text;
    if (active === state) document.getElementById('fcSaveStatus').textContent = text;
  }

  function changed() {
    const state = active;
    state.dirty = true; state.revision++;
    setStatus(state, 'Unsaved changes');
    clearTimeout(state.timer);
    state.timer = setTimeout(() => save(state), 600);
  }

  function renderScenario() {
    const cell = document.getElementById('fcAgentMao');
    if (cell) cell.textContent = active.scenario ? money(active.scenario.cash_mao) : '—';
    const status = document.getElementById('fcScenarioStatus');
    if (status) status.textContent = active.scenarioStatus || 'Enter both agent estimates. Cash MAO updates automatically.';
    const button = document.querySelector('#fixerCallHud [data-action="calculate-agent"]');
    if (button) button.disabled = Boolean(active.calculatingScenario);
  }

  function scheduleAgentScenario(state) {
    clearTimeout(state.scenarioTimer);
    if (state.invalid.agent_arv !== undefined || state.invalid.agent_repairs !== undefined
        || !numeric(state.notes.agent_arv) || Number(state.notes.agent_arv) <= 0
        || !numeric(state.notes.agent_repairs) || Number(state.notes.agent_repairs) < 0) return;
    state.scenarioStatus = 'Updating agent Cash MAO…';
    state.scenarioTimer = setTimeout(() => calculateAgentScenario(state), 250);
    if (active === state) renderScenario();
  }

  async function calculateAgentScenario(state = active) {
    clearTimeout(state.scenarioTimer);
    if (state.calculatingScenario) return;
    const arv = state.notes.agent_arv, repairs = state.notes.agent_repairs;
    state.scenario = null;
    if (state.invalid.agent_arv !== undefined || state.invalid.agent_repairs !== undefined
        || !numeric(arv) || Number(arv) <= 0 || !numeric(repairs) || Number(repairs) < 0) {
      state.scenarioStatus = 'Enter an ARV greater than zero and repairs of zero or more.';
      if (active === state) renderScenario(); return;
    }
    const token = state.scenarioToken = (state.scenarioToken || 0) + 1;
    state.calculatingScenario = true;
    state.scenarioStatus = 'Calculating agent Cash MAO…';
    if (active === state) renderScenario();
    try {
      const response = await fetch(`/api/fixers/${encodeURIComponent(state.fixer.id)}/call-hud/agent-scenario`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
          agent_arv: arv, agent_repairs: repairs, underwriting: state.fixer.underwriting || {},
          underwriting_407flips: state.fixer.underwriting_407flips || {},
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not calculate. Check the estimates and retry.');
      if (!numeric(result.cash_mao) || Number(result.cash_mao) < 0) throw new Error('The calculator did not return a valid MAO. Retry.');
      if (state.scenarioToken !== token) return;
      state.scenario = result;
      state.scenarioStatus = 'Calculated using agent estimates and our existing calculator assumptions. Our underwriting stays unchanged.';
    } catch (error) {
      if (state.scenarioToken !== token) return;
      state.scenarioStatus = error.message || 'Could not calculate. Retry.';
    } finally {
      if (state.scenarioToken === token) {
        state.calculatingScenario = false;
        if (active === state) renderScenario();
      }
    }
  }

  function handleInput(event) {
    if (!active) return;
    const input = event.target;
    if (input.dataset.field) {
      const key = input.dataset.field;
      if (key === 'agent_arv' || key === 'agent_repairs') {
        active.scenario = null; active.scenarioStatus = '';
        clearTimeout(active.scenarioTimer);
        active.scenarioToken = (active.scenarioToken || 0) + 1;
        active.calculatingScenario = false;
        renderScenario();
      }
      if (!input.checkValidity()) {
        active.invalid[key] = input.value;
        if (key === 'agent_arv' || key === 'agent_repairs') {
          const cell = document.getElementById(key === 'agent_arv' ? 'fcAgentArv' : 'fcAgentRepairs');
          if (cell) cell.textContent = 'Unknown';
        }
        changed();
        setStatus(active, 'Not saved — check the highlighted field');
        return;
      }
      delete active.invalid[key];
      active.notes[key] = input.type === 'number' ? (input.value === '' ? null : Number(input.value)) : (input.type === 'date' ? input.value || null : input.value);
      if (key === 'agent_arv' || key === 'agent_repairs') {
        const cell = document.getElementById(key === 'agent_arv' ? 'fcAgentArv' : 'fcAgentRepairs');
        if (cell) cell.textContent = money(active.notes[key]);
        scheduleAgentScenario(active);
      }
    } else if (input.dataset.repair) active.notes.repairs[input.dataset.repair] = input.value;
    else if (input.hasAttribute('data-review')) active.notes.reviewed_snapshot = input.checked ? financials(active.fixer).snapshot : '';
    else if (input.hasAttribute('data-future')) active.notes.open_to_fixers = input.checked;
    else return;
    changed();
    if (input.hasAttribute('data-review')) renderFinancials();
  }

  async function save(state) {
    clearTimeout(state.timer);
    if (Object.keys(state.invalid).length) {
      setStatus(state, 'Not saved — check the highlighted field');
      return false;
    }
    if (state.saving) { await state.saving; return state.dirty ? save(state) : true; }
    if (!state.dirty) return true;
    const revision = state.revision;
    const payload = JSON.stringify(state.notes);
    setStatus(state, 'Saving…');
    let ok = false;
    state.saving = (async () => {
      try {
        const response = await fetch(`/api/fixers/${encodeURIComponent(state.fixer.id)}/call-hud`, {
          method: 'PUT', headers: {'Content-Type': 'application/json'}, body: payload,
        });
        if (!response.ok) throw new Error('Save failed');
        const result = await response.json();
        if (result.status !== 'success' || !result.record) throw new Error('Save failed');
        if (revision === state.revision) { state.dirty = false; setStatus(state, 'Saved to this property'); }
        else setStatus(state, 'Unsaved changes');
        ok = true;
      } catch (_) { setStatus(state, 'Not saved — your edits are still here. Retry Save notes.'); }
    })();
    await state.saving; state.saving = null;
    if (ok && state.dirty) return save(state);
    return ok;
  }

  async function close() {
    const state = active;
    if (!state || !await save(state)) return;
    if (active !== state) return;
    document.getElementById('fixerCallHud').hidden = true;
    document.body.style.overflow = state.previousOverflow;
    active = null; state.opener?.focus();
  }

  function renderFinancials() {
    const f = financials(active.fixer);
    document.getElementById('fcFinancials').innerHTML = [
      ['Asking', positiveMoney(active.fixer.list_price)], ['Our ARV', positiveMoney(f.arv)], ['Our repairs', money(f.repairs)],
      [reviewed(active) ? 'Lauren MAO · reviewed' : 'Lauren MAO · preliminary', positiveMoney(f.offer)],
    ].map(([label, value]) => `<div><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('')
      + `<p class="fc-verification">${esc(f.label)}</p>`;
  }

  function renderStages() {
    document.getElementById('fcStages').innerHTML = stages().map(([title, content], index) => `<section class="fc-stage">
      <button type="button" class="fc-stage-heading" id="fcStageButton${index}" data-stage="${index}" aria-expanded="${active.stage === index}" aria-controls="fcStageBody${index}"><span>${index + 1}</span>${esc(title)}<b>${active.stage === index ? '−' : '+'}</b></button>
      <div class="fc-stage-body" id="fcStageBody${index}" ${active.stage === index ? '' : 'hidden'}>${active.stage === index ? '<p class="fc-you-say">You say</p>' + content() : ''}</div></section>`).join('');
    // Rendering keeps the selected section immediately accessible without auto-advancing.
    document.getElementById(`fcStageButton${active.stage}`)?.scrollIntoView({block: 'nearest'});
    if (active.calculatingScenario) renderScenario();
    else if (active.mode === 'initial' && active.stage === 3 && !active.scenario) scheduleAgentScenario(active);
  }

  function renderOutcomes() {
    document.querySelector('#fixerCallHud .fc-outcomes').innerHTML = outcomes.map(([key, label]) => `<button type="button" data-outcome="${key}" aria-pressed="${active.notes.outcome === key}">${esc(label)}</button>`).join('');
  }

  function render() {
    const fixer = active.fixer;
    document.getElementById('fcAddress').textContent = fixer.address || 'Address unknown';
    const contact = document.getElementById('fcContact');
    contact.textContent = [active.notes.agent_name || 'Agent unknown', active.notes.agent_phone || 'Phone unknown',
      numeric(fixer.sqft) && Number(fixer.sqft) > 0 ? Number(fixer.sqft).toLocaleString('en-US') + ' sqft' : 'Sqft unknown'].join(' · ');
    // Add only a real Redfin URL, never a made-up listing or an executable URL.
    try {
      const url = new URL(fixer.redfin_url);
      if (url.protocol === 'https:' && (url.hostname === 'redfin.com' || url.hostname.endsWith('.redfin.com'))) {
        const link = document.createElement('a'); link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.textContent = 'Redfin ↗'; contact.append(' · ', link);
      }
    } catch (_) { /* Missing link. */ }
    const location = [fixer.city, fixer.state, fixer.zip].filter(Boolean).filter(value => !String(fixer.address || '').toLowerCase().includes(String(value).toLowerCase()));
    if (location.length) document.getElementById('fcAddress').append(' · ' + location.join(', '));
    renderFinancials();
    document.querySelectorAll('#fixerCallHud [data-mode]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.mode === active.mode)));
    document.getElementById('fcSharedNotes').innerHTML = field('general_notes', 'Call notes / other fixer opportunities', 'textarea')
      + `<label class="fc-check"><input type="checkbox" data-future ${active.notes.open_to_fixers ? 'checked' : ''}> Agent open to sending future fixer opportunities</label>`;
    document.getElementById('fcExistingNotes').innerHTML = [fixer.notes, fixer.repair_notes, fixer.remarks].filter(Boolean).map(note => `<p>${esc(note)}</p>`).join('') || '<p>No existing notes.</p>';
    document.getElementById('fcContactFields').innerHTML = field('agent_name', 'Agent name') + field('agent_phone', 'Phone', 'tel') + field('agent_email', 'Offer email', 'email');
    renderStages(); renderOutcomes(); setStatus(active, active.status);
  }

  window.openFixerCallHud = async (fixerId, opener = document.activeElement) => {
    if (opening || active) return;
    opening = true;
    try {
      const response = await fetch(`/api/fixers/${encodeURIComponent(fixerId)}/call-hud`);
      if (!response.ok) throw new Error('Could not load call notes. Confirm the app server is up to date and retry.');
      const data = await response.json();
      if (data.fixer?.id !== fixerId) throw new Error('The selected property could not be loaded.');
      ensureModal();
      let state = drafts.get(fixerId);
      // Our in-memory calculator may contain newer explicitly calculated values.
      const local = typeof allFixers !== 'undefined' ? allFixers.find(f => f.id === fixerId) : null;
      const fixer = {...data.fixer, ...(local || {})};
      if (!state || !state.dirty) {
        const saved = data.record?.notes || {};
        state = {invalid: {}, notes: {
          agent_name: fixer.agent_name || '', agent_phone: fixer.agent_phone || '', agent_email: fixer.agent_email || '',
          condition_notes: '', seller_situation: '', occupancy: '', timeline: '', previous_offers: '', price_flexibility: '',
          agent_arv: fixer.agent_arv_estimate ?? null, agent_repairs: fixer.agent_repair_estimate ?? null,
          outcome: '', next_action: '', follow_up_date: null, general_notes: '', open_to_fixers: false, reviewed_snapshot: '',
          ...saved, repairs: Object.fromEntries(repairItems.map(([key]) => [key, saved.repairs?.[key] || 'Unknown'])),
        }, dirty: false, revision: 0, status: data.record ? 'Saved to this property' : 'No call notes saved yet'};
        drafts.set(fixerId, state);
      }
      Object.assign(state, {fixer, mode: 'initial', stage: 0, stagesByMode: {initial: 0, callback: 0}, opener, previousOverflow: document.body.style.overflow});
      active = state; document.body.style.overflow = 'hidden'; document.getElementById('fixerCallHud').hidden = false;
      render(); document.querySelector('#fixerCallHud [data-action="close"]').focus();
    } catch (error) { alert(error.message); }
    finally { opening = false; }
  };
})();
