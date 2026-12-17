# -*- coding: utf-8 -*-
"""config.json 的离线 schema 校验：只返回问题清单，绝不输出 Cookie 内容。

与 collector.doctor 的 checks 同形（item / ok / detail / required），
便于 doctor 直接并入体检结果；本模块不 import collector，避免循环依赖。
"""
from __future__ import annotations

from urllib.parse import urlparse

SAFETY_BOOLS = (
    "only_own_groups", "stop_on_unknown_response", "allow_realtime_poll",
    "allow_message_sending", "auto_receive_on_start", "no_message_sending",
)
DICT_FIELDS = (
    "extra_params", "extra_headers", "extra_upload_params", "extra_send_params",
)
WEIBO_HOSTS = ("api.weibo.com", "upload.api.weibo.com", "weibo.com", "passport.weibo.com")


def validate(cfg: dict) -> list[dict]:
    checks: list[dict] = []

    def add(item: str, ok: bool, detail: str = "", required: bool = True) -> None:
        checks.append({"item": item, "ok": bool(ok),
                       "detail": detail, "required": required})

    if not isinstance(cfg, dict):
        add("配置为对象", False, "config.json 顶层必须是 JSON 对象")
        return checks
    add("配置为对象", True)

    groups = cfg.get("groups")
    if not isinstance(groups, list):
        add("groups 为数组", False, "groups 必须是数组")
    else:
        add("groups 为数组", True, f"{len(groups)} 个群")
        for i, g in enumerate(groups, 1):
            ok = isinstance(g, dict) and str(g.get("id") or "").strip() and str(g.get("name") or "").strip()
            add(f"群 {i} 结构完整", ok, "需同时具备 id 与 name（不显示具体值）")

    safety = cfg.get("safety")
    if not isinstance(safety, dict):
        add("safety 为对象", False, "缺少安全开关区块")
    else:
        add("safety 为对象", True)
        for key in SAFETY_BOOLS:
            if key in safety:
                add(f"safety.{key} 为布尔", isinstance(safety[key], bool))

    interval = cfg.get("realtime_poll_seconds")
    add("轮询间隔 >= 60 秒",
        isinstance(interval, (int, float)) and not isinstance(interval, bool) and interval >= 60,
        f"当前 {interval} 秒（代码强制下限 60）")
    budget = cfg.get("max_api_requests_per_hour")
    add("账号级请求预算为合理正整数",
        isinstance(budget, int) and not isinstance(budget, bool) and 30 <= budget <= 1000,
        f"当前 {budget} 次/小时（缺省回落到 180）", required=False)
    hist = cfg.get("history_sync_interval_minutes")
    add("历史补齐间隔 >= 30 分钟",
        isinstance(hist, (int, float)) and not isinstance(hist, bool) and hist >= 30,
        f"当前 {hist} 分钟（缺省回落到 60）", required=False)
    delay = cfg.get("request_delay_seconds")
    add("请求间隔为 [下限, 上限]",
        isinstance(delay, (list, tuple)) and len(delay) == 2
        and all(isinstance(x, (int, float)) for x in delay) and float(delay[0]) >= 3,
        "低频读取的下限不得低于 3 秒")
    add("max_send_media >= 1",
        isinstance(cfg.get("max_send_media"), int)
        and not isinstance(cfg.get("max_send_media"), bool)
        and cfg["max_send_media"] >= 1)
    add("send_payload_mode 合法",
        cfg.get("send_payload_mode") in ("form", "json"), "仅支持 form / json")
    add("send_fids_format 合法",
        cfg.get("send_fids_format") in ("json", "comma"), "仅支持 json / comma")
    for field in DICT_FIELDS:
        if field in cfg:
            add(f"{field} 为对象", isinstance(cfg[field], dict))

    # P6：模型接口独立配置块；api_key 只校验类型，绝不输出其值
    llm = cfg.get("llm")
    if llm is not None:
        add("llm 为对象", isinstance(llm, dict), required=False)
        if isinstance(llm, dict):
            add("llm.enabled 为布尔", isinstance(llm.get("enabled"), bool), required=False)
            add("llm.api_key 为字符串", isinstance(llm.get("api_key", ""), str), required=False)
            add("llm.timeout_seconds 合理",
                isinstance(llm.get("timeout_seconds", 60), (int, float))
                and not isinstance(llm.get("timeout_seconds", 60), bool)
                and 10 <= llm.get("timeout_seconds", 60) <= 180, required=False)
            add("llm.allowed_hosts 为数组",
                isinstance(llm.get("allowed_hosts", []), (list, tuple)), required=False)
            base = str(llm.get("base_url") or "").strip()
            if base:
                u = urlparse(base)
                add("llm.base_url 为 HTTPS/443 且无 userinfo",
                    u.scheme == "https" and u.port in (None, 443)
                    and not u.username and not u.password,
                    (u.hostname or "无法解析主机名"), required=False)
    if isinstance(llm, dict) and 'allow_private_host' in llm:
        add('llm.allow_private_host 为布尔', isinstance(llm['allow_private_host'], bool))

    up = str(cfg.get("media_upload_url") or "").strip()
    if up:
        u = urlparse(up)
        host = (u.hostname or "").lower()
        add("图片上行端点为 HTTPS 微博域",
            u.scheme == "https" and (u.port in (None, 443))
            and (host in WEIBO_HOSTS or host.endswith(".weibo.com")),
            host or "无法解析主机名")
    else:
        add("图片上行端点为 HTTPS 微博域", True,
            "留空（已收录媒体复用 fid，本地新素材明确拒绝）", required=False)
    return checks
