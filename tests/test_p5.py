# -*- coding: utf-8 -*-
"""P5 单测：布局自查 8 项与按钮语义 gap 17 项的静态契约。

全部离线：只读取 web/ 与入口源码做文本断言，不联网、不写库、不启动 Qt。
发布态克隆同样运行本文件，因此不依赖 publish_build.py 是否存在。
"""
from __future__ import annotations

import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import publish_build  # 发布态克隆不含本地构建工具
except ImportError:  # pragma: no cover
    publish_build = None

CSS = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
ICONS = (ROOT / "web" / "icons.html").read_text(encoding="utf-8")
APP = (ROOT / "web_app.py").read_text(encoding="utf-8")


class LayoutRectification(unittest.TestCase):
    """对应自查报告 L1–L10（L0 两项已在 P4 完成）。"""

    def test_L1_L2_no_fake_titlebar_and_fixed_ai_foot(self):
        for dead in (".titlebar{", ".dots i", ".tb-title{", ".tb-right{",
                     ".avatar-me{", ".avatar-me::after"):
            self.assertNotIn(dead, CSS, dead)
        self.assertNotIn('class="titlebar"', HTML)
        self.assertNotIn('class="dots"', HTML)
        self.assertIn(".ai-foot{flex:none", CSS)
        foot = HTML.split('<div class="ai-foot">', 1)[1].split("</div>\n    </div>", 1)[0]
        self.assertIn('id="aiText"', foot)
        self.assertIn('id="btnAnalyze"', foot)

    def test_L3_head_ellipsis_and_live_nowrap(self):
        self.assertIn("text-overflow:ellipsis", CSS)
        self.assertIn(".head-sub{font-size:11px", CSS)
        self.assertIn("white-space:nowrap}", CSS)
        self.assertIn(".live{display:flex", CSS)
        self.assertIn("flex:none;white-space:nowrap", CSS)
        self.assertIn("@media(max-width:1200px)", CSS)
        self.assertIn(".live .live-txt{display:none}", CSS)

    def test_L4_conv_row_shortened_but_total_preserved(self):
        self.assertIn("String(g.date_to || '').slice(5)", JS)
        self.assertIn("esc(g.preview || '暂无可见消息')", JS)
        self.assertIn('class="conv-total"', JS)
        self.assertIn('title="以最近活跃成员头像代表"', JS)

    def test_L5_overflow_declared_once(self):
        self.assertNotIn(".msgs,.ai-body,.list-scroll{overflow-y:auto}", CSS)
        self.assertIn(".msgs{flex:1;min-height:180px;min-width:0;"
                      "overflow-x:hidden;overflow-y:auto", CSS)
        self.assertIn(".list-scroll{flex:1;min-height:0;"
                      "overflow-x:hidden;overflow-y:auto}", CSS)
        self.assertIn(".ai-body{flex:1;min-height:0;"
                      "overflow-x:hidden;overflow-y:auto", CSS)

    def test_L6_scroll_paging_guard(self):
        self.assertIn("st.ready && b.scrollTop < 60 && "
                      "b.scrollHeight > b.clientHeight + 60", JS)

    def test_L7_vertical_elasticity(self):
        self.assertIn(".msgs{flex:1;min-height:180px", CSS)
        self.assertIn("@media(max-height:700px)", CSS)
        self.assertIn(".composer{height:88px", CSS)
        self.assertIn(".readonly{height:36px", CSS)

    def test_L8_breakpoints_and_real_rail_button(self):
        for bp in ("@media(max-width:1000px)", "@media(max-width:820px)",
                   "@media(max-width:660px)"):
            self.assertIn(bp, CSS)
        self.assertIn(".ai.open{transform:none}", CSS)
        self.assertIn(".ai.collapsed{display:none}", CSS)
        self.assertIn(".nav.toggled{", CSS)
        self.assertIn('.list{width:68px}', CSS)
        self.assertIn("window.addEventListener('resize', syncAiPanel)", JS)

    def test_L9_L10_fluid_widths(self):
        self.assertIn(".linkcard{margin-top:10px;width:min(330px,100%)", CSS)
        self.assertIn(".media{margin-top:10px;width:min(232px,100%)", CSS)
        self.assertIn("max-width:min(220px,100%)", CSS)
        self.assertIn(".modal-card{width:min(320px,calc(100vw - 40px))", CSS)
        self.assertIn(".modal-card img{width:180px;height:180px;max-width:100%", CSS)
        self.assertIn("max-height:min(320px,calc(100vh - 180px))", CSS)


class SemanticRectification(unittest.TestCase):
    """对应自查报告 S1–S17。"""

    def test_S1_S2_only_bound_controls_in_rail(self):
        rail = HTML.split('<div class="rail">', 1)[1].split(
            "\n\n    <!-- 会话列表", 1)[0]
        self.assertEqual(rail.count('class="nav'), 3)
        self.assertEqual(rail.count('id="btnReader"'), 1)
        self.assertIn("$('btnReader').onclick=()=>openReader()", JS)
        self.assertEqual(rail.count('aria-disabled="true"'), 1)
        self.assertEqual(rail.count('role="button"'), 1)
        self.assertIn('id="btnToggleAi"', rail)
        self.assertEqual(HTML.count('id="btnLogin"'), 1)
        self.assertIn('class="logo" id="btnLogin" title="本地扫码登录"', rail)
        self.assertIn("$('btnLogin').addEventListener('click'", JS)
        self.assertIn("call('login_start', {})", JS)
        self.assertIn('aria-disabled="true"]{cursor:default}', CSS)
        self.assertIn('[role="button"]{cursor:pointer}', CSS)
        self.assertIn('class="rail-mark"', rail)
        self.assertIn('id="i-close"', ICONS)

    def test_S3_panel_is_ai_summarizer(self):
        self.assertIn('<div class="ai-title">AI总结助手</div>', HTML)
        self.assertIn('id="aiSub"', HTML)
        self.assertNotIn("导出范围助手", HTML + CSS)
        self.assertIn('title="按 AI分析范围调用模型（会外发语料）"', HTML)
        self.assertIn("AI一键分析", HTML)
        self.assertIn("function doAnalyze(", JS)

    def test_S4_sections_fixed(self):
        self.assertNotIn("dim-hint", HTML + CSS + JS)
        self.assertNotIn('id="dimHint"', HTML)
        self.assertIn('class="result-tips"', HTML)
        tips = HTML.split('<ol class="result-tips">', 1)[1].split('</ol>', 1)[0]
        self.assertEqual(tips.count("<li>"), 3)
        self.assertIn("配置模型后点「AI一键分析」", tips)
        self.assertIn("分析维度默认包含要点概览；正文按主题分类，具体话题包含不同观点及总结；", tips)
        self.assertIn("链接与资料、风险项、待核实项以附注标注", tips)
        self.assertIn("box.textContent = text", JS)  # 模型输出仍纯文本，不注入 HTML
        self.assertNotIn('class="check"', HTML)
        self.assertNotIn("sec-item", HTML + CSS + JS)
        self.assertNotIn("renderScopeTags", JS)

    def test_S5_S6_attach_and_close_icons(self):
        self.assertIn('id="btnAttach" title="选择本地素材"', HTML)
        self.assertIn("<b>本地素材库</b>", HTML)
        self.assertEqual(HTML.count('use href="#i-close"'), 5)
        self.assertIn('id="btnAttachClose" title="关闭素材面板"', HTML)
        self.assertIn('id="btnLoginClose" title="关闭登录弹层"', HTML)

    def test_S7_S8_button_titles(self):
        self.assertIn('title="立即从微博拉取新消息（受请求预算限制）"', HTML)
        self.assertEqual(HTML.count("导出分析语料留档"), 2)
        self.assertNotIn('btnExportComposer', HTML)
        self.assertIn('btnHistory', HTML)
        self.assertIn("正在按 AI分析范围生成语料留档…", JS)
        self.assertIn("已按 AI分析范围生成语料留档", JS)
        self.assertIn("new_total", JS)  # 逐群结果仍被消费

    def test_S9_S10_user_language_no_readonly_claim(self):
        self.assertIn('<span class="pill"', HTML)
        self.assertIn("本地安全模式", HTML)
        self.assertNotIn("P2 交互闭环", HTML)
        self.assertNotIn("本地 SQLite 只读视图", HTML)
        self.assertNotIn("微博群聊 · 本地归档", HTML)
        self.assertIn("本地归档 · 共 ", JS)
        self.assertIn("不监听端口 · 凭据不出后端", HTML)

    def test_S11_live_follows_budget_and_poll_result(self):
        for token in ("function setLive(", "function liveFromCapabilities(",
                      "b.cooldown_left", "b.remaining", "已暂停 · 请求冷却",
                      "if (paused) setLive(", "c.timer_active !== false", "live.title = tip || text"):
            self.assertIn(token, JS, token)
        self.assertIn("poll: '从微博拉取新消息'", JS)

    def test_S12_static_mark_no_online_dot(self):
        self.assertNotIn("avatar-me", HTML + CSS)
        self.assertIn("本地客户端 · 不监听端口 · 凭据不出后端", HTML)
        self.assertIn(".rail-mark{", CSS)

    def test_S13_group_avatar_disclaimer(self):
        self.assertEqual(HTML.count("以最近活跃成员头像代表"), 0)  # 由 JS 生成
        self.assertIn('title="以最近活跃成员头像代表"', JS)
        self.assertIn('alt="群成员微博头像" title="以最近活跃成员头像代表"', JS)

    def test_S14_S15_filter_language_and_state(self):
        self.assertNotIn('class="chips"', HTML)
        self.assertNotIn('st.filter', JS)
        self.assertNotIn('真实 / 演示', JS)
        self.assertIn('id="groupFilter"', HTML)
        self.assertIn("groupQuery: '',", JS)
        self.assertIn("String(st.groupQuery || '').toLowerCase()", JS)
        self.assertIn("st.groupQuery = String(e.target.value || '').trim();", JS)
        self.assertNotIn("el.style.display", JS)

    def test_S16_S17_login_and_send_feedback(self):
        confirmed = JS.split("else if (s === 'confirmed')", 1)[1].split("else if", 1)[0]
        self.assertNotIn('sync_avatars', confirmed)
        self.assertNotIn('btnAvatar', HTML + JS)
        self.assertNotIn("call('sync_avatars'", JS)
        self.assertIn('服务端已受理', JS)
        self.assertIn("call('send_verify', { group: job.group, ticket: r.ticket })", JS)
        self.assertNotIn('st.lastSentText', JS)
        self.assertIn('e.isComposing', JS)
        self.assertIn('d.version === job.version', JS)
        self.assertIn("切勿重复发送", JS)
        self.assertIn("发言已启用 · 单次外发，不做本地回显", JS)


class P6Contract(unittest.TestCase):
    """P6：AI 总结助手重排 + 模型接口 + 多媒体/链接的静态契约。"""

    def test_right_rail_order_and_no_demo_bubbles(self):
        body = HTML.split('<div class="ai-body">', 1)[1].split('<div class="ai-foot">', 1)[0]
        head = body.index('id="statCard"')
        result = body.index('id="resultCard"')
        scope = body.index('id="scopeFrom"')
        self.assertLess(head, result)
        self.assertLess(result, scope)
        self.assertNotIn("dimHint", body)
        foot = HTML.split('<div class="ai-foot">', 1)[1]
        self.assertLess(foot.index('id="aiText"'), foot.index('id="btnAnalyze"'))
        self.assertNotIn('bubble-user', HTML)
        self.assertNotIn('解析出的导出范围', HTML)
        self.assertNotIn('总结最近 3 天的待办', HTML)
        self.assertIn('<div class="card-head">统计概览', HTML)
        self.assertIn('<div class="card-head">AI分析范围', HTML)

    def test_P8_right_rail_trim(self):
        # 1. 统计概览：删「命中消息 / 活跃成员」大数字块，卡片压成紧凑明细
        self.assertNotIn('id="statMatched"', HTML)
        self.assertNotIn('id="statUsers"', HTML)
        self.assertIn('class="section-card compact"', HTML)
        self.assertIn('.section-card.compact', CSS)
        self.assertNotIn('.stat{', CSS)
        self.assertNotIn('活跃成员', JS.split('function renderStats', 1)[1]
                         .split('function renderResult', 1)[0])
        # 2. 模型设置按钮移到 AI 分析结果标题栏右上角
        result_head = HTML.split('id="resultCard"', 1)[1].split('</div>', 1)[0]
        self.assertIn('class="head-tools"', result_head)
        self.assertIn('id="btnModelSettings"', result_head)
        self.assertIn('.head-btn{', CSS)
        self.assertNotIn('.ai-compose button', CSS)
        self.assertNotIn('id="btnModelSettings"', HTML.split('<div class="ai-foot">', 1)[1])
        # 3/4 删除「可手动纠正」与底部安全脚注
        self.assertNotIn('可手动纠正', HTML + JS)
        self.assertNotIn('id="aiFootNote"', HTML)
        self.assertNotIn('每次分析需二次确认后才会外发语料', HTML)
        self.assertNotIn('.local-note', CSS)

    def test_P9_model_spec_single_numbered_block(self):
        # 1. 两处文案合并到唯一的编号说明块；旧的 modal-foot 与状态行文案作废
        self.assertEqual(HTML.count('id="modelSpec"'), 1)
        self.assertEqual(HTML.count('class="spec-list" id="modelSpec"'), 1)
        spec = HTML.split('id="modelSpec"', 1)[1].split('</ol>', 1)[0]
        self.assertEqual(spec.count('<li>'), 4)
        self.assertEqual(HTML.count('密钥只写入本机 config.json'), 1)
        self.assertIn('密钥只写入本机 config.json', spec)
        self.assertIn('<div class="modal-note" id="modelNote">尚未保存密钥</div>', HTML)
        self.assertNotIn('密钥只写入本机 config.json，不会回显到界面。', JS)
        self.assertNotIn('仅 OpenAI 兼容的 chat/completions', HTML)
        self.assertNotIn('主机需在配置中显式允许', HTML)
        self.assertNotIn('密钥只写入本机，不回显', HTML)
        self.assertNotIn('<div class="modal-foot">', HTML.split('id="modelModal"', 1)[1]
                         .split('<!-- 每次分析的二次确认弹层 -->', 1)[0])
        self.assertIn('.spec-list{', CSS)
        self.assertIn('list-style:decimal', CSS)
        # 2. 按真实可接入范围改写：兼容面 + 明确不兼容面 + 出口约束 + 密钥边界
        for t in ('国内外主流模型', 'Bearer', 'DeepSeek', 'Gemini 兼容层',
                  '暂不兼容原生协议', 'temperature=0.2', 'HTTPS / 443',
                  '默认只放行接口地址自身的主机', 'llm.allowed_hosts',
                  '不会回显到界面', '微博 Cookie 绝不走模型出口',
                  '每次分析仍需二次确认'):
            self.assertIn(t, spec, t)

    def test_sections_are_three_plus_three(self):
        focus = pathlib.Path(ROOT / "focus.json").read_text(encoding="utf-8")
        self.assertIn('"sections": [\n      "要点概览"', focus)
        self.assertIn('"按主题分类"', focus)
        self.assertIn('"appendix_sections"', focus)
        for s in ("要点概览", "按主题分类", "不同观点及总结",
                  "链接与资料", "风险项", "待核实项"):
            self.assertIn(s, focus, s)
        self.assertIn("默认含「要点概览」", focus)
        self.assertIn("仅作为附注标注", focus)
        self.assertIn("st.focus && st.focus.ai", JS)
        self.assertIn("appendix_sections", JS)

    def test_model_dialog_and_confirmation(self):
        for token in ('id="modelModal"', 'id="modelBaseUrl"', 'id="modelName"',
                      'id="modelKey"', 'id="btnModelSave"', 'id="confirmModal"',
                      'id="btnConfirmOk"', 'id="btnConfirmCancel"'):
            self.assertIn(token, HTML, token)
        self.assertIn("placeholder", HTML)
        self.assertIn("function openModelDialog(", JS)
        self.assertIn("function askConfirm(", JS)
        self.assertIn("每次分析", JS + HTML)

    def test_backend_actions_and_independent_llm_exit(self):
        bridge = (ROOT / "web_bridge.py").read_text(encoding="utf-8")
        runtime = (ROOT / "web_runtime.py").read_text(encoding="utf-8")
        llm = (ROOT / "llm_client.py").read_text(encoding="utf-8")
        for a in ("ai_analyze", "model_config", "model_save", "fetch_media",
                  "open_link", "result_save"):
            self.assertIn('"' + a + '"', bridge)
        self.assertIn('"ai_analyze"', bridge.split("ASYNC_ACTIONS", 1)[1])
        self.assertIn("def ai_analyze(", runtime)
        self.assertIn("def model_save(", runtime)
        self.assertIn("def fetch_media(", runtime)
        self.assertIn("def open_link(", runtime)
        self.assertIn("llm_configured", runtime)
        self.assertIn("def chat(", llm)
        body = llm.split('"""', 2)[-1]   # 说明性 docstring 不是代码出口
        self.assertNotIn("collector.safe_post", body)
        self.assertNotIn('cfg["cookie"]', body)
        self.assertNotIn('"Cookie":', body)
        self.assertNotIn("allow_ai_analysis", (ROOT / "config.example.json").read_text(
            encoding="utf-8"))
        self.assertIn('"llm"', (ROOT / "config_schema.py").read_text(encoding="utf-8"))

    def test_publish_defaults_and_whitelist(self):
        tool = ROOT / "publish_build.py"
        if not tool.is_file():
            self.skipTest("发布态克隆不含本地构建工具")
        pb = tool.read_text(encoding="utf-8")
        self.assertIn('"llm_client.py"', pb)
        self.assertIn('llm["enabled"] = False', pb)
        self.assertIn("llm_disabled", pb)

    def test_media_and_links_rendered(self):
        for token in ("function mediaHtml(", "media-placeholder", "function linkHtml(",
                      "msg-link", "call('fetch_media'", "call('open_link'",
                      "call('result_save'"):
            self.assertIn(token, JS, token)
        self.assertIn(".media-placeholder{", CSS)
        self.assertIn(".msg-link{", CSS)

    def test_no_case_demo_or_dead_intent_button(self):
        self.assertNotIn('id="btnIntent"', HTML)
        self.assertNotIn('id="rangeTags"', HTML)
        self.assertNotIn('id="rangeNote"', HTML)
        self.assertNotIn("本地规则解析 · 零外发", HTML)
        self.assertNotIn("导出上下文包", HTML + JS)


class DiagnosticContract(unittest.TestCase):
    def test_all_dom_ids_referenced_by_js_exist(self):
        refs = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", JS))
        refs |= set(re.findall(r"getElementById\('([A-Za-z0-9_-]+)'\)", JS))
        have = set(re.findall(r'id="([A-Za-z0-9_-]+)"', HTML))
        self.assertTrue(refs)
        self.assertEqual(refs - have, set(), "JS 引用了不存在的 DOM id")

    def test_probe_diagnostics_present(self):
        for token in ('--diag-toggle-ai', 'titlebar:!!document.querySelector',
                      'aiComposeInFoot:', 'aiPressed:', 'deadNav:',
                      'exportTitles:', 'analyzeTitle:', 'resultCard:',
                      'modelModal:', 'confirmModal:', 'msgLinks:', 'modalW:'):
            self.assertIn(token, APP, token)
        self.assertIn("TOGGLE_AI_SIZE", (ROOT / "p4_probe.py").read_text(encoding="utf-8"))
        if publish_build is not None:
            self.assertIn("tests/test_p5.py", publish_build.WHITELIST)


if __name__ == "__main__":
    unittest.main()
