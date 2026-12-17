# -*- coding: utf-8 -*-
"""进程内运行时契约：类型化事件与后台任务调度。

从 app.py 抽出的基础设施层，不依赖 tkinter：
  Event       统一队列消息形状，取代 8 种字符串 kind + 三种 payload 猜测
  TaskRunner  同类任务互斥、去重、可取消、统一开连接与投递结果
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

import store


@dataclass(frozen=True)
class Event:
    kind: str
    label: str = ""
    payload: Any = None
    task_key: str | None = None


class TaskRunner:
    """后台任务单入口：同一 key 同时只允许一个实例在跑。

    emit 必须是线程安全的（通常传 queue.Queue.put）；connector 供测试注入。
    """

    def __init__(self, emit: Callable[[Event], None], connector: Callable[[], Any] = store.connect):
        self._emit = emit
        self._connector = connector
        self._active: set[str] = set()
        self._threads: list[threading.Thread] = []
        self._stopped = False
        self._lock = threading.Lock()

    @property
    def active(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._active)

    def submit(self, key: str, label: str, fn: Callable[[Any], Any], *,
               done_kind: str = "done", err_kind: str = "error") -> bool:
        with self._lock:
            if self._stopped or key in self._active:
                return False
            self._active.add(key)

        def worker():
            conn = None
            try:
                conn = self._connector()
                result = fn(conn)
                self._emit(Event(done_kind, label, result, key))
            except Exception as e:  # 失败必须明示，不静默吞掉
                self._emit(Event(err_kind, label, str(e), key))
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        with self._lock:
            if self._stopped:            # shutdown 与 submit 竞态：不再新起线程
                self._active.discard(key)
                return False
            t = threading.Thread(target=worker, daemon=True)
            self._threads.append(t)
            t.start()
        return True

    def shutdown(self, *, timeout: float = 2.0) -> None:
        """关闭时拒绝新任务并等待在跑的线程收尾，避免后台线程持有已关闭的连接。"""
        with self._lock:
            self._stopped = True
            alive = [t for t in self._threads if t.is_alive()]
        for t in alive:
            try:
                t.join(timeout=max(0.0, timeout))
            except RuntimeError:
                pass

    def release(self, key: str | None) -> None:
        if not key:
            return
        with self._lock:
            self._active.discard(key)
