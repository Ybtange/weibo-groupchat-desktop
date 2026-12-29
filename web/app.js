/* 交互视图：通过 QWebChannel 调 web_bridge.BridgeApi 的唯一 call Slot，
   并以 state Signal 接收后台任务结果。
   数据主体来自本机 SQLite；联网动作只由后端 Runtime 发起，凭据不出后端进程。
   P6：右栏改 AI总结助手（统计置顶 / 固定维度 / 分析结果 / 补充命令 / 一键分析），
   模型设置与每次外发的二次确认；消息行支持本地媒体缩略图、按需下载与可点击链接。 */
(function () {
  'use strict';
  var st = {
    api: null, current: null, groups: [], focus: null, stats: null, rows: [],
    ready: false, error: null, actions: [], events: [], capabilities: null,
    unread: {}, sections: [], appendix: [], scope: {}, total: 0,
    groupQuery: '', aiVisible: window.innerWidth > 1000,
    loginOpen: false, loginTimer: null,
    paging: false, lastExport: null, lastResult: null, avatars: null, diag: [],
    modelConfig: null, pendingConfirm: null, analyzing: false, aiTimer: null, mediaBatch: 0,
    autoMediaCount: 0, autoMediaRunning: false, autoMediaStopped: false
  };
  window.__ui = st;

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function $(id) { return document.getElementById(id); }
  function shortName(s) { return String(s || '?').trim().slice(0, 1); }
  function avClass(s) {
    var h = 0, t = String(s || '');
    for (var i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) % 997;
    return 'a' + (1 + h % 4);
  }
  function gavClass(i) { return 'g' + (1 + i % 6); }
  function setStatus(t) { $('footStatus').textContent = t; }
  function num(v) { return Number(v || 0).toLocaleString(); }

  var querySeq=0, queries=new Map();
  function call(action, payload) {
    return new Promise(function (resolve, reject) {
      if (!st.api) { reject(new Error('QWebChannel api not ready')); return; }
      var id=0;
      if(['bootstrap','groups','history_search','stats','analyze_preview','report_tokens'].includes(action)){
        id=++querySeq; queries.set(id,resolve); payload=Object.assign({},payload,{_requestId:id});
      }
      st.api.call(action, JSON.stringify(payload || {})).then(function (txt) {
        var reply=JSON.parse(txt);
        if (!reply.queued){queries.delete(id);resolve(reply);}
      })['catch'](function(e){queries.delete(id);reject(e);});
    });
  }
  window.__diagCall = function (a, p) { return call(a, p || {}); };
  window.__diagAiStatus = function () { return call('ai_status'); };
  window.__diagUnread = function (map) {
    st.groups.forEach(function (g) {
      if (map[g.group_name] != null) g.unread = Number(map[g.group_name]) || 0;
    });
    renderGroups();
    return Array.prototype.map.call(document.querySelectorAll('.conv .unread'),
      function (n) { return n.getAttribute('data-unread'); });
  };
  window.__diagToggleAi = function () { toggleAi(); return aiPanelState(); };
  window.__diagMediaHtml = function (m) { return mediaItemHtml(m); };
  window.__diagAutoMedia = function () {
    var prev = window.__diagNoAutoMedia;
    window.__diagNoAutoMedia = false;   // 仅本次探针显式放行
    st.autoMediaStopped = false;
    scheduleAutoMedia();
    window.__diagNoAutoMedia = prev;
    return { count: st.autoMediaCount, running: st.autoMediaRunning };
  };

  function aiPanelState() {
    var ai = $('aiPanel');
    return { visible: st.aiVisible, narrow: window.innerWidth <= 1000,
             open: ai.classList.contains('open'),
             collapsed: ai.classList.contains('collapsed'),
             pressed: $('btnToggleAi').getAttribute('aria-pressed') };
  }
  function syncAiPanel() {
    var narrow = window.innerWidth <= 1000, ai = $('aiPanel');
    ai.classList.toggle('open', narrow && st.aiVisible);
    ai.classList.toggle('collapsed', !narrow && !st.aiVisible);
    var btn = $('btnToggleAi');
    btn.className = 'nav' + (st.aiVisible ? ' toggled' : '');
    btn.setAttribute('aria-pressed', st.aiVisible ? 'true' : 'false');
    btn.title = (st.aiVisible ? '隐藏' : '显示') + 'AI总结助手' +
      (narrow ? '（当前为抽屉）' : '（当前为右栏）');
  }
  function toggleAi() {
    st.aiVisible = !st.aiVisible;
    syncAiPanel();
    st.actions.push('toggleAi:' + (st.aiVisible ? 'shown' : 'hidden'));
  }

  // ---- 会话列表：角标 = 未读，总条数降级为副文本 -----
  let groupsDeferred=false;
  function renderGroups() {
    if(!$('readerModal').hidden){groupsDeferred=true;return;}
    groupsDeferred=false;
    $('groupCount').textContent = st.groups.length + ' 个';
    var q = String(st.groupQuery || '').toLowerCase();
    var shown = st.groups.filter(function (g) {
      return !q || String(g.group_name || '').toLowerCase().indexOf(q) >= 0;
    });
    if (!shown.length) {
      $('groupList').innerHTML = '<div class="empty">' +
        (q ? '没有匹配「' + esc(st.groupQuery) + '」的群聊' : '本地库暂无群聊') + '</div>';
      return;
    }
    $('groupList').innerHTML = shown.map(function (g) {
      var i = st.groups.indexOf(g), on = g.group_id === st.current ? ' on' : '';
      var n = Number(g.unread || 0);
      var badge = n > 0 ? '<span class="unread" data-unread="' + n + '" title="' +
        n + ' 条未读新消息">' + (n > 99 ? '99+' : n) + '</span>' : '';
      var tip = g.group_name + ' · ' + g.date_from + ' ~ ' + g.date_to +
        ' · 共 ' + num(g.count) + ' 条' + (n ? ' · ' + n + ' 条未读' : '');
      return '<div class="conv' + on + '" data-g="' + esc(g.group_id) +
        '" title="' + esc(tip) + '">' +
        (g.avatar ? '<img class="gav-img" alt="群成员微博头像" title="以最近活跃成员头像代表" src="' +
                    esc(g.avatar) + '" data-fb="' + esc(shortName(g.group_name)) +
                    '" data-cls="' + gavClass(i) + '">'
                  : '<div class="gav ' + gavClass(i) + '" title="以首字代表该群">' +
                    esc(shortName(g.group_name)) + '</div>') +
        '<div class="conv-txt"><div class="conv-row"><span class="conv-name">' +
        esc(g.group_name) + '</span><span class="conv-time">' +
        esc(String(g.date_to || '').slice(5)) + '</span></div>' +
        '<div class="conv-prev">' + esc(g.preview || '暂无可见消息') + '</div>' +
        '<div class="conv-foot"><span class="conv-total">共 ' +
        num(g.count) + ' 条</span>' + badge + '</div></div></div>';
    }).join('');
    Array.prototype.forEach.call($('groupList').querySelectorAll('.conv'), function (el) {
      el.addEventListener('click', function () { selectGroup(el.getAttribute('data-g')); });
    });
    bindAvatarFallback();
  }

  function bindAvatarFallback() {
    Array.prototype.forEach.call(
      document.querySelectorAll('.mav-img,.gav-img,.head-av img'), function (img) {
        if (img.dataset.bound) return;
        img.dataset.bound = '1';
        img.addEventListener('error', function () {
          var fb = img.getAttribute('data-fb') || '?';
          if (img.classList.contains('head-av-img')) {
            if (img.parentNode) img.parentNode.textContent = fb;
            return;
          }
          var d = document.createElement('div');
          d.className = (img.classList.contains('gav-img') ? 'gav ' : 'mav ') +
            (img.getAttribute('data-cls') || 'a1');
          d.textContent = fb;
          if (img.parentNode) img.parentNode.replaceChild(d, img);
        });
      });
  }

  function refreshGroups() {
    return call('groups').then(function (d) {
      if (!d.ok) return;
      st.groups = d.groups || [];
      st.unread = {};
      st.groups.forEach(function (g) { st.unread[g.group_id] = Number(g.unread || 0); });
      renderGroups();
    });
  }

  // ---- 右栏：维度口径、统计、结果 ----
  function renderFocus() {
    // 维度只以一行文字提示展示；口径数据仍供分析预览与语料构造使用。
    var ai = (st.focus && st.focus.ai) || {};
    st.sections = (ai.sections || []).slice();
    st.appendix = (ai.appendix_sections || []).slice();
  }

  function renderStats(s) {
    if (!s) return;
    // 统计卡只保留紧凑明细；底部大数字块已取消。
    var items = [
      ['库中总条数', num(s.total_in_db)],
      ['日期范围', (s.date_from || '—') + ' ~ ' + (s.date_to || '—')]
    ];
    $('statList').innerHTML = items.map(function (p) {
      return '<div class="kv"><span>' + esc(p[0]) + '</span><b>' + esc(p[1]) + '</b></div>';
    }).join('');
  }

  var aiResults = new Map(), initialTips = null, aiGroup = null;
  var analysisScope=null, syncTimes=new Map();
  function reportAge(){
    var r=aiResults.get(st.current), el=$('reportAge');
    el.hidden=!r?.ok || !r.scope || (st.analyzing && aiGroup===st.current);
    if(el.hidden)return;
    var p=currentScope(), changed=['date_from','date_to','keywords','content_mode','instruction'].some(k=>JSON.stringify(p[k])!==JSON.stringify(r.scope[k]));
    el.classList.toggle('stale',changed || r.added>0);
    el.textContent='生成于 '+r.generated+' · '+r.matched+' 条 · '+(r.scope.keywords.join('、')||'不限关键词')+' · '+(r.scope.content_mode==='own'?'不含引用':'含引用')+(r.added?' · 快照后本群新增入库 '+r.added+' 条':'')+(changed?' · 当前条件已变化，报告未更新':'');
  }
  function showGroupResult() {
    reportAge();
    var box = $('resultText'), saved = aiResults.get(st.current);
    if (initialTips === null) initialTips = box.innerHTML;
    st.lastResult = null; $('resultMeta').title = '';
    $('btnRead').disabled = $('btnResultCopy').disabled = $('btnResultSave').disabled = true;
    if (st.analyzing && aiGroup === st.current) {
      box.textContent = '正在分析…'; $('resultMeta').textContent = '进行中';
    } else if (saved && saved.ok) {
      var dates = saved.date_from === saved.date_to ? saved.date_from : saved.date_from + ' 至 ' + saved.date_to;
      renderResult(saved.text, dates + ' · ' + saved.model);
      $('resultMeta').title = (saved.time_range || dates) + ' · ' + saved.model;
    } else if (saved) {
      var why = saved.error || '未完成';
      $('resultText').textContent = '分析未完成：' + why;
      $('resultMeta').textContent = '未完成';
    } else { box.innerHTML = initialTips; $('resultMeta').textContent = '未运行'; }
  }
  function renderResult(text, meta) {
    $('btnRead').disabled = $('btnResultCopy').disabled = $('btnResultSave').disabled = !text;
    var box = $('resultText');
    box.textContent = text || '（模型未返回内容）';
    box.className = 'result-body';
    $('resultMeta').textContent = meta || '已完成';
    st.lastResult = box.textContent;
  }

  function setLive(text, off, tip) {
    var live = $('liveState');
    live.className = 'live' + (off ? ' off' : '');
    live.innerHTML = '<span class="pulse"></span><span class="live-txt">' + esc(text) + '</span>';
    live.classList.toggle('warn',off && /冷却|补齐|待核实|部分/.test(text));
    live.classList.toggle('fail',off && /未同步|失效/.test(text));
    live.classList.toggle('pending',text==='同步中');
    live.title = tip || text;
  }
  function pollSeconds() { return (st.capabilities || {}).poll_seconds || 60; }
  function liveFromCapabilities(c) {
    var mode = c.receive_mode || 'full';
    $('receiveMode').value = mode;
    $('btnSync').disabled=mode==='paused' || !!st.syncing;
    $('btnSync').title = (mode === 'paused' ? '已暂停消息查询' : '立即拉取全文') + '（受请求预算限制）';
    if (mode === 'paused') { setLive('已暂停', true, '不启动新查询，已发出的请求可能仍在完成'); return; }
    var on = c && c.timer_active !== false && c.auto_receive_on_start && c.allow_realtime_poll && c.has_cookie;
    if (!on) {
      setLive('自动接收已关闭', true, '自动接收由 config.json 安全开关与登录态决定');
      return;
    }
    var b = c.budget || {};
    var cooling = Number(b.cooldown_left || 0) > 0 ||
      (Number(b.max || 0) > 0 && Number(b.remaining) === 0);
    if (!cooling && syncTimes.get(st.current)) {setLive('已同步 · '+syncTimes.get(st.current),false);return;}
    setLive(cooling ? '已暂停 · 请求冷却' : '自动接收中 · ' + c.poll_seconds + 's', cooling,
      cooling ? '请求预算冷却中，暂不自动接收'
              : '按 ' + c.poll_seconds + 's 间隔自动拉取，本轮结果会在此更新');
  }
  function updateModelState() {
    var c = st.capabilities || {}, cfg = st.modelConfig || {};
    var on = !!(c.llm_enabled && c.llm_configured);
    $('aiSub').textContent = on
      ? '已配置 ' + (c.llm_model || cfg.model || '模型') + ' · 外发需确认'
      : '未配置模型 · 外发需确认';
    $('modelNote').textContent = cfg.has_api_key
      ? '已保存密钥，留空表示沿用'
      : '尚未保存密钥';
  }
  function setCapabilities(c) {
    var oldNote = (st.capabilities || {}).note;
    st.capabilities = c;
    liveFromCapabilities(c);
    if (c.note && c.note !== oldNote && c.note.indexOf('配置格式错误') === 0) $('composeTip').title = c.note;
    else if (!c.note) $('composeTip').removeAttribute('title');
    $('composeTip').textContent = c && c.allow_message_sending && !c.no_message_sending
      ? '发言已启用 · 单次外发，不做本地回显' : '发言未启用 · 本次仅本地归档';
    updateModelState(); updateSend();
  }

  // ---- 消息流：富文本链接、本地媒体、按需下载 ----
  var URL_RE = /(https?:\/\/[^\s<>"'）)\[\]]+)/g;
  var faces = {}, faceNames = [], nextFaces = 0;
  function faceText(text) {
    return esc(text).replace(/\[[^\[\]<>]{1,24}\]/g, function(token){
      return faces[token] ? '<img class="wb-face" src="'+esc(faces[token])+'" alt="'+token+'" title="'+token+'">' : token;
    });
  }
  function paintFaces(){
    var grid=$('faceGrid'); grid.replaceChildren();
    Array.from(new Set(Object.keys(faces).concat(faceNames))).forEach(function(token){
      var b=document.createElement('button'); b.title=token; b.innerHTML=faceText(token);
      b.onclick=function(){
        var box=$('sendText'); box.focus(); box.setRangeText(token,box.selectionStart,box.selectionEnd,'end');
        box.dispatchEvent(new Event('input')); $('facePanel').hidden=true;
      }; grid.append(b);
    });
  }
  function moreFaces(){
    if(window.__diagNoAutoMedia || Date.now()<nextFaces || !st.capabilities.has_cookie || st.capabilities.receive_mode!=='full') return;
    nextFaces=Date.now()+180000; call('sync_faces',{});
  }
  function contentHtml(text) {
    var raw = String(text || ''), out = '', pos = 0, m;
    URL_RE.lastIndex = 0;
    while ((m = URL_RE.exec(raw)) !== null) {
      if (m.index > pos) out += faceText(raw.slice(pos, m.index));
      var u = m[0].replace(/[.,;，。；」』】]+$/, '');
      if (!u) break;
      out += '<span class="msg-link" data-url="' + esc(u) + '" title="用系统浏览器打开">' +
        esc(u) + '</span>';
      pos = m.index + u.length;
      URL_RE.lastIndex = pos;
    }
    if (pos < raw.length) out += faceText(raw.slice(pos));
    return out;
  }
  function linkHtml(r) {
    var seen = {}, own = String(r.own || '');
    var links = (r.links || []).filter(function (u) {
      u = String(u || '');
      if (!u || own.indexOf(u) >= 0 || seen[u]) return false;
      seen[u] = 1;
      return /^https?:\/\//i.test(u);
    }).slice(0, 3);
    if (!links.length) return '';
    return '<div class="linkbox"><svg class="ic sm"><use href="#i-link"/></svg>' +
      links.map(function (u) {
        var label = u.replace(/^https?:\/\//i, '').slice(0, 46);
        return '<span class="msg-link" data-url="' + esc(u) +
          '" title="用系统浏览器打开">' + esc(label) + '</span>';
      }).join('') + '</div>';
  }
  function fileLabel(m) {
    var fid = String(m.fid || ''), n = String(m.name || '').trim();
    var hint = String(m.hint || '').trim();
    // 历史缓存无索引时 name 退化为 fid.ext；优先用正文里的真实文件名
    if ((!n || (fid && n.indexOf(fid) === 0)) && hint) n = hint;
    if (!n) n = fid ? '分享文件' : '附件';
    var e = String(m.ext || '').replace(/^\./, '');
    if (!e) {
      var mm = n.match(/\.([A-Za-z0-9]{2,5})\s*$/);
      if (mm) e = mm[1];
    }
    return { name: n, ext: (e || 'FILE').toUpperCase() };
  }
  function fmtSize(n) {
    n = Number(n || 0);
    if (!n) return '';
    return n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.round(n / 1024) + ' KB';
  }
  function mediaAttrs(m) {
    return ' data-fid="' + esc(m.fid || '') + '" data-poster="' + esc(m.poster_fid || '') +
      '" data-kind="' + esc(m.kind || 'image') + '" data-cat="' + esc(m.category || 'image') +
      '" data-hint="' + esc(m.hint || '') + '"';
  }
  function mediaItemHtml(m) {
    if (!m) return '';
    var cat = m.category || (m.kind === 'video' ? 'video' : 'image');
    if (cat === 'image' || cat === 'gif') {
      if (m.uri) {
        return '<img class="mediathumb' + (cat === 'gif' ? ' gif' : '') +
          '" alt="本地缓存图片" title="点击查看原图" src="' + esc(m.uri) +
          '" data-key="' + esc(m.key || m.fid) + '">';
      }
      return '<div class="media-placeholder"' + mediaAttrs(m) +
        ' title="加载缩略图（受请求预算限制，失败不重试）">' +
        '<svg class="ic sm ph-ic"><use href="#i-image"/></svg>' +
        esc(cat === 'gif' ? '动图 · 点击加载' : '分享图片 · 点击加载') + '</div>';
    }
    if (cat === 'video') {
      var pu = m.poster_uri || null, vu = m.uri || null;
      if (pu || vu) {
        return '<div class="media-video"' + mediaAttrs(m) +
          ' data-video-uri="' + esc(vu || '') + '" data-key="' + esc(m.key || '') +
          '" title="点击播放视频">' +
          (pu ? '<img class="mediathumb" alt="视频预览图" src="' + esc(pu) + '">'
              : '<div class="video-fallback">视频已缓存</div>') +
          '<span class="play-badge">▶</span></div>';
      }
      return '<div class="media-placeholder"' + mediaAttrs(m) +
        ' title="加载视频预览图（受请求预算限制，失败不重试）">' +
        '<svg class="ic sm ph-ic"><use href="#i-image"/></svg>分享视频 · 点击加载预览图</div>';
    }
    var f = fileLabel(m), sz = fmtSize(m.size);
    return '<div class="media-file"' + mediaAttrs(m) + '>' +
      '<span class="fext">' + esc(f.ext) + '</span>' +
      '<span class="fname" title="' + esc(f.name) + '">' + esc(f.name) + '</span>' +
      (sz ? '<span class="fsize">' + esc(sz) + '</span>' : '') +
      (m.uri ? '<button class="media-btn media-open" data-key="' + esc(m.key || '') +
                '" title="用系统默认程序打开本机缓存文件">打开</button>'
             : '<button class="media-btn media-download" data-fid="' + esc(m.fid || '') +
                '" data-owner="' + esc(m.fid || '') +
                '" title="下载到本机 data/media 缓存">下载</button>') +
      '</div>';
  }
  function mediaHtml(r) {
    return (r.media || []).map(mediaItemHtml).join('');
  }
  function replaceNode(old, html) {
    var t = document.createElement('div');
    t.innerHTML = html;
    if (t.firstElementChild && old.parentNode) old.parentNode.replaceChild(t.firstElementChild, old);
  }
  function quoteChip(r) {
    var n = r.quote_depth || 0;
    if (!n) return '';
    return '<div class="quote-chip" data-mid="' + esc(r.mid) + '">' +
      '<svg class="ic sm q"><use href="#i-quote"/></svg>引用 ' + n + ' 轮前文' +
      '<span class="cnt">· 点击查看</span></div>';
  }
  function msgHtml(r, prev) {
    var datePill = (!prev || prev.date !== r.date)
      ? '<div class="date-pill">' + esc(r.date) + '</div>' : '';
    if (r.unread && (!prev || !prev.unread)) {
      datePill += '<div class="newline">加载时未读 · 本机</div>';
      prev = null;
    }
    if (r.mid === st.located) prev = null;
    // 系统消息不是群成员发言：居中灰色小字，无头像、无昵称、无媒体卡片
    if (r.is_system) {
      var sysText = String(r.own || '').trim().split('\n')[0].slice(0, 160);
      return datePill + '<div class="sysmsg" data-mid="' + esc(r.mid) + '">' +
        esc(sysText) + (r.hhmm ? '<span class="systime">' + esc(r.hhmm) + '</span>' : '') +
        '</div>';
    }
    var merged = prev && !prev.is_system && prev.from_uid === r.from_uid && prev.user === r.user && prev.date === r.date;
    var av = merged ? '<div style="width:34px;flex:none"></div>'
      : (r.avatar ? '<img class="mav-img" alt="微博头像" src="' + esc(r.avatar) +
                    '" data-fb="' + esc(shortName(r.user)) +
                    '" data-cls="' + avClass(r.user) + '">'
                  : '<div class="mav ' + avClass(r.user) + '">' + esc(shortName(r.user)) + '</div>');
    var meta = merged ? '' :
      '<div class="mmeta"><span class="mname">' + esc(r.user) + '</span>' +
      '<span class="mtime">' + esc(r.hhmm || '') + '</span></div>';
    return datePill + '<div class="msg" data-mid="' + esc(r.mid) + '">' + av +
      '<div class="mbody"><div class="msg-wrap">' + meta +
      '<div class="mtext">' + contentHtml(r.own || '') + '</div>' +
      quoteChip(r) + mediaHtml(r) + linkHtml(r) + '</div></div></div>';
  }
  function renderMessages(rows, keepScroll) {
    var box = $('msgs'), oldTop = box.scrollTop, oldHeight = box.scrollHeight;
    var html = '', prev = null;
    rows.forEach(function (r) { html += msgHtml(r, prev); prev = r; });
    box.innerHTML = html || '<div class="empty">该群暂无消息</div>';
    bindQuotes(box);
    bindAvatarFallback();
    var target = st.located && box.querySelector('.msg[data-mid="' + CSS.escape(st.located) + '"],.sysmsg[data-mid="' + CSS.escape(st.located) + '"]');
    if (target) target.classList.add('hl');
    if (keepScroll) box.scrollTop = oldTop + (box.scrollHeight - oldHeight);
    else if (target) target.scrollIntoView({block:'center'});
    else box.scrollTop = box.scrollHeight;
    updateJump();
    // P7：图片 / GIF / 视频预览图自动补缩略图（受控串行 + 会话上限）
    setTimeout(scheduleAutoMedia, 140);
  }
  function bindQuotes(root) {
    root.querySelectorAll('.quote-chip').forEach(function (el) {
      el.addEventListener('click', function () { toggleQuotes(el); });
    });
  }
  function prependPage(rows) {
    if (!rows.length) return;
    var box = $('msgs'), old = st.rows[0], last = rows[rows.length - 1];
    var anchor = box.querySelector('.msg,.sysmsg'), y = anchor.getBoundingClientRect().top;
    var chunk = document.createElement('template');
    chunk.innerHTML = rows.map(function (r,i) { return msgHtml(r, rows[i-1]); }).join('');
    bindQuotes(chunk.content);
    if (old.date === last.date && box.firstElementChild.matches('.date-pill')) box.firstElementChild.remove();
    if (old.unread && last.unread && anchor.previousElementSibling?.matches('.newline')) anchor.previousElementSibling.remove();
    box.prepend(chunk.content); st.rows = rows.concat(st.rows);
    box.scrollTop += anchor.getBoundingClientRect().top - y;
    bindAvatarFallback(); setTimeout(scheduleAutoMedia, 140);
    if (!st.located) $('headSub').textContent = '本地归档 · 共 ' + num(st.total) + ' 条 · 已加载 ' + num(st.rows.length) + ' 条';
  }
  function toggleQuotes(el) {
    var mid = el.getAttribute('data-mid');
    var box = el.parentNode.querySelector('.quote-panel');
    if (box) { Array.prototype.forEach.call(
      el.parentNode.querySelectorAll('.quote-panel'), function (n) { n.remove(); }); return; }
    call('quotes', { mid: mid }).then(function (d) {
      if (!d.ok || !d.found || !el.isConnected || el.parentNode.querySelector('.quote-panel')) return;
      (d.segments || []).forEach(function (seg, i) {
        var p = document.createElement('div');
        p.className = 'quote-panel';
        var kind = i === 0 && d.placeholder;
        var html = '<div class="qn">引用 ' + (i + 1) + ' / ' + d.depth + '</div>';
        if (!kind) {
          html += contentHtml(seg);
        } else {
          function attachment(row, label) {
            return '<div class="quote-option"><strong>' + label + '</strong> · ' + esc(row.user || '群成员') + ' · ' + esc(row.date || '') + ' ' + esc(row.hhmm || '') + linkHtml(row) + mediaHtml(row) + '</div>';
          }
          if (d.origin) {
            html += attachment(d.origin, '引用原文');
          } else {
            var choices = d.candidates || [];
            html += '<div class="quote-note">' + esc(seg) + ' · ' + esc(d.origin_note || '无法确认原消息') + '</div>';
            if (choices.length) {
              html += '<div class="quote-warning">网页端无法定位引用原文，候选仅为推测。</div>' + attachment(choices[0], '候选 1');
              if (choices.length > 1) {
                html += '<details><summary>查看其他 ' + (choices.length - 1) + ' 条候选</summary>';
                choices.slice(1).forEach(function (item, j) { html += attachment(item, '候选 ' + (j + 2)); });
                html += '</details>';
              }
            } else {
              html += '<div class="quote-note">网页端无法定位引用原文，同群此前 30 分钟内未找到候选。</div>';
            }
          }
        }
        p.innerHTML = html;

        el.parentNode.appendChild(p);
      });
    })['catch'](function (e) { st.error = String(e); });
  }
  // 自动补缩略图只覆盖「图片 / GIF / 视频预览图」；文件与视频本体需人工点击。
  function autoLoadSelector() {
    return '.media-placeholder:not(.busy):not(.quote-panel *)[data-cat="image"],' +
           '.media-placeholder:not(.busy):not(.quote-panel *)[data-cat="gif"],' +
           '.media-placeholder:not(.busy):not(.quote-panel *)[data-cat="video"][data-poster]';
  }
  function scheduleAutoMedia() {
    if (window.__diagNoAutoMedia || st.autoMediaRunning || st.autoMediaStopped) return;
    if (st.autoMediaCount >= 24 || !document.querySelector(autoLoadSelector())) return;
    st.autoMediaRunning = true;
    st.mediaBatch = 5;
    loadNextMedia();
  }
  // 一次点击或一次自动批次最多补 6 个；串行、逐个经账号级预算，失败即停不重试
  function loadNextMedia(preferred) {
    if(!preferred && !$('readerModal').hidden){st.autoMediaRunning=false;st.mediaBatch=0;return;}
    if (!preferred && (st.capabilities || {}).receive_mode === 'paused') { st.autoMediaRunning = false; return; }
    var ph = preferred && preferred.className.indexOf('busy') < 0
      ? preferred : document.querySelector(autoLoadSelector());
    if (!ph || st.autoMediaCount >= 24) {
      st.mediaBatch = 0; st.autoMediaRunning = false; return;
    }
    ph.className = 'media-placeholder busy';
    var fid = ph.getAttribute('data-poster') || ph.getAttribute('data-fid');
    var owner = ph.getAttribute('data-fid') || fid;
    st.autoMediaCount++;
    call('fetch_media', { fid: fid, owner_fid: owner }).then(function (d) {
      if (!d.ok && !d.accepted) {
        ph.className = 'media-placeholder';
        st.mediaBatch = 0; st.autoMediaRunning = false; st.autoMediaStopped = true;
        setStatus('媒体加载未受理：' + (d.error || ''));
      }
    })['catch'](function (err) {
      ph.className = 'media-placeholder';
      st.mediaBatch = 0; st.autoMediaRunning = false; st.autoMediaStopped = true;
      fail(err);
    });
  }
  function busyMediaNode() {
    return document.querySelector('.media-placeholder.busy,.media-download.busy,.media-video.busy');
  }
  function stopMediaBatch(msg) {
    var n = busyMediaNode();
    if (n) n.className = n.className.replace(/\s*busy/, '');
    st.mediaBatch = 0; st.autoMediaRunning = false; st.autoMediaStopped = true;
    setStatus(msg);
  }
  function resultView(node, r) {
    var m = {
      fid: node.getAttribute('data-fid'), poster_fid: node.getAttribute('data-poster') || null,
      kind: node.getAttribute('data-kind') || 'image', hint: node.getAttribute('data-hint') || '',
      category: r.category, ext: r.ext, mime: r.mime, size: r.size || r.bytes,
      name: r.name, key: r.key, uri: null, poster_uri: null, available: false
    };
    if (r.is_poster) {
      m.category = 'video'; m.poster_uri = r.uri; m.uri = r.video_uri || null;
    } else {
      m.uri = r.uri; m.available = !!r.uri;
    }
    return m;
  }
  // Only retain the last source for a short reopen window; never cache a gallery.
  var viewer = {scale:1, fit:1, x:0, y:0, drag:null, release:0, focus:null};
  function imageActive() {
    return !$('lightboxModal').hidden && !$('imageStage').hidden && !$('lightboxImg').hidden;
  }
  function paintImage() {
    var a=viewer, img=$('lightboxImg');
    var dx=Math.max(0,(img.naturalWidth*a.scale-a.w)/2);
    var dy=Math.max(0,(img.naturalHeight*a.scale-a.h)/2);
    a.x=Math.max(-dx,Math.min(dx,a.x)); a.y=Math.max(-dy,Math.min(dy,a.y));
    img.style.transform='translate('+a.x+'px,'+a.y+'px) scale('+a.scale+')';
    img.classList.toggle('pan',dx>0 || dy>0);
    $('zoomValue').textContent=Number((a.scale*100).toFixed(a.scale<0.1?2:0))+'%';
    $('zoomOut').disabled=a.scale<=a.min; $('zoomIn').disabled=a.scale>=8;
  }
  function fitImage() {
    var img=$('lightboxImg'), stage=$('imageStage'), a=viewer;
    if (!imageActive() || !img.naturalWidth) return;
    a.w=stage.clientWidth; a.h=stage.clientHeight;
    a.fit=Math.min(1,a.w/img.naturalWidth,a.h/img.naturalHeight);
    a.min=Math.min(.1,a.fit); a.scale=a.fit; a.x=a.y=0; a.drag=null;
    paintImage();
  }
  function zoomImage(value, point) {
    if (!imageActive()) return;
    var a=viewer, next=Math.max(a.min,Math.min(8,value)), ratio=next/a.scale;
    var x=0,y=0;
    if(point){
      var r=$('imageStage').getBoundingClientRect();
      x=point.clientX-r.left-r.width/2; y=point.clientY-r.top-r.height/2;
    }
    a.x=x+(a.x-x)*ratio; a.y=y+(a.y-y)*ratio; a.scale=next; a.drag=null;
    paintImage();
  }
  function openImage(uri) {
    if (!uri) return;
    var v=$('lightboxVideo'), img=$('lightboxImg'), stage=$('imageStage');
    clearTimeout(viewer.release);
    if (!v.hidden) { v.pause(); v.removeAttribute('src'); v.hidden=true; }
    if ($('lightboxModal').hidden) viewer.focus=document.activeElement;
    $('lightboxModal').hidden=false; stage.hidden=false;
    $('btnLightboxClose').focus({preventScroll:true});
    function ready(){
      if (stage.hidden || $('lightboxModal').hidden || img.getAttribute('src')!==uri || !img.naturalWidth) return;
      $('imageStatus').hidden=true; img.hidden=false; $('imageTools').hidden=false; fitImage();
    }
    if (img.getAttribute('src')===uri && img.complete && img.naturalWidth) { ready(); return; }
    img.hidden=true; $('imageTools').hidden=true; $('imageStatus').hidden=false;
    $('imageStatus').textContent='正在加载图片…';
    img.onload=ready;
    img.onerror=function(){ $('imageStatus').textContent='图片加载失败，请关闭后重试'; };
    img.src=uri;
  }
  function hideImage() {
    viewer.drag=null;
    var img=$('lightboxImg'); img.onload=img.onerror=null;
    $('imageStage').hidden=true; $('imageTools').hidden=true;
    clearTimeout(viewer.release);
    if (img.hasAttribute('src')) viewer.release=setTimeout(function(){img.removeAttribute('src');},30000);
  }
  function bindImageViewer() {
    var img=$('lightboxImg'), stage=$('imageStage'), a=viewer;
    $('zoomIn').onclick=function(){zoomImage(a.scale*1.25);};
    $('zoomOut').onclick=function(){zoomImage(a.scale/1.25);};
    $('zoomFit').onclick=fitImage;
    $('zoomActual').onclick=function(){zoomImage(1);};
    stage.addEventListener('wheel',function(e){
      e.preventDefault(); if(e.deltaY) zoomImage(a.scale*(e.deltaY<0?1.2:1/1.2),e);
    },{passive:false});
    img.ondblclick=function(e){
      if(Math.abs(a.scale-a.fit)<.000001) zoomImage(a.fit<1?1:2,e); else fitImage();
    };
    img.onpointerdown=function(e){
      if(e.button!==0 || !img.classList.contains('pan')) return;
      img.setPointerCapture(e.pointerId); a.drag={id:e.pointerId,x:e.clientX-a.x,y:e.clientY-a.y};
    };
    img.onpointermove=function(e){
      if(!a.drag || e.pointerId!==a.drag.id) return;
      a.x=e.clientX-a.drag.x; a.y=e.clientY-a.drag.y; paintImage();
    };
    img.onlostpointercapture=img.onpointercancel=img.onpointerup=function(){a.drag=null;};
    window.addEventListener('resize',fitImage);
    document.addEventListener('keydown',function(e){
      if($('lightboxModal').hidden) return;
      if(e.key==='Escape') closeLightbox();
      else if(!imageActive() || e.ctrlKey || e.altKey || e.metaKey) return;
      else if(e.key==='+' || e.key==='=') zoomImage(a.scale*1.25);
      else if(e.key==='-') zoomImage(a.scale/1.25);
      else if(e.key==='0') fitImage();
      else if(e.key==='1') zoomImage(1);
      else return;
      e.preventDefault(); e.stopPropagation();
    },true);
  }
  // QtWebEngine 官方构建未启用 H.264/AAC 专有编解码，<video> 对 mp4 会报
  // MEDIA_ERR_SRC_NOT_SUPPORTED；优先交给独立 Qt 原生播放窗口，逐级降级。
  function inlineVideoSupported(uri) {
    var t = document.createElement('video');
    if (/\.webm(?:[?#]|$)/i.test(String(uri || '')))
      return !!t.canPlayType('video/webm; codecs="vp9, vorbis"');
    return !!t.canPlayType('video/mp4; codecs="avc1.42E01E, mp4a.40.2"');
  }
  function openSystemVideo(key) {
    if (!key) { setStatus('视频缓存文件名缺失，请重新加载视频'); return; }
    call('open_media', { key: key }).then(function (d) {
      setStatus(d.ok ? '已用系统播放器打开：' + (d.name || '')
                     : '播放失败：' + (d.error || ''));
    })['catch'](function (err) { fail(err); });
  }
  function launchVideo(key, uri) {
    function fallback() {
      if (uri && inlineVideoSupported(uri)) playVideo(uri);
      else openSystemVideo(key);
    }
    if (st.api && st.api.playVideo) {
      setStatus('正在打开视频播放器…');
      st.api.playVideo(key || '').then(function (ok) {
        if (ok) setStatus('视频已在独立播放窗口中打开');
        else fallback();
      })['catch'](fallback);
      return;
    }
    fallback();
  }
  function playVideo(uri) {
    if (!uri) { setStatus('视频尚未缓存，请稍后重试'); return; }
    if ($('lightboxModal').hidden) viewer.focus=document.activeElement;
    hideImage();
    var v = $('lightboxVideo');
    v.hidden = false; v.src = uri;
    $('lightboxModal').hidden = false;
    var p = v.play();
    if (p && p['catch']) p['catch'](function () { /* 自动播放受限时由 controls 手动播放 */ });
  }
  function closeLightbox() {
    var v = $('lightboxVideo');
    if (!v.hidden) { v.pause(); v.removeAttribute('src'); v.hidden = true; }
    hideImage();
    $('lightboxModal').hidden = true;
    if(viewer.focus && viewer.focus.isConnected) viewer.focus.focus({preventScroll:true});
    viewer.focus=null;
  }
  function onMsgClick(e) {
    var t = e.target;
    var hit = t.closest ? t.closest(
      '.msg-link,.mediathumb,.media-placeholder,.media-video,.media-btn') : null;
    if (!hit || !$('msgs').contains(hit)) return;
    e.preventDefault();
    if (hit.classList.contains('msg-link')) {
      var url = hit.getAttribute('data-url');
      if(!e.shiftKey && /^https?:\/\/(?:(?:www\.|m\.)?weibo\.(?:com|cn)\/(?:\d+|detail|status)\/[A-Za-z0-9]{7,20}|www\.sina\.cn\/news\/detail\/\d+\.html)\/?(?:[?#]|$)/.test(url)){openReader(url);return;}
      call('open_link', { url: url }).then(function (d) {
        setStatus(d.ok ? '已调用系统浏览器打开链接' : '链接未打开：' + (d.error || '已拒绝'));
      })['catch'](function (err) { setStatus('链接未打开：' + err); });
      return;
    }
    var video = hit.classList.contains('media-video') ? hit
      : (hit.closest ? hit.closest('.media-video') : null);
    if (video) {
      if (video.classList.contains('busy')) return;
      var vu = video.getAttribute('data-video-uri');
      if (vu) { launchVideo(video.getAttribute('data-key'), vu); return; }
      video.className = 'media-video busy';
      var badge = video.querySelector('.play-badge');
      if (badge) badge.textContent = '…';
      setStatus('正在下载视频，请稍候…');
      call('fetch_media', { fid: video.getAttribute('data-fid'),
                            owner_fid: video.getAttribute('data-fid') }).then(function (d) {
        if (!d.ok && !d.accepted) {
          video.className = 'media-video';
          if (badge) badge.textContent = '▶';
          setStatus('视频加载未受理：' + (d.error || ''));
        }
      })['catch'](function (err) {
        video.className = 'media-video';
        if (badge) badge.textContent = '▶';
        fail(err);
      });
      return;
    }
    if (hit.classList.contains('media-open')) {
      if (hit.classList.contains('busy')) return;
      hit.className = 'media-btn media-open busy';
      call('open_media', { key: hit.getAttribute('data-key') }).then(function (d) {
        hit.className = 'media-btn media-open';
        setStatus(d.ok ? '已用系统默认程序打开：' + (d.name || '')
                       : '打开失败：' + (d.error || ''));
      })['catch'](function (err) { hit.className = 'media-btn media-open'; fail(err); });
      return;
    }
    if (hit.classList.contains('media-download')) {
      if (hit.classList.contains('busy')) return;
      hit.className = 'media-btn media-download busy';
      var df = hit.getAttribute('data-fid');
      call('fetch_media', { fid: df, owner_fid: hit.getAttribute('data-owner') || df })
        .then(function (d) {
          if (!d.ok && !d.accepted) {
            hit.className = 'media-btn media-download';
            setStatus('文件下载未受理：' + (d.error || ''));
          }
        })['catch'](function (err) { hit.className = 'media-btn media-download'; fail(err); });
      return;
    }
    if (hit.classList.contains('mediathumb')) {
      openImage(hit.getAttribute('src'));
      return;
    }
    if (hit.classList.contains('busy')) return;
    st.mediaBatch = 4;
    st.autoMediaRunning = false;
    loadNextMedia(hit);
  }
  function atBottom() {
    var b = $('msgs');
    return b.scrollHeight - b.scrollTop - b.clientHeight < 60;
  }
  var searchSerial = 0, query = null;
  function searchHistory(append) {
    var serial = ++searchSerial, box = $('hits');
    $('moreHits').hidden = true;
    if (!append) {
      box.replaceChildren(); box.scrollTop = 0;
      query = {group: st.current, term: $('historyTerm').value.trim(), day: $('historyDay').value, limit: 30};
    }
    if (!query.term && !query.day) { $('historyHint').textContent = '请输入关键词、昵称或选择日期'; return; }
    $('historyHint').textContent = '正在查找本机记录…';
    call('history_search', query).then(function (d) {
      if (serial !== searchSerial || query.group !== st.current) return;
      if (!d.ok) throw Error(d.error);
      d.rows.reverse().forEach(function (r) {
        var item = document.createElement('button'); item.className = 'hit';
        var label = document.createElement('small'), snippet = document.createElement('span');
        label.textContent = (r.is_system ? '系统消息' : r.user) + ' · ' + r.date + ' ' + (r.hhmm || '');
        var body = r.own || '附件或分享内容', i = body.toLowerCase().indexOf(query.term.toLowerCase());
        snippet.textContent = (i > 35 ? '…' : '') + body.slice(Math.max(0,i-35), Math.max(0,i)+125);
        item.append(label,snippet); item.onclick = function () { locate(r.mid); }; box.append(item);
        query.before = r.mid;
      });
      $('historyHint').textContent = box.childElementCount ? '已显示 ' + box.childElementCount + ' 条 · 点击查看上下文' : '本群本地归档没有匹配记录';
      $('moreHits').hidden = !d.more;
    }).catch(function (e) { if (serial === searchSerial) $('historyHint').textContent = String(e); });
  }
  function locate(mid) {
    var serial = ++searchSerial, rev = st.viewRevision;
    call('history_search', {group:st.current, around:mid}).then(function (d) {
      if (serial !== searchSerial || rev !== st.viewRevision || !$('historyDialog').open) return;
      if (!d.ok) throw Error(d.error);
      $('historyDialog').close(); ++st.viewRevision; st.paging = false;
      st.located = mid; st.more = d.more; st.rows = d.rows;
      renderMessages(st.rows); updateJump();
      $('headSub').textContent = '正在查看历史上下文 · 点击「回到最新」退出';
    }).catch(function (e) { if (serial === searchSerial) $('historyHint').textContent = String(e); });
  }
  function updateJump() {
    var button = $('jumpLatest');
    button.hidden = !st.located && !st.arrivals && atBottom();
    button.textContent = (st.arrivals ? '新增 ' + num(st.arrivals) + ' 条 · ' : '') + '回到最新 ↓';
  }
  function loadOlder() {
    if (st.paging || !st.current || !st.rows.length || !st.more) return;
    st.paging = true;
    var revision = st.viewRevision, currentRows = st.rows;
    call('history_search', { group: st.current, limit: 60, before: st.rows[0].mid })
      .then(function (d) {
        if (revision !== st.viewRevision || currentRows !== st.rows) return;
        if (!d.ok) throw Error(d.error);
        st.more = d.more;
        if (!d.rows.length) return;
        var seen = new Set(st.rows.map(function (r) { return r.mid; }));
        prependPage(d.rows.filter(function (r) { return !seen.has(r.mid); }));
        st.actions.push('loadOlder:' + d.rows.length);
      })['catch'](function (e) { st.error = String(e); })
      .then(function () { st.paging = false; });
  }
  function markViewed() {
    if (st.located || st.arrivals || document.querySelector('dialog[open]') ||
        !st.current || st.viewedGroup !== st.current || document.hidden || !document.hasFocus() ||
        !atBottom() || !st.rows.length || document.querySelector('.modal:not([hidden])')) return;
    var ids = st.rows.slice(-60).map(function (r) { return r.mid; });
    return call('mark_read', {group: st.current, through_mid: ids}).then(refreshGroups)['catch'](fail);
  }
  function reloadMessages() {
    var name = st.current, rev = st.viewRevision, count = st.arrivals;
    if (!name || st.located || !atBottom() || $('historyDialog').open) return Promise.resolve();
    return call('history_search', { group: name, limit: 60 }).then(function (m) {
      if (st.current !== name || rev !== st.viewRevision || !atBottom() || $('historyDialog').open || count !== st.arrivals) return;
      if (!m.ok) throw Error(m.error);
      st.arrivals = 0; st.more = m.more;
      st.rows = m.rows || []; st.total = m.total || 0;
      renderMessages(st.rows);
      $('headSub').textContent = '本地归档 · 共 ' + num(st.total) + ' 条 · 当前显示最新 ' + st.rows.length + ' 条';
    }).catch(fail);
  }

  var drafts = new Map(), pendingSend = null, awaiting = new Map();
  function settleReceipt(ticket, confirmed) {
    var job=awaiting.get(ticket); if (!job) return;
    awaiting.delete(ticket);
    var d=draft(job.group);
    var unchanged = d.version === job.version;
    if (!unchanged) return;
    if (confirmed) { d.text=''; d.file=null; d.version++; }
    d.note=confirmed ? '已确认消息回流' : '核验超时，请先到官方客户端确认，切勿重复发送';
    if (job.group===st.current) paintDraft();
  }
  function draft(id) {
    if (!drafts.has(id)) drafts.set(id, {text:'', file:null, version:0, note:''});
    return drafts.get(id);
  }
  function paintDraft() {
    var d = draft(st.current), chip = $('removeAttachment');
    if ($('sendText').value !== d.text) $('sendText').value = d.text;
    var preview=$('previewAttachment');
    preview.hidden=!d.file?.preview;
    if (!preview.hidden) {
      var f=d.file, label=f.width+'×'+f.height+' · '+Math.ceil(f.size/1024)+' KB';
      if(preview.firstChild.getAttribute('src')!==f.preview) preview.firstChild.src=f.preview;
      preview.lastChild.textContent=label; preview.title=f.name+' · '+label+' · 点击放大（静态预览）';
    } else preview.firstChild.removeAttribute('src');
    chip.hidden = !d.file;
    chip.textContent = d.file ? '移除 × ' + d.file.name : '';
    chip.title = d.file ? '移除附件：' + d.file.name : '';
    $('composeTip').textContent = d.note || ((st.capabilities || {}).allow_message_sending ? 'Enter 发送 · Shift+Enter 换行' : '未启用发言');
    $('btnSend').className = pendingSend ? 'send busy' : 'send';
    updateSend();
  }
  function updateSend(){
    var d=draft(st.current), c=st.capabilities||{};
    $('btnSend').disabled=!!pendingSend || !st.current || st.viewedGroup!==st.current || !c.allow_message_sending || c.no_message_sending || (!d.text.trim()&&!d.file) || Array.from(awaiting.values()).some(j=>j.group===st.current&&j.version===d.version);
    $('btnAttach').disabled=!!pendingSend;
  }
  function selectGroup(name, automatic) {
    $('facePanel').hidden=true;
    st.viewedGroup = null;
    st.current = name;
    liveFromCapabilities(st.capabilities||{});
    showGroupResult();
    $('attachPanel').hidden = true;
    paintDraft();
    var cur = st.groups.filter(function (g) { return g.group_id === name; })[0];
    $('headName').textContent = cur ? cur.group_name : '—';
    var revision = st.viewRevision = (st.viewRevision || 0) + 1;
    if (name !== query?.group) {
      ++searchSerial; query = null; $('historyForm').reset(); $('hits').replaceChildren();
      $('moreHits').hidden = true; $('historyHint').textContent = '只查本机归档，不搜索引用原文';
    }
    st.located = null; st.arrivals = 0; st.more = false; st.paging = false;
    $('jumpLatest').hidden = true;
    st.rows = []; st.total = 0;
    $('msgs').textContent = '正在读取本地消息…';
    $('headAv').innerHTML = cur && cur.avatar
      ? '<img class="head-av-img" alt="群成员微博头像" title="以最近活跃成员头像代表" src="' +
        esc(cur.avatar) + '" data-fb="' + esc(shortName(cur ? cur.group_name : '群')) + '">'
      : esc(shortName(cur ? cur.group_name : '群'));
    bindAvatarFallback();
    renderGroups();
    setStatus('正在读取本地消息…');
    return Promise.all([
      call('history_search', { group: name, limit: 60 }),
      call('stats', { group: name })
    ]).then(function (a) {
      if (st.current !== name || revision !== st.viewRevision) return;
      var m = a[0], s = a[1];
      if (!m.ok) throw new Error(m.error);
      st.more = m.more;
      st.rows = m.rows || []; st.total = m.total || 0;
      renderMessages(st.rows);
      if (s.ok) { st.stats = s.stats; renderStats(st.stats); }
      st.viewedGroup = name; updateSend();
      if (!automatic) requestAnimationFrame(markViewed);
      $('headSub').textContent = '本地归档 · 共 ' + num(st.total) +
        ' 条 · 当前显示最新 ' + st.rows.length + ' 条';
      setStatus('已加载最新 ' + st.rows.length + ' 条 · 向上滚动加载更早消息');
      st.actions.push('selectGroup:' + name);
    })['catch'](function (e) { fail(e); });
  }

  // ---- 后台任务结果（state Signal） ----
  var LABELS = { read_post: '读取微博', poll: '从微博拉取新消息', send: '发送消息', export: '生成分析语料留档',
    send_verify: '只读核对发送结果',
    login_start: '申请二维码', login_check: '查询扫码状态',
    login_cancel: '取消登录', ai_analyze: 'AI 分析群聊',
    model_save: '保存模型设置', fetch_media: '加载本地媒体', result_save: '保存分析结果' };
  function label(a) { return LABELS[a] || a; }

  function handleDone(action, r) {
    r = r || {};
    if(action==='read_post'){showPost(r);setStatus(r.ok?'微博已加载':'微博未加载');return;}
    if (action === 'sync_faces') {
      if (r.faces) {
        faces=r.faces; paintFaces();
        var rows=new Map(st.rows.map(x=>[String(x.mid),x]));
        document.querySelectorAll('#msgs .msg').forEach(function(el){
          var row=rows.get(el.dataset.mid), body=el.querySelector('.mtext');
          if(row && body && body.textContent.includes('[')) body.innerHTML=contentHtml(row.own||'');
        });
      }
      $('faceHint').textContent=Object.keys(faces).length+' 个已缓存'; return;
    }
    if (action === 'avatars_updated') {
      st.avatars = r.avatars || null;
      var users = (r.avatars || {}).users || {};
      st.rows.forEach(function(row){
        var uri = users[row.from_uid]; if (!uri) return;
        row.avatar = uri;
        var old = $('msgs').querySelector('.msg[data-mid="'+CSS.escape(row.mid)+'"] .mav');
        if (old) {
          var img = document.createElement('img'); img.className='mav-img'; img.alt='微博头像';
          img.dataset.fb=old.textContent; img.src=uri; old.replaceWith(img);
        }
      });
      bindAvatarFallback();
      refreshGroups();
      return;
    }
    if (action === 'ai_analyze') {
      st.analyzing = false;
      stopAiStatusPoll();
      $('btnAnalyze').className = 'primary';
      var owner = aiGroup; aiGroup = null;
      if (!owner || (r.group_id && r.group_id !== owner)) return;
      if (r.ok && analysisScope) {
        r.scope=analysisScope; r.added=analysisScope.added;
        r.generated=new Date().toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
      }
      analysisScope=null;
      aiResults.set(owner, r);
      if (owner !== st.current) return;
      showGroupResult();
      if (!r.ok) { setStatus('AI 分析未完成：' + r.error); return; }
      setStatus('AI 分析完成：' + num(r.matched) + ' 条语料 · ' + r.model +
        (r.truncated ? '（语料曾被截断）' : ''));
      return;
    }
    if (action === 'model_save') {
      if (!r.ok) { $('modelNote').textContent = '保存失败：' + (r.error || '未知原因'); return; }
      $('modelModal').hidden = true;
      $('modelKey').value = '';
      Promise.all([call('model_config'), call('capabilities')]).then(function (a) {
        if (a[0].ok) { st.modelConfig = a[0].config || {}; }
        if (a[1].ok) setCapabilities(a[1].capabilities);
        updateModelState();
        setStatus('模型设置已保存到本机 config.json' +
          (r.resolved_endpoint ? ' · 实际请求端点 ' + String(r.resolved_endpoint) +
            (r.endpoint_auto ? '（已自动补全路径）' : '') : ''));
      });
      return;
    }
    if (action === 'fetch_media') {
      var node = busyMediaNode();
      if (!r.ok) {
        stopMediaBatch('媒体加载失败：' + String(r.error || '未知原因') + '（不自动重试）');
        return;
      }
      if (node && node.classList.contains('media-video')) {
        node.className = 'media-video';
        node.setAttribute('data-video-uri', r.uri || '');
        node.setAttribute('data-key', r.key || '');
        var vbadge = node.querySelector('.play-badge');
        if (vbadge) vbadge.textContent = '▶';
        launchVideo(r.key, r.uri);
      } else if (node && node.classList.contains('media-download')) {
        var card = node.parentNode;
        replaceNode(card, mediaItemHtml({
          fid: r.fid, poster_fid: null, kind: 'file',
          hint: card.getAttribute('data-hint') || '', category: r.category,
          ext: r.ext, mime: r.mime, size: r.size || r.bytes, name: r.name,
          key: r.key, uri: r.uri, poster_uri: null, available: !!r.uri
        }));
      } else if (node) {
        replaceNode(node, mediaItemHtml(resultView(node, r)));
      } else {
        reloadMessages();
      }
      setStatus(r.cached ? '媒体已命中本地缓存 · 零联网' :
        '媒体已下载到本地缓存：' + num(r.bytes) + ' B');
      if (st.mediaBatch > 0) { st.mediaBatch--; loadNextMedia(); }
      else st.autoMediaRunning = false;
      return;
    }
    if (action === 'result_save') {
      setStatus(r.ok ? '分析结果已保存：' + String(r.name)
                     : '保存失败：' + String(r.error || '未知原因'));
      return;
    }
    if (action === 'poll') {
      st.syncing=false; $('btnSync').disabled=st.capabilities.receive_mode==='paused';
      (r.results||[]).forEach(function(x){
        if (!x.ok) return;
        syncTimes.set(x.group_id,String(r.at||'').slice(11,16));
        var saved=aiResults.get(x.group_id);
        if(saved?.ok)saved.added=(saved.added||0)+Number(x.new||0);
        if(analysisScope?.group===x.group_id)analysisScope.added+=Number(x.new||0);
      });
      reportAge();
      (r.receipts || []).forEach(function(x){settleReceipt(x.ticket,x.confirmed);});
      if (st.capabilities.receive_mode === 'paused') { liveFromCapabilities(st.capabilities); refreshGroups(); return; }
      var rs = r.results || [];
      var paused = rs.some(function (x) { return !x.ok && x.reason === 'cooldown'; });
      if (!r.ok) {
        var reason=String(r.error || '实时同步未启用');
        var authFailed = reason.includes('微博认证失败（21301）');
        if (authFailed) reason = reason.slice(reason.indexOf('微博认证失败（21301）'));
        setLive(paused ? '请求冷却' : authFailed ? '认证失败' : /登录失效|未登录|登录过期|凭据已失效/.test(reason) ? '登录失效' : '本轮未同步', true, reason);
        setStatus('同步未执行：' + reason);
        return;
      }
      liveFromCapabilities(st.capabilities);
      if(r.sync_status==='complete' && syncTimes.get(st.current))setLive('已同步 · '+syncTimes.get(st.current),false);
      if (paused) setLive('已暂停 · 请求冷却', true, '账号级冷却或请求预算耗尽，本轮已停止拉取');
      refreshGroups();
      var curNew = 0;
      var gap = rs.some(function (x) { return x.gap_status === 'pending' || x.gap_status === 'unverified'; });
      if (!paused && (r.sync_status === 'partial' || gap)) setLive(r.sync_status === 'partial' ? '部分同步失败' : rs.some(x=>x.gap_status==='pending')?'补齐历史中':'历史待核实', true, '部分群未同步或尚未确认连续性');
      rs.forEach(function (x) { if (x.group_id === st.current) curNew += Number(x.arrivals == null ? x.new || 0 : x.arrivals); });
      var detail = rs.map(function (x) {
        return x.group + (x.ok ? ' +' + Number(x.new || 0) + ' 条'
          : '（' + (x.reason === 'cooldown' ? '冷却暂停' : String(x.error || '未取到')) + '）');
      }).join(' · ');
      if (r.new_total > 0) {
        if (curNew > 0) { st.arrivals += curNew; updateJump(); }
        else if (rs.some(function(x){return x.group_id===st.current && x.new>0;})) {
          reloadMessages(); setStatus('本群归档已更新，未增加实时未读 · ' + detail); return;
        }
        if (curNew > 0 && atBottom() && !st.located && !document.querySelector('dialog[open]')) {
          reloadMessages().then(refreshGroups);
          setStatus('拉取完成：本群新增 ' + curNew + ' 条，未自动标为已读' +
            (detail ? ' · ' + detail : ''));
        } else {
          setStatus('拉取完成：新到 ' + r.new_total + ' 条 · 未读角标已更新' +
            (detail ? ' · ' + detail : ''));
        }
      } else setStatus('拉取完成：暂无新消息 · ' + (r.at || '') +
        (detail ? ' · ' + detail : ''));
      return;
    }
    if (action === 'send') {
      var job = pendingSend;
      if (!job) return;
      if (!r.ok) { finishSend((r.verdict === 'unknown' ? '结果未知，切勿重复发送：' : '发送失败：') + r.error); return; }
      var d = draft(job.group);
      awaiting.set(r.ticket,job);
      setTimeout(function(){settleReceipt(r.ticket,false);},301000);
      d.note = '服务端已受理 · 待核实' + (r.audit_failed ? ' · 本机审计未写入，请勿重发' : ''); paintDraft();
      call('send_verify', { group: job.group, ticket: r.ticket }).then(function (reply) {
        if (!reply.ok && !reply.accepted) finishSend('服务端已受理，待核实，切勿重复发送');
      }).catch(function () { finishSend('回流未知，切勿重复发送'); });
      return;
    }
    if (action === 'send_verify') {
      if (!pendingSend) return;
      if (pendingSend.group === st.current && atBottom()) reloadMessages();
      refreshGroups();
      if (r.confirmed) awaiting.forEach(function(v,k){if(v===pendingSend)settleReceipt(k,true);});
      finishSend(r.confirmed ? '已确认本人消息回流' : (r.note || '结果未知，切勿重复发送'));
      return;
    }
    if (action === 'export') {
      st.lastExport = r;
      if (!r.ok) { setStatus('语料留档失败：' + esc(r.error || '未知原因')); return; }
      var reveal = r.revealed ? ' · 已打开所在文件夹'
        : (r.reveal_error ? ' · 文件夹打开失败：' + String(r.reveal_error) : '');
      setStatus('已按 AI分析范围生成语料留档 ' + String(r.name) + ' · 命中 ' +
        num(r.matched) + ' 条' + (r.truncated ? '（已截断，建议缩小范围）' : '') + reveal);
      return;
    }
    if (action === 'result_save') {
      setStatus(r.ok ? '分析结果已保存到 exports/' + (r.revealed ? ' · 已打开所在文件夹' : '')
                     : '保存结果未成功：' + String(r.error || '未知原因'));
      return;
    }
    if (action === 'login_start') {
      if (!st.loginOpen) return;
      $('archiveConfirm').disabled = false;
      if (!r.ok) { $('loginNote').textContent = '出码失败：' + (r.error || '未知原因'); return; }
      $('archiveMigration').hidden = !r.migration_required;
      $('qrImg').hidden = !!r.migration_required;
      if (r.migration_required) {
        $('loginNote').textContent = 'UID 不是昵称。请勿输入密码或验证码。';
        $('archiveUid').focus(); return;
      }
      $('qrImg').src = r.uri;
      $('loginNote').textContent = r.hint || '';
      openLogin();
      return;
    }
    if (action === 'login_check') {
      if (!r.ok || (r.status === 'confirmed' && !r.verified)) { clearInterval(st.loginTimer); st.loginTimer=null; $('loginNote').textContent = '登录未完成：' + (r.error || ''); return; }
      var s = r.status;
      if (s === 'wait') $('loginNote').textContent = '等待扫码…';
      else if (s === 'scanned') $('loginNote').textContent = '已扫码，请在手机上点确认登录。';
      else if (s === 'confirmed') {
        closeLogin();
        setStatus('登录成功（webim ' + String(r.verify_state) + '），凭据已写入本机 config.json');
        refreshGroups();
        call('capabilities').then(function (d) { if (d.ok) setCapabilities(d.capabilities); });
      } else if (s === 'expired') { closeLogin(); $('loginNote').textContent = '二维码已过期'; }
      else $('loginNote').textContent = '状态异常：' + s + ' ' + (r.detail || '');
      return;
    }
    if (action === 'login_cancel') { closeLogin(); return; }
    setStatus(label(action) + '：' + (r.ok ? '完成' : esc(r.error || '失败')));
  }

  function onState(txt) {
    var ev;
    try { ev = JSON.parse(txt); } catch (e) { return; }
    if(ev.type==='query_done'){
      var resolve=queries.get(ev.id);queries.delete(ev.id);if(resolve)resolve(ev.result);return;
    }
    if (ev.type === 'timer_changed') {
      call('capabilities').then(function (d) { if (d.ok) setCapabilities(d.capabilities); }); return;
    }
    st.events.push((ev.type || 'event') + ':' + (ev.action || ''));
    if(st.events.length>100)st.events.shift();
    if(window.__diagNoAutoMedia){st.diag.push(ev);if(st.diag.length>50)st.diag.shift();}
    if(ev.type==='task_started' && ev.action==='poll'){st.syncing=true; $('btnSync').disabled=true; setLive('同步中',false);}
    if(ev.type==='send_progress' && pendingSend?.group===ev.group){draft(ev.group).note='图片已上传，正在提交消息…';paintDraft();return;}
    if (ev.type === 'task_started') { setStatus('正在' + label(ev.action) + '…'); return; }
    if (ev.type === 'task_done') handleDone(ev.action, ev.result);
  }

  // ---- 交互动作 ----
  function finishSend(note) {
    if (!pendingSend) return;
    var group = pendingSend.group;
    draft(group).note = note; pendingSend = null; paintDraft();
    if (group === st.current) setStatus(note);
  }
  function doSend() {
    if ($('btnSend').disabled || pendingSend || !st.current || st.current !== st.viewedGroup) return;
    var d = draft(st.current), file = d.file;
    if (Array.from(awaiting.values()).some(function(j){return j.group===st.current && j.version===d.version;})) {
      setStatus('此条消息仍待核实，请勿重复发送'); return;
    }
    d.text = $('sendText').value;
    if (!d.text.trim() && !file) { setStatus('消息内容为空，未发送'); return; }
    var group=st.current, version=d.version, text=d.text;
    if (!$('confirmModal').hidden || !$('lightboxModal').hidden) return;
    if (!window.confirm('确认发到「'+$('headName').textContent+'」？\n'+
        (file ? '含一张图片\n' : '') + text)) return;
    // A native confirmation dialog runs a nested event loop. Recheck the draft afterwards.
    if (pendingSend || group!==st.current || group!==st.viewedGroup || $('btnSend').disabled ||
        d!==draft(group) || version!==d.version || text!==$('sendText').value || file!==d.file) {
      setStatus('群聊、草稿或权限已变化，请重新确认'); return;
    }
    pendingSend = Object.freeze({group:group, version:version, file:file, text:text});
    d.note = file ? '正在上传图片…' : '发送中…'; paintDraft();
    var p = {confirmed:true, group:pendingSend.group, text:pendingSend.text, fids:[]};
    if (file && file.fid) p.fids = [file.fid];
    else if (file) p.attachment_path = file.path;
    call('send', p).then(function (reply) {
      if (!reply.ok && !reply.accepted) finishSend(reply.error || '未受理');
    }).catch(function () { finishSend('结果未知，切勿重复发送'); });
  }
  function isoDay(d) {
    return [d.getFullYear(), String(d.getMonth()+1).padStart(2,'0'), String(d.getDate()).padStart(2,'0')].join('-');
  }
  function currentDay(now = new Date()) {
    return isoDay(new Date(now.getFullYear(), now.getMonth(), now.getDate() - (now.getHours() < 4 ? 1 : 0)));
  }
  var followDay = true, targetDate, month;
  function setDateButton(id, value) {
    var button = $(id);
    button.value = button.textContent = value;
    button.setAttribute('aria-label', (id === 'scopeFrom' ? '起始日期 ' : '结束日期 ') + value);
  }
  function followToday() {
    var day = currentDay();
    if (!followDay || $('scopePicker').open || $('scopeFrom').value === day) return;
    setDateButton('scopeFrom',day); setDateButton('scopeTo',day);
    if (st.ready) reportAge();
  }
  function paintMonth() {
    var y = month.getFullYear(), m = month.getMonth(), grid = $('calendarDays');
    $('monthText').textContent = y + ' 年 ' + (m+1) + ' 月';
    grid.replaceChildren();
    for (var day of '一二三四五六日') {
      var label = document.createElement('span'); label.textContent = day; grid.append(label);
    }
    for (let i=1; i<=new Date(y,m+1,0).getDate(); i++) {
      let btn = document.createElement('button'), value = isoDay(new Date(y,m,i));
      if (i === 1) btn.style.gridColumnStart = String((month.getDay()+6)%7+1);
      btn.type = 'button'; btn.textContent = i; btn.setAttribute('aria-label',value);
      btn.setAttribute('aria-pressed',String($(targetDate).value === value));
      btn.onclick = function () {
        followDay = false; setDateButton(targetDate,value);
        if ($('scopeFrom').value > $('scopeTo').value) setDateButton(targetDate === 'scopeFrom' ? 'scopeTo' : 'scopeFrom',value);
        $('scopePicker').close(); $(targetDate).dispatchEvent(new Event('change'));
      };
      grid.append(btn);
    }
  }
  function bindDates() {
    followToday(); window.addEventListener('focus',followToday); setInterval(followToday,30000);
    ['scopeFrom','scopeTo'].forEach(function (id) {
      $(id).onclick = function () {
        followToday(); targetDate = id;
        var parts = $(id).value.split('-').map(Number);
        month = new Date(parts[0],parts[1]-1,1);
        $('calendarTitle').textContent = id === 'scopeFrom' ? '选择起始日期' : '选择结束日期';
        paintMonth(); $('scopePicker').showModal();
        $('calendarDays').querySelector('[aria-pressed=true]').focus();
      };
    });
    $('prevMonth').onclick = function () { month.setMonth(month.getMonth()-1); paintMonth(); };
    $('nextMonth').onclick = function () { month.setMonth(month.getMonth()+1); paintMonth(); };
    $('calendarClose').onclick = function () { $('scopePicker').close(); followToday(); };
    $('resetDay').onclick = function () {
      $('scopePicker').close(); followDay = true;
      var day = currentDay(); setDateButton('scopeFrom',day); setDateButton('scopeTo',day);
      $('scopeFrom').dispatchEvent(new Event('change'));
    };
  }
  function currentScope() {
    followToday();
    var kw = String($('scopeKeywords').value || '').split(/[,，、\s]+/)
      .map(function (s) { return s.trim(); }).filter(Boolean);
    return {
      group: st.current, sections: st.sections.slice(),
      appendix: st.appendix.slice(),
      date_from: $('scopeFrom').value || null, date_to: $('scopeTo').value || null,
      keywords: kw, keyword_mode: 'any', content_mode: $('scopeMode').value || 'own',
      instruction: String($('aiText').value || '').trim().slice(0, 500)
    };
  }
  function doExport() {
    var p = currentScope();
    st.scope = { date_from: p.date_from, date_to: p.date_to,
                 keywords: p.keywords, content_mode: p.content_mode };
    setStatus('正在按 AI分析范围生成语料留档…');
    call('export', p).then(function (d) {
      if (!d.ok && !d.accepted) setStatus('语料留档未受理：' + (d.error || ''));
    })['catch'](function (e) { fail(e); });
  }
  function askConfirm(text, onOk) {
    $('confirmText').textContent = text;
    st.pendingConfirm = onOk;
    $('confirmModal').hidden = false;
  }
  function stopAiStatusPoll() {
    if (st.aiTimer) { clearInterval(st.aiTimer); st.aiTimer = null; }
  }
  function startAiStatusPoll() {
    stopAiStatusPoll();
    var tick = function () {
      call('ai_status').then(function (d) {
        if (!st.analyzing || aiGroup !== st.current) return;
        if (!d.ok || !d.running) return;
        $('resultMeta').textContent = '正在分析 · 已 ' + Math.round(d.elapsed_seconds || 0) +
          's · ' + (d.host || '未配置端点') + ' · 超时 ' + (d.timeout_seconds || 60) + 's';
        $('resultMeta').title = '阶段：' + String(d.phase || '') +
          ' · 端点路径：' + String(d.endpoint_path || '/') +
          ' · 模型：' + String(d.model || '') +
          ' · 语料：' + num(d.chars) + ' 字符';
      })['catch'](function () { stopAiStatusPoll(); });
    };
    tick();
    st.aiTimer = setInterval(tick, 2000);
  }
  function doAnalyze() {
    if (st.analyzing || st.preparing || st.previewId) return;
    st.preparing=true; $('btnAnalyze').disabled=true; setStatus('正在本地构建分析快照…');
    var p = currentScope();
    st.scope = { date_from: p.date_from, date_to: p.date_to,
                 keywords: p.keywords, content_mode: p.content_mode };
    call('analyze_preview', p).then(function (d) {
      if (!d.ok) { setStatus('无法分析：' + (d.error || '范围无效')); return; }
      if (JSON.stringify(currentScope()) !== JSON.stringify(p)) { call('cancel_preview', {snapshot_id:d.snapshot_id});setStatus('分析条件发生变化，请重新分析'); return; }
      analysisScope=Object.assign({},p,{added:0});
      st.previewId = d.snapshot_id;
      clearTimeout(st.previewTimer);
      st.previewTimer=setTimeout(function(){
        if (st.previewId!==d.snapshot_id) return;
        $('btnConfirmCancel').click();
        setStatus('分析预览已超时，未发送，请重新分析');
      },300000);
      var lines = [
        '确认后只外发本次快照，5 分钟内有效。',
        '· 模型：' + d.model,
        '',
        '· 外发端点：' + (d.endpoint || '未配置模型端点') +
          (d.endpoint_auto ? '（已自动补全路径）' : ''),
        '· 群范围：' + (d.group || '全部群'),
        '· 统计时间：' + (d.time_range || d.date_from + ' ~ ' + d.date_to),
        '· 关键词（任一）：' + (p.keywords.join('、') || '不限'),
        '· 外发：群名、日期、昵称、正文、命中统计及分析要求。消息编号改用临时序号，正文仍可能包含个人信息。',
        '· 命中消息：' + num(d.matched) + ' 条',
        '· 语料规模：' + num(d.chars) + ' 字符',
        '· 语料口径：' + (d.content_mode === 'full' ? '含引用原文' : '不含引用原文'),
        '· 分析维度：' + (d.sections || []).join('、'),
        '· 附注标注：' + (d.appendix || []).join('、') + '（有内容才输出）',
        '· 补充命令：' + (p.instruction || '无')
      ];
      if (d.truncated) lines.push('', '注意：本范围共 ' + num(d.matched_total) +
        ' 条，已按上限截断；请缩小范围后重试。');
      askConfirm(lines.join('\n'), function () {
        st.previewId = null;
        if (p.group !== st.current || d.group_id !== st.current) {
          call('cancel_preview', {snapshot_id:d.snapshot_id}); setStatus('群聊已改变，请重新分析'); return;
        }
        st.analyzing = true; aiGroup = p.group;
        $('btnAnalyze').className = 'primary busy';
        showGroupResult();
        call('ai_analyze', {snapshot_id:d.snapshot_id, confirmed:true}).then(function (r) {
          if (!r.ok && !r.accepted) handleDone('ai_analyze', r);
          else if (st.analyzing) startAiStatusPoll();
        }).catch(function (e) { handleDone('ai_analyze', {ok:false,error:String(e)}); });
      });
    })['catch'](function (e) { setStatus('范围预览失败：' + e); }).finally(function(){st.preparing=false;$('btnAnalyze').disabled=false;});
  }
  function openModelDialog() {
    call('model_config').then(function (d) {
      if (!d.ok) { setStatus('模型配置不可读：' + (d.error || '')); return; }
      st.modelConfig = d.config || {};
      var c = st.modelConfig;
      $('modelBaseUrl').value = c.base_url || '';
      $('modelName').value = c.model || '';
      $('modelTimeout').value = c.timeout_seconds || 60;
      $('modelKey').value = '';
      updateModelState();
      $('modelModal').hidden = false;
    })['catch'](function (e) { setStatus('模型配置不可读：' + e); });
  }
  function saveModel() {
    var p = {
      base_url: String($('modelBaseUrl').value || '').trim(),
      model: String($('modelName').value || '').trim(),
      api_key: String($('modelKey').value || '').trim(),
      timeout_seconds: Number($('modelTimeout').value || 60)
    };
    if (!p.base_url || !p.model) { $('modelNote').textContent = '接口地址与模型名称不能为空'; return; }
    $('modelNote').textContent = '正在保存到本机…';
    call('model_save', p).then(function (d) {
      if (!d.ok && !d.accepted) $('modelNote').textContent = '保存未受理：' + (d.error || '');
    })['catch'](function (e) { $('modelNote').textContent = '保存失败：' + e; });
  }
  var readerVersion = 0, readerSource = '', readerTokens = null;
  function paintReport(raw) {
    var box = $('readerText'), nav = $('readerOutline'), mode = $('readerMode');
    box.replaceChildren(); nav.replaceChildren(); nav.hidden = true; box.onscroll = null;
    box.classList.toggle('raw',raw); mode.setAttribute('aria-pressed',String(raw));
    mode.textContent = raw ? '排版阅读' : '查看原文';
    if (raw) { box.textContent = readerSource; box.scrollTop = 0; return; }
    var safe = new Set('h1 h2 h3 h4 h5 h6 p ul ol li em strong s blockquote table thead tbody tr th td'.split(' '));
    var root = document.createDocumentFragment(), stack = [root];
    readerTokens.forEach(function (token) {
      var [op,v,arg] = token, parent = stack[stack.length-1], el;
      if (op === 'close') { if (stack.length > 1) stack.pop(); return; }
      if (op === 'text') {
        var group=st.current, refs=aiResults.get(group)?.citations||{};
        String(v).split(/(【原文[:：][1-9][0-9]{0,4}】)/g).forEach(function(part){
          var n=part.match(/^【原文[:：]([1-9][0-9]{0,4})】$/), mid=n && refs[n[1]];
          if (!mid || parent.closest?.('code,pre,button')) {parent.append(document.createTextNode(part));return;}
          var link=document.createElement('button');link.className='report-link';link.textContent='查看原文';
          link.title='定位本群原文，引用准确性请自行核对';
          link.onclick=function(){
            if(group!==st.current || !box.contains(link))return;
            $('reportReader').close();
            if(innerWidth<=1000 && st.aiVisible)toggleAi();
            $('historyDialog').showModal();$('historyHint').textContent='正在定位报告引用…';locate(mid);
          };
          parent.append(link);
        });return;
      }
      if (op === 'open') {
        el = document.createElement(safe.has(v) ? v : 'span');
        if (v === 'a' && /^https?:\/\//i.test(arg || '')) {
          el = document.createElement('button'); el.className = 'report-link'; el.title = arg;
          el.onclick = function () { call('open_link',{url:arg}).then(function (r) {
            if (!r.ok) $('readerMeta').textContent = '链接未打开：' + (r.error || '已拒绝');
          }); };
        }
        if (v === 'ol' && Number.isInteger(arg)) el.start = arg;
        if (v === 'table') {
          var wrap = document.createElement('div'); wrap.className = 'table-scroll'; parent.append(wrap); parent = wrap;
        }
        parent.append(el); stack.push(el); return;
      }
      if (['br','hr','code','pre'].includes(op)) {
        el = document.createElement(op); if (v) el.textContent = v; parent.append(el);
      }
    });
    box.append(root); box.scrollTop = 0;
    var headings = Array.from(box.querySelectorAll('h1,h2,h3')).filter(function (h) {return h.textContent.trim();});
    if (headings.length < 2) return;
    nav.hidden = false;
    var links = headings.map(function (h) {
      var b = document.createElement('button'); b.textContent = h.textContent;
      if (h.tagName === 'H3') b.style.paddingLeft = '20px';
      b.onclick = function () { h.scrollIntoView({block:'start'}); };
      nav.append(b); return b;
    });
    var last = -1;
    box.onscroll = function () {
      var top = box.getBoundingClientRect().top + 32, i = 0;
      while (i+1 < headings.length && headings[i+1].getBoundingClientRect().top <= top) i++;
      if (i === last) return;
      if (last >= 0) links[last].removeAttribute('aria-current');
      links[i].setAttribute('aria-current','true'); last = i;
    };
    box.onscroll();
  }
  function copyResult() {
    var t = st.lastResult || '';
    if (!t) { setStatus('尚无分析结果可复制'); return; }
    try {
      var ta = document.createElement('textarea');
      ta.value = t; document.body.appendChild(ta); ta.select();
      document.execCommand('copy'); document.body.removeChild(ta);
      setStatus('分析结果已复制到剪贴板');
    } catch (e) { setStatus('复制失败：' + e); }
  }
  function saveResult() {
    if (!st.lastResult) { setStatus('尚无分析结果可保存'); return; }
    call('result_save', { text: st.lastResult }).then(function (d) {
      if (!d.ok && !d.accepted) setStatus('保存未受理：' + (d.error || ''));
    })['catch'](function (e) { fail(e); });
  }
  function openLogin() { st.loginOpen = true; $('loginModal').hidden = false; startLoginTimer(); }
  function closeLogin() {
    st.loginOpen = false; $('loginModal').hidden = true;
    $('archiveUid').value = ''; $('qrImg').removeAttribute('src');
    if (st.loginTimer) { clearInterval(st.loginTimer); st.loginTimer = null; }
  }
  function startLoginTimer() {
    if (st.loginTimer) clearInterval(st.loginTimer);
    st.loginTimer = setInterval(function () {
      if (!st.loginOpen) return;
      call('login_check', {});
    }, 2500);
  }
  function openReader(url) {
    if(st.api && st.api.openReader){
      st.api.openReader(url||'').then(ok=>{if(!ok)openInlineReader(url);}).catch(()=>openInlineReader(url));
      return;
    }
    openInlineReader(url);
  }
  function openInlineReader(url){
    $('readerModal').hidden=false;
    if(url && !$('readerGo').disabled){$('readerUrl').value=url; readPost(false);}
    else if(!$('readerGo').disabled){$('readerUrl').focus();$('readerUrl').select();}
  }
  function readPost(pub){
    const url=$('readerUrl').value.trim();
    if(!url || $('readerGo').disabled)return;
    ['readerGo','readerPublic','readerUrl'].forEach(k=>$(k).disabled=true);
    $('readerBody').replaceChildren(); $('readerNote').textContent='正在读取正文并核对图片…';
    call('read_post',{url:url,public:pub}).then(r=>{if(!r.accepted)showPost(r);}).catch(()=>showPost({error:'客户端连接中断'}));
  }
  function showPost(r){
    ['readerGo','readerPublic','readerUrl'].forEach(k=>$(k).disabled=false);
    const body=$('readerBody'); body.replaceChildren();
    if(!r.ok){$('readerNote').textContent=r.error||'读取失败';return;}
    const add=(root,tag,text,cls)=>{const el=document.createElement(tag);el.textContent=text||'';if(cls)el.className=cls;root.append(el);return el;};
    $('readerNote').textContent=r.posts[0].source==='微博'?'点击图片可放大。部分配图缺失时也会尝试补齐。':'新浪新闻公开页可能不含转发原文；如有缺失，请粘贴原博链接。';
    r.posts.forEach((p,index)=>{
      const card=add(body,'article','','reader-post');
      add(card,'b',(index?'转发原文 · ':'')+p.author);
      add(card,'small',[p.date,p.source,'MID '+p.mid].filter(Boolean).join('  ·  '));
      add(card,'p',p.text || '（无文字正文）');
      if(p.text_state==='full')add(card,'small','已展开全文');
      else if(p.long){
        const line=add(card,'div','','reader-row');
        add(line,'small','全文暂未加载，当前显示摘要。');
        add(line,'button','重试加载全文').onclick=()=>{
          $('readerUrl').value=r.posts[0].mid;
          readPost(false);
        };
      }
      const pics=add(card,'div','','reader-pics');
      p.images.forEach((im,i)=>{
        const b=add(pics,'button');
        if(im.uri){const img=add(b,'img');img.alt='第 '+(i+1)+' 张配图';img.src=im.uri;b.onclick=()=>openImage(im.uri);}
        else {
          b.disabled=true;
          if(im.state==='redirect_placeholder'){
            b.className='reader-redirect';
            add(b,'small','第 '+(i+1)+' 张 · '+im.source+' · HTTP '+im.http_status);
            add(b,'strong','服务端重定向至占位图');
            add(b,'small','当前来源未返回实际图片，无法确认原图是否已删除。');
            return;
          }
        }
        const desc=im.size||({placeholder:'疑似占位图',missing:'未提供图片',denied:'不可访问',failed:'加载失败'})[im.state];
        add(b,'small',(i+1)+' · '+im.source+' · '+desc);
      });
      const row=add(card,'div','','reader-row');
      add(row,'small',p.count?'已显示 '+p.images.filter(x=>x.uri).length+' / '+p.count+' 张':'未返回配图');
      add(row,'button','打开原帖').onclick=()=>call('open_link',{url:p.url});
      add(row,'button','新浪新闻').onclick=()=>call('open_link',{url:p.news});
    });
  }
  function bind() {
    $('btnReader').onclick=()=>openReader();
    $('readerGo').onclick=()=>readPost(false); $('readerPublic').onclick=()=>readPost(true);
    $('readerClose').onclick=()=>{
      $('readerModal').hidden=true;
      if(groupsDeferred)renderGroups();
      scheduleAutoMedia();
      $('btnReader').focus({preventScroll:true});
    };
    $('readerUrl').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();readPost(false);}};
    document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!$('readerModal').hidden&&$('lightboxModal').hidden)$('readerClose').click();},true);
    bindDates();
    $('groupFilter').addEventListener('input', function (e) {
      st.groupQuery = String(e.target.value || '').trim();
      renderGroups();
    });
    $('btnToggleAi').addEventListener('click', toggleAi);
    window.addEventListener('resize', syncAiPanel);
    $('msgs').addEventListener('scroll', function () {
      var b = $('msgs');
      updateJump();
      if (st.ready && b.scrollTop < 60 && b.scrollHeight > b.clientHeight + 60) loadOlder();
    });
    $('msgs').addEventListener('click', onMsgClick);
    $('previewAttachment').onclick=function(){var f=draft(st.current).file;if(f?.preview)openImage(f.preview);};
    $('removeAttachment').addEventListener('click', function () { var d=draft(st.current); d.file=null; d.note=''; d.version++; paintDraft(); });
    $('sendText').addEventListener('input', function () {
      var d = draft(st.current); d.text = this.value; d.version++; d.note='';updateSend(); $('composeTip').textContent='Enter 发送 · Shift+Enter 换行';
    });
    $('btnSend').addEventListener('click', doSend);
    $('sendText').addEventListener('keydown', function (e) {
      if (e.isComposing || e.keyCode === 229 || e.repeat) return;
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); doSend(); }
    });
    $('btnFace').onclick=function(){
      $('attachPanel').hidden=true; $('facePanel').hidden=!$('facePanel').hidden;
      if (!$('facePanel').hidden) {paintFaces(); moreFaces();}
    };
    document.addEventListener('click',function(e){
      if (!$('facePanel').hidden && !$('facePanel').contains(e.target) && !$('btnFace').contains(e.target)) {
        $('facePanel').hidden=true;
      }
    },true);
    document.addEventListener('keydown',function(e){if(e.key==='Escape') $('facePanel').hidden=true;});
    $('pickPicture').onclick=async function(){
      var group=st.current, reply=await call('pick_picture',{group:group});
      if(!reply.ok) {setStatus(reply.error||'未选择图片');return;}
      if(!reply.item || group!==st.current) return;
      if (!reply.item.fid && !st.capabilities?.media_upload_configured) {
        const hint='未配置 media_upload_url，图片未附加。可继续发送文字。';
        $('composeTip').textContent=hint; setStatus(hint); return;
      }
      var d=draft(group); d.file=reply.item; d.version++; d.note=reply.item.fid?'已附加图片':'点击发送后上传图片';
      $('attachPanel').hidden=true; paintDraft();
    };
    $('btnAttach').addEventListener('click', function () {
      $('facePanel').hidden=true;
      $('attachPanel').hidden = !$('attachPanel').hidden;
    });
    $('btnAttachClose').addEventListener('click', function () { $('attachPanel').hidden = true; });
    function openHistory() {
      if (!st.current || st.viewedGroup !== st.current || document.querySelector('.modal:not([hidden]),dialog[open]')) return;
      $('historyDialog').showModal(); $('historyTerm').focus();
    }
    $('btnHistory').onclick = openHistory;
    document.addEventListener('keydown', function (e) {
      if (e.ctrlKey && e.key === 'f') { e.preventDefault(); openHistory(); }
    });
    $('closeHistory').onclick = function () { $('historyDialog').close(); };
    $('historyForm').onsubmit = function (e) { e.preventDefault(); searchHistory(false); };
    $('moreHits').onclick = function () { searchHistory(true); };
    $('jumpLatest').onclick = function () { if (st.current) selectGroup(st.current, false); };
    ['btnExportCorpus', 'btnExportHead'].forEach(function (id) {
      $(id).addEventListener('click', doExport);
    });
    $('btnAnalyze').addEventListener('click', doAnalyze);
    $('btnModelSettings').addEventListener('click', openModelDialog);
    $('btnModelSave').addEventListener('click', saveModel);
    $('btnModelClose').addEventListener('click', function () {
      $('modelKey').value = ''; $('modelModal').hidden = true;
    });
    function clearSnapshot() {
      $('snapshotDetails').open=false; $('snapshotBody').textContent='';
    }
    $('snapshotDetails').ontoggle=async function(){
      var id=st.previewId;
      if(!this.open || !id){$('snapshotBody').textContent='';return;}
      $('snapshotBody').textContent='正在读取本地快照…';
      var r=await call('snapshot_text',{snapshot_id:id}).catch(function(){return {error:'读取失败'};});
      if(this.open && id===st.previewId) $('snapshotBody').textContent=r.ok ? '系统指令\n'+r.system+'\n\n用户语料\n'+r.corpus : r.error;
    };
    $('btnConfirmOk').addEventListener('click', function () {
      clearSnapshot();
      $('confirmModal').hidden = true;
      var fn = st.pendingConfirm; st.pendingConfirm = null;
      if (fn) fn();
    });
    $('btnConfirmCancel').addEventListener('click', function () {
      clearSnapshot(); analysisScope=null;
      $('confirmModal').hidden = true; st.pendingConfirm = null;
      call('cancel_preview', {snapshot_id:st.previewId}); st.previewId = null;
      setStatus('已取消本次 AI 分析，未外发任何语料');
    });
    $('btnRead').onclick = function () {
      if (!st.lastResult) return;
      $('readerTitle').textContent = $('headName').textContent + ' · AI 分析结果';
      $('readerMeta').textContent = $('resultMeta').title || $('resultMeta').textContent;
      var version = ++readerVersion;
      readerSource = st.lastResult; readerTokens = null; $('readerMode').hidden = true;
      $('readerText').textContent = '正在排版…'; $('reportReader').showModal(); $('readerText').focus();
      call('report_tokens',{text:readerSource}).then(function (d) {
        if (version !== readerVersion || !$('reportReader').open) return;
        if (!d.ok) throw Error('unavailable');
        readerTokens = d.tokens; paintReport(false); $('readerMode').hidden = false;
      }).catch(function () {
        if (version !== readerVersion || !$('reportReader').open) return;
        paintReport(true); $('readerMeta').textContent += ' · 排版不可用，已显示原文';
      });
    };
    $('readerMode').onclick = function () { if (readerTokens) paintReport(!$('readerText').classList.contains('raw')); };
    $('closeReader').onclick = function () { $('reportReader').close(); };
    $('reportReader').onclose = function () {
      ++readerVersion; readerSource = ''; readerTokens = null; $('readerText').onscroll = null;
      $('readerText').replaceChildren(); $('readerOutline').replaceChildren(); $('readerOutline').hidden = true;
    };
    $('btnResultCopy').addEventListener('click', copyResult);
    $('btnResultSave').addEventListener('click', saveResult);
    bindImageViewer();
    $('btnLightboxClose').addEventListener('click', closeLightbox);
    $('lightboxModal').addEventListener('click', function (e) {
      if (e.target === $('lightboxModal') || e.target === $('imageStage') || e.target === $('imageStatus')) closeLightbox();
    });
    $('aiText').addEventListener('keydown', function (e) {
      if (e.isComposing || e.keyCode === 229 || e.repeat) return;
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); doAnalyze(); }
    });
    $('msgs').addEventListener('click', markViewed);
    $('msgs').addEventListener('wheel', function () { requestAnimationFrame(markViewed); });
    $('receiveMode').addEventListener('change', function () {
      var mode = this.value;
      this.value = st.capabilities.receive_mode;
      $('receiveNotice').hidden = mode !== 'full';
      if (mode === 'full') return;
      changeReceiveMode(mode);
    });
    function changeReceiveMode(mode) {
      $('receiveNotice').hidden = true;
      call('receive_mode', {mode: mode, confirmed: mode === 'full'}).then(function (d) {
        if (!d.ok) { setStatus(d.error); return; }
        setCapabilities(d.capabilities);
        setStatus(mode === 'paused' ? '已暂停消息查询，已发出的请求可能仍在完成' : '已恢复全文接收，重启后保持此模式');
      })['catch'](fail);
    }
    $('receiveYes').onclick = function () { changeReceiveMode('full'); };
    $('receiveNo').onclick = function () { $('receiveNotice').hidden = true; };
    $('btnSync').addEventListener('click', function () { call('poll', {}); });
    $('archiveConfirm').onclick = function () {
      var uid = $('archiveUid').value.trim();
      if (!/^[1-9][0-9]{0,19}$/.test(uid)) { $('loginNote').textContent = '请填写原账号的数字 UID。'; return; }
      $('archiveUid').value = ''; this.disabled = true;
      $('loginNote').textContent = '正在申请二维码…';
      call('login_start', {migrate:true, expected_owner:uid});
    };
    $('btnLogin').addEventListener('click', function () {
      if (st.loginOpen) return;
      st.loginOpen = true; $('loginModal').hidden = false;
      $('archiveMigration').hidden = true; $('qrImg').hidden = true;
      $('loginNote').textContent = '正在申请二维码…';
      call('login_start', {});
    });
    $('btnLoginClose').addEventListener('click', function () {
      closeLogin(); call('login_cancel', {});
    });
    ['scopeKeywords','aiText'].forEach(id=>$(id).addEventListener('input',reportAge));
    ['scopeFrom', 'scopeTo', 'scopeMode', 'scopeKeywords'].forEach(function (id) {
      $(id).addEventListener('change', function () {
        st.scope = currentScope(); reportAge();
        setStatus('AI分析范围已更新，可直接分析');
      });
    });
    syncAiPanel();
  }

  function fail(e) {
    st.error = String(e);
    setStatus('桥接失败：' + st.error);
    $('msgs').innerHTML = '<div class="empty">无法读取本地库：' + esc(st.error) + '</div>';
  }

  function boot() {
    if (typeof qt === 'undefined' || !qt.webChannelTransport) {
      fail('qt.webChannelTransport 未注入'); return;
    }
    new QWebChannel(qt.webChannelTransport, function (ch) {
      st.api = ch.objects.api;
      if (!st.api) { fail('api 对象未注册'); return; }
      if (st.api.state) st.api.state.connect(onState);
      Promise.all([call('bootstrap'), call('capabilities'), call('model_config')]).then(function (a) {
        var d = a[0], c = a[1], mc = a[2];
        if (!d.ok) throw new Error(d.error);
        st.groups = d.groups || [];
        faces=d.faces||{}; faceNames=d.face_names||[];
        if (!window.__diagNoAutoMedia && !Object.keys(faces).length) setTimeout(moreFaces,2000);
        st.focus = d.focus;
        st.stats = d.stats;
        st.current = d.current_group;
        st.groups.forEach(function (g) { st.unread[g.group_id] = Number(g.unread || 0); });
        if (c.ok) setCapabilities(c.capabilities);
        if (mc.ok) st.modelConfig = mc.config || {};
        updateModelState();
        renderGroups();
        renderFocus();
        renderStats(st.stats);
        st.ready = true;
        st.actions.push('bootstrap');
        if (st.current) return selectGroup(st.current, true);
      })['catch'](fail);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    bind();
    var t = 0;
    (function wait() {
      if (typeof QWebChannel !== 'undefined') { boot(); return; }
      if (++t > 40) { fail('qwebchannel.js 未加载'); return; }
      setTimeout(wait, 100);
    })();
  });
})();
