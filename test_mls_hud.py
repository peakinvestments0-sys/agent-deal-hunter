"""MLS HUD regressions. All writes use temporary records; no scheduler or outreach starts.

Run: python -m unittest test_mls_hud -v
Browser checks use Playwright when installed. Set HUD_SCREENSHOTS to save UI captures.
"""
import ast
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from urllib.parse import urlparse

from fastapi.testclient import TestClient
import server
from src import storage
from src.deal_calculator import calculate_buy_box, generate_setup_call_hud

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parent


class HudTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for name, path in {
            'BASE_DIR': self.folder, 'DATA_DIR': self.folder,
            'STATE_FILE': self.folder / 'state.json',
            'CUSTOM_AGENTS_FILE': self.folder / 'custom.json',
        }.items():
            self.stack.enter_context(patch.object(storage, name, str(path)))
        self.agent = {
            'agent_id': 'hud_fixture', 'full_name': 'Alex Test', 'brokerage': 'Example Realty',
            'primary_address': '123 Sunshine Way', 'primary_price': 250000,
            'notes': 'Keep existing contact notes.', 'county': 'TEST',
            'listings': [{'address': '123 Sunshine Way', 'listing_price': 250000,
                          'estimated_value': 400000, 'sqft': 1500, 'year_built': 1980}],
        }
        Path(storage.CUSTOM_AGENTS_FILE).write_text(json.dumps({'hud_fixture': self.agent}), encoding='utf-8')
        self.manager = storage.AgentDataManager()
        self.stack.enter_context(patch.object(server, 'data_manager', self.manager))
        self.client = TestClient(server.app)  # No lifespan: no scheduler, tunnel, email or SMS.

    def calculate(self, **changes):
        payload = {'agent_name': 'Alex Test', 'property_address': '123 Sunshine Way',
                   'listing_price': 250000, 'estimated_value': 400000}
        return self.client.post('/api/deal/calculate', json={**payload, **changes}).json()

    def test_calculator_formula_is_unchanged(self):
        original = subprocess.check_output(['git', 'show', 'HEAD:src/deal_calculator.py'], cwd=ROOT, text=True)
        def formula(source):
            return ast.dump(next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == 'calculate_buy_box'))
        self.assertEqual(formula(original), formula((ROOT / 'src/deal_calculator.py').read_text(encoding='utf-8')))
        self.assertEqual(calculate_buy_box(250000, 400000)['formula_mao'], 225100)

    def test_scripts_and_valid_offer(self):
        data = self.calculate()
        self.assertEqual([s['title'] for s in data['hud']['steps']],
                         ['Connect', 'Property & Seller', 'Numbers', 'Is There a Deal?', 'Agent Connection'])
        self.assertIn('Hey Alex, this is John.', data['hud']['steps'][0]['script'])
        self.assertEqual(data['hud']['offer_amount'], data['buy_box']['formula_mao'])
        self.assertIn('before they hit the market?', data['hud']['transition'])
        self.assertIn('happy to talk about', data['hud']['steps'][4]['representation'])
        self.assertNotIn('both sides of the commission', json.dumps(data['hud']))

    def test_missing_and_invalid_offers_are_not_quoted(self):
        self.assertIsNone(self.calculate(listing_price=0, estimated_value=0)['hud']['offer_amount'])
        self.assertIsNone(self.calculate(estimated_value=10000)['hud']['offer_amount'])
        for value in [0, -1, float('nan'), float('inf'), None]:
            box = {**calculate_buy_box(250000, 400000), 'formula_mao': value}
            self.assertIsNone(generate_setup_call_hud('', '', 0, box)['offer_amount'])

    def test_notes_persist_without_touching_underwriting_or_contact_notes(self):
        before = self.calculate()['buy_box']
        values = {'agent_arv': '999999', 'agent_repairs': '0', 'seller_asking': '260000',
                  'price_flexibility': 'Some room', 'seller_motivation': 'Inherited',
                  'property_condition': 'Original roof', 'off_market_opportunities': 'Vacant fixer next month',
                  'follow_up_notes': 'Check in Friday', 'has_off_market': True,
                  'open_to_deals': True, 'follow_up_needed': True}
        response = self.client.post('/api/agent/hud_fixture/edit', json={'hud_notes': {'123 sunshine way': values}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['agent']['notes'], self.agent['notes'])
        self.manager.refresh()
        self.assertEqual(self.manager.get_agent('hud_fixture')['hud_notes']['123 sunshine way'], values)
        self.assertEqual(self.calculate()['buy_box'], before)
        self.assertEqual(self.manager.get_agent('hud_fixture')['listings'], self.agent['listings'])
        self.client.post('/api/agent/hud_fixture/edit', json={'hud_notes': {'another property': {'agent_arv': '500000'}}})
        self.manager.refresh()
        self.assertEqual(len(self.manager.get_agent('hud_fixture')['hud_notes']), 2)
        self.assertTrue(self.manager.get_agent('hud_fixture')['hud_notes']['123 sunshine way']['follow_up_needed'])

    def test_csv_agent_notes_survive_refresh(self):
        Path(storage.CUSTOM_AGENTS_FILE).write_text('{}', encoding='utf-8')
        (self.folder / 'fixture.csv').write_text('fixture', encoding='utf-8')
        with patch.object(storage, 'parse_real_estate_csv', side_effect=lambda _: [copy.deepcopy(self.agent)]):
            self.manager.refresh()
            self.client.post('/api/agent/hud_fixture/edit', json={'hud_notes': {'123 sunshine way': {'agent_repairs': '35000'}}})
            self.manager.refresh()
            self.assertEqual(self.manager.get_agent('hud_fixture')['hud_notes']['123 sunshine way']['agent_repairs'], '35000')

    @unittest.skipUnless(sync_playwright, 'Playwright not installed')
    def test_browser_paths_notes_and_responsive_layout(self):
        html = (ROOT / 'frontend/index.html').read_text(encoding='utf-8')
        html = re.sub(r'<script src="/app.js[^\"]*"></script>', '', html)
        errors = []
        fail_save = False
        legacy_hud = False
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={'width': 1366, 'height': 900}, device_scale_factor=1)
            page.on('pageerror', lambda error: errors.append(str(error)))
            def route_local(route):
                request = route.request
                path = urlparse(request.url).path
                if path == '/':
                    route.fulfill(status=200, content_type='text/html', body=html)
                elif path.startswith('/api/'):
                    if fail_save and path.endswith('/edit'):
                        route.fulfill(status=500, content_type='application/json', body='{"detail":"Temporary error"}')
                    else:
                        response = self.client.request(request.method, path, content=request.post_data,
                                                       headers={'Content-Type': 'application/json'})
                        body = response.content
                        if legacy_hud and path == '/api/deal/calculate':
                            data = response.json()
                            data['hud'] = {'steps': [
                                {'step_num': number, 'title': 'Old script', 'script': 'Old prompt'}
                                for number in range(1, 6)
                            ]}
                            body = json.dumps(data)
                        route.fulfill(status=response.status_code, content_type='application/json', body=body)
                else:
                    route.fulfill(status=404, body='')
            page.route('http://hud.test/**', route_local)
            page.goto('http://hud.test/', wait_until='load')
            page.add_script_tag(content=(ROOT / 'frontend/app.js').read_text(encoding='utf-8'))
            page.evaluate('(agent) => { allAgents = [agent]; }', self.manager.get_agent('hud_fixture'))
            # A server left running before the redesign must not crash on missing arrays.
            legacy_hud = True
            alerts = []
            def dismiss_legacy_alert(dialog):
                alerts.append(dialog.message)
                dialog.accept()
            page.once('dialog', dismiss_legacy_alert)
            page.evaluate("openNegotiationHud('hud_fixture')")
            self.assertEqual(len(alerts), 1)
            self.assertIn('server is out of date', alerts[0])
            expect(page.locator('#negotiationModal')).not_to_be_visible()
            legacy_hud = False
            page.evaluate("openNegotiationHud('hud_fixture')")
            expect(page.locator('#negotiationModal')).to_be_visible()
            self.assertEqual(page.locator('.hud-stage-heading[aria-expanded="true"]').count(), 1)
            expect(page.locator('#hudStageBody1')).to_be_visible()
            for stage in [2, 3, 4, 5, 1]:
                page.locator(f'#hudStageButton{stage}').click()
                expect(page.locator(f'#hudStageBody{stage}')).to_be_visible()
                self.assertEqual(page.locator('.hud-stage-heading[aria-expanded="true"]').count(), 1)
            # Direct relationship route from the opening; no questionnaire or offer required.
            page.locator('.hud-nav button').click()
            expect(page.locator('#hudConnectionQuestion')).to_be_visible()
            page.locator('#hudStageButton4').click()
            page.locator('.hud-pass').click()
            expect(page.locator('#hudTransition')).to_be_visible()
            expect(page.locator('#hudConnectionQuestion')).not_to_be_visible()
            page.locator('#hudStageButton4').click()
            page.locator('#hudPursue').click()
            expect(page.locator('#hudOfferConversation')).to_contain_text('$225,100')
            page.locator('#hudOfferConversation summary').nth(1).click()
            expect(page.locator('#hudOfferConversation')).to_contain_text('70% of the fixed-up value')
            page.locator('#hudOfferConversation button').click()
            expect(page.locator('#hudConnectionQuestion')).to_be_visible()
            # Agent input cannot affect our four financial values.
            financials = page.locator('.hud-financials').inner_text()
            page.locator('#hudStageButton3').click()
            page.locator('#hudNote_agent_arv').fill('999999')
            page.locator('#hudNote_agent_repairs').fill('0')
            page.locator('#hudNote_seller_asking').fill('260000')
            page.locator('#hudNote_price_flexibility').fill('Some room')
            page.locator('#hudNote_off_market_opportunities').fill('A vacant fixer next month')
            for key in ['has_off_market', 'open_to_deals', 'follow_up_needed']:
                page.locator('#hudNote_' + key).check()
            page.wait_for_function("document.getElementById('hudNotesStatus').textContent === 'Saved to agent'")
            self.assertEqual(page.locator('.hud-financials').inner_text(), financials)
            self.manager.refresh()
            saved = self.manager.get_agent('hud_fixture')['hud_notes']['123 sunshine way']
            self.assertEqual(saved['agent_arv'], '999999')
            self.assertTrue(saved['open_to_deals'])
            # Failure is visible and retry preserves the edit.
            fail_save = True
            page.locator('#hudNote_follow_up_notes').fill('Friday at 10')
            page.wait_for_function("document.getElementById('hudNotesStatus').textContent.includes('Not saved')")
            fail_save = False
            page.locator('#hudSaveNotes').click()
            page.wait_for_function("document.getElementById('hudNotesStatus').textContent === 'Saved to agent'")
            # Close/reopen through a fresh agent fetch to exercise persisted notes.
            page.evaluate("closeModal('negotiationModal'); hudDrafts.clear()")
            page.evaluate('(agent) => { allAgents = [agent]; }', self.manager.get_agent('hud_fixture'))
            page.evaluate("openNegotiationHud('hud_fixture')")
            page.locator('#hudStageButton3').click()
            expect(page.locator('#hudNote_agent_arv')).to_have_value('999999')
            expect(page.locator('#hudNote_follow_up_needed')).to_be_checked()
            expect(page.locator('#hudNote_follow_up_notes')).to_have_value('Friday at 10')
            # Reuse the real analyzer's selected values and selected rule for this property.
            page.evaluate("closeModal('negotiationModal'); openLoiAnalyzer('hud_fixture'); setLoiRule('margin'); closeModal('loiAnalyzerModal')")
            page.evaluate("openNegotiationHud('hud_fixture')")
            page.locator('#hudStageButton4').click()
            page.locator('#hudPursue').click()
            expect(page.locator('#hudMao')).to_have_text('$255,500')
            expect(page.locator('#hudOfferConversation')).to_contain_text('15% profit margin')
            # Open the response to inspect the explanation visually as well.
            page.locator('#hudOfferConversation summary').nth(1).click()
            self.capture(page, 'mls-hud-offer.png')
            page.locator('.hud-pass').click()
            page.locator('#hudStageBody5 > details').first.click()
            self.capture(page, 'mls-hud-connection.png')
            # Header and relationship shortcut must stay put while the body scrolls.
            before = page.locator('.hud-financials').bounding_box()['y']
            page.locator('#hudScrollArea').evaluate('el => el.scrollTop = el.scrollHeight')
            self.assertEqual(page.locator('.hud-financials').bounding_box()['y'], before)
            expect(page.locator('.hud-nav button')).to_be_in_viewport()
            page.set_viewport_size({'width': 390, 'height': 844})
            page.locator('#hudStageButton4').click()
            self.capture(page, 'mls-hud-mobile.png')
            self.assertTrue(page.locator('.hud-window').evaluate('el => el.scrollWidth <= el.clientWidth'))
            self.assertTrue(page.locator('#hudScrollArea').evaluate('el => el.scrollWidth <= el.clientWidth'))
            expect(page.locator('.hud-nav button')).to_be_in_viewport()
            expect(page.locator('.hud-footer')).to_be_in_viewport()
            # No matching calculator result: don't carry another listing's offer over.
            page.evaluate("closeModal('negotiationModal'); allAgents[0].primary_address = 'Missing listing'; allAgents[0].primary_price = 0")
            page.evaluate("openNegotiationHud('hud_fixture')")
            expect(page.locator('#hudMao')).to_have_text('\u2014')
            page.locator('#hudStageButton4').click()
            page.locator('#hudPursue').click()
            expect(page.locator('#hudOfferConversation')).to_contain_text('No valid cash offer')
            self.assertEqual(errors, [])
            browser.close()

    @staticmethod
    def capture(page, name):
        destination = os.environ.get('HUD_SCREENSHOTS')
        if destination:
            folder = Path(destination)
            folder.mkdir(parents=True, exist_ok=True)
            page.locator('#negotiationModal').screenshot(path=str(folder / name))


if __name__ == '__main__':
    unittest.main()
