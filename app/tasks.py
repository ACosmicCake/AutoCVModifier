# app/tasks.py
"""Slow work (tailoring CVs, searching job sites) that runs in the background and reports progress."""
import itertools
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

logger = logging.getLogger(__name__)

KEEP_FINISHED = 20


class TaskCancelled(Exception):
    pass


class Task:
    def __init__(self, task_id: int, kind: str, label: str, items: list[dict] | None = None):
        self.id = task_id
        self.kind = kind
        self.label = label
        self.status = "running"  # running | done | failed | cancelled
        self.message = ""
        self.items = items or []  # [{"job_id", "title", "status": waiting|working|done|failed, "message"}]
        self.result: dict = {}
        self.started_at = datetime.now()
        self._cancel = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check_cancelled(self):
        if self.cancelled:
            raise TaskCancelled()

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "label": self.label, "status": self.status, "message": self.message,
                "items": [dict(i) for i in self.items], "result": self.result, "cancelling": self.cancelled and self.status == "running",
                "started_at": self.started_at.isoformat()}


class TaskManager:
    def __init__(self, max_workers: int = 3):
        self.max_workers = max(1, max_workers)
        self._tasks: dict[int, Task] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        with self._lock:
            return [t.to_dict() for t in self._tasks.values()]

    def get(self, task_id: int) -> Task | None:
        return self._tasks.get(task_id)

    def busy_job_ids(self, kind: str) -> set[int]:
        with self._lock:
            return {i["job_id"] for t in self._tasks.values() if t.kind == kind and t.status == "running"
                    for i in t.items if i["status"] in ("waiting", "working")}

    def cancel(self, task_id: int) -> bool:
        task = self._tasks.get(task_id)
        if not task or task.status != "running":
            return False
        task._cancel.set()
        return True

    def _add(self, kind, label, items=None) -> Task:
        with self._lock:
            task = Task(next(self._ids), kind, label, items)
            self._tasks[task.id] = task
            finished = [t.id for t in self._tasks.values() if t.status != "running"]
            for old in finished[:-KEEP_FINISHED]:
                del self._tasks[old]
            return task

    def run(self, kind: str, label: str, work) -> Task:
        """Runs work(task) once in the background. Its return value (a dict) becomes task.result."""
        task = self._add(kind, label)

        def target():
            try:
                task.result = work(task) or {}
                task.status = "cancelled" if task.cancelled else "done"
            except TaskCancelled:
                task.status = "cancelled"
            except Exception as e:
                logger.exception("Task '%s' failed", label)
                task.message, task.status = str(e) or "Something went wrong.", "failed"

        threading.Thread(target=target, name=f"task-{task.id}", daemon=True).start()
        return task

    def run_items(self, kind: str, label: str, items: list[dict], work) -> Task:
        """Runs work(task, item) for each item, a few at a time. An exception fails only that item."""
        for item in items:
            item.update(status="waiting", message="")
        task = self._add(kind, label, items)

        def run_one(item):
            if task.cancelled:
                item.update(status="failed", message="Cancelled")
                return
            item["status"] = "working"
            try:
                item["message"] = work(task, item) or ""
                item["status"] = "done"
            except Exception as e:
                logger.warning("Task '%s' failed for %s: %s", label, item.get("title"), e)
                item.update(status="failed", message=str(e) or "Something went wrong.")

        def target():
            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(items))) as pool:
                list(pool.map(run_one, items))
            failed = [i for i in items if i["status"] == "failed"]
            if task.cancelled:
                task.status = "cancelled"
            else:
                task.message = failed[0]["message"] if failed else ""
                task.status = "failed" if len(failed) == len(items) else "done"

        threading.Thread(target=target, name=f"task-{task.id}", daemon=True).start()
        return task
