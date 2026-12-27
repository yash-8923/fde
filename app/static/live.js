/* Connects ui.html to the real API. Loaded after the inline script; replaces its mock actions.
 * All server text is escaped here because the page renders with innerHTML. */
const PAGE = 20;
const LANG = { en: 'English', hinglish: 'Hinglish', hi: 'Hindi', ta: 'Tamil' };
const RESCUE = ['reattempt', 'address', 'prepaid'];
const chatId = (location.pathname.match(/^\/chat\/(c_[0-9a-f]+)/) || [])[1];
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const time = v => v ? new Date(v).toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
let total = 0, detail = null, lastDetail = '', lastChat = '';
const EMPTY = { id: '', name: 'No conversation selected', brand: '', awb: '', reason: '', state: '', language: 'English',
  owner: 'Agent', messages: [], timeline: [], tmsWrites: [] };

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} :
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (res.status === 401 && !path.endsWith('/login')) openLoginModal();
  if (!res.ok) throw new Error('Request failed (' + res.status + ')');
  return res.json();
}

function uiState(state, outcome) {
  if (state === 'handoff') return 'Needs attention';
  if (state === 'opted_out') return 'Opted out';
  if (state === 'resolved' && RESCUE.includes(outcome)) return 'Rescued';
  if (state === 'resolved' || state === 'closed') return 'Closed';
  return 'Active';
}

function toMessage(m) {
  return { id: m.id, sender: m.from === 'human' ? 'ops' : m.from, senderLabel: m.from === 'human' ? 'Ops' : 'AI Agent',
    text: esc(m.text), time: time(m.at), status: 'sent' };
}

function toRow(r) {
  return { id: r.id, name: esc(r.customer_name), brand: esc(r.brand), awb: esc(r.awb), reason: esc(r.reason_code),
    state: uiState(r.state, r.outcome), language: LANG[r.lang] || esc(r.lang), owner: r.owner === 'human' ? 'Human' : 'Agent',
    messages: [], timeline: [], tmsWrites: [] };
}

getSelected = () => detail || conversations.find(c => c.id === appState.selectedId) || EMPTY;
getFilteredConversations = () => conversations;

const drawList = renderList;
renderList = () => {
  const page = appState.page;
  appState.page = 1;                       // the server already sliced the page
  appState.pageSize = PAGE;
  drawList();
  appState.page = page;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  $('listCountLabel').textContent = total + ' shown';
  $('pageInfo').textContent = 'Page ' + page + ' of ' + pages;
  $('prevPageBtn').disabled = page <= 1;
  $('nextPageBtn').disabled = page >= pages;
};

async function loadList() {
  const p = new URLSearchParams({ limit: PAGE, offset: (appState.page - 1) * PAGE });
  const fields = { q: 'filterSearch', state: 'filterState', reason: 'filterReason', lang: 'filterLanguage',
    owner: 'filterOwner', outcome: 'filterOutcome' };
  for (const [key, id] of Object.entries(fields)) if ($(id).value && $(id).value !== 'All') p.set(key, $(id).value);
  if (appState.needsAttnOnly) p.set('attention', 'true');
  if (appState.showTestTenants) p.set('scope', 'all');
  const data = await api('/api/console/conversations?' + p);
  total = data.total;
  conversations = data.conversations.map(toRow);
  if (!appState.selectedId && conversations.length) appState.selectedId = conversations[0].id;
  renderList();
}

async function loadDetail() {
  const id = appState.selectedId;
  if (!id) return renderDetail();
  const d = await api('/api/console/conversations/' + id);
  if (id !== appState.selectedId) return;   // the user picked another chat while we waited
  const snapshot = JSON.stringify(d);
  if (snapshot === lastDetail) return;      // no redraw, so the scroll position stays
  lastDetail = snapshot;
  const cv = d.conversation;
  detail = { ...toRow({ ...cv, customer_name: d.ndr.customer?.name, brand: d.ndr.brand }),
    messages: d.messages.map(toMessage),
    timeline: d.timeline.map(t => ({ time: time(t.at), event: esc(t.type === 'message' ? t.from + ': ' + t.text :
      t.kind + ' ' + (t.detail ? JSON.stringify(t.detail) : '')) })),
    tmsWrites: d.writes.map(w => ({ time: time(w.created_at), endpoint: esc(w.action), status: esc(w.status + (w.error ? ' ' + w.error : '')),
      payload: esc(JSON.stringify(w.body)) })) };
  renderDetail();
}

async function loadMetrics() {
  const p = new URLSearchParams({ hours: appState.timeframe === '24h' ? 24 : 168 });
  if (appState.showTestTenants) p.set('scope', 'all');
  const m = await api('/api/console/metrics?' + p);
  const median = m.time_to_resolve_minutes.median;
  $('metricContacted').textContent = m.contacted;
  $('metricResolved').textContent = m.resolved;
  $('metricRescued').textContent = m.rescued_pct == null ? '-' : m.rescued_pct + '%';
  $('metricTime').textContent = median == null ? '-' : median + 'm';
}

const fail = e => showToast(e.message);
const refresh = () => Promise.all([loadList(), loadDetail(), loadMetrics()]).catch(fail);

applyFilters = () => { appState.page = 1; loadList().catch(fail); };
changePage = delta => { appState.page += delta; loadList().catch(fail); };
selectConversation = id => { appState.selectedId = id; detail = null; lastDetail = ''; renderList(); renderDetail(); loadDetail().catch(fail); };
toggleTestTenants = checked => { appState.showTestTenants = checked; appState.page = 1; refresh(); };
setTimeframe = tf => {
  appState.timeframe = tf;
  for (const [id, key] of [['tf24h', '24h'], ['tf7d', '7d']])
    $(id).className = 'px-3 py-1 text-xs font-medium rounded-md ' + (tf === key ? 'bg-tealMain text-white' : 'text-slate-600');
  loadMetrics().catch(fail);
};

async function act(path, body) {
  if (!appState.selectedId) return;
  try { await api('/api/console/conversations/' + appState.selectedId + path, body); } catch (e) { fail(e); }
  lastDetail = '';
  await refresh();
}
toggleTakeOver = () => act(getSelected().owner === 'Human' ? '/release' : '/takeover', {});
sendOpsMessage = e => {
  e.preventDefault();
  const text = $('opsReplyInput').value.trim();
  if (!text) return;
  $('opsReplyInput').value = '';
  act('/messages', { text });
};
confirmCloseChat = () => { closeConfirmDialog(); act('/close', {}); };
copyChatLink = () => navigator.clipboard.writeText(location.origin + '/chat/' + appState.selectedId)
  .then(() => showToast('Link copied'), () => showToast('Copy failed'));
handleLogin = async e => {
  e.preventDefault();
  try { await api('/api/console/login', { password: $('loginPasswordInput').value }); closeLoginModal(); refresh(); }
  catch (err) { fail(err); }
};

/* ---- customer chat: /chat/{id} ---- */
const consoleSwitch = switchView;
switchView = view => {
  if (view === 'chat' && !chatId) {
    if (appState.selectedId) window.open('/chat/' + appState.selectedId, '_blank');
    return;
  }
  consoleSwitch(view);
};

let chatData = null, pending = [];
getCustomer = () => ({ ...EMPTY, brand: chatData?.conversation.brand || '',
  state: chatData ? uiState(chatData.conversation.state, '') : '',
  language: LANG[chatData?.conversation.lang] || 'English',
  messages: [...(chatData?.messages || []).map(toMessage), ...pending] });

function drawChat() {
  renderCustomerChat();
  const state = chatData?.conversation.state;
  $('custHeaderSub').textContent = 'Delivery support';
  $('custHeaderStatus').innerHTML = state === 'opted_out' ? getStateBadgeHtml('Opted out') : '';
}

async function loadChat() {
  const d = await api('/api/chat/' + chatId + '/messages');
  const snapshot = JSON.stringify(d);
  if (snapshot === lastChat) return;
  lastChat = snapshot;
  chatData = d;
  drawChat();
}

async function deliver(msg) {
  msg.status = 'sending';
  drawChat();
  try {
    await api('/api/chat/' + chatId + '/messages', { text: msg.raw });
    pending = pending.filter(m => m !== msg);
    lastChat = '';
    await loadChat();
  } catch (e) {
    msg.status = 'error';
    drawChat();
  }
}
dispatchCustomerText = raw => {
  const msg = { id: 'p' + Date.now(), sender: 'customer', raw, text: esc(raw), time: time(Date.now()) };
  pending.push(msg);
  deliver(msg);
};
retryMessage = id => { const msg = pending.find(m => m.id === id); if (msg) deliver(msg); };

/* ---- start ---- */
conversations = [];
appState.selectedId = '';
function options(id, label, pairs) {
  $(id).innerHTML = `<option value="All">${label}: All</option>` + pairs.map(([v, t]) => `<option value="${v}">${t}</option>`).join('');
}

window.addEventListener('DOMContentLoaded', () => {
  $('simulateErrorToggle').closest('label').remove();
  $('passwordModeToggle').closest('label').remove();
  if (chatId) {
    getSelected = getCustomer;
    document.querySelector('body > header').remove();
    document.querySelector('#chatView button[title="Back to Ops Console"]').remove();
    $('custReplyInput').maxLength = 1000;
    switchView('chat');
    loadChat().catch(fail);
    setInterval(() => loadChat().catch(() => {}), 3000);
    return;
  }
  $('switchChatBtn').remove();
  options('filterState', 'State', [['collecting,confirming,writing', 'Active'], ['handoff', 'Needs attention'], ['resolved', 'Resolved'], ['closed', 'Closed'], ['opted_out', 'Opted out']]);
  options('filterReason', 'Reason', ['CUSTOMER_NOT_REACHABLE', 'ADDRESS_ISSUE', 'FUTURE_DELIVERY_REQUESTED', 'CUSTOMER_REFUSED', 'COD_NOT_READY'].map(r => [r, r.replaceAll('_', ' ').toLowerCase()]));
  options('filterLanguage', 'Lang', Object.entries(LANG));
  options('filterOwner', 'Owner', [['agent', 'Agent'], ['human', 'Human']]);
  options('filterOutcome', 'Outcome', ['reattempt', 'address', 'prepaid', 'rto', 'opted_out', 'closed_abuse', 'no_response', 'closed_by_human'].map(o => [o, o.replaceAll('_', ' ')]));
  refresh();
  setInterval(() => loadList().then(loadDetail).catch(() => {}), 3000);
  setInterval(() => loadMetrics().catch(() => {}), 15000);
});
