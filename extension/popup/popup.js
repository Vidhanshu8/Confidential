const DEFAULTS = {
  candleSec: 60, emaFast: 9, emaSlow: 21, rsiPeriod: 14, rsiLow: 30, rsiHigh: 70, notify: true,
  backendUrl: 'http://localhost:8000', dashboardUrl: 'http://localhost:4300',
};
const $ = (id) => document.getElementById(id);
const NUM = ['candleSec', 'emaFast', 'emaSlow', 'rsiPeriod', 'rsiLow', 'rsiHigh'];

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

async function send(msg) {
  const tab = await activeTab();
  try {
    return await chrome.tabs.sendMessage(tab.id, msg);
  } catch {
    $('status').innerHTML = 'Not available on this page. <span class="sub">Reload the tab (the extension only loads into pages opened after it was installed). Chrome pages like chrome:// cannot be used.</span>';
    return undefined;
  }
}

async function refreshStatus() {
  const st = await send({ type: 'status' });
  if (!st) return;
  if (!st.watching) {
    $('status').innerHTML = `<b>${st.host}</b><div class="sub">Not watching. Click "Pick price element" and then the price on the page.</div>`;
    return;
  }
  $('status').innerHTML = `<b>${st.host}</b><div>Price: ${st.price ?? '–'} · Signal: <b>${st.action ?? '…'}</b></div>
    <div class="sub">${st.have}/${st.need} candles collected</div>`;
}

async function loadSettings() {
  const { settings } = await chrome.storage.sync.get('settings');
  const s = { ...DEFAULTS, ...(settings || {}) };
  for (const k of NUM) $(k).value = s[k];
  $('notify').checked = s.notify;
  $('backendUrl').value = s.backendUrl;
  $('dashboardUrl').value = s.dashboardUrl;
  return s;
}

$('pick').onclick = async () => {
  await send({ type: 'pick' });
  window.close();
};
$('toggle').onclick = () => send({ type: 'togglePanel' });
$('dash').onclick = async () => {
  const s = await loadSettings();
  chrome.tabs.create({ url: s.dashboardUrl });
};
$('save').onclick = async () => {
  const s = {};
  for (const k of NUM) s[k] = Number($(k).value);
  s.notify = $('notify').checked;
  s.backendUrl = $('backendUrl').value.trim() || DEFAULTS.backendUrl;
  s.dashboardUrl = $('dashboardUrl').value.trim() || DEFAULTS.dashboardUrl;
  if (NUM.some((k) => !Number.isFinite(s[k]) || s[k] <= 0)) return ($('err').textContent = 'All numbers must be positive.');
  if (s.emaFast >= s.emaSlow) return ($('err').textContent = 'EMA fast must be smaller than EMA slow.');
  if (s.rsiLow >= s.rsiHigh) return ($('err').textContent = 'RSI oversold must be below overbought.');
  $('err').textContent = '';
  await chrome.storage.sync.set({ settings: s });
  $('save').textContent = 'Saved ✓';
  setTimeout(() => ($('save').textContent = 'Save'), 1200);
};

loadSettings();
refreshStatus();
