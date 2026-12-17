"""Opt-in browser verification against the real application on port 8001.

RUN_LIVE_FIXER_HUD=1 python -m unittest test_fixer_call_hud_live -v
Only the selected property's call notes are edited. Original notes are restored
after checking persistence; concurrent edits prevent cleanup rather than being lost.
"""
import json
import os
from pathlib import Path
import unittest
from urllib.parse import quote
from urllib.request import urlopen

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parent
BASE_URL = 'http://127.0.0.1:8001'


def get_json(path):
    with urlopen(BASE_URL + path, timeout=10) as response:
        return json.load(response)


@unittest.skipUnless(os.environ.get('RUN_LIVE_FIXER_HUD') == '1', 'Explicit opt-in required for the running app')
class LiveFixerHudTests(unittest.TestCase):
    def test_existing_eldron_property_load_save_reopen_and_modes(self):
        fixers_file = ROOT / 'data/on_market_fixers.json'
        queue_file = ROOT / 'data/drip_queue_log.json'
        notes_file = ROOT / 'data/fixer_call_hud.json'
        property_before = fixers_file.read_bytes()
        queue_before = queue_file.read_bytes()
        notes_before = notes_file.read_bytes() if notes_file.exists() else None
        written_bytes = None
        selected = next(f for f in get_json('/api/fixers') if f.get('address', '').startswith('621 Eldron Blvd SE'))
        endpoint = '/api/fixers/' + quote(selected['id'], safe='') + '/call-hud'
        original = get_json(endpoint)
        if notes_before is None:
            self.assertIsNone(original['record'])
        calls, alerts, errors = [], [], []
        fail_load = False
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={'width': 1366, 'height': 900})
                page.on('dialog', lambda dialog: (alerts.append(dialog.message), dialog.accept()))
                page.on('pageerror', lambda error: errors.append(str(error)))
                def guard(route):
                    request = route.request
                    if request.method != 'GET' and not (request.method == 'PUT' and request.url.endswith(endpoint)):
                        self.fail('Unexpected live mutation: ' + request.method + ' ' + request.url)
                    if request.url.endswith(endpoint):
                        calls.append((request.method, request.url))
                        if fail_load and request.method == 'GET':
                            route.fulfill(status=500, content_type='application/json', body='{"detail":"Test load failure"}')
                            return
                    route.continue_()
                page.route(BASE_URL + '/api/**', guard)
                page.goto(BASE_URL, wait_until='domcontentloaded')
                page.locator('#btnDeskLauren').click()
                button = page.locator('[data-fixer-call-id="' + selected['id'] + '"]')
                expect(button).to_be_visible()
                # An actual browser open request goes to the real backend, including
                # the comma in this property's ID, rather than the isolated fixture.
                button.click()
                modal = page.locator('#fixerCallHud')
                expect(modal).to_be_visible()
                expect(page.locator('#fcAddress')).to_contain_text('621 Eldron Blvd SE')
                expect(page.locator('#fcFinancials')).to_contain_text('$97,575')
                if original['record'] is None:
                    expect(page.locator('#fcSaveStatus')).to_have_text('No call notes saved yet')
                    expect(page.locator('#fc_general_notes')).to_have_value('')
                marker = 'Temporary verification: Eldron call notes persist across both call modes.'
                page.locator('#fc_general_notes').fill(marker)
                page.locator('[data-action="save"]').click()
                expect(page.locator('#fcSaveStatus')).to_have_text('Saved to this property')
                written_bytes = notes_file.read_bytes()
                self.assertEqual(get_json(endpoint)['record']['notes']['general_notes'], marker)
                page.locator('[data-mode="callback"]').click()
                expect(page.locator('#fc_general_notes')).to_have_value(marker)
                self.assertEqual(page.locator('.fc-stage').count(), 4)
                page.locator('[data-mode="initial"]').click()
                expect(page.locator('#fc_general_notes')).to_have_value(marker)
                self.assertEqual(page.locator('.fc-stage').count(), 6)
                page.locator('[data-action="close"]').first.click()
                expect(modal).not_to_be_visible()
                # Reload the entire application to discard all in-memory drafts.
                page.reload(wait_until='domcontentloaded')
                page.locator('#btnDeskLauren').click()
                button.click()
                expect(modal).to_be_visible()
                expect(page.locator('#fc_general_notes')).to_have_value(marker)
                expect(page.locator('#fcSaveStatus')).to_have_text('Saved to this property')
                if os.environ.get('HUD_SCREENSHOTS'):
                    destination = Path(os.environ['HUD_SCREENSHOTS'])
                    destination.mkdir(parents=True, exist_ok=True)
                    modal.screenshot(path=str(destination / 'fixer-hud-live-eldron.png'))
                page.locator('[data-action="close"]').first.click()
                # Loading failure must never initialize/overwrite notes or underwriting.
                puts_before = sum(method == 'PUT' for method, _ in calls)
                fail_load = True
                button.click()
                page.wait_for_function('!document.getElementById("fixerCallHud") || document.getElementById("fixerCallHud").hidden')
                expect(page.locator('[data-fixer-call-id="' + selected['id'] + '"]')).to_be_enabled()
                page.wait_for_timeout(700)
                self.assertTrue(alerts and 'Could not load call notes' in alerts[-1])
                self.assertEqual(sum(method == 'PUT' for method, _ in calls), puts_before)
                self.assertEqual(fixers_file.read_bytes(), property_before)
                self.assertEqual(notes_file.read_bytes(), written_bytes)
                fail_load = False
                button.click()
                expect(modal).to_be_visible()
                expect(page.locator('#fc_general_notes')).to_have_value(marker)
                page.locator('[data-action="close"]').first.click()
                self.assertEqual(errors, [])
                self.assertEqual(fixers_file.read_bytes(), property_before)
                self.assertEqual(queue_file.read_bytes(), queue_before)
                self.assertTrue(any(method == 'GET' for method, _ in calls))
                self.assertTrue(any(method == 'PUT' for method, _ in calls))
                print('\nLive Eldron HUD: GET/PUT succeeded; reload, both modes, and failure isolation verified.')
                browser.close()
        finally:
            # Remove only our temporary edit. Preserve any concurrent real changes.
            if written_bytes is not None and notes_file.exists() and notes_file.read_bytes() == written_bytes:
                if notes_before is None:
                    notes_file.unlink()
                else:
                    notes_file.write_bytes(notes_before)


if __name__ == '__main__':
    unittest.main()
