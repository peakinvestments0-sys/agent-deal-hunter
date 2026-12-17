"""Isolated call HUD tests: temporary records, no lifespan or live outreach."""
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
from src import land_call_hud as hud, lana_engine

ROOT = Path(__file__).resolve().parent


class LandHudTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.lots_file = self.folder / 'lots.json'
        self.notes_file = self.folder / 'calls.json'
        self.stack.enter_context(patch.object(lana_engine, 'LOTS_DATA_FILE', str(self.lots_file)))
        self.stack.enter_context(patch.object(hud, 'NOTES_FILE', self.notes_file))
        self.stack.enter_context(patch.object(lana_engine, 'get_build_cost_psf', return_value=(120, 'Test market')))
        self.stack.enter_context(patch.object(hud, 'load_land_comps', return_value={}))
        self.lots = [{
            'id': 'lot_a', 'address': '123 Sunshine Way, Palm Bay, FL 32909', 'city': 'Palm Bay', 'county': 'BREVARD',
            'parcel_id': 'TEST-PARCEL-1', 'lot_acres': .23, 'lot_sqft': 10018.8, 'days_on_market': 72,
            'agent_name': 'Alex Test', 'agent_phone': '5550101000', 'agent_email': 'alex@example.test',
            'notes': 'Existing property note', 'remarks': 'Agent says it is buildable.', 'list_price': 100000,
            'status': 'NEW', 'messages': [], 'underwriting': lana_engine.calculate_residual_land_value(
                list_price=100000, county='BREVARD', planned_sqft=2000, finished_newbuild_value=400000,
                builder_profit_pct=.18, fees_pct=.04),
        }, {'id': 'lot_b', 'address': '', 'parcel_id': 'PARCEL-ONLY', 'status': 'NEW'}]
        # Use a target with cents to check exact display versus rounded speech.
        self.lots[0]['underwriting']['offer_price'] = 62374.25
        self.write_lots()
        self.original = self.lots_file.read_bytes()
        self.client = TestClient(server.app)  # No context manager: no scheduler/tunnel.
        self.protected = {p: p.read_bytes() for p in [ROOT / 'data/drip_queue_log.json',
                          ROOT / 'frontend/fixer-call-hud.js', ROOT / 'frontend/fixer-call-hud.css',
                          ROOT / 'src/deal_calculator.py']}
        self.addCleanup(self.assert_protected)

    def assert_protected(self):
        for path, before in self.protected.items():
            self.assertEqual(path.read_bytes(), before, str(path))

    def write_lots(self):
        self.lots_file.write_text(json.dumps(self.lots), encoding='utf-8')

    def endpoint(self, key='lot_a'):
        return f'/api/lana/lots/{key}/call-hud'

    def scenario_payload(self, **changes):
        self.lots[0]['underwriting'] = lana_engine.calculate_residual_land_value(
            list_price=100000, county='BREVARD', planned_sqft=2000, finished_newbuild_value=400000,
            builder_profit_pct=.18, fees_pct=.04)
        self.write_lots()
        return {'agent_resale': 450000, 'agent_site_costs': 0, 'agent_land_value': 200000,
                'underwriting': copy.deepcopy(self.lots[0]['underwriting']), **changes}

    def test_records_validation_and_buildability(self):
        self.assertEqual(self.client.get(self.endpoint()).json()['lot']['id'], 'lot_a')
        self.assertIsNone(self.client.get(self.endpoint()).json()['record'])
        payload = {'agent_name': 'New Agent', 'agent_phone': '123', 'agent_email': 'new@example.test',
                   'checklist': {'water': 'Well Required', 'sewer': 'Septic Required', 'buildability': 'Needs Verification'},
                   'lot_notes': 'Agent statement only', 'buildability_concerns': 'Confirm setbacks', 'utility_notes': 'Check capacity',
                   'seller_motivation': 'Inherited', 'previous_offers': 'One fell through', 'seller_timing': 'Next month',
                   'price_flexibility': 'Some room', 'agent_land_value': 75000, 'agent_resale': 400000,
                   'agent_site_costs': 8000, 'follow_up_date': '2026-11-06', 'general_notes': 'Call Friday',
                   'next_action': 'Ask for survey', 'open_to_land': True, 'stages': {'initial': 3, 'callback': 2}}
        for outcome in ['offer_ready', 'need_information', 'follow_up', 'no_deal']:
            saved = self.client.put(self.endpoint(), json={**payload, 'outcome': outcome})
            self.assertEqual(saved.status_code, 200, saved.text)
            record = self.client.get(self.endpoint()).json()['record']
            for key, value in {**payload, 'outcome': outcome}.items():
                if key != 'checklist':
                    self.assertEqual(record['notes'][key], value)
            self.assertEqual(record['notes']['checklist']['water'], 'Well Required')
            self.assertFalse(record['notes']['independent_review'])
        saved_bytes = self.notes_file.read_bytes()
        for invalid in [{'underwriting': {'max_payable': 1}}, {'agent_resale': 0}, {'agent_site_costs': -1},
                        {'agent_land_value': 1e20}, {'checklist': {'water': 'Maybe'}}, {'outcome': 'sent'},
                        {'follow_up_date': 'wrong'}, {'stages': {'callback': 4}}, {'checklist': {'buildability': 'Verified'}}]:
            self.assertEqual(self.client.put(self.endpoint(), json=invalid).status_code, 422, str(invalid))
        self.assertEqual(self.notes_file.read_bytes(), saved_bytes)
        verified = {'checklist': {'buildability': 'Verified'}, 'independent_review': True,
                    'verification_notes': 'City zoning, dimensions, access, utilities and environmental review, 2026-10-29'}
        self.assertEqual(self.client.put(self.endpoint(), json=verified).status_code, 200)
        self.assertEqual(self.client.put(self.endpoint(), json={**verified, 'verification_notes': ' '}).status_code, 422)
        self.assertEqual(self.client.put(self.endpoint(), json={**verified, 'checklist': {'buildability': 'Verified', 'access': 'Issue'}}).status_code, 422)
        self.client.put(self.endpoint('lot_b'), json={'general_notes': 'Other lot'})
        self.assertEqual(self.client.get(self.endpoint()).json()['record']['notes']['verification_notes'], verified['verification_notes'])
        self.assertEqual(self.client.get(self.endpoint('missing')).status_code, 404)
        self.assertEqual(self.client.put(self.endpoint('missing'), json={}).status_code, 404)
        self.assertEqual(self.lots_file.read_bytes(), self.original)

    def test_save_failures_preserve_records(self):
        self.client.put(self.endpoint(), json={'general_notes': 'Keep this'})
        before = self.notes_file.read_bytes()
        with patch.object(hud.os, 'replace', side_effect=OSError('Disk unavailable')):
            self.assertEqual(self.client.put(self.endpoint(), json={'general_notes': 'New'}).status_code, 500)
        self.assertEqual(self.notes_file.read_bytes(), before)
        self.assertEqual(list(self.folder.glob('*.tmp')), [])
        self.notes_file.write_text('broken JSON', encoding='utf-8')
        self.assertEqual(self.client.get(self.endpoint()).status_code, 500)
        self.assertEqual(self.client.put(self.endpoint(), json={}).status_code, 500)
        self.assertEqual(self.notes_file.read_text(), 'broken JSON')
        self.assertEqual(self.lots_file.read_bytes(), self.original)

    def test_comp_comparison_uses_recorded_sales_without_default_values(self):
        county = {'county_benchmarks': {'median_vacant_lot_price': 65000}, 'total_vacant_sales_found': 12,
                  'neighborhood_benchmarks': {'ABC': {'median_vacant_lot_price': 54000, 'vacant_count': 3}}}
        self.lots[0]['neighborhood_code'] = 'ABC'
        self.write_lots()
        with patch.object(hud, 'load_land_comps', return_value={'BREVARD': county}):
            self.assertEqual(self.client.get(self.endpoint()).json()['land_comparison']['value'], 54000)
            county['neighborhood_benchmarks']['ABC']['vacant_count'] = 0
            self.assertEqual(self.client.get(self.endpoint()).json()['land_comparison']['value'], 65000)
            county['total_vacant_sales_found'] = 0
            self.assertIsNone(self.client.get(self.endpoint()).json()['land_comparison'])
        self.assertIsNone(self.client.get(self.endpoint()).json()['land_comparison'])

    def test_scenarios_use_existing_calculator_and_preserve_all_data(self):
        payload = self.scenario_payload()
        before = self.lots_file.read_bytes()
        self.client.put(self.endpoint(), json={'general_notes': 'Keep call notes'})
        notes_before = self.notes_file.read_bytes()
        with patch.object(lana_engine, 'calculate_residual_land_value', wraps=lana_engine.calculate_residual_land_value) as calculator:
            response = self.client.post(self.endpoint() + '/agent-scenario', json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(calculator.call_count, 2)
        result = response.json()
        self.assertEqual(result['max_payable'], lana_engine.calculate_residual_land_value(
            list_price=100000, county='BREVARD', planned_sqft=2000, finished_newbuild_value=450000)['max_payable'])
        self.assertEqual(result['benchmark'], 90000)
        self.assertEqual(result['label'], 'HYPOTHETICAL / UNVERIFIED')
        self.assertEqual(result['missing_inputs'], [])
        changed_land = self.client.post(self.endpoint() + '/agent-scenario', json={**payload, 'agent_land_value': 9999999}).json()
        self.assertEqual(changed_land['max_payable'], result['max_payable'])
        for changes, expected in [({'agent_site_costs': 5000}, 'no separate site-cost input'),
                                  ({'agent_site_costs': None}, 'site-preparation estimate'),
                                  ({'agent_resale': None}, 'resale estimate')]:
            partial = self.client.post(self.endpoint() + '/agent-scenario', json={**payload, **changes}).json()
            self.assertIsNone(partial['max_payable'])
            self.assertIn(expected, '; '.join(partial['missing_inputs']))
        self.assertEqual(self.lots_file.read_bytes(), before)
        self.assertEqual(self.notes_file.read_bytes(), notes_before)
        self.lots[0]['underwriting']['max_payable'] += 1
        self.write_lots()
        self.assertEqual(self.client.post(self.endpoint() + '/agent-scenario', json=payload).status_code, 409)
        payload['underwriting'] = self.lots[0]['underwriting']
        self.assertIn('no longer reproduce', str(self.client.post(self.endpoint() + '/agent-scenario', json=payload).json()))
        payload = self.scenario_payload()
        for key in ['builder_profit_pct', 'planned_sqft', 'fees']:
            invalid = copy.deepcopy(payload['underwriting'])
            invalid.pop(key)
            self.lots[0]['underwriting'] = invalid
            self.write_lots()
            partial = self.client.post(self.endpoint() + '/agent-scenario', json={**payload, 'underwriting': invalid}).json()
            self.assertIsNone(partial['max_payable'])
            self.assertIn(key.replace('_', ' '), str(partial['missing_inputs']))
        self.lots[0]['underwriting'] = {**payload['underwriting'], 'pricing_rule': 'FALLBACK_60_PCT'}
        self.write_lots()
        partial = self.client.post(self.endpoint() + '/agent-scenario', json={**payload, 'underwriting': self.lots[0]['underwriting']}).json()
        self.assertIsNone(partial['max_payable'])
        self.assertIn('fallback', str(partial['missing_inputs']))

    def test_browser_workflow_persistence_missing_data_and_mobile(self):
        html = (ROOT / 'frontend/index.html').read_text(encoding='utf-8')
        html = re.sub(r'<script src="[^\"]+"[^>]*></script>', '', html)
        html = html.replace('tailwind.config =', 'window.tailwind = {}; tailwind.config =')
        requests, errors, alerts = [], [], []
        fail_save = fail_load = False
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width': 1366, 'height': 900})
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('dialog', lambda dialog: (alerts.append(dialog.message), dialog.accept()))
            def route_local(route):
                request = route.request
                path = urlparse(request.url).path
                requests.append((request.method, path))
                if path == '/':
                    route.fulfill(content_type='text/html', body=html)
                elif path.startswith('/api/lana/lots/') and '/call-hud' in path:
                    if (fail_save and request.method == 'PUT') or (fail_load and request.method == 'GET'):
                        route.fulfill(status=500, content_type='application/json', body='{}')
                    else:
                        response = self.client.request(request.method, path, content=request.post_data, headers={'Content-Type': 'application/json'})
                        route.fulfill(status=response.status_code, content_type='application/json', body=response.content)
                elif path == '/land-call-hud.css':
                    route.fulfill(content_type='text/css', body=(ROOT / 'frontend/land-call-hud.css').read_text())
                else:
                    route.fulfill(status=404, body='')
            page.route('**/*', route_local)
            def load_app():
                page.goto('http://land.test/', wait_until='load')
                page.add_style_tag(content='.hidden { display: none !important; }')
                for name in ['app.js', 'land-call-hud.js']:
                    page.add_script_tag(content=(ROOT / 'frontend' / name).read_text(encoding='utf-8'))
                page.evaluate('(lots) => { allLots = lots; renderLots(lots); document.getElementById("lanaDeskView").classList.remove("hidden"); }', self.lots)
            load_app()
            page.locator('[data-land-call-id="lot_a"]').click()
            modal = page.locator('#landCallHud')
            expect(modal).to_be_visible()
            expect(page.locator('#lotDetails_lot_a')).not_to_be_visible()
            expect(page.locator('#lcAddress')).to_contain_text('123 Sunshine Way')
            expect(page.locator('#lcContact')).to_contain_text('Alex Test')
            expect(page.locator('#lcFinancials')).to_contain_text('$400,000')
            expect(page.locator('#lcFinancials')).to_contain_text('$80,000')
            expect(page.locator('#lcFinancials')).to_contain_text('$72,000')
            expect(page.locator('#lcBuildability')).to_have_text('🟡 NEEDS VERIFICATION')
            self.assertEqual(page.locator('.lc-stage').count(), 6)
            self.assertEqual(page.locator('.lc-stage-heading[aria-expanded="true"]').count(), 1)
            expect(page.locator('#lcStageBody0')).to_contain_text("Hey Alex, this is John. I'm calling about your lot on Sunshine Way. Is that still available?")
            expect(page.locator('#lcStageBody0')).not_to_contain_text('123')
            page.locator('#lcPropertyInfo').locator('..').locator('summary').click()
            expect(page.locator('#lcPropertyInfo')).to_contain_text('TEST-PARCEL-1')
            expect(page.locator('#lcPropertyInfo')).to_contain_text('0.23 acres')
            page.locator('#lcExistingNotes').locator('..').locator('summary').click()
            expect(page.locator('#lcExistingNotes')).to_contain_text('Existing property note')
            page.locator('#lcStageButton4').click()
            expect(page.locator('#lcStageBody4')).to_contain_text('$62,374.25')
            expect(page.locator('#lcStageBody4 .lc-question')).to_contain_text('around $62,000')
            for title in ["That's too low", 'How did you get that number?', "Seller won't accept it", "Won't present it", 'Seller might consider it']:
                expect(page.locator('#lcStageBody4')).to_contain_text(title)
            page.locator('#lcStageButton1').click()
            self.assertEqual(page.locator('[data-checklist]').count(), 10)
            expect(page.locator('[data-checklist="buildability"] option[value="Verified"]')).to_have_attribute('disabled', '')
            page.locator('[data-checklist="water"]').select_option('Well Required')
            page.locator('[data-checklist="sewer"]').select_option('Septic Required')
            page.locator('#lc_lot_notes').fill('Confirm utility capacity')
            page.get_by_text('Buildability concerns / independent review', exact=True).click()
            page.locator('#lc_verification_notes').fill('Independent review of applicable city and county constraints, 2026-10-29')
            expect(page.locator('#lcBuildability')).to_contain_text('NEEDS VERIFICATION')
            page.locator('[data-review]').check()
            expect(page.locator('#lcBuildability')).to_contain_text('NEEDS VERIFICATION')
            page.locator('[data-checklist="buildability"]').select_option('Verified')
            expect(page.locator('#lcBuildability')).to_contain_text('VERIFIED BUILDABLE')
            page.locator('[data-review]').uncheck()
            expect(page.locator('[data-checklist="buildability"]')).to_have_value('Needs Verification')
            page.locator('[data-checklist="buildability"]').select_option('Known Issue')
            expect(page.locator('#lcBuildability')).to_contain_text('KNOWN ISSUE')
            page.locator('[data-checklist="buildability"]').select_option('Needs Verification')
            page.locator('#lcStageButton2').click()
            expect(page.locator('#lcStageBody2')).to_contain_text('60–89 days')
            expect(page.locator('#lcStageBody2')).to_contain_text('cash offer')
            page.locator('#lc_seller_motivation').fill('Inherited')
            page.locator('#lc_seller_timing').fill('Next month')
            page.locator('#lc_previous_offers').fill('One fell through')
            page.locator('#lcStageButton3').click()
            financial_before = page.locator('#lcFinancials').inner_text()
            page.locator('#lc_agent_resale').fill('450000')
            page.locator('#lc_agent_site_costs').fill('8000')
            page.locator('#lc_agent_land_value').fill('150000')
            page.get_by_role('button', name='Calculate Using Agent Estimates').click()
            expect(page.locator('#lcScenarioStatus')).to_contain_text('no separate site-cost input')
            expect(page.locator('#lcComparison')).to_contain_text('HYPOTHETICAL / UNVERIFIED')
            expect(page.locator('#lcComparison')).to_contain_text('$90,000')
            self.assertEqual(page.locator('#lcFinancials').inner_text(), financial_before)
            page.locator('#lc_general_notes').fill('Agent may have another lot')
            page.locator('[data-future]').check()
            page.locator('[data-mode="callback"]').click()
            self.assertEqual(page.locator('.lc-stage').count(), 4)
            page.locator('#lcStageButton1').click()
            expect(page.locator('#lcStageBody1')).to_contain_text("Looking at everything, I'm coming in around $62,000.")
            page.locator('[data-mode="initial"]').click()
            expect(page.locator('#lcStageBody3')).to_be_visible()
            expect(page.locator('#lc_agent_resale')).to_have_value('450000')
            page.locator('[data-mode="callback"]').click()
            expect(page.locator('#lcStageBody1')).to_be_visible()
            for key, script in [
                ('offer_ready', "Sounds good. I'll put the offer together and send it over."),
                ('need_information', 'Alright, let me confirm a few things about the lot and get back with you.'),
                ('follow_up', 'Fair enough. Mind if I check back if the lot is still available?'),
                ('no_deal', 'Gotcha. If anything changes or you come across another buildable lot, keep me in mind.')]:
                page.locator(f'[data-outcome="{key}"]').click()
                expect(page.locator(f'[data-outcome="{key}"]')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('#lcStageBody3')).to_contain_text(script)
            page.locator('#lc_next_action').fill('Check Friday')
            page.locator('#lc_follow_up_date').fill('2026-11-06')
            page.locator('[data-action="save"]').click()
            expect(page.locator('#lcSaveStatus')).to_have_text('Saved to this lot')
            fail_save = True
            page.locator('#lc_general_notes').fill('Keep this failed edit')
            page.locator('[data-action="close"]').last.click()
            expect(modal).to_be_visible()
            expect(page.locator('#lcSaveStatus')).to_contain_text('Not saved')
            fail_save = False
            page.locator('[data-action="save"]').click()
            expect(page.locator('#lcSaveStatus')).to_have_text('Saved to this lot')
            page.locator('[data-mode="initial"]').click()
            page.locator('#lc_agent_resale').fill('-1')
            page.locator('[data-action="save"]').click()
            expect(page.locator('#lcSaveStatus')).to_contain_text('Not saved')
            page.locator('#lc_agent_resale').fill('450000')
            page.locator('[data-action="save"]').click()
            expect(page.locator('#lcSaveStatus')).to_have_text('Saved to this lot')
            page.locator('[data-action="close"]').first.click()
            # Full page reload proves disk persistence rather than draft reuse.
            load_app()
            page.locator('[data-land-call-id="lot_a"]').click()
            expect(page.locator('#lcStageBody3')).to_be_visible()
            expect(page.locator('#lc_general_notes')).to_have_value('Keep this failed edit')
            expect(page.locator('#lc_agent_resale')).to_have_value('450000')
            page.locator('[data-mode="callback"]').click()
            expect(page.locator('#lcStageBody3')).to_be_visible()
            expect(page.locator('#lc_follow_up_date')).to_have_value('2026-11-06')
            page.locator('[data-mode="initial"]').click()
            page.locator('#lcStageButton1').click()
            expect(page.locator('[data-checklist="water"]')).to_have_value('Well Required')
            expect(page.locator('#lc_lot_notes')).to_have_value('Confirm utility capacity')
            top_y = page.locator('#lcFinancials').bounding_box()['y']
            page.locator('.lc-scroll').evaluate('el => el.scrollTop = el.scrollHeight')
            self.assertEqual(page.locator('#lcFinancials').bounding_box()['y'], top_y)
            destination = Path(os.environ.get('HUD_SCREENSHOTS', str(self.folder)))
            destination.mkdir(parents=True, exist_ok=True)
            page.locator('#lcStageButton0').click()
            modal.screenshot(path=str(destination / 'land-hud-desktop.png'))
            page.set_viewport_size({'width': 390, 'height': 844})
            expect(page.locator('#lcFinancials')).to_be_in_viewport()
            expect(page.locator('#landCallHud footer')).to_be_in_viewport()
            self.assertTrue(page.locator('.lc-window').evaluate('el => el.scrollWidth <= el.clientWidth'))
            self.assertTrue(page.locator('.lc-scroll').evaluate('el => el.scrollWidth <= el.clientWidth'))
            modal.screenshot(path=str(destination / 'land-hud-mobile.png'))
            page.locator('[data-action="close"]').first.click()
            page.evaluate("openLandCallHud('lot_b')")
            expect(page.locator('#lcFinancials')).to_contain_text('Unknown')
            expect(page.locator('#lc_general_notes')).to_have_value('')
            expect(page.locator('#lcStageBody0')).to_contain_text('parcel PARCEL-ONLY')
            expect(page.locator('#lcStageBody0')).not_to_contain_text('Sunshine')
            page.locator('#lcStageButton4').click()
            expect(page.locator('#lcStageBody4')).to_contain_text('No valid target offer')
            page.locator('[data-action="close"]').first.click()
            fail_load = True
            count_before = sum(method == 'PUT' for method, _ in requests)
            page.locator('[data-land-call-id="lot_a"]').click()
            expect(modal).not_to_be_visible()
            expect(page.locator('[data-land-call-id="lot_a"]')).to_be_enabled()
            self.assertTrue(alerts and 'Could not load land call notes' in alerts[-1])
            self.assertEqual(sum(method == 'PUT' for method, _ in requests), count_before)
            self.assertEqual(errors, [])
            self.assertFalse(any(method != 'GET' and '/call-hud' not in path for method, path in requests))
            self.assertEqual(self.lots_file.read_bytes(), self.original)
            browser.close()


if __name__ == '__main__':
    unittest.main()
