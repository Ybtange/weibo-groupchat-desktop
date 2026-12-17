# -*- coding: utf-8 -*-
"""账号级请求预算与分级退避：全群自动接收的「全局刹车」。

纯本地计数与等待时长计算，不联网、不依赖 tkinter，时钟可注入以便单测。
所有外发读取请求（接口调用与固定素材域媒体下载）在真正发出前必须先
try_consume()，否则无论全群轮询、历史补齐、昵称解析还是媒体懒加载叠加，
都无法形成账号级的总量上限。
"""
from __future__ import annotations

import random
import threading
import time
from collections import deque

DEFAULT_MAX_PER_HOUR = 180
WINDOW_SECONDS = 3600.0
COOLDOWN_STEPS = (300, 1800, 3600)  # 连续触发限流：5 分钟 → 30 分钟 → 60 分钟


class BudgetExceeded(Exception):
    def __init__(self, wait_seconds: float, reason: str = ""):
        super().__init__(reason or "请求预算已达上限")
        self.wait_seconds = float(wait_seconds)
        self.reason = reason or "请求预算已达上限"


class RequestBudget:
    """滑动窗口计数 + 账号级冷却，进程内单例，线程安全。"""

    def __init__(self, max_per_hour: int = DEFAULT_MAX_PER_HOUR, *,
                 clock=time.monotonic, window: float = WINDOW_SECONDS):
        self.max = max(1, int(max_per_hour))
        self.window = float(window)
        self._clock = clock
        self._hits: deque[float] = deque()
        self._lock = threading.Lock()
        self._cooldown_until = 0.0
        self._cool_step = 0

    def configure(self, cfg: dict) -> None:
        """由 config.json 的 max_api_requests_per_hour 校准上限。"""
        try:
            value = int(cfg.get("max_api_requests_per_hour", DEFAULT_MAX_PER_HOUR))
        except (TypeError, ValueError):
            value = DEFAULT_MAX_PER_HOUR
        with self._lock:
            self.max = max(1, min(1000, value))

    def _purge(self, now: float) -> None:
        while self._hits and now - self._hits[0] >= self.window:
            self._hits.popleft()

    def try_consume(self, cost: int = 1) -> None:
        """超预算或冷却中抛 BudgetExceeded（携带建议等待秒数）。"""
        with self._lock:
            now = self._clock()
            if now < self._cooldown_until:
                raise BudgetExceeded(self._cooldown_until - now, "账号级冷却中")
            self._purge(now)
            if len(self._hits) + int(cost) > self.max:
                wait = (max(1.0, self.window - (now - self._hits[0]))
                        if self._hits else 60.0)
                raise BudgetExceeded(wait, f"每小时 {self.max} 次请求预算已用尽")
            self._hits.extend([now] * max(1, int(cost)))

    def cool(self) -> float:
        """连续触发时限流时逐级加长冷却，返回本次冷却秒数。"""
        with self._lock:
            now = self._clock()
            secs = COOLDOWN_STEPS[self._cool_step]  # 首次触发用最低一级
            self._cool_step = min(len(COOLDOWN_STEPS) - 1, self._cool_step + 1)
            self._cooldown_until = now + secs
            return float(secs)

    def recover(self) -> None:
        """一轮完全成功后降一级，避免一次抖动把冷却永久钉死在最高级。"""
        with self._lock:
            self._cool_step = max(0, self._cool_step - 1)

    def status(self) -> dict:
        with self._lock:
            now = self._clock()
            self._purge(now)
            return {"used": len(self._hits), "max": self.max,
                    "remaining": max(0, self.max - len(self._hits)),
                    "cooldown_left": max(0.0, self._cooldown_until - now),
                    "cool_step": self._cool_step}

    @staticmethod
    def jitter(seconds: float, ratio: float = 0.2) -> float:
        """固定间隔加抖动，避免整点式自动化特征。"""
        return max(0.0, float(seconds) * (1.0 + random.uniform(-ratio, ratio)))


BUDGET = RequestBudget()
