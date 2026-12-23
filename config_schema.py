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


def valid_host(value) -> bool:
    import ipaddress
    import re
    if not isinstance(value, str):
        return False
    name = value.strip().lower().removesuffix('.')
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        labels = name.split('.')
        return name == 'localhost' or (len(name) <= 253 and len(labels) >= 2 and
            all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', x) for x in labels))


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

    # 账号绑定字段（只校验格式与一致性，绝不回显具体 UID）
    for key in ("self_uid", "archive_owner"):
        if key in cfg:
            val = cfg[key]
            text = str(val).strip()
            ok = (val is None or val == "" or
                  (isinstance(val, (int, str)) and text.isascii() and text.isdecimal()
                   and not text.startswith('0') and len(text) <= 20))
            add(f"{key} 为数字账号标识或留空", ok, "仅校验类型与格式，不显示具体值",
                required=False)
    uid = str(cfg.get("self_uid") or "").strip()
    owner = str(cfg.get("archive_owner") or "").strip()
    if owner:
        add("archive_owner 与 self_uid 一致", uid == owner,
            "已绑定归档时须提供一致的登录账号", required=True)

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
            hosts = llm.get("allowed_hosts", [])
            add("llm.allowed_hosts 为数组", isinstance(hosts, (list, tuple)), required=False)
            if isinstance(hosts, (list, tuple)):
                add('llm.allowed_hosts 仅允许完整主机名', all(valid_host(h) for h in hosts),
                    '请逐一填写完整主机名，不支持通配符', required=False)
            base = str(llm.get("base_url") or "").strip()
            if base:
                try:
                    u = urlparse(base)
                    valid = bool(u.hostname and u.scheme == 'https' and u.port in (None, 443)
                                 and '@' not in u.netloc)
                except ValueError:
                    valid = False
                add('llm.base_url 为 HTTPS/443 且无 userinfo', valid, required=False)

    up = str(cfg.get("media_upload_url") or "").strip()
    if up:
        try:
            u = urlparse(up)
            host = (u.hostname or '').lower()
            valid = (u.scheme == 'https' and u.port in (None, 443) and '@' not in u.netloc
                     and (host in WEIBO_HOSTS or host.endswith('.weibo.com')))
        except ValueError:
            valid = False
        add('图片上行端点为 HTTPS 微博域', valid)
    else:
        add("图片上行端点为 HTTPS 微博域", True,
            "留空（已收录媒体复用 fid，本地新素材明确拒绝）", required=False)
    return checks
