// Service worker: badge text per tab, desktop notifications, and syncing candles to the local backend.
const DEFAULT_BACKEND = 'http://localhost:8000';
const BADGE = {
  'STRONG BUY': { text: 'BUY+', color: '#0f9d58' },
  BUY: { text: 'BUY', color: '#34a853' },
  HOLD: { text: 'HOLD', color: '#777777' },
  SELL: { text: 'SELL', color: '#ea4335' },
  'STRONG SELL': { text: 'SEL+', color: '#b31412' },
  WAIT: { text: '…', color: '#999999' },
  EXIT: { text: 'EXIT', color: '#dc2626' },
};

const syncChains = new Map(); // instrument key -> promise of its last sync request

async function backendUrl() {
  const { settings } = await chrome.storage.sync.get('settings');
  return ((settings && settings.backendUrl) || DEFAULT_BACKEND).replace(/\/+$/, '');
}

// Login token from the popup, kept per backend URL in chrome.storage.local (never synced) and only sent to that URL.
async function jsonHeaders(url) {
  const { authTokens } = await chrome.storage.local.get('authTokens');
  const t = authTokens && authTokens[url];
  return t ? { 'Content-Type': 'application/json', Authorization: `Bearer ${t}` } : { 'Content-Type': 'application/json' };
}

// The toolbar icon opens / hides the panel on the page (everything lives in the panel; there is no separate popup).
chrome.action.onClicked.addListener(async (tab) => {
  try {
    await chrome.tabs.sendMessage(tab.id, { type: 'togglePanel' });
  } catch {
    chrome.notifications.create({
      type: 'basic',
      iconUrl: chrome.runtime.getURL('icons/icon128.png'),
      title: 'Trade Signal Assistant',
      message: 'The panel can\'t open on this tab. Reload the tab (pages opened before the extension loaded need it); browser pages like chrome:// can\'t be used.',
    });
  }
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const tabId = sender.tab && sender.tab.id;

  if (msg.type === 'badge' && tabId != null) {
    const b = BADGE[msg.action] || { text: '', color: '#777777' };
    chrome.action.setBadgeText({ tabId, text: msg.action ? b.text : '' });
    chrome.action.setBadgeBackgroundColor({ tabId, color: b.color });
  }

  if (msg.type === 'notify') {
    chrome.notifications.create({
      type: 'basic',
      iconUrl: chrome.runtime.getURL('icons/icon128.png'),
      title: `${msg.action} — ${msg.site}`,
      message: `${msg.price}\n${msg.reason || ''}\nSuggestion only. Verify before trading.`,
      priority: 1,
    });
  }

  // Forward candles to the Python backend. Done here (not in the page) to avoid page CORS / CSP rules.
  // Requests are chained per instrument so a history reset can never land after the candles that follow it
  // (that race used to leave a stray candle from the previous instrument in the backend).
  if (msg.type === 'sync') {
    const k = (msg.payload && msg.payload.key) || '';
    const prev = syncChains.get(k) || Promise.resolve();
    const run = prev.then(async () => {
      try {
        const url = await backendUrl();
        const res = await fetch(`${url}/api/ingest`, {
          method: 'POST',
          headers: await jsonHeaders(url),
          body: JSON.stringify(msg.payload),
        });
        let body = null;
        try {
          body = await res.json();
        } catch {}
        reply({ ok: res.ok, status: res.status, body });
      } catch (e) {
        reply({ ok: false, error: String(e) });
      }
    });
    syncChains.set(k, run);
    run.finally(() => { if (syncChains.get(k) === run) syncChains.delete(k); });
    return true; // async reply
  }

  if (msg.type === 'orderbook') {
    (async () => {
      try {
        const url = await backendUrl();
        const res = await fetch(`${url}/api/orderbook`, {
          method: 'POST',
          headers: await jsonHeaders(url),
          body: JSON.stringify(msg.payload),
        });
        reply({ ok: res.ok });
      } catch (e) {
        reply({ ok: false, error: String(e) });
      }
    })();
    return true;
  }

  if (msg.type === 'live') {
    // fire-and-forget: the forming candle for the dashboard's live chart
    backendUrl()
      .then(async (url) => fetch(`${url}/api/live`, { method: 'POST', headers: await jsonHeaders(url), body: JSON.stringify(msg.payload) }))
      .catch(() => {});
    return false;
  }

  // Generic backend call for the content script (pages can't call localhost themselves because of CORS / CSP).
  if (msg.type === 'api') {
    (async () => {
      try {
        const url = await backendUrl();
        const res = await fetch(`${url}${msg.path}`, {
          method: msg.method || 'GET',
          headers: await jsonHeaders(url),
          body: msg.body !== undefined && msg.method && msg.method !== 'GET' ? JSON.stringify(msg.body) : undefined,
        });
        let body = null;
        try {
          body = await res.json();
        } catch {}
        reply({ ok: res.ok, status: res.status, body });
      } catch (e) {
        reply({ ok: false, error: String(e) });
      }
    })();
    return true;
  }

  if (msg.type === 'backendUrl') {
    backendUrl().then((url) => reply({ url }));
    return true;
  }
});
