"""Isolated API and browser checks; no lifespan, schedulers, or live outreach."""
import copy
import json
import os
import re
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect
import server
from src import fixer_call_hud as hud, lauren_engine

ROOT = Path(__file__).resolve().parent


class FixerHudTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.fixers_file = self.folder / 'fixers.json'
        self.notes_file = self.folder / 'calls.json'
        self.stack.enter_context(patch.object(lauren_engine, 'FIXERS_DATA_FILE', str(self.fixers_file)))
        self.stack.enter_context(patch.object(hud, 'NOTES_FILE', self.notes_file))
        self.fixers = [{
            'id': 'fixer_a', 'address': '621 Eldron Blvd SE', 'city': 'Palm Bay', 'state': 'FL', 'zip': '32909',
            'list_price': 183817, 'sqft': 1458, 'agent_name': 'Alex Test', 'agent_phone': '5550101000',
            'agent_email': 'alex@example.test', 'notes': 'Existing property note', 'repair_notes': 'Original roof',
            'redfin_url': 'https://www.redfin.com/FL/Palm-Bay/example/home/123',
            'status': 'NEW', 'messages': [], 'underwriting': {'arv': 218282.69, 'total_rehab': 68320,
                'offer_price': 97574.84, 'flippers_profit_pct': 18, 'total_fees': 19645.44},
        }, {'id': 'fixer_b', 'address': '10 Other Way', 'status': 'NEW'}]
        self.fixers_file.write_text(json.dumps(self.fixers), encoding='utf-8')
        self.original = self.fixers_file.read_bytes()
        self.client = TestClient(server.app)

    def endpoint(self, key='fixer_a'):
        return f'/api/fixers/{key}/call-hud'

    def scenario_fixture(self, **assumptions):
        self.fixers[0]['underwriting'] = lauren_engine.calculate_trojan_horse_mao(
            arv=218282.69, sqft=1458, rehab_per_sqft=35, high_ticket_total=17290, **assumptions)
        self.fixers_file.write_text(json.dumps(self.fixers), encoding='utf-8')
        return {'agent_arv': 380000, 'agent_repairs': 60000,
                'underwriting': self.fixers[0]['underwriting']}

    def test_agent_scenario_reuses_calculator_without_writing(self):
        for assumptions in [{}, {'closing_cost_pct': 0, 'carrying_cost_pct': .03,
                                  'commission_pct': .04, 'flipper_profit_pct': .18, 'wholesale_fee': 7500}]:
            payload = self.scenario_fixture(**assumptions)
            before = self.fixers_file.read_bytes()
            self.client.put(self.endpoint(), json={'general_notes': 'Preserve this', 'price_flexibility': 'Some room'})
            notes_before = self.notes_file.read_bytes()
            with patch.object(lauren_engine, 'calculate_trojan_horse_mao', wraps=lauren_engine.calculate_trojan_horse_mao) as calculator:
                response = self.client.post(self.endpoint() + '/agent-scenario', json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(calculator.call_count, 2)  # Baseline validation and scenario, same function.
            expected = lauren_engine.calculate_trojan_horse_mao(
                arv=380000, sqft=0, high_ticket_total=60000, **assumptions)['offer_price']
            self.assertEqual(response.json()['cash_mao'], expected)
            self.assertEqual(response.json()['label'], 'Agent Scenario')
            self.assertEqual(self.fixers_file.read_bytes(), before)
            self.assertEqual(self.notes_file.read_bytes(), notes_before)
        payload = self.scenario_fixture()
        self.assertEqual(self.client.post(self.endpoint() + '/agent-scenario', json=payload).json()['cash_mao'], 228800)
        for changes in [{'agent_arv': 0}, {'agent_repairs': -1}, {'agent_arv': None}]:
            self.assertEqual(self.client.post(self.endpoint() + '/agent-scenario', json={**payload, **changes}).status_code, 422)
        payload['agent_repairs'] = 900000
        self.assertEqual(self.client.post(self.endpoint() + '/agent-scenario', json=payload).json()['cash_mao'], 0)
        payload = copy.deepcopy(payload)
        self.fixers[0]['underwriting']['offer_price'] = 1
        self.fixers_file.write_text(json.dumps(self.fixers))
        self.assertEqual(self.client.post(self.endpoint() + '/agent-scenario', json=payload).status_code, 409)
        payload['underwriting'] = self.fixers[0]['underwriting']
        response = self.client.post(self.endpoint() + '/agent-scenario', json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertIn('cannot be calculated reliably', response.json()['detail'])
        payload = self.scenario_fixture()
        del payload['underwriting']['wholesale_fee']
        self.fixers_file.write_text(json.dumps(self.fixers))
        self.assertEqual(self.client.post(self.endpoint() + '/agent-scenario', json=payload).status_code, 422)
        payload = self.scenario_fixture()
        report = {'mao_breakdown': {'tier1_max_offer_mao': payload['underwriting']['offer_price']}}
        self.fixers[0]['underwriting_407flips'] = payload['underwriting_407flips'] = report
        self.fixers_file.write_text(json.dumps(self.fixers))
        response = self.client.post(self.endpoint() + '/agent-scenario', json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertIn('407flips', response.json()['detail'])

    def test_browser_agent_scenario_and_mode_persistence(self):
        self.scenario_fixture()
        before = self.fixers_file.read_bytes()
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width': 1366, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            def route_local(route):
                request = route.request
                path = urlparse(request.url).path
                if path.startswith('/api/'):
                    response = self.client.request(request.method, path, content=request.post_data,
                                                   headers={'Content-Type': 'application/json'})
                    route.fulfill(status=response.status_code, content_type='application/json', body=response.content)
                elif path == '/fixer-call-hud.css':
                    route.fulfill(content_type='text/css', body=(ROOT / 'frontend/fixer-call-hud.css').read_text())
                else:
                    route.fulfill(content_type='text/html', body='<html><body><button>Open</button></body></html>')
            page.route('**/*', route_local)
            page.goto('http://fixer.test/')
            page.add_script_tag(content="function escapeHtml(s) { const el = document.createElement('span'); el.textContent = s; return el.innerHTML; }")
            page.add_script_tag(content=(ROOT / 'frontend/fixer-call-hud.js').read_text(encoding='utf-8'))
            page.evaluate("openFixerCallHud('fixer_a')")
            page.locator('[data-action="numbers"]').click()
            expect(page.get_by_label("Seller's Price Flexibility")).to_have_attribute('type', 'text')
            page.get_by_label("Seller's Price Flexibility").fill('Seller may negotiate')
            page.locator('#fc_general_notes').fill('Keep the call notes')
            page.get_by_role('button', name='Calculate Using Agent Estimates').click()
            expect(page.locator('#fcScenarioStatus')).to_contain_text('Enter an ARV greater than zero')
            page.locator('#fc_agent_arv').fill('380000')
            page.locator('#fc_agent_repairs').fill('60000')
            page.get_by_role('button', name='Calculate Using Agent Estimates').click()
            expect(page.locator('#fcAgentMao')).to_have_text('$228,800')
            page.locator('#fc_agent_arv').fill('400000')
            page.locator('#fc_agent_repairs').fill('65000')
            expect(page.locator('#fcAgentMao')).to_have_text('$239,000')
            page.locator('#fc_agent_repairs').fill('64999')
            expect(page.locator('#fcAgentMao')).to_have_text('$239,001')
            page.locator('#fc_agent_arv').fill('380000')
            page.locator('#fc_agent_repairs').fill('60000')
            page.get_by_role('button', name='Calculate Using Agent Estimates').click()
            expect(page.locator('#fcAgentMao')).to_have_text('$228,800')
            expect(page.locator('.fc-comparison')).not_to_contain_text('Hypothetical')
            expect(page.locator('.fc-comparison')).not_to_contain_text('Unverified')
            expect(page.locator('.fc-comparison')).to_contain_text('$97,575')
            expect(page.locator('#fcFinancials')).to_contain_text('$97,575')
            page.locator('[data-mode="callback"]').click()
            page.locator('[data-mode="initial"]').click()
            expect(page.locator('#fc_agent_arv')).to_have_value('380000')
            expect(page.locator('#fc_agent_repairs')).to_have_value('60000')
            expect(page.locator('#fcAgentMao')).to_have_text('$228,800')
            page.locator('#fc_agent_repairs').fill('70000')
            expect(page.locator('#fcAgentMao')).to_have_text('$218,800')
            # A response for older estimates must never populate the new scenario.
            page.evaluate('''() => {
                const originalFetch = window.fetch;
                window.fetch = (...args) => args[0].endsWith('/agent-scenario')
                    ? new Promise(resolve => { window.releaseScenario = () => resolve(new Response(JSON.stringify({cash_mao: 218800}))); })
                    : originalFetch(...args);
                window.restoreScenarioFetch = () => { window.fetch = originalFetch; };
            }''')
            page.get_by_role('button', name='Calculate Using Agent Estimates').click()
            expect(page.get_by_role('button', name='Calculate Using Agent Estimates')).to_be_disabled()
            page.locator('#fc_agent_repairs').fill('65000')
            page.evaluate('async () => { window.releaseScenario(); await new Promise(resolve => setTimeout(resolve, 0)); window.restoreScenarioFetch(); }')
            expect(page.locator('#fcAgentMao')).to_have_text('—')
            page.locator('#fc_agent_repairs').fill('-1')
            expect(page.locator('#fcAgentMao')).to_have_text('—')
            page.locator('#fc_agent_repairs').fill('0')
            page.get_by_role('button', name='Calculate Using Agent Estimates').click()
            expect(page.locator('#fcAgentMao')).to_have_text('$288,800')
            if os.environ.get('HUD_SCREENSHOTS'):
                destination = Path(os.environ['HUD_SCREENSHOTS'])
                destination.mkdir(parents=True, exist_ok=True)
                page.locator('#fixerCallHud').screenshot(path=str(destination / 'agent-scenario-desktop.png'))
            page.set_viewport_size({'width': 390, 'height': 844})
            self.assertTrue(page.locator('.fc-scroll').evaluate('el => el.scrollWidth <= el.clientWidth'))
            if os.environ.get('HUD_SCREENSHOTS'):
                destination = Path(os.environ['HUD_SCREENSHOTS'])
                destination.mkdir(parents=True, exist_ok=True)
                page.locator('#fixerCallHud').screenshot(path=str(destination / 'agent-scenario-mobile.png'))
            page.locator('[data-action="close"]').first.click()
            expect(page.locator('#fixerCallHud')).not_to_be_visible()
            page.evaluate("openFixerCallHud('fixer_a')")
            page.locator('[data-action="numbers"]').click()
            expect(page.locator('#fc_agent_arv')).to_have_value('380000')
            expect(page.locator('#fc_agent_repairs')).to_have_value('0')
            expect(page.get_by_label("Seller's Price Flexibility")).to_have_value('Seller may negotiate')
            expect(page.locator('#fc_general_notes')).to_have_value('Keep the call notes')
            expect(page.locator('#fcFinancials')).to_contain_text('$97,575')
            self.assertEqual(self.fixers_file.read_bytes(), before)
            self.assertEqual(errors, [])
            browser.close()

    def test_api_persists_separate_property_notes_without_changing_fixers(self):
        self.assertIsNone(self.client.get(self.endpoint()).json()['record'])
        payload = {'repairs': {'roof': 'Replace'}, 'condition_notes': 'Roof leaks', 'seller_situation': 'Inherited',
                   'occupancy': 'Vacant', 'timeline': 'Soon', 'previous_offers': 'One fell through',
                   'agent_arv': 999999, 'agent_repairs': 0, 'price_flexibility': 'Some', 'agent_email': 'alex@example.test',
                   'outcome': 'follow_up', 'next_action': 'Ask for photos', 'follow_up_date': '2026-11-06',
                   'general_notes': 'Another fixer coming', 'open_to_fixers': True}
        response = self.client.put(self.endpoint(), json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.client.get(self.endpoint()).json()['record']
        for key, value in payload.items():
            if key != 'repairs': self.assertEqual(saved['notes'][key], value)
        self.assertEqual(saved['notes']['repairs']['roof'], 'Replace')
        self.assertEqual(saved['property_id'], 'fixer_a')
        self.client.put(self.endpoint('fixer_b'), json={'general_notes': 'Different property'})
        self.assertEqual(self.client.get(self.endpoint()).json()['record'], saved)
        self.assertEqual(self.fixers_file.read_bytes(), self.original)

    def test_failures_and_validation_preserve_saved_data(self):
        self.client.put(self.endpoint(), json={'general_notes': 'Keep this'})
        before = self.notes_file.read_bytes()
        for payload in [{'underwriting': {'offer_price': 1}}, {'agent_arv': -1}, {'repairs': {'roof': 'Invalid'}},
                        {'outcome': 'SENT'}, {'follow_up_date': 'not-a-date'}]:
            self.assertEqual(self.client.put(self.endpoint(), json=payload).status_code, 422)
        self.assertEqual(self.client.put(self.endpoint('missing'), json={}).status_code, 404)
        with patch.object(hud.os, 'replace', side_effect=OSError('disk unavailable')):
            self.assertEqual(self.client.put(self.endpoint(), json={'general_notes': 'New'}).status_code, 500)
        self.assertEqual(self.notes_file.read_bytes(), before)
        self.assertEqual(list(self.folder.glob('*.tmp')), [])
        self.notes_file.write_text('broken JSON', encoding='utf-8')
        self.assertEqual(self.client.get(self.endpoint()).status_code, 500)
        self.assertEqual(self.client.put(self.endpoint(), json={}).status_code, 500)
        self.assertEqual(self.notes_file.read_text(), 'broken JSON')
        self.assertEqual(self.fixers_file.read_bytes(), self.original)

    def test_browser_workflow_persistence_review_and_mobile(self):
        html = (ROOT / 'frontend/index.html').read_text(encoding='utf-8')
        html = re.sub(r'<script src="[^\"]+"[^>]*></script>', '', html)
        html = html.replace('tailwind.config =', 'window.tailwind = {}; tailwind.config =')
        errors, requests = [], []
        fail_save = False
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width': 1366, 'height': 900})
            page.on('pageerror', lambda error: errors.append(str(error)))
            def route_local(route):
                request = route.request
                path = urlparse(request.url).path
                requests.append((request.method, path))
                if path == '/':
                    route.fulfill(status=200, content_type='text/html', body=html)
                elif path.startswith('/api/fixers/') and path.endswith('/call-hud'):
                    if fail_save and request.method == 'PUT':
                        route.fulfill(status=500, content_type='application/json', body='{}')
                    else:
                        response = self.client.request(request.method, path, content=request.post_data,
                                                       headers={'Content-Type': 'application/json'})
                        route.fulfill(status=response.status_code, content_type='application/json', body=response.content)
                elif path == '/fixer-call-hud.css':
                    route.fulfill(status=200, content_type='text/css', body=(ROOT / 'frontend/fixer-call-hud.css').read_text())
                else: route.fulfill(status=404, body='')
            page.route('**/*', route_local)
            page.goto('http://fixer.test/', wait_until='load')
            page.add_style_tag(content='.hidden { display: none !important; }')
            page.add_script_tag(content=(ROOT / 'frontend/app.js').read_text(encoding='utf-8'))
            page.add_script_tag(content=(ROOT / 'frontend/fixer-call-hud.js').read_text(encoding='utf-8'))
            page.evaluate('(fixers) => { allFixers = fixers; renderFixers(fixers); document.getElementById("laurenDeskView").classList.remove("hidden"); }', self.fixers)
            page.locator('[data-fixer-call-id="fixer_a"]').click()
            modal = page.locator('#fixerCallHud')
            expect(modal).to_be_visible()
            expect(page.locator('#fixer_details_fixer_a')).not_to_be_visible()
            expect(page.locator('#fcAddress')).to_contain_text('621 Eldron Blvd SE')
            expect(page.locator('#fcAddress')).to_contain_text('32909')
            expect(page.locator('#fcContact')).to_contain_text('Alex Test · 5550101000 · 1,458 sqft')
            expect(page.locator('#fcFinancials')).to_contain_text('$183,817')
            expect(page.locator('#fcFinancials')).to_contain_text('$97,575')
            expect(page.locator('#fcFinancials')).to_contain_text('ARV NEEDS REVIEW')
            self.assertEqual(page.locator('.fc-stage').count(), 6)
            self.assertEqual(page.locator('.fc-stage-heading[aria-expanded="true"]').count(), 1)
            expect(page.locator('#fcStageBody0')).to_contain_text("Hey Alex, this is John. I'm calling about your listing on Eldron Blvd SE. Is that still available?")
            expect(page.locator('#fcStageBody0')).to_contain_text("What's the story on that one?")
            expect(page.locator('#fcStageBody0')).not_to_contain_text('621')
            # Jump directly to Offer and back; stages collapse without auto-advance.
            page.locator('#fcStageButton4').click()
            expect(page.locator('#fcStageBody4')).to_contain_text('Preliminary target')
            expect(page.locator('#fcStageBody4')).to_contain_text('18% profit margin')
            expect(page.locator('#fcStageBody4 .fc-question')).to_contain_text('around $98,000')
            expect(page.locator('#fcStageBody4')).to_contain_text('Review sold comps')
            for label, script in [
                ('Agent rejects offer', 'I understand. Would you be willing to present it if I put it in writing?'),
                ('Agent declines to present it', 'What number do you think the seller would seriously consider?'),
            ]:
                response = page.locator('#fcStageBody4 details').filter(has=page.get_by_text(label, exact=True))
                response.locator('summary').click()
                expect(response.locator('.fc-script')).to_have_text(script)
            page.locator('#fcStageButton4').click()
            self.assertEqual(page.locator('.fc-stage-heading[aria-expanded="true"]').count(), 0)
            original_financials = page.locator('#fcFinancials').inner_text()
            page.locator('#fcStageButton1').click()
            self.assertEqual(page.locator('[data-repair]').count(), 9)
            condition_questions = page.locator('#fcStageBody1 details').first
            condition_questions.locator('summary').click()
            expect(condition_questions).to_contain_text('Has anybody had a contractor look at it or gotten an estimate on the repairs?')
            page.locator('[data-repair="roof"]').select_option('Replace')
            page.locator('#fc_condition_notes').fill('Needs a roof, ask for photos')
            page.locator('#fcStageButton2').click()
            seller_questions = page.locator('#fcStageBody2 details').first
            seller_questions.locator('summary').click()
            self.assertEqual(seller_questions.locator('.fc-script').all_text_contents(), [
                'Are they trying to get it sold pretty quickly, or are they in no hurry?',
                'Is anybody living there now, or is it vacant?', 'Have they had any offers on it yet?',
                'If yes, what happened with those?',
            ])
            page.locator('#fc_seller_situation').fill('Estate sale')
            page.locator('#fc_timeline').fill('Next month')
            page.locator('#fcStageButton3').click()
            page.locator('#fc_agent_arv').fill('999999')
            page.locator('#fc_agent_repairs').fill('0')
            expect(page.locator('#fcAgentArv')).to_have_text('$999,999')
            self.assertEqual(page.locator('#fcFinancials').inner_text(), original_financials)
            page.locator('[data-review]').check()
            expect(page.locator('#fcFinancials')).to_contain_text('preliminary')
            page.locator('#fc_general_notes').fill('Agent has another fixer next week')
            page.locator('[data-future]').check()
            page.locator('[data-mode="callback"]').click()
            self.assertEqual(page.locator('.fc-stage').count(), 4)
            expect(page.locator('#fc_general_notes')).to_have_value('Agent has another fixer next week')
            page.locator('#fcStageButton1').click()
            expect(page.locator('#fcStageBody1')).to_contain_text('preliminary target')
            expect(page.locator('#fcStageBody1 .fc-question')).to_contain_text('around $98,000')
            page.locator('[data-mode="initial"]').click()
            expect(page.locator('#fcStageBody3')).to_be_visible()
            page.locator('[data-mode="callback"]').click()
            expect(page.locator('#fcStageBody1')).to_be_visible()
            # Collapsed state and the Numbers shortcut preserve the other mode's place.
            page.locator('#fcStageButton1').click()
            page.locator('[data-mode="initial"]').click()
            expect(page.locator('#fcStageBody3')).to_be_visible()
            page.locator('[data-mode="callback"]').click()
            self.assertEqual(page.locator('.fc-stage-heading[aria-expanded="true"]').count(), 0)
            page.locator('#fcStageButton2').click()
            page.locator('[data-action="numbers"]').click()
            expect(page.locator('#fcStageBody3')).to_be_visible()
            page.locator('[data-mode="callback"]').click()
            expect(page.locator('#fcStageBody2')).to_be_visible()
            for outcome in ['offer_ready', 'need_information', 'follow_up', 'no_deal']:
                page.locator(f'[data-outcome="{outcome}"]').click()
                expect(page.locator(f'[data-outcome="{outcome}"]')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('#fc_next_action')).to_be_visible()
            page.locator('[data-outcome="follow_up"]').click()
            page.locator('#fc_next_action').fill('Call Friday for comp photos')
            page.locator('#fc_follow_up_date').fill('2026-11-06')
            page.locator('[data-action="save"]').click()
            expect(page.locator('#fcSaveStatus')).to_have_text('Saved to this property')
            # Failed save stays visible, retains edits and prevents Save & close.
            fail_save = True
            page.locator('#fc_general_notes').fill('Keep this edit on failure')
            page.locator('[data-action="close"]').last.click()
            expect(page.locator('#fcSaveStatus')).to_contain_text('Not saved')
            expect(modal).to_be_visible()
            fail_save = False
            page.locator('[data-action="save"]').click()
            expect(page.locator('#fcSaveStatus')).to_have_text('Saved to this property')
            # Fixed header, scroll body, footer and mobile width.
            before = page.locator('#fcFinancials').bounding_box()['y']
            page.locator('.fc-scroll').evaluate('el => el.scrollTop = el.scrollHeight')
            self.assertEqual(page.locator('#fcFinancials').bounding_box()['y'], before)
            page.screenshot(path=str(self.folder / 'desktop.png'))
            if os.environ.get('HUD_SCREENSHOTS'):
                destination = Path(os.environ['HUD_SCREENSHOTS'])
                destination.mkdir(parents=True, exist_ok=True)
                modal.screenshot(path=str(destination / 'fixer-hud-desktop.png'))
            page.set_viewport_size({'width': 390, 'height': 844})
            expect(page.locator('#fcFinancials')).to_be_in_viewport()
            expect(page.locator('#fixerCallHud footer')).to_be_in_viewport()
            self.assertTrue(page.locator('.fc-window').evaluate('el => el.scrollWidth <= el.clientWidth'))
            self.assertTrue(page.locator('.fc-scroll').evaluate('el => el.scrollWidth <= el.clientWidth'))
            page.screenshot(path=str(self.folder / 'mobile.png'))
            if os.environ.get('HUD_SCREENSHOTS'):
                modal.screenshot(path=str(destination / 'fixer-hud-mobile.png'))
            # Reopening reads disk, not only the draft. Second property has no inherited numbers.
            page.locator('[data-action="close"]').first.click()
            page.evaluate("openFixerCallHud('fixer_b')")
            expect(page.locator('#fcFinancials')).to_contain_text('Unknown')
            expect(page.locator('#fc_general_notes')).to_have_value('')
            page.locator('#fcStageButton4').click()
            expect(page.locator('#fcStageBody4')).to_contain_text('No valid Cash MAO')
            page.locator('[data-action="close"]').first.click()
            page.evaluate("openFixerCallHud('fixer_a')")
            expect(page.locator('#fc_general_notes')).to_have_value('Keep this edit on failure')
            page.locator('#fcStageButton1').click()
            expect(page.locator('[data-repair="roof"]')).to_have_value('Replace')
            expect(page.locator('#fc_condition_notes')).to_have_value('Needs a roof, ask for photos')
            # A recorded verification plus the caller's review permits a final amount.
            page.locator('[data-action="close"]').first.click()
            updated = copy.deepcopy(self.fixers)
            updated[0]['underwriting']['arv_verification_status'] = 'ARV_VERIFIED'
            self.fixers_file.write_text(json.dumps(updated), encoding='utf-8')
            page.evaluate('(fixers) => { allFixers = fixers; }', updated)
            page.evaluate("openFixerCallHud('fixer_a')")
            expect(page.locator('#fcFinancials')).to_contain_text('ARV VERIFIED')
            expect(page.locator('#fcFinancials')).to_contain_text('preliminary')
            page.locator('[data-action="numbers"]').click()
            page.locator('[data-review]').check()
            expect(page.locator('#fcFinancials')).to_contain_text('reviewed')
            page.locator('#fcStageButton4').click()
            expect(page.locator('#fcStageBody4')).to_contain_text('Reviewed offer · $97,575')
            offer_script = "With the work it needs, I'm coming in around $98,000. Think there's any chance the seller would consider that?"
            expect(page.locator('#fcStageBody4 .fc-question')).to_have_text(offer_script)
            page.locator('[data-mode="callback"]').click()
            page.locator('#fcStageButton1').click()
            expect(page.locator('#fcStageBody1 .fc-question')).to_have_text(offer_script)
            expect(page.locator('#fcStageBody1 .fc-target')).to_have_text('Reviewed offer · $97,575')
            page.locator('[data-mode="initial"]').click()
            expect(page.locator('#fcStageBody4')).to_be_visible()
            # Any underwriting change invalidates the previous review.
            page.locator('[data-action="close"]').first.click()
            updated[0]['underwriting']['offer_price'] = 90000
            self.fixers_file.write_text(json.dumps(updated), encoding='utf-8')
            page.evaluate('(fixers) => { allFixers = fixers; }', updated)
            page.evaluate("openFixerCallHud('fixer_a')")
            expect(page.locator('#fcFinancials')).to_contain_text('preliminary')
            page.locator('[data-action="close"]').first.click()
            # Missing photo evidence takes precedence over an old verified label.
            updated[0]['underwriting']['arv_verification'] = {'comp_photos_reviewed': False}
            self.fixers_file.write_text(json.dumps(updated), encoding='utf-8')
            page.evaluate('(fixers) => { allFixers = fixers; }', updated)
            page.evaluate("openFixerCallHud('fixer_a')")
            expect(page.locator('#fcFinancials')).to_contain_text('MISSING COMP PHOTOS')
            expect(page.locator('#fcFinancials')).to_contain_text('preliminary')
            # A 407flips report can have a different margin than stale legacy fields.
            page.locator('[data-action="close"]').first.click()
            updated[0]['underwriting_407flips'] = {'mao_breakdown': {
                'arv': 300000, 'tier1_max_offer_mao': 90000, 'flipper_profit_14pct': 42000,
                'closing_cost_2pct': 6000, 'carrying_cost_2pct': 6000, 'agent_commission_5pct': 15000}}
            self.fixers_file.write_text(json.dumps(updated), encoding='utf-8')
            page.evaluate('(fixers) => { allFixers = fixers; }', updated)
            page.evaluate("openFixerCallHud('fixer_a')")
            expect(page.locator('#fcFinancials')).to_contain_text('$300,000')
            page.locator('#fcStageButton4').click()
            expect(page.locator('#fcStageBody4')).to_contain_text('14% profit margin')
            # Invalid input remains unsaved until corrected, with no false save status.
            page.locator('[data-action="numbers"]').click()
            page.locator('#fc_agent_arv').fill('-1')
            page.locator('[data-action="save"]').click()
            expect(page.locator('#fcSaveStatus')).to_contain_text('Not saved')
            page.locator('#fc_agent_arv').fill('400000')
            page.locator('[data-action="save"]').click()
            expect(page.locator('#fcSaveStatus')).to_have_text('Saved to this property')
            self.assertEqual(errors, [])
            self.assertFalse(any(method != 'GET' and not path.endswith(('/call-hud', '/call-hud/agent-scenario')) for method, path in requests))
            browser.close()


if __name__ == '__main__':
    unittest.main()
