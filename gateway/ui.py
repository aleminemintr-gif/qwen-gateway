"""The chat page: one file, no build step, no external assets."""

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Qwen gateway</title>
<style>
  :root { --bg:#0f1115; --panel:#171a21; --line:#252a35; --text:#e6e8ee; --muted:#8b93a7; --accent:#5b8cff; }
  * { box-sizing: border-box; }
  body { margin:0; font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }
  header { display:flex; align-items:center; gap:12px; padding:14px 18px; border-bottom:1px solid var(--line); }
  header h1 { font-size:15px; margin:0; font-weight:600; letter-spacing:.2px; }
  header .spacer { flex:1; }
  header .pill { font-size:12px; color:var(--muted); border:1px solid var(--line); padding:3px 9px; border-radius:99px; }
  main { display:grid; grid-template-columns: 1fr 300px; gap:0; height: calc(100vh - 53px); }
  #chat { display:flex; flex-direction:column; min-height:0; }
  #log { flex:1; overflow-y:auto; padding:18px; display:flex; flex-direction:column; gap:12px; }
  .msg { max-width:760px; padding:10px 13px; border-radius:10px; white-space:pre-wrap; word-wrap:break-word; }
  .user { align-self:flex-end; background:#1d2a4a; }
  .assistant { align-self:flex-start; background:var(--panel); border:1px solid var(--line); }
  .system { align-self:center; color:var(--muted); font-size:13px; }
  form { display:flex; gap:8px; padding:12px; border-top:1px solid var(--line); }
  textarea { flex:1; resize:none; min-height:46px; max-height:180px; padding:11px 12px; border-radius:10px; border:1px solid var(--line); background:var(--panel); color:var(--text); font:inherit; }
  button { padding:0 16px; border-radius:10px; border:1px solid var(--line); background:var(--accent); color:white; font:inherit; font-weight:600; cursor:pointer; }
  button.ghost { background:transparent; color:var(--muted); font-weight:500; }
  aside { border-left:1px solid var(--line); padding:16px; overflow-y:auto; }
  aside h2 { font-size:12px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted); margin:0 0 8px; }
  aside section { margin-bottom:22px; }
  #facts { list-style:none; padding:0; margin:0 0 10px; display:flex; flex-direction:column; gap:6px; }
  #facts li { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:7px 9px; font-size:13px; display:flex; gap:8px; }
  #facts li span { flex:1; }
  #facts button { padding:0 7px; background:transparent; color:var(--muted); border:none; cursor:pointer; }
  input[type=text], input[type=password] { width:100%; padding:9px 10px; border-radius:8px; border:1px solid var(--line); background:var(--panel); color:var(--text); font:inherit; margin-bottom:8px; }
  .row { display:flex; gap:8px; }
  .row button { padding:8px 12px; }
  .small { font-size:12px; color:var(--muted); }
  code { font-size:12px; }
</style>
</head>
<body>
<header>
  <h1>Qwen gateway</h1>
  <span class="pill" id="model">qwen-demo</span>
  <span class="spacer"></span>
  <span class="pill" id="usage">not connected</span>
</header>
<main>
  <div id="chat">
    <div id="log"></div>
    <form id="form">
      <textarea id="input" placeholder="Write a message. Enter sends, Shift+Enter adds a line." autofocus></textarea>
      <button type="submit">Send</button>
    </form>
  </div>
  <aside>
    <section>
      <h2>API key</h2>
      <input type="password" id="key" placeholder="sk-...">
      <div class="row"><button class="ghost" id="save">Save key</button><button class="ghost" id="forget">Forget</button></div>
      <p class="small">Kept in this browser only. The same key works from any OpenAI client at <code>/v1</code>.</p>
    </section>
    <section>
      <h2>Memory</h2>
      <ul id="facts"></ul>
      <input type="text" id="fact" placeholder="A fact to remember">
      <div class="row"><button class="ghost" id="addFact">Add fact</button></div>
      <p class="small">Facts are sent with every request as a system message.</p>
    </section>
    <section>
      <h2>Session</h2>
      <div class="row"><button class="ghost" id="clear">Clear chat</button></div>
    </section>
  </aside>
</main>
<script>
const $ = (id) => document.getElementById(id);
const log = $('log');
let key = localStorage.getItem('gw-key') || '';
let messages = [];
let model = 'qwen-demo';

if (key) { $('key').value = key; refresh(); }

function add(role, text) {
  const el = document.createElement('div');
  el.className = 'msg ' + role;
  el.textContent = text;
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;
  return el;
}

function headers() { return { 'content-type': 'application/json', 'authorization': 'Bearer ' + key }; }

async function refresh() {
  if (!key) return;
  try {
    const me = await fetch('/v1/me', { headers: headers() }).then(r => r.json());
    if (me.error) { $('usage').textContent = me.error.message; return; }
    $('usage').textContent = me.name + ' · ' + me.usage_today.requests + '/' + me.limits.requests_per_day + ' today';
    const mem = await fetch('/v1/memory', { headers: headers() }).then(r => r.json());
    const list = $('facts');
    list.innerHTML = '';
    (mem.facts || []).forEach(f => {
      const li = document.createElement('li');
      const span = document.createElement('span'); span.textContent = f.text;
      const del = document.createElement('button'); del.textContent = '×';
      del.onclick = async () => { await fetch('/v1/memory', { method: 'DELETE', headers: headers() }); refresh(); };
      li.append(span, del); list.appendChild(li);
    });
    const models = await fetch('/v1/models', { headers: headers() }).then(r => r.json());
    if (models.data && models.data[0]) { model = models.data[0].id; $('model').textContent = model; }
  } catch (err) { $('usage').textContent = 'cannot reach the gateway'; }
}

$('save').onclick = () => { key = $('key').value.trim(); localStorage.setItem('gw-key', key); refresh(); };
$('forget').onclick = () => { key = ''; localStorage.removeItem('gw-key'); $('usage').textContent = 'not connected'; };
$('clear').onclick = () => { messages = []; log.innerHTML = ''; };
$('addFact').onclick = async () => {
  const text = $('fact').value.trim(); if (!text) return;
  await fetch('/v1/memory', { method: 'POST', headers: headers(), body: JSON.stringify({ text }) });
  $('fact').value = ''; refresh();
};

$('form').onsubmit = async (event) => {
  event.preventDefault();
  const text = $('input').value.trim();
  if (!text || !key) { if (!key) $('usage').textContent = 'add your API key first'; return; }
  $('input').value = '';
  messages.push({ role: 'user', content: text });
  add('user', text);
  const bubble = add('assistant', '…');
  let answer = '';
  try {
    const res = await fetch('/v1/chat/completions', {
      method: 'POST', headers: headers(),
      body: JSON.stringify({ model, messages, stream: true })
    });
    if (!res.ok || !res.body) {
      const err = await res.json().catch(() => ({ error: { message: res.status + ' ' + res.statusText } }));
      bubble.textContent = err.error ? err.error.message : 'request failed';
      return;
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split('\\n\\n');
      buffer = parts.pop();
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith('data:')) continue;
        const payload = line.slice(5).trim();
        if (payload === '[DONE]') continue;
        try {
          const parsed = JSON.parse(payload);
          const delta = parsed.choices && parsed.choices[0] && parsed.choices[0].delta;
          if (delta && delta.content) { answer += delta.content; bubble.textContent = answer; log.scrollTop = log.scrollHeight; }
        } catch (e) { /* ignore keep-alives */ }
      }
    }
    messages.push({ role: 'assistant', content: answer });
    refresh();
  } catch (err) {
    bubble.textContent = 'connection lost';
  }
};

$('input').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); $('form').requestSubmit(); }
});
</script>
</body>
</html>
"""
