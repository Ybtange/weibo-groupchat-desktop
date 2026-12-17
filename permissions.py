"""Strict opt-in checks. Never treat strings or integers as JSON booleans."""
from __future__ import annotations


def section(cfg, name):
    value = cfg.get(name) if isinstance(cfg, dict) else None
    return value if isinstance(value, dict) else {}


def enabled(values, key):
    return isinstance(values, dict) and values.get(key) is True


def safety_flags(cfg):
    raw = section(cfg, 'safety')
    blocked = raw.get('no_message_sending') is not False
    return {
        'allow_realtime_poll': enabled(raw, 'allow_realtime_poll'),
        'auto_receive_on_start': enabled(raw, 'auto_receive_on_start'),
        'no_message_sending': blocked,
        'allow_message_sending': not blocked and enabled(raw, 'allow_message_sending'),
    }


def invalid_flags(cfg):
    bad = []
    for name, keys in [('safety', safety_flags(cfg)), ('llm', ('enabled', 'allow_private_host'))]:
        if not isinstance(cfg, dict) or name not in cfg:
            continue
        if not isinstance(cfg[name], dict):
            bad.append(name)
            continue
        bad.extend(f'{name}.{k}' for k in keys if k in cfg[name] and type(cfg[name][k]) is not bool)
    return bad
