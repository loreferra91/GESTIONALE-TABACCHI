const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, 'app.js'), 'utf8');

function launcher(initialRunning = false) {
  const handlers = {};
  const nodes = {};
  for (const id of ['check', 'open', 'start', 'stop', 'login', 'online', 'credentials', 'status', 'message']) {
    nodes[id] = {
      disabled: false, hidden: true, textContent: '',
      addEventListener(event, callback) { handlers[`${id}:${event}`] = callback; },
      classList: { add() {}, remove() {} },
    };
  }
  let running = initialRunning;
  let ready = false;
  let timer;
  let retryTimer;
  const calls = [];
  const context = {
    document: { getElementById(id) { return nodes[id]; } },
    window: { __TAURI__: { core: { async invoke(command) {
      calls.push(command);
      if (command === 'local_runtime_running') return running;
      if (command === 'probe_local_backend') return { ready, detail: 'probe' };
      if (command === 'start_experimental_runtime') { running = true; return 'started'; }
      if (command === 'stop_experimental_runtime') { running = false; return 'stopped'; }
      return undefined;
    } } } },
    setInterval(callback) { timer = callback; return 1; },
    clearInterval() { timer = null; },
    setTimeout(callback) { retryTimer = callback; return 2; },
    clearTimeout() { retryTimer = null; },
    Date,
  };
  vm.runInNewContext(source, context);
  return {
    nodes, calls, handlers,
    setReady(value) { ready = value; },
    setRunning(value) { running = value; },
    async tick() { if (timer) await timer(); },
    async retry() { if (retryTimer) { const callback = retryTimer; retryTimer = null; await callback(); } },
  };
}

const settle = () => new Promise(resolve => setImmediate(resolve));

test('starts offline runtime on launch, enables the app when healthy, and recovers after exit', async () => {
  const ui = launcher();
  await settle();
  assert.ok(ui.calls.includes('start_experimental_runtime'));
  assert.equal(ui.nodes.open.disabled, true);

  ui.setReady(true);
  await ui.tick();
  assert.equal(ui.nodes.open.disabled, false);
  assert.match(ui.nodes.message.textContent, /Copia offline pronta/);

  ui.setRunning(false);
  await ui.tick();
  assert.equal(ui.nodes.start.disabled, false);
  assert.equal(ui.nodes.stop.disabled, true);
  assert.match(ui.nodes.message.textContent, /si è arrestato/);
});

test('retries once when the first startup exits before becoming ready', async () => {
  const ui = launcher();
  await settle();
  ui.setRunning(false);
  await ui.tick();
  assert.match(ui.nodes.message.textContent, /Riprovo automaticamente/);
  assert.equal(ui.nodes.start.disabled, true);
  await ui.tick();
  assert.match(ui.nodes.message.textContent, /Riprovo automaticamente/);

  await ui.retry();
  assert.equal(ui.calls.filter(call => call === 'start_experimental_runtime').length, 2);
  ui.setRunning(false);
  await ui.tick();
  assert.match(ui.nodes.message.textContent, /Portachiavi/);
  await ui.retry();
  assert.equal(ui.calls.filter(call => call === 'start_experimental_runtime').length, 2);
});

test('does not spawn a second backend after a launcher reload', async () => {
  const ui = launcher(true);
  await settle();
  assert.equal(ui.calls.includes('start_experimental_runtime'), false);
  assert.equal(ui.nodes.start.disabled, true);
});
