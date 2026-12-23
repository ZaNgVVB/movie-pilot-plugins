"""异步转存串行任务队列与实时时间轴状态管理器。

特点：
1. 实例级单工作线程串行消费队列，避免并发触发 115 风控或争抢宿主浏览器上下文；
2. 每步精确记录起止时间、耗时（ms）、状态与脱敏实时明细；
3. 支持失败任务一键重试，且 `stop()` 可干净退出不残留线程。
"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from .schemas import SingleShareTransferResult, TaskStepItem, TransferTaskState


_MAX_TASKS_IN_MEMORY = 50
_STOP_SENTINEL = object()


def _now_time_str() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%H:%M:%S")


def _now_datetime_str() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class _TaskEntry:
    state: TransferTaskState
    runner: Callable[["TaskTimelineTracker"], None]
    retry_factory: Optional[Callable[[], Tuple[TransferTaskState, Callable[["TaskTimelineTracker"], None]]]] = None
    started_mono: Optional[float] = None
    step_started_mono: Dict[str, float] = field(default_factory=dict)


class TaskTimelineTracker:
    """供具体业务执行体回调的线程安全时间轴更新句柄。"""

    def __init__(self, manager: "TransferTaskManager", task_id: str) -> None:
        self._manager = manager
        self.task_id = task_id

    def start_step(self, key: str, detail: str = "") -> None:
        self._manager._update_step(self.task_id, key, status="running", detail=detail)

    def update_step(self, key: str, detail: str) -> None:
        self._manager._update_step(self.task_id, key, status=None, detail=detail)

    def complete_step(self, key: str, detail: str = "") -> None:
        self._manager._update_step(self.task_id, key, status="success", detail=detail)

    def skip_step(self, key: str, detail: str = "") -> None:
        self._manager._update_step(self.task_id, key, status="skipped", detail=detail)

    def fail_step(self, key: str, detail: str) -> None:
        self._manager._update_step(self.task_id, key, status="failed", detail=detail)

    def set_metadata(
        self,
        *,
        target_dir: Optional[str] = None,
        share_code: Optional[str] = None,
        unlock_points: Optional[int] = None,
        organized: Optional[bool] = None,
        message: Optional[str] = None,
        share_results: Optional[List[SingleShareTransferResult]] = None,
    ) -> None:
        self._manager._update_task_meta(
            self.task_id,
            target_dir=target_dir,
            share_code=share_code,
            unlock_points=unlock_points,
            organized=organized,
            message=message,
            share_results=share_results,
        )

    def snapshot_steps(self) -> List[TaskStepItem]:
        state = self._manager.get_task(self.task_id)
        return [step.model_copy() for step in state.steps] if state else []

    def total_duration_ms(self) -> Optional[int]:
        return self._manager._calc_duration_ms(self.task_id)


class TransferTaskManager:
    """实例级单线程串行转存任务调度与时间轴状态存储。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._tasks: Dict[str, _TaskEntry] = {}
        self._order: List[str] = []
        self._queued_ids: List[str] = []
        self._worker: Optional[threading.Thread] = None
        self._stopping = False

    def submit(
        self,
        *,
        task_type: Literal["re0_transfer", "share_transfer"],
        title: str,
        steps: List[Tuple[str, str]],
        runner: Callable[[TaskTimelineTracker], None],
        target_dir: str = "",
        slug: str = "",
        unlock_points: int = 0,
        retry_payload: Optional[Dict[str, Any]] = None,
        retry_submitter: Optional[Callable[[Dict[str, Any]], TransferTaskState]] = None,
    ) -> TransferTaskState:
        """创建新时间轴任务并放入串行队列，立即返回任务快照。"""
        task_id = uuid.uuid4().hex[:12]
        step_models = [TaskStepItem(key=k, title=t, status="pending") for k, t in steps]
        state = TransferTaskState(
            task_id=task_id,
            task_type=task_type,
            title=title,
            status="queued",
            created_at=_now_datetime_str(),
            target_dir=target_dir,
            slug=slug,
            unlock_points=max(0, int(unlock_points)),
            can_retry=bool(retry_payload is not None and retry_submitter is not None),
            message="已加入串行队列，等待执行",
            steps=step_models,
        )

        entry = _TaskEntry(state=state, runner=runner)
        # 挂载重试工厂（仅记录非敏感重试参数，重新走 submit）
        if retry_payload is not None and retry_submitter is not None:
            saved_payload = dict(retry_payload)
            entry.retry_factory = lambda p=saved_payload, fn=retry_submitter: (fn(p), runner)

        with self._lock:
            self._stopping = False
            self._tasks[task_id] = entry
            self._order.insert(0, task_id)
            self._queued_ids.append(task_id)
            self._refresh_queue_positions_locked()
            self._trim_history_locked()
            self._ensure_worker_locked()
            snapshot = entry.state.model_copy(deep=True)

        self._queue.put(task_id)
        return snapshot

    def retry(self, task_id: str) -> Optional[TransferTaskState]:
        """根据失败任务的重试参数重新入队一个新任务。"""
        with self._lock:
            entry = self._tasks.get(task_id)
            if entry is None or entry.retry_factory is None:
                return None
            factory = entry.retry_factory
        new_state, _ = factory()
        return new_state

    def get_task(self, task_id: str) -> Optional[TransferTaskState]:
        with self._lock:
            entry = self._tasks.get(task_id)
            if entry is None:
                return None
            self._refresh_queue_positions_locked()
            return entry.state.model_copy(deep=True)

    def list_tasks(self, limit: int = 20) -> Tuple[int, int, List[TransferTaskState]]:
        with self._lock:
            self._refresh_queue_positions_locked()
            running = sum(1 for tid in self._order if self._tasks[tid].state.status == "running")
            queued = sum(1 for tid in self._order if self._tasks[tid].state.status == "queued")
            items = [
                self._tasks[tid].state.model_copy(deep=True)
                for tid in self._order[: max(1, int(limit))]
            ]
            return running, queued, items

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """等待队列中所有已提交任务完成（供单元测试使用）。"""
        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            with self._lock:
                active = any(
                    entry.state.status in ("queued", "running")
                    for entry in self._tasks.values()
                )
            if not active and self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.02)
        return False

    def stop(self, timeout: float = 3.0) -> None:
        """停止后台工作线程并清理待排队项。"""
        with self._lock:
            self._stopping = True
            worker = self._worker
            if worker is not None and worker.is_alive():
                self._queue.put(_STOP_SENTINEL)
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=max(0.1, timeout))
        with self._lock:
            if self._worker is not None and not self._worker.is_alive():
                self._worker = None

    # ------------------------------------------------------------------
    # 内部调度与状态更新
    # ------------------------------------------------------------------

    def _ensure_worker_locked(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="re0transfer115-task-worker",
                daemon=True,
            )
            self._worker.start()

    def _refresh_queue_positions_locked(self) -> None:
        for idx, tid in enumerate(self._queued_ids, start=1):
            entry = self._tasks.get(tid)
            if entry and entry.state.status == "queued":
                entry.state.queue_position = idx

    def _trim_history_locked(self) -> None:
        while len(self._order) > _MAX_TASKS_IN_MEMORY:
            oldest_id = self._order[-1]
            oldest = self._tasks.get(oldest_id)
            if oldest and oldest.state.status in ("queued", "running"):
                break
            self._order.pop()
            self._tasks.pop(oldest_id, None)

    def _calc_duration_ms(self, task_id: str) -> Optional[int]:
        with self._lock:
            entry = self._tasks.get(task_id)
            if entry is None or entry.started_mono is None:
                return None
            return max(0, int((time.monotonic() - entry.started_mono) * 1000))

    def _update_step(
        self,
        task_id: str,
        key: str,
        *,
        status: Optional[Literal["pending", "running", "success", "skipped", "failed"]],
        detail: Optional[str],
    ) -> None:
        now_mono = time.monotonic()
        now_str = _now_time_str()
        with self._lock:
            entry = self._tasks.get(task_id)
            if entry is None:
                return
            for step in entry.state.steps:
                if step.key != key:
                    continue
                if detail is not None and detail != "":
                    step.detail = detail
                if status == "running":
                    step.status = "running"
                    if not step.started_at:
                        step.started_at = now_str
                    entry.step_started_mono.setdefault(key, now_mono)
                elif status in ("success", "failed", "skipped"):
                    step.status = status
                    if not step.started_at:
                        step.started_at = now_str
                    step.finished_at = now_str
                    start_t = entry.step_started_mono.get(key)
                    step.duration_ms = (
                        max(0, int((now_mono - start_t) * 1000))
                        if start_t is not None
                        else 0
                    )
                break

    def _update_task_meta(
        self,
        task_id: str,
        *,
        target_dir: Optional[str] = None,
        share_code: Optional[str] = None,
        unlock_points: Optional[int] = None,
        organized: Optional[bool] = None,
        message: Optional[str] = None,
        share_results: Optional[List[SingleShareTransferResult]] = None,
    ) -> None:
        with self._lock:
            entry = self._tasks.get(task_id)
            if entry is None:
                return
            if target_dir is not None:
                entry.state.target_dir = target_dir
            if share_code is not None:
                entry.state.share_code = share_code
            if unlock_points is not None:
                entry.state.unlock_points = max(0, int(unlock_points))
            if organized is not None:
                entry.state.organized = bool(organized)
            if message is not None:
                entry.state.message = message
            if share_results is not None:
                entry.state.share_results = list(share_results)

    def _worker_loop(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=30.0)
            except queue.Empty:
                with self._lock:
                    if not self._queue.empty():
                        continue
                    self._worker = None
                    return

            if item is _STOP_SENTINEL:
                self._queue.task_done()
                return

            task_id = str(item)
            try:
                self._execute_one(task_id)
            finally:
                self._queue.task_done()

    def _execute_one(self, task_id: str) -> None:
        with self._lock:
            entry = self._tasks.get(task_id)
            if entry is None:
                return
            if task_id in self._queued_ids:
                self._queued_ids.remove(task_id)
            self._refresh_queue_positions_locked()
            if self._stopping:
                entry.state.status = "failed"
                entry.state.finished_at = _now_datetime_str()
                entry.state.message = "插件正在停止，任务未执行"
                return
            entry.state.status = "running"
            entry.state.queue_position = 0
            entry.state.started_at = _now_datetime_str()
            entry.started_mono = time.monotonic()
            entry.state.message = "任务正在执行"
            runner = entry.runner

        tracker = TaskTimelineTracker(self, task_id)
        failed_exc: Optional[Exception] = None
        try:
            runner(tracker)
        except Exception as exc:
            failed_exc = exc

        now_mono = time.monotonic()
        now_dt = _now_datetime_str()
        now_t = _now_time_str()
        with self._lock:
            entry = self._tasks.get(task_id)
            if entry is None:
                return
            entry.state.finished_at = now_dt
            if entry.started_mono is not None:
                entry.state.total_duration_ms = max(0, int((now_mono - entry.started_mono) * 1000))

            if failed_exc is not None:
                # 若仍有处于 running 的步骤，自动将其标记为 failed
                marked = False
                for step in entry.state.steps:
                    if step.status == "running":
                        step.status = "failed"
                        step.finished_at = now_t
                        start_t = entry.step_started_mono.get(step.key)
                        step.duration_ms = (
                            max(0, int((now_mono - start_t) * 1000))
                            if start_t is not None
                            else 0
                        )
                        if not step.detail:
                            step.detail = str(failed_exc)
                        marked = True
                        break
                if not marked:
                    for step in entry.state.steps:
                        if step.status == "pending":
                            step.status = "failed"
                            step.started_at = now_t
                            step.finished_at = now_t
                            step.duration_ms = 0
                            step.detail = str(failed_exc)
                            break
                entry.state.status = "failed"
                if not entry.state.message or entry.state.message == "任务正在执行":
                    entry.state.message = str(failed_exc)
            else:
                has_failed_step = any(s.status == "failed" for s in entry.state.steps)
                entry.state.status = "failed" if has_failed_step else "success"
                if not entry.state.message or entry.state.message == "任务正在执行":
                    entry.state.message = "执行失败" if has_failed_step else "执行完成"
