"""后台定时任务（v1.1 T10 / T11）：每天自动归档、清理过期下载包；按设置执行定时备份。

每 10 分钟检查一次；同一项任务每天只执行一次（记录在 settings 表）。环境变量 SCHEDULER=0 可关闭（测试用）。
"""
from __future__ import annotations

import logging
import os
import threading
import time

from . import sysconf

log = logging.getLogger("hongbi")
_started = False


def _due(key: str, every: float) -> bool:
    last = float((sysconf.get(f"sched:{key}") or {}).get("at") or 0)
    return time.time() - last >= every


def _mark(key: str, **info) -> None:
    sysconf.put(f"sched:{key}", {"at": time.time(), **info}, None)


def run_once() -> dict:
    out = {}
    from . import archive
    if _due("archive", 86400 - 600):
        out["archive"] = archive.auto_archive()
        out["packs_cleaned"] = archive.cleanup_packs()
        _mark("archive", **out["archive"])
    try:
        from . import backup
        out["backup"] = backup.run_due()
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001
        log.warning("定时备份检查失败：%s", e)
    return out


def _loop() -> None:
    time.sleep(30)
    while True:
        try:
            run_once()
        except Exception:  # noqa: BLE001
            log.exception("定时任务失败")
        time.sleep(600)


def start() -> None:
    global _started
    if _started or os.getenv("SCHEDULER", "1") in ("0", "false", "no"):
        return
    _started = True
    threading.Thread(target=_loop, name="scheduler", daemon=True).start()
