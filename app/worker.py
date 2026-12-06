"""后台任务队列（线程池）。原型用进程内队列；正式部署可换成 Celery/RQ + Redis，接口保持不变。"""
from __future__ import annotations

import logging
import queue
import threading

from . import db
from .config import settings

log = logging.getLogger("hongbi.worker")
_q: "queue.Queue[tuple]" = queue.Queue()
_started = False


def _loop() -> None:
    while True:
        fn, args = _q.get()
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001
            log.exception("task failed: %s", e)
        finally:
            _q.task_done()


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    for i in range(settings.workers):
        threading.Thread(target=_loop, name=f"worker-{i}", daemon=True).start()
    # 重启后恢复未完成的任务
    from .pipeline import process_submission

    for s in db.q("SELECT id FROM submissions WHERE status IN ('queued','processing')"):
        enqueue(process_submission, s["id"])
    db.run("UPDATE exams SET status='draft', status_msg='上次处理被中断，请重新上传原卷' WHERE status='building'")


def enqueue(fn, *args) -> None:
    _q.put((fn, args))


def pending() -> int:
    return _q.qsize()


def wait_idle() -> None:
    _q.join()
