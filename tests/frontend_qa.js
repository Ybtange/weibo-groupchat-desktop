/* 前端回归探针（零外部依赖，Node 内置 vm + 最小 DOM 桩）。
 * 由 tests/test_frontend_qa.py 通过 unittest discover 统一调度。
 * 全程离线：QWebChannel api 由内存桩替代，不发起任何网络或桌面请求。
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const ROOT = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'web', 'index.html'), 'utf8');
const appJs = fs.readFileSync(path.join(ROOT, 'web', 'app.js'), 'utf8');

class FakeEvent {
  constructor(type, init = {}) {
    this.type = type;
    Object.assign(this, init);
    this.defaultPrevented = false;
  }
  preventDefault() { this.defaultPrevented = true; }
  stopPropagation() {}
}

class FakeElement {
  constructor(id = '', tag = 'div') {
    this.id = id;
    this.tagName = tag.toUpperCase();
    this.value = '';
    this.textContent = '';
    this.innerHTML = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.open = false;
    this.title = '';
    this.className = '';
    this.style = {};
    this.dataset = {};
    this.children = [];
    this.attributes = {};
    this._listeners = {};
    this._classes = new Set();
    this.classList = {
      contains: c => this._classes.has(c),
      add: c => this._classes.add(c),
      remove: c => this._classes.delete(c),
      toggle: (c, on) => {
        const enabled = on === undefined ? !this._classes.has(c) : !!on;
        if (enabled) this._classes.add(c); else this._classes.delete(c);
        return enabled;
      },
    };
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.parentNode = null;
  }
  get firstChild() { return this.children[0] || null; }
  get lastChild() { return this.children[this.children.length - 1] || null; }
  get isConnected() { return true; }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); }
  addEventListener(type, fn) {
    (this._listeners[type] || (this._listeners[type] = [])).push(fn);
  }
  removeEventListener(type, fn) {
    const list = this._listeners[type] || [];
    this._listeners[type] = list.filter(f => f !== fn);
  }
  dispatchEvent(ev) {
    (this._listeners[ev.type] || []).slice().forEach(fn => fn.call(this, ev));
    return true;
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }
  removeAttribute(k) { delete this.attributes[k]; }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  append(...xs) { xs.forEach(x => this.appendChild(x)); }
  replaceChildren(...xs) { this.children = []; xs.forEach(x => this.appendChild(x)); }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  contains() { return false; }
  focus() {}
  blur() {}
  reset() {}
  showModal() { this.open = true; this.hidden = false; }
  close() { this.open = false; }
  setRangeText() {}
  scrollIntoView() {}
  getBoundingClientRect() {
    return { left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100 };
  }
}

function buildContext() {
  const elements = new Map();
  for (const m of html.matchAll(/<([a-zA-Z][^>]*)>/g)) {
    const tag = m[1];
    const idm = tag.match(/\bid="([^"]+)"/);
    if (!idm) continue;
    const e = new FakeElement(idm[1], tag.split(/\s/)[0]);
    e.hidden = /\shidden(?=[\s>]|$)/.test(tag);
    e.disabled = /\sdisabled(?=[\s>]|$)/.test(tag);
    elements.set(idm[1], e);
  }
  // HTML 中 previewAttachment 内置的 <img><span> 子节点
  const preview = elements.get('previewAttachment');
  if (preview) preview.append(new FakeElement('', 'img'), new FakeElement('', 'span'));
  const documentListeners = {};
  const windowListeners = {};
  const calls = [];
  const timers = [];
  let stateCb = null;

  const document = {
    body: new FakeElement('', 'body'),
    documentElement: new FakeElement('', 'html'),
    getElementById: id => elements.get(id) || null,
    createElement: tag => new FakeElement('', tag),
    addEventListener: (type, fn) => {
      (documentListeners[type] || (documentListeners[type] = [])).push(fn);
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    dispatchEvent: ev => {
      (documentListeners[ev.type] || []).slice().forEach(fn => fn.call(document, ev));
      return true;
    },
  };

  function replyFor(action) {
    if (action === 'bootstrap') {
      return { ok: true, groups: [{ group_id: '11', group_name: '群A', avatar: '' }],
        current_group: '11', focus: {}, stats: {}, faces: {}, face_names: [] };
    }
    if (action === 'capabilities') {
      return { ok: true, capabilities: { allow_message_sending: true,
        no_message_sending: false, has_cookie: true, receive_mode: 'full',
        allow_realtime_poll: true, auto_receive_on_start: true } };
    }
    if (action === 'model_config') {
      return { ok: true, config: { enabled: true, model: 'test-model',
        endpoint: 'api.example.com/chat/completions' } };
    }
    if (action === 'history_search') return { ok: true, rows: [], total: 0 };
    if (action === 'stats') return { ok: true, stats: { total_in_db: 0 } };
    if (action === 'analyze_preview') {
      return { ok: true, snapshot_id: 'snap-1', model: 'test-model',
        endpoint: 'api.example.com/chat/completions', group: '群A', group_id: '11',
        date_from: '2026-12-24', date_to: '2026-12-24',
        matched: 2, chars: 100, sections: ['要点概览'], appendix: [], instruction: '' };
    }
    if (action === 'pick_picture') return {ok:true,item:{path:'mock-ticket'}};
    if (action === 'send') return { ok: true, accepted: true, ticket: 't-1' };
    return { ok: true, queued: true };
  }

  const api = {
    state: { connect: fn => { stateCb = fn; } },
    call: (action, raw) => {
      let payload = {};
      try { payload = JSON.parse(raw || '{}'); } catch (_) {}
      calls.push({ action, payload });
      return Promise.resolve(JSON.stringify(replyFor(action)));
    },
  };

  const sandbox = {
    document,
    window: null,
    qt: { webChannelTransport: {} },
    QWebChannel: function (_transport, cb) { cb({ objects: { api } }); },
    Event: FakeEvent,
    console,
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    requestAnimationFrame: () => 1,
    matchMedia: () => ({ matches: false, addEventListener: () => {} }),
    navigator: { userAgent: 'qa-stub' },
    location: { href: '' },
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    innerWidth: 1440,
    innerHeight: 900,
    devicePixelRatio: 1,
    addEventListener: (type, fn) => {
      (windowListeners[type] || (windowListeners[type] = [])).push(fn);
    },
    removeEventListener: () => {},
    MutationObserver: function () { this.observe = () => {}; this.disconnect = () => {}; },
    alert: () => {},
    confirm: () => true,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(appJs, sandbox, { filename: 'web/app.js' });
  return { sandbox, elements, calls, document,
    emitState: ev => { if (stateCb) stateCb(JSON.stringify(ev)); } };
}

function flush() {
  let p = Promise.resolve();
  for (let i = 0; i < 120; i++) p = p.then(() => Promise.resolve());
  return p;
}

async function main() {
  const { sandbox, elements, calls, document, emitState } = buildContext();
  const el = id => elements.get(id);
  const fire = (elem, type, init = {}) => elem.dispatchEvent(new FakeEvent(type, init));
  const settleSend = async () => {
    emitState({ type: 'task_done', action: 'send',
      result: { ok: true, accepted: true, ticket: 't-1', confirmed: true } });
    await flush();
    emitState({ type: 'task_done', action: 'send_verify',
      result: { ok: true, confirmed: true, note: '已确认本人消息回流' } });
    await flush();
  };
  const results = [];

  document.dispatchEvent(new FakeEvent('DOMContentLoaded'));
  await flush();
  assert.strictEqual(sandbox.__ui.ready, true, 'boot 未完成: ' + sandbox.__ui.error);
  assert.strictEqual(sandbox.__ui.current, '11');
  assert.strictEqual(sandbox.__ui.viewedGroup, '11', 'selectGroup 未完成: ' + sandbox.__ui.error);

  // 1. 点击发送：取消后不发送，确认后才调用 send
  calls.length = 0;
  el('sendText').value = '测试消息';
  fire(el('sendText'), 'input');
  sandbox.confirm = () => false;
  fire(el('btnSend'), 'click');
  assert.strictEqual(calls.filter(c => c.action === 'send').length, 0);
  sandbox.confirm = () => true;
  fire(el('btnSend'), 'click');
  await flush();
  const sendCalls = calls.filter(c => c.action === 'send');
  assert.strictEqual(sendCalls.length, 1, '确认后只能触发一次 send');
  assert.strictEqual(sendCalls[0].payload.confirmed, true);
  assert.strictEqual(sendCalls[0].payload.text, '测试消息');
  assert.strictEqual(el('confirmModal').hidden, true, '不应复用 AI 确认层');
  assert.strictEqual(sandbox.__ui.pendingConfirm, null, '发言不应设置待确认回调');
  results.push('send_click_confirmed');

  // 2. 重复点击被在途锁拦截
  fire(el('btnSend'), 'click');
  assert.strictEqual(calls.filter(c => c.action === 'send').length, 1, '发送中不得重复提交');
  results.push('in_flight_dedupe');

  // 3. Enter 确认、Shift+Enter 换行
  await settleSend();
  assert.strictEqual(el('sendText').value, '', '回执确认后应清空输入框');
  calls.length = 0;
  el('sendText').value = '回车发送';
  fire(el('sendText'), 'input');
  assert.strictEqual(el('btnSend').disabled, false, '回执完成后应允许再次发送');
  fire(el('sendText'), 'keydown', { key: 'Enter', shiftKey: false, isComposing: false });
  assert.strictEqual(calls.filter(c => c.action === 'send').length, 1, 'Enter 经确认后发送');
  await settleSend();
  calls.length = 0;
  el('sendText').value = '未发送的草稿';
  fire(el('sendText'), 'input');
  assert.strictEqual(el('btnSend').disabled, false);
  for (const extra of [{isComposing:true}, {repeat:true}, {keyCode:229}]) {
    fire(el('sendText'), 'keydown', {key:'Enter', ...extra});
  }
  fire(el('sendText'), 'keydown', { key: 'Enter', shiftKey: true, isComposing: false });
  assert.strictEqual(calls.filter(c => c.action === 'send').length, 0, 'Shift+Enter 不应发送');
  results.push('enter_send_confirmed');

  // 4. 空消息不发送
  calls.length = 0;
  el('sendText').value = '   ';
  fire(el('sendText'), 'input');
  fire(el('btnSend'), 'click');
  assert.strictEqual(calls.filter(c => c.action === 'send').length, 0, '空消息不得发送');
  results.push('empty_message_blocked');

  await el('pickPicture').onclick();
  assert.ok(el('composeTip').textContent.includes('media_upload_url'));
  assert.strictEqual(el('btnSend').disabled, true);
  assert.strictEqual(calls.filter(c => c.action === 'send').length, 0);
  results.push('unconfigured_picture_blocked');

  // 5. AI 分析仍须二次确认（与发言流程区分）
  calls.length = 0;
  fire(el('btnAnalyze'), 'click');
  await flush();
  assert.strictEqual(calls.filter(c => c.action === 'analyze_preview').length, 1);
  assert.strictEqual(calls.filter(c => c.action === 'ai_analyze').length, 0,
    '未确认前不得外发 AI 分析');
  assert.strictEqual(el('confirmModal').hidden, false, 'AI 分析必须显示确认层');
  assert.strictEqual(typeof sandbox.__ui.pendingConfirm, 'function');
  fire(el('btnConfirmOk'), 'click');
  await flush();
  const aiCalls = calls.filter(c => c.action === 'ai_analyze');
  assert.strictEqual(aiCalls.length, 1, '确认后应触发一次 AI 分析');
  assert.strictEqual(aiCalls[0].payload.confirmed, true);
  assert.strictEqual(el('confirmModal').hidden, true);
  results.push('ai_confirm_preserved');

  // 6. HTML 转义（XSS 纵深防御）
  const htmlOut = sandbox.__diagMediaHtml({ category: 'image', uri: 'x" onerror="alert(1)' });
  assert.ok(!htmlOut.includes('" onerror="'), '媒体属性必须转义');
  assert.ok(htmlOut.includes('&quot; onerror=&quot;'), '应输出 HTML 实体');
  results.push('html_escape');

  // 7. CSP meta 存在且禁止外联与 frame
  assert.ok(/Content-Security-Policy/i.test(html), 'index.html 必须包含 CSP');
  assert.ok(/connect-src 'none'/.test(html) && /object-src 'none'/.test(html));
  results.push('csp_meta');

  process.stdout.write(JSON.stringify({ ok: true, cases: results }) + '\n');
}

main().catch(e => {
  process.stdout.write(JSON.stringify({ ok: false, error: String(e && e.stack || e) }) + '\n');
  process.exitCode = 1;
});
