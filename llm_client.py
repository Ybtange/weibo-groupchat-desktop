# -*- coding: utf-8 -*-
"""P6 独立大模型出口：与 collector 的微博凭据出口完全隔离。

安全边界（与 web_runtime / web_bridge 的安全契约一致）：
  · 绝不复用 collector.safe_post —— 它固定带 Cookie: cfg["cookie"]，
    复用即等于把微博登录凭据投递给第三方模型服务；
  · 只有本模块能读取 llm.api_key，密钥不进入任何桥接返回值、日志或异常；
  · HTTPS + 443、禁止 userinfo、禁止重定向、主机白名单显式配置、
    缺省拒绝回环 / 内网 / 链路本地地址（allow_private_host=true 才放行）；
  · 请求失败不重试、不回显响应体（响应体可能含密钥或第三方敏感信息）。

本模块不 import Qt、不读数据库、不引用 config.json 的 cookie 字段。
"""
from __future__ import annotations
import permissions

import ipaddress
from urllib.parse import parse_qsl, unquote, urlparse, urlunparse


def _private_url(url, key):
    """Never expose URL-embedded authentication in settings, previews or logs."""
    try:
        p = urlparse(url)
        params = parse_qsl(p.query, keep_blank_values=True)
        return (p.username is not None or bool(p.fragment or p.params) or
                any(name.lower() != 'api-version' for name, _ in params) or
                bool(key and len(key) >= 6 and key in unquote(url)))
    except ValueError:
        return True

import requests

DEFAULT_TIMEOUT = 60
DEFAULT_TEMPERATURE = 0.2
CHAT_COMPLETIONS = "chat/completions"
MAX_INPUT_CHARS = 120000
MAX_OUTPUT_CHARS = 100000


class LLMError(Exception):
    """模型配置或调用失败；消息文本保证不含密钥。"""


def config_of(cfg: dict) -> dict:
    """归一化 llm 配置块；只在后端进程内调用。"""
    llm = (cfg or {}).get("llm") or {}
    if not isinstance(llm, dict):
        llm = {}
    hosts = llm.get('allowed_hosts', [])
    if not isinstance(hosts, (tuple, list)):
        hosts = ['']  # 错误配置不能回落为允许任意已填地址
    try:
        timeout = int(llm.get("timeout_seconds") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    try:
        max_chars = int(llm.get("max_input_chars") or MAX_INPUT_CHARS)
    except (TypeError, ValueError):
        max_chars = MAX_INPUT_CHARS
    return {
        "enabled": permissions.enabled(llm, "enabled"),
        "provider": str(llm.get("provider") or "openai-compatible"),
        "base_url": str(llm.get("base_url") or "").strip(),
        "model": str(llm.get("model") or "").strip(),
        "api_key": str(llm.get("api_key") or "").strip(),
        'key_host': str(llm.get('key_host') or '').lower(),
        "allowed_hosts": hosts,
        "timeout_seconds": min(180, max(10, timeout)),
        "max_input_chars": min(MAX_INPUT_CHARS, max(1000, max_chars)),
        "temperature": llm.get("temperature", DEFAULT_TEMPERATURE),
        "allow_private_host": permissions.enabled(llm, "allow_private_host"),
    }


def projection(cfg: dict) -> dict:
    """可下发到前端的只读投影；api_key 只以布尔 has_api_key 出现。"""
    llm = config_of(cfg)
    public_url = '' if _private_url(llm['base_url'], llm['api_key']) else llm['base_url']
    return {"base_url": public_url, "model": llm["model"],
            "provider": llm["provider"], "enabled": llm["enabled"],
            "has_api_key": bool(llm["api_key"]),
            "allowed_hosts": llm["allowed_hosts"],
            "timeout_seconds": llm["timeout_seconds"],
            "max_input_chars": llm["max_input_chars"],
            "temperature": temperature_of(llm)}


def is_configured(cfg: dict) -> bool:
    llm = config_of(cfg)
    return bool(llm["base_url"] and llm["model"] and llm["api_key"])


def temperature_of(llm: dict) -> float | None:
    """llm.temperature 默认 0.2；设为 null/omit 表示不发送该字段。

    推理类模型常拒绝 temperature，省略它比按厂商特判更通用。
    """
    raw = (llm or {}).get("temperature", DEFAULT_TEMPERATURE)
    if raw is None or (isinstance(raw, str)
                       and raw.strip().lower() in ("", "none", "null", "omit")):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError) as e:
        raise LLMError("llm.temperature 不是合法数值") from e
    if not 0 <= val <= 2:
        raise LLMError("llm.temperature 需在 0~2 之间，或设为 null 不发送该字段")
    return val


def normalize_endpoint(url: str) -> tuple[str, bool]:
    """把 OpenAI 兼容的 base_url 口径补全成可直接 POST 的完整端点。

    只补两种「前缀」形态：无路径、或仅 /v1；其它显式路径一律原样保留，
    因此各家兼容层（含带 query 的 Azure 风格）都可用配置直接覆盖，
    无需维护厂商特判表。返回 (url, 是否发生补全)；仅重写 path。
    """
    raw = str(url or "").strip()
    p = urlparse(raw)
    if p.query or p.fragment or p.params:
        return raw, False
    path = (p.path or "").rstrip("/")
    if not path:
        new_path = "/" + CHAT_COMPLETIONS
    elif path.lower() == "/v1":
        new_path = "/v1/" + CHAT_COMPLETIONS
    else:
        return raw, False
    return urlunparse(p._replace(path=new_path)), True


def checked_endpoint(llm: dict) -> str:
    """HTTPS + 443 + 显式主机白名单 + 禁止 userinfo；返回归一化后可直接 POST 的 URL。"""
    url = str(llm.get("base_url") or "").strip()
    try:
        p = urlparse(url)
        host = (p.hostname or '').lower()
    except ValueError as exc:
        raise LLMError('模型接口地址无法解析') from exc
    if p.scheme.lower() != "https":
        raise LLMError("模型接口必须是 HTTPS，已拒绝发起请求")
    try:
        port = p.port
    except ValueError as e:
        raise LLMError("模型接口端口无法解析，已拒绝发起请求") from e
    if port not in (None, 443):
        raise LLMError("模型接口只允许 443 端口，已拒绝发起请求")
    if _private_url(url, llm.get('api_key')):
        raise LLMError('请移除地址中的凭据、片段和非 api-version 查询参数')
    if llm.get('key_host') and host != llm['key_host']:
        raise LLMError('接口域名与密钥绑定不一致，请重新配置密钥')
    if not host:
        raise LLMError("模型接口主机名为空，已拒绝发起请求")
    allowed = llm.get('allowed_hosts', [])
    if not isinstance(allowed, (list, tuple)) or (allowed and not _host_allowed(host, allowed)):
        raise LLMError("模型接口主机不在 llm.allowed_hosts 白名单内，已拒绝发起请求")
    if not permissions.enabled(llm, 'allow_private_host') and _is_private_host(host):
        raise LLMError("模型接口指向回环或内网地址；如需本机模型请显式设置 "
                       "llm.allow_private_host=true")
    full, _ = normalize_endpoint(url)
    return full


def endpoint_view(llm: dict) -> dict:
    """端点只读投影：主机、实际请求路径、是否自动补全；绝不含密钥。"""
    raw = str((llm or {}).get("base_url") or "").strip()
    try:
        full = checked_endpoint(llm)
        _, auto = normalize_endpoint(raw)
    except (LLMError, ValueError):
        return {'host':'', 'endpoint_path':'', 'endpoint':'', 'auto_completed':False}
    p = urlparse(full)
    return {"host": p.hostname or "", "endpoint_path": p.path or "/",
            "endpoint": full, "auto_completed": auto}


def is_private_host(host: str) -> bool:
    """公共判断：回环 / 内网 / 保留地址，供模型出口与外部链接放行共用。"""
    h = str(host or "").strip().lower().rstrip(".")
    if h in ("localhost", "localhost.localdomain") or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_reserved or ip.is_multicast)
    except ValueError:
        return False


# 兼容既有调用方
_is_private_host = is_private_host


def _host_allowed(host: str, allowed: list[str]) -> bool:
    """仅匹配完整主机名，不推断公共后缀。"""
    from config_schema import valid_host
    return all(valid_host(x) for x in allowed) and host.lower().removesuffix('.') in {
        x.strip().lower().removesuffix('.') for x in allowed}


def chat(cfg: dict, messages: list[dict]) -> str:
    """单次 OpenAI 兼容 chat/completions 调用；失败不重试，不回显响应体。"""
    llm = config_of(cfg)
    if not llm["enabled"]:
        raise LLMError("模型接口未启用（llm.enabled=false）")
    if not (llm["base_url"] and llm["model"] and llm["api_key"]):
        raise LLMError("模型配置不完整：需接口地址、模型名称与 API 密钥")
    url = checked_endpoint(llm)
    total = sum(len(str(m.get("content") or "")) for m in messages
                if isinstance(m, dict))
    if total > llm["max_input_chars"]:
        raise LLMError(f"本次语料 {total} 字符超过 llm.max_input_chars="
                       f"{llm['max_input_chars']}，请缩小 AI分析范围")
    body = {"model": llm["model"], "messages": messages, "stream": False}
    temp = temperature_of(llm)
    if temp is not None:
        body["temperature"] = temp
    headers = {"Authorization": "Bearer " + llm["api_key"],
               "Content-Type": "application/json"}
    try:
        resp = requests.post(url, json=body, headers=headers,
                             timeout=llm["timeout_seconds"], allow_redirects=False)
    except requests.RequestException as e:
        raise LLMError(f"模型请求失败：{type(e).__name__}") from e
    if 300 <= resp.status_code < 400:
        raise LLMError("模型响应要求重定向，已拒绝跟随")
    if resp.status_code != 200:
        hints = {400: "；常见原因：模型名、temperature 或语料长度与该端点不兼容",
                 401: "；请检查 API 密钥", 403: "；请检查密钥权限或端点主机",
                 404: "；请检查接口地址路径，可能缺少 /chat/completions",
                 405: "；请检查接口地址路径与请求方法",
                 429: "；触发限流，请稍后再试"}
        hint = hints.get(resp.status_code, "；服务端错误" if resp.status_code >= 500 else "")
        raise LLMError(f"模型返回 HTTP {resp.status_code}{hint}（响应内容不回显）")
    try:
        data = resp.json()
        text = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise LLMError("模型响应结构无法解析，已忽略响应内容") from e
    return str(text or "")[:MAX_OUTPUT_CHARS]
