const element = (id) => document.getElementById(id);
let state = null;
let codeExpiry;

function ownerHeaders() {
  if (!state?.pc) return {};
  try {
    const key = JSON.parse(localStorage.getItem('igris-settings') || '{}').apiKey;
    return key ? { Authorization: 'Bearer ' + key } : {};
  } catch {
    return {};
  }
}

async function request(path, body) {
  const headers = ownerHeaders();
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const result = await fetch('/companion/' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  });
  const data = await result.json();
  if (!result.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the pairing code.');
  return data;
}

function showStatus(message) {
  element('status').textContent = message;
}

function populate(id, items) {
  const list = element(id);
  list.replaceChildren();
  for (const item of items) {
    const row = document.createElement('li');
    const detail = document.createElement('small');
    row.textContent = item.title;
    detail.textContent = item.status || item.kind;
    row.append(detail);
    list.append(row);
  }
  if (!items.length) {
    const empty = document.createElement('li');
    empty.textContent = 'Nothing to show yet.';
    list.append(empty);
  }
}

async function refresh() {
  state = await request('session');
  element('pc').hidden = !state.pc;
  element('phone').hidden = state.pc || state.paired || !state.https;
  element('activity').hidden = !state.pc && !state.paired;
  if (state.pc || state.paired) {
    const activity = await request('activity');
    for (const id of ['tasks', 'jobs', 'notifications']) populate(id, activity[id]);
    showStatus(state.pc ? 'Connected to the local Igris backend.' : 'This device is paired.');
  } else {
    showStatus(state.https ? 'Enter a new code from the Igris PC.' : 'Open the private HTTPS address to pair this device.');
  }
}

async function handle(action) {
  try {
    await action();
  } catch (error) {
    showStatus(error instanceof Error ? error.message : 'Could not connect to Igris.');
  }
}

element('generate').addEventListener('click', () => void handle(async () => {
  const data = await request('code', {});
  clearTimeout(codeExpiry);
  element('pair-code').textContent = data.code;
  showStatus('New code ready. Pair a phone within five minutes.');
  codeExpiry = setTimeout(() => { element('pair-code').textContent = 'Code expired.'; }, data.expires_in * 1000);
}));

element('revoke').addEventListener('click', () => void handle(async () => {
  if (!confirm('Disconnect all paired devices and invalidate the current code?')) return;
  await request('revoke', {});
  clearTimeout(codeExpiry);
  element('pair-code').textContent = '';
  showStatus('Paired devices disconnected.');
}));

element('redeem').addEventListener('submit', (event) => {
  event.preventDefault();
  void handle(async () => {
    await request('redeem', { code: element('code').value.trim() });
    element('code').value = '';
    await refresh();
  });
});

element('refresh').addEventListener('click', () => void handle(refresh));
setInterval(() => {
  if (document.visibilityState === 'visible' && (state?.pc || state?.paired)) void handle(refresh);
}, 15000);
void handle(refresh);
