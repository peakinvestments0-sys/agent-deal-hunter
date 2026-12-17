const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const extension = path.join(__dirname, 'chrome_extension');
const read = name => fs.readFileSync(path.join(extension, name), 'utf8');

function background(overrides = {}) {
  const calls = [];
  const chrome = {
    runtime: { getURL: name => `chrome-extension://test/${name}` },
    action: { onClicked: { addListener() {} }, setBadgeText() {}, setTitle() {} },
    windows: {
      create: async options => { calls.push(['window', options]); return { id: 5 }; },
      get: async () => ({ tabs: [{ id: 99 }] }),
      update: async (...args) => calls.push(['focus', ...args]),
    },
    tabs: {
      create: async options => calls.push(['tab', options]),
      update: async (...args) => calls.push(['update', ...args]),
    },
  };
  overrides(chrome);
  const context = vm.createContext({ chrome, console });
  vm.runInContext(read('background.js'), context);
  return { context, calls };
}

function popup(chrome, search = '?tabId=42') {
  let ready;
  const elements = new Map();
  const document = {
    addEventListener: (event, callback) => { ready = callback; },
    getElementById: id => {
      if (!elements.has(id)) elements.set(id, { style: {}, value: '', innerText: '', addEventListener() {} });
      return elements.get(id);
    },
  };
  const context = vm.createContext({
    chrome, document, window: { location: { search } }, URLSearchParams, console,
    setTimeout: (callback, delay) => setTimeout(callback, Math.min(delay, 10)), clearTimeout,
  });
  vm.runInContext(read('popup.js'), context);
  return { ready: () => ready(), elements };
}

test('toolbar uses a worker rather than the failing transient popup', () => {
  const manifest = JSON.parse(read('manifest.json'));
  assert.equal(manifest.background.service_worker, 'background.js');
  assert.equal(manifest.action.default_popup, undefined);
});

test('toolbar captures the Redfin source tab and reuses the desk window', async () => {
  const { context, calls } = background(() => {});
  await context.openDesk({ id: 42 });
  assert.equal(calls[0][1].url, 'chrome-extension://test/popup.html?tabId=42');
  assert.equal(calls[0][1].type, 'popup');
  await context.openDesk({ id: 77 });
  assert.equal(calls.filter(call => call[0] === 'window').length, 1);
  assert.equal(calls.find(call => call[0] === 'update')[2].url, 'chrome-extension://test/popup.html?tabId=77');
});

test('toolbar falls back to a regular extension tab if the window fails', async () => {
  const { context, calls } = background(chrome => {
    chrome.windows.create = async () => { throw new Error('Window unavailable'); };
  });
  await context.openDesk({ id: 42 });
  assert.equal(calls[0][0], 'tab');
  assert.match(calls[0][1].url, /tabId=42$/);
});

test('desk reads the source tab rather than its own newly focused window', async () => {
  const requested = [];
  const ui = popup({
    tabs: {
      get: async id => { requested.push(id); return { id, url: 'https://www.redfin.com/county/444/FL/Charlotte-County' }; },
      query: async () => { throw new Error('Must not query the desk window'); },
      sendMessage: async () => ({ success: true, mode: 'SEARCH_RESULTS', listings: [{ address: '1 Main St' }] }),
    },
  });
  await ui.ready();
  assert.deepEqual(requested, [42]);
  assert.equal(ui.elements.get('bulkCountBadge').innerText, '1 Listings');
  assert.equal(ui.elements.get('loadingBox').style.display, 'none');
});

test('missing content script is reinjected before retrying the scan', async () => {
  let attempts = 0;
  let injections = 0;
  const ui = popup({
    tabs: {
      get: async id => ({ id, url: 'https://www.redfin.com/county/444/FL/Charlotte-County' }),
      sendMessage: async () => {
        if (++attempts === 1) throw new Error('Receiving end does not exist');
        return { success: true, mode: 'SEARCH_RESULTS', listings: [] };
      },
    },
    scripting: { executeScript: async () => { injections++; } },
  });
  await ui.ready();
  assert.equal(injections, 1);
  assert.equal(attempts, 2);
  assert.equal(ui.elements.get('bulkContentBox').style.display, 'block');
});

test('a closed source tab produces a visible error', async () => {
  const ui = popup({ tabs: { get: async () => { throw new Error('No tab with id 42'); } } });
  await ui.ready();
  assert.equal(ui.elements.get('loadingBox').style.display, 'none');
  assert.match(ui.elements.get('alertBox').innerText, /No tab with id 42/);
});

test('injection failures produce a visible error instead of silent callback errors', async () => {
  const ui = popup({
    tabs: {
      get: async id => ({ id, url: 'https://www.redfin.com/' }),
      sendMessage: async () => { throw new Error('No receiver'); },
    },
    scripting: { executeScript: async () => { throw new Error('Cannot access this page'); } },
  });
  await ui.ready();
  assert.equal(ui.elements.get('loadingBox').style.display, 'none');
  assert.match(ui.elements.get('alertBox').innerText, /Cannot access this page/);
});

test('an unresponsive Redfin page times out with a visible recovery message', async () => {
  const ui = popup({
    tabs: {
      get: async id => ({ id, url: 'https://www.redfin.com/' }),
      sendMessage: () => new Promise(() => {}),
    },
    scripting: { executeScript: async () => {} },
  });
  await ui.ready();
  assert.match(ui.elements.get('alertBox').innerText, /Redfin did not respond/);
  assert.equal(ui.elements.get('loadingBox').style.display, 'none');
});

test('reinjection installs one listener, and scraper exceptions are returned to the desk', () => {
  const listeners = [];
  const context = vm.createContext({
    chrome: { runtime: { onMessage: { addListener: callback => listeners.push(callback) } } },
    window: { location: { href: 'https://www.redfin.com/county/444/FL/Charlotte-County' } },
    document: { querySelectorAll: () => { throw new Error('Page is not ready'); } }, console,
  });
  vm.runInContext(read('content.js'), context);
  vm.runInContext(read('content.js'), context);
  assert.equal(listeners.length, 1);
  let response;
  listeners[0]({ action: 'SCRAPE_REDFIN' }, {}, data => { response = data; });
  assert.equal(response.success, false);
  assert.equal(response.error, 'Page is not ready');
});
