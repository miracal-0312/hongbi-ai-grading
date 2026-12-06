"""登录限流（单进程内存实现）。

三条规则：
1. 同一 IP 对同一账号：5 分钟内失败 10 次 → 这个 IP 暂停登录这个账号 5 分钟。
2. 同一账号（不论来自哪些 IP）：15 分钟内失败 30 次 → 账号临时锁定 15 分钟（防止换 IP 分布式猜密码）。
3. 同一 IP 的登录请求频率：1 分钟内超过 LOGIN_IP_RATE 次（默认 120）→ 暂停 1 分钟。
   这条只限制频率、不按失败次数锁定，所以全校共用一个出口 IP 时，个别人反复输错不会把全校锁住。

限流记录在内存里，最多保留 MAX_KEYS 个键，超过时先清理过期记录、再丢弃最旧的。
多进程 / 多机部署时各进程分别计数，需要统一限流时请换成 Redis 等共享存储。
"""
from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict

MAX_KEYS = 50_000
PAIR_LIMIT, PAIR_WINDOW = 10, 300
ACCOUNT_LIMIT, ACCOUNT_WINDOW = 30, 900
IP_RATE_WINDOW = 60


def _ip_rate() -> int:
    try:
        return max(10, int(os.getenv("LOGIN_IP_RATE", "120")))
    except ValueError:
        return 120


class _Window:
    def __init__(self) -> None:
        self.data: OrderedDict[str, list[float]] = OrderedDict()
        self.lock = threading.Lock()

    def _prune(self, now: float, window: float) -> None:
        if len(self.data) <= MAX_KEYS:
            return
        for k in [k for k, v in self.data.items() if not v or now - v[-1] >= window]:
            self.data.pop(k, None)
        while len(self.data) > MAX_KEYS:
            self.data.popitem(last=False)

    def count(self, key: str, window: float) -> int:
        now = time.monotonic()
        with self.lock:
            ts = [t for t in self.data.get(key, []) if now - t < window]
            if ts:
                self.data[key] = ts
            else:
                self.data.pop(key, None)
            return len(ts)

    def add(self, key: str, window: float) -> None:
        now = time.monotonic()
        with self.lock:
            ts = [t for t in self.data.pop(key, []) if now - t < window] + [now]
            self.data[key] = ts                         # 移到末尾，表示最近使用
            self._prune(now, window)

    def clear(self, key: str) -> None:
        with self.lock:
            self.data.pop(key, None)

    def reset(self) -> None:
        with self.lock:
            self.data.clear()


_fails_pair = _Window()
_fails_account = _Window()
_requests_ip = _Window()


def check_login(ip: str, login: str) -> str:
    """登录前检查，返回空字符串表示放行，否则返回提示文字。会把这次请求计入 IP 频率。"""
    acc = login.strip()
    if _requests_ip.count(f"ip:{ip}", IP_RATE_WINDOW) >= _ip_rate():
        return "登录请求过于频繁，请 1 分钟后再试"
    _requests_ip.add(f"ip:{ip}", IP_RATE_WINDOW)
    if acc and _fails_account.count(f"acc:{acc}", ACCOUNT_WINDOW) >= ACCOUNT_LIMIT:
        return "该账号近期登录失败次数过多，已临时锁定 15 分钟，请稍后再试或联系管理员重置密码"
    if _fails_pair.count(f"{ip}|{acc}", PAIR_WINDOW) >= PAIR_LIMIT:
        return "登录失败次数过多，请 5 分钟后再试"
    return ""


def record_failure(ip: str, login: str) -> None:
    acc = login.strip()
    _fails_pair.add(f"{ip}|{acc}", PAIR_WINDOW)
    if acc:
        _fails_account.add(f"acc:{acc}", ACCOUNT_WINDOW)


def record_success(ip: str, login: str) -> None:
    _fails_pair.clear(f"{ip}|{login.strip()}")


def reset() -> None:
    """测试用：清空全部限流记录。"""
    for w in (_fails_pair, _fails_account, _requests_ip):
        w.reset()


def sizes() -> dict:
    return {"pair": len(_fails_pair.data), "account": len(_fails_account.data), "ip": len(_requests_ip.data)}
