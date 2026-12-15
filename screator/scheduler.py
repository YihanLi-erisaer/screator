"""Shared download/validation workers and one serial lane per bound account."""
from __future__ import annotations

import logging
import json
import queue
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path

from screator import events, media, pipeline, publications
from screator.db import Task
from screator.exceptions import InvalidMediaError, AppError
from screator.locking import work_lock
from screator.youtube import YoutubeMeta
from screator.upload_coordinator import UploadCoordinator
from screator.task_paths import validate_task_paths


@dataclass
class ScheduledJob:
    task_id: str
    run_id: str
    job: pipeline._PipelineJob
    settings: object
    payload: dict
    stage: str = "download"
    cancel: threading.Event = field(default_factory=threading.Event)
    lock: object = None
    assets_complete: bool = False
    deadline: float | None = None
    wait_reason: str = ""
    sequence: int = 0
    running: bool = False
    running_action: str = ""
    platform: str = ""
    children: dict = field(default_factory=dict)

    @property
    def mode(self): return self.payload["mode"]

    @property
    def video_id(self): return self.job.task.video_id


class AccountLane:
    def __init__(self, scheduler, account_id, platform="bilibili"):
        self.scheduler, self.account_id = scheduler, account_id
        self.platform = platform
        self.condition = threading.Condition()
        self.items = []
        self.stopped = False
        self.thread = threading.Thread(target=self.work, name=f"upload-{account_id[:8]}", daemon=True)
        self.thread.start()

    def put(self, item):
        with self.condition:
            self.items.append(item)
            self.items.sort(key=lambda x: x.sequence)
            self.condition.notify_all()

    def wake(self, credentials=False):
        with self.condition:
            if credentials:
                for item in self.items:
                    if self.platform != "bilibili" and item.wait_reason == "rate_limited": continue
                    item.deadline, item.wait_reason = 0, ""
            self.condition.notify_all()

    def work(self):
        while True:
            with self.condition:
                if self.stopped and not self.items:
                    return
                items = list(self.items)
            item = next((i for i in items if i.cancel.is_set()), None)
            action = "cancel"
            if item is None:
                head = next((i for i in items if i.mode not in ("preview", "retranslate")), None)
                if head and head.assets_complete and (not head.wait_reason or
                        head.deadline is not None and time.monotonic() >= head.deadline):
                    item, action = head, "submit"
            if item is None:
                with self.condition:
                    self.condition.wait(.25)
                continue
            finished = False
            try:
                item.running = True
                item.running_action = action
                if self.scheduler.closing: item.cancel.set()
                with self.scheduler.context(item):
                    events.check_cancelled()
                    self.scheduler.require_license()
                    if self.platform == "douyin":
                        from screator.douyin import AuthRequired, RateLimited
                        try:
                            self.scheduler.douyin.publish(item)
                            reason, deadline = "finished", None
                        except AuthRequired:
                            with self.scheduler.store.transaction() as db:
                                db.execute("UPDATE douyin_accounts SET auth_state='expired' WHERE lifecycle='active'")
                            reason, deadline = "auth_required", None
                        except RateLimited:
                            reason, deadline = "rate_limited", None
                    elif self.platform == "acfun":
                        from screator.acfun import AuthRequired, RateLimited
                        try:
                            self.scheduler.acfun.publish(item)
                            reason, deadline = "finished", None
                        except AuthRequired:
                            with self.scheduler.store.transaction() as db:
                                db.execute("UPDATE acfun_accounts SET auth_state='expired' WHERE lifecycle='active'")
                            reason, deadline = "auth_required", None
                        except RateLimited:
                            reason, deadline = "rate_limited", None
                    elif self.platform == "youtube":
                        from screator.youtube_upload import AuthRequired, RateLimited
                        try:
                            self.scheduler.youtube_upload.publish(item)
                            reason, deadline = "finished", None
                        except (AuthRequired, RateLimited) as exc:
                            if isinstance(exc, AuthRequired):
                                with self.scheduler.store.transaction() as db:
                                    db.execute("UPDATE youtube_accounts SET auth_state='expired' WHERE lifecycle='active'")
                            pub = publications.for_platform(self.scheduler.store, item.task_id, "youtube")
                            if pub["status"] == "submission_unknown": raise
                            reason, deadline = ("auth_required" if isinstance(exc, AuthRequired) else "rate_limited"), None
                    elif self.platform == "xiaohongshu":
                        from screator.xiaohongshu import AuthRequired, RateLimited
                        try:
                            self.scheduler.xiaohongshu.publish(item)
                            reason, deadline = "finished", None
                        except (AuthRequired, RateLimited) as exc:
                            p = publications.for_platform(self.scheduler.store, item.task_id, self.platform)
                            if p["status"] == "submission_unknown": raise
                            if isinstance(exc, AuthRequired):
                                with self.scheduler.store.transaction() as db:
                                    db.execute("UPDATE xiaohongshu_accounts SET auth_state='expired' WHERE lifecycle='active'")
                            reason, deadline = ("auth_required" if isinstance(exc, AuthRequired) else "rate_limited"), None
                    elif self.platform in self.scheduler.social:
                        from screator.social_upload import AuthRequired, RateLimited
                        try:
                            self.scheduler.social[self.platform].publish(item)
                            reason, deadline = "finished", None
                        except (AuthRequired, RateLimited) as exc:
                            p = publications.for_platform(self.scheduler.store, item.task_id, self.platform)
                            if p["status"] == "submission_unknown": raise
                            if isinstance(exc, AuthRequired):
                                with self.scheduler.store.transaction() as db:
                                    db.execute("UPDATE social_accounts SET auth_state='expired' WHERE platform=? AND lifecycle='active'", (self.platform,))
                            reason, deadline = ("auth_required" if isinstance(exc, AuthRequired) else "rate_limited"), None
                    else:
                        reason, deadline = self.scheduler.uploader.try_submit(item)
                    finished = reason == "finished"
                    if not finished:
                        item.wait_reason, item.deadline = reason, deadline
                        p = publications.for_platform(self.scheduler.store, item.task_id, self.platform)
                        if p: publications.change(self.scheduler.store, p["publication_id"], status="waiting", error=reason)
                        self.scheduler.store.update(item.task_id, wait_reason=reason)
                        publications.project(self.scheduler.store, item.task_id)
                    self.scheduler.persist(item)
            except Exception as exc:
                finished = True
                self.scheduler.fail(item, exc)
            finally:
                item.running = False
                item.running_action = ""
                if finished:
                    with self.condition:
                        self.items.remove(item)
                    self.scheduler.finish(item)


class Scheduler:
    def __init__(self, store, config, emit, accounts, douyin=None, acfun=None, youtube_upload=None, social=None,
                 xiaohongshu=None, require_license=lambda: None):
        self.store, self.config, self.emit, self.accounts = store, config, emit, accounts
        self.douyin = douyin
        self.acfun = acfun
        self.youtube_upload = youtube_upload
        self.social = social or {}
        self.xiaohongshu = xiaohongshu
        self.require_license = require_license
        self.guard = threading.RLock()
        self.active, self.upload_lanes = {}, {}
        self.closing = False
        self.closed = threading.Event()
        self.signal = threading.Event()
        self.session_id = str(uuid.uuid4())
        self.queue_revision = 0
        self.queues = {name: queue.Queue() for name in ("download", "validate", "prepare")}
        self.uploader = UploadCoordinator(store, accounts)
        self._recover()
        self.sync_accounts()
        self.douyin_lane = AccountLane(self, "douyin", "douyin")
        self.acfun_lane = AccountLane(self, "acfun", "acfun")
        self.youtube_lane = AccountLane(self, "youtube", "youtube")
        self.xiaohongshu_lane = AccountLane(self, "xiaohongshu", "xiaohongshu")
        self.social_lanes = {platform: AccountLane(self, platform, platform) for platform in self.social}
        self.threads = [threading.Thread(target=self._work, args=(stage,), name=f"desktop-{stage}", daemon=True)
                        for stage in ["download", "validate"] + ["prepare"] * 5]
        for thread in self.threads:
            thread.start()
        self.dispatcher = threading.Thread(target=self._dispatch, name="desktop-dispatch", daemon=True)
        self.dispatcher.start()

    def _recover(self):
        for task in self.store.recovery_tasks():
            if task.status == "downloaded":
                saved = self.store.get_job(task.task_id)
                if saved:
                    saved["execution_state"] = "finished"
                    self.store.save_job(task.task_id, saved)
                continue
            if publications.multi_target(self.store, task.task_id):
                for p in publications.items(self.store, task.task_id):
                    if p["platform"] == "xiaohongshu":
                        attempt = self.store._conn.execute("SELECT phase,remote_id FROM xiaohongshu_attempts WHERE publication_id=?", (p["publication_id"],)).fetchone()
                        if attempt and attempt["phase"] == "submitted" and attempt["remote_id"]:
                            publications.change(self.store, p["publication_id"], status="submitted", remote_id=attempt["remote_id"], retain_assets=1, error="")
                            continue
                        if attempt and attempt["phase"] in ("creating", "unknown"):
                            publications.change(self.store, p["publication_id"], status="submission_unknown", retain_assets=1, error="上次小红书发布结果待核对，不会自动重发。")
                            continue
                    if p["platform"] in self.social:
                        from screator.social_upload import PROTECTED_PHASES
                        attempt = self.social[p["platform"]].attempt(p["publication_id"])
                        if attempt and attempt["phase"] == "submitted" and attempt["remote_id"]:
                            publications.change(self.store, p["publication_id"], status="submitted", remote_id=attempt["remote_id"], retain_assets=1, error="上次已取得作品标识，请检查平台处理状态。")
                            continue
                        if attempt and attempt["phase"] in PROTECTED_PHASES:
                            publications.change(self.store, p["publication_id"], status="submission_unknown", retain_assets=1, error="上次平台发布结果待核对，禁止自动重投。")
                            continue
                    if p["platform"] == "youtube":
                        attempt = self.store._conn.execute("SELECT phase,remote_id FROM youtube_attempts WHERE publication_id=?", (p["publication_id"],)).fetchone()
                        if attempt and attempt["phase"] == "submitted" and attempt["remote_id"]:
                            publications.change(self.store, p["publication_id"], status="submitted", remote_id=attempt["remote_id"], retain_assets=1,
                                                error="上次已取得视频 ID，请检查 YouTube Studio 的处理状态及封面。")
                            continue
                        if attempt and attempt["phase"] in ("finalizing", "unknown"):
                            publications.change(self.store, p["publication_id"], status="submission_unknown", retain_assets=1,
                                                error="上次 YouTube 最终上传结果待核对，不会自动重投。")
                            continue
                    acfun_uncertain = p["platform"] == "acfun" and p["status"] == "uploading_media" and bool(
                        self.store._conn.execute("SELECT 1 FROM acfun_attempts WHERE publication_id=? AND phase IN ('creating_video','cover','creating')", (p["publication_id"],)).fetchone())
                    if p["status"] in ("creating", "submission_unknown") or p["platform"] == "bilibili" and p["status"] in publications.INFLIGHT or acfun_uncertain:
                        publications.change(self.store, p["publication_id"], status="submission_unknown", error="上次投稿结果待核对，不会自动重投。")
                    elif p["status"] not in publications.TERMINAL | {"ready", "failed", "cancelled", "interrupted", "blocked_validation"}:
                        publications.change(self.store, p["publication_id"], status="interrupted", error="上次运行中断，请手动继续。")
                publications.project(self.store, task.task_id)
                saved = self.store.get_job(task.task_id)
                if saved:
                    saved["execution_state"] = "interrupted"
                    self.store.save_job(task.task_id, saved)
                continue
            saved = self.store.get_job(task.task_id) or {}
            bili = publications.for_platform(self.store, task.task_id, "bilibili")
            if task.status in ("uploading", "submission_unknown") or (bili and bili["status"] in publications.INFLIGHT) or task.status == "submitted" and not task.bv_id:
                if bili and bili["status"] in publications.INFLIGHT:
                    publications.change(self.store, bili["publication_id"], status="submission_unknown",
                                        error="上次投稿结果待核对，不会自动重投。")
                self.store.update(task.task_id, status="submission_unknown", error="请核对该账号动态；不会自动重复发布。" if task.source_kind == "image_post" else "请核对该账号创作中心；不会自动重复投稿。")
            elif task.cancel_requested and task.status not in ("submitted", "failed", "cancelled"):
                if bili and bili["status"] not in publications.TERMINAL | {"submission_unknown"}:
                    publications.change(self.store, bili["publication_id"], status="cancelled", error="上次取消已保留素材。")
                self.store.update(task.task_id, status="cancelled", error="上次取消已保留素材，请手动继续。")
            elif task.status not in ("submitted", "ready", "failed", "cancelled", "interrupted"):
                self.store.update(task.task_id, status=saved.get("original_status") or "interrupted",
                                  error="上次运行中断，素材保留，请手动继续。")
            if saved:
                saved["execution_state"] = "interrupted"
                self.store.save_job(task.task_id, saved)

    def sync_accounts(self, changed_account=None):
        with self.guard:
            wanted = {a["account_id"] for a in self.store.accounts()}
            for account_id in wanted:
                if account_id not in self.upload_lanes:
                    self.upload_lanes[account_id] = AccountLane(self, account_id)
            for account_id in list(self.upload_lanes):
                if account_id not in wanted:
                    lane = self.upload_lanes.pop(account_id)
                    with lane.condition:
                        lane.stopped = True
                        lane.condition.notify_all()
            for key, lane in self.upload_lanes.items():
                lane.wake(credentials=key == changed_account)

    def all_lanes(self):
        return [*self.upload_lanes.values(), self.douyin_lane, self.acfun_lane, self.youtube_lane, self.xiaohongshu_lane, *self.social_lanes.values()]

    def context(self, item):
        p = publications.for_platform(self.store, item.task_id, item.platform) if item.platform else None
        return events.task_context(item.video_id, item.cancel, self.emit, task_id=item.task_id,
                                   account_id=p["account_id"] if p else item.job.task.account_id, run_id=item.run_id,
                                   platform=item.platform or None, publication_id=p["publication_id"] if p else None)

    def add(self, task: Task, mode="preview", snapshot=None, stage="download", repair=False, targets=None):
        if self.closing:
            raise AppError("应用正在退出，不能添加任务。")
        needs_bili = targets is None or any(p["platform"] == "bilibili" and p["publication_id"] in targets for p in publications.items(self.store, task.task_id))
        if task.source_kind != "material":
            self.store.account(task.account_id, active=not repair and needs_bili)
        with self.store.transaction():
            if self.closing:
                raise AppError("应用正在退出，不能添加任务。")
            saved = self.store.get_job(task.task_id) or {}
            if saved.get("owner_session_id") == self.session_id and saved.get("execution_state") in ("queued", "running", "waiting"):
                raise AppError("此任务已在队列中。")
            values = snapshot or self.config.snapshot()
            if not task.work_root:
                task.work_root = values["work_dir"]
            if not task.work_dir:
                task.work_dir = str(Path(task.work_root) / task.task_id)
            validate_task_paths(task)
            original = task.status if repair or mode == "retranslate" else ""
            task.status = {"download": "queued_download", "validate": "queued_validation", "upload": "queued_upload"}[stage]
            task.error, task.wait_reason, task.cancel_requested = "", "", 0
            self.store._conn.execute("UPDATE tasks SET cancel_requested=0 WHERE task_id=?", (task.task_id,))
            self.store.upsert(task)
            self.store.save_job(task.task_id, dict(mode="repair" if repair else mode, settings=values,
                original_status=original, stage=stage, execution_state="queued",
                run_id=str(uuid.uuid4()), owner_session_id=self.session_id, sequence=self.store.next_sequence(),
                media_attempts=0, assets_complete=mode == "submit", targets=targets))
        self.signal.set()

    def _dispatch(self):
        # Successful uploads may have deferred deletion during a prior shutdown.
        with self.store._lock:
            cleanup = [r[0] for r in self.store._conn.execute(
                "SELECT task_id FROM tasks WHERE cleanup_state='pending' AND work_dir!=''")]
        for task_id in cleanup:
            if self.closing: break
            task = self.store.require(task_id)
            try:
                with work_lock(Path(task.work_dir)):
                    self.uploader.cleanup(task_id)
            except (OSError, AppError):
                pass  # Keep the marker; never delete another owner's material.
        while not self.closed.is_set():
            # Enqueue, cancellation and shutdown signal explicitly. An idle
            # queue needs no repeated database scan or WebView notification;
            # active work still refreshes stage changes and upload countdowns.
            with self.guard:
                timeout = .25 if self.active else None
            signaled = self.signal.wait(timeout)
            if signaled:
                self.signal.clear()
            if self.closed.is_set():
                break
            with self.guard:
                if not signaled and not self.active:
                    continue
            pending = [(task, saved) for task, saved, _ in self.store.session_jobs(self.session_id, ("queued",))]
            for task, saved in sorted(pending, key=lambda pair: pair[1]["sequence"]):
                with self.guard:
                    if task.task_id in self.active:
                        continue
                    # A cancel/retry may have committed since the scan above.
                    current = self.store.get_job(task.task_id) or {}
                    if current.get("run_id") != saved.get("run_id") or current.get("execution_state") != "queued":
                        continue
                    task = self.store.require(task.task_id)
                    if self.closing or task.cancel_requested:
                        self.store.update(task.task_id, status="cancelled", wait_reason="")
                        if saved.get("mode") == "retranslate":
                            record = self.store.translation(task.task_id) or {}
                            self.store.save_translation(self.store.require(task.task_id), {**record, "state": "cancelled"})
                        saved["execution_state"] = "finished"
                        self.store.save_job(task.task_id, saved)
                        continue
                    lock = work_lock(Path(task.work_dir))
                    try:
                        lock.__enter__()
                        settings = replace(self.config.build(saved["settings"]), work_dir=Path(task.work_root))
                        Path(task.work_dir).mkdir(parents=True, exist_ok=True)
                        job = pipeline._PipelineJob(task.url, task=task, work_dir=Path(task.work_dir))
                        job.attempts = saved.get("media_attempts", 0)
                        if saved["stage"] != "download" and task.source_kind != "image_post":
                            job.meta = YoutubeMeta.load(Path(task.work_dir) / "meta.json")
                            job.source = Path(task.video_path)
                        item = ScheduledJob(task.task_id, saved["run_id"], job, settings, saved,
                                            saved["stage"], lock=lock, assets_complete=saved.get("assets_complete", False),
                                            sequence=saved["sequence"])
                        self.active[task.task_id] = item
                        self.persist(item)
                        self._put(item)
                    except Exception as exc:
                        self.active.pop(task.task_id, None)
                        lock.__exit__(None, None, None)
                        saved["execution_state"] = "finished"
                        self.store.save_job(task.task_id, saved)
                        self.store.update(task.task_id, status="failed", error=str(exc))
                        if saved.get("mode") == "retranslate":
                            record = self.store.translation(task.task_id) or {}
                            self.store.save_translation(self.store.require(task.task_id), {**record, "state": "failed"})
            self.emit("queue.changed", self.snapshot())

    def _put(self, item):
        if item.stage == "upload":
            if item.assets_complete:
                self.fanout(item)
            else:
                item.stage = "prepare"
                self.queues["prepare"].put(item)
        else:
            self.queues[item.stage].put(item)

    def persist(self, item, finished=False):
        if item.platform:
            return
        item.payload.update(stage=item.stage, execution_state="finished" if finished else "running",
                            media_attempts=item.job.attempts, assets_complete=item.assets_complete, sequence=item.sequence)
        self.store.save_job(item.task_id, item.payload)

    def route(self, item, stage):
        events.check_cancelled()
        item.stage, item.sequence = stage, self.store.next_sequence()
        self.store.update(item.task_id, status={"download":"queued_download","validate":"queued_validation","upload":"queued_upload"}[stage])
        self.persist(item)
        self._put(item)

    def cancel_target(self, p, child, *, stop_upload=True):
        """Called under the scheduler guard and store transaction."""
        if p["status"] in publications.INFLIGHT:
            if not (stop_upload and child and publications.cancellable_upload(p)):
                return False
            publications.change(self.store, p["publication_id"], status="cancel_requested")
        elif p["status"] not in publications.TERMINAL | {"submission_unknown", "cancelled"}:
            publications.change(self.store, p["publication_id"], status="cancelled", error="用户取消，素材保留。")
        else:
            return False
        if child:
            child.cancel.set()
        return True

    def cancel(self, identity, *, stop_upload=True):
        task_id = self.store.require(identity).task_id
        with self.guard:
            with self.store.transaction():
                item = self.active.get(task_id)
                task = self.store.require(task_id)
                pubs = publications.items(self.store, task_id)
                inflight = any(p["status"] in publications.INFLIGHT for p in pubs)
                if item and item.children and (len(pubs) > 1 or inflight):
                    cancelled = task.status == "cancel_requested"
                    by_platform = {p["platform"]: p for p in pubs}
                    for child in item.children.values():
                        if self.cancel_target(by_platform[child.platform], child, stop_upload=stop_upload):
                            cancelled = True
                    if not cancelled:
                        raise AppError("所有剩余目标均已在途或待核对，请等待并核对结果。")
                    publications.project(self.store, task_id)
                    for lane in self.all_lanes(): lane.wake()
                    return
                if inflight:
                    raise AppError("正在投稿，请等待结果；可单独取消尚未上传的目标。")
                if task.status == "uploading":
                    raise AppError("正在提交，请等待上传结束并核对结果。")
                saved = self.store.get_job(task.task_id) or {}
                if task.status in ("submitted", "submission_unknown", "downloaded"):
                    raise AppError("该任务不能取消，请先核对投稿结果。")
                # Dispatched downloads can wait behind another video for a long time.
                # Settle them now; the worker will discard their stale queue entries.
                immediate = item is None or (task.status == "queued_download" and
                    item.stage == "download" and not item.running)
                self.store.update(task.task_id, cancel_requested=1,
                                  status="cancelled" if immediate else "cancel_requested",
                                  wait_reason="" if immediate else task.wait_reason)
                if immediate:
                    if saved.get("mode") == "retranslate":
                        record = self.store.translation(task.task_id) or {}
                        self.store.save_translation(self.store.require(task.task_id), {**record, "state": "cancelled"})
                    for p in pubs:
                        if p["status"] not in publications.TERMINAL | {"submission_unknown"}:
                            publications.change(self.store, p["publication_id"], status="cancelled", error="用户取消，素材保留。")
                    publications.project(self.store, task.task_id)
                    if item is None:
                        saved["execution_state"] = "finished"
                        self.store.save_job(task.task_id, saved)
            if item:
                item.cancel.set()
                for child in item.children.values(): child.cancel.set()
                if immediate:
                    self.finish(item)
            for lane in self.upload_lanes.values():
                lane.wake()
            self.douyin_lane.wake()
            self.acfun_lane.wake()
            self.youtube_lane.wake()
            self.xiaohongshu_lane.wake()
            for lane in self.social_lanes.values(): lane.wake()
        self.signal.set()
        if immediate and item is None:
            self.emit("queue.changed", self.snapshot())

    def _work(self, stage):
        while True:
            item = self.queues[stage].get()
            if item is None:
                self.queues[stage].task_done()
                return
            finished = False
            try:
                with self.guard:
                    if self.active.get(item.task_id) is not item:
                        continue
                    item.running = True
                    item.running_action = stage
                with self.context(item):
                    events.check_cancelled()
                    self.require_license()
                    if stage == "download":
                        if item.job.task.source_kind == "material":
                            from screator.materials import download
                            self.store.update(item.task_id, status="downloading")
                            files = download(item.job.task, item.settings, item.job.work_dir)
                            events.check_cancelled()
                            self.materials.commit(item.job.task.library_id, item.task_id, files)
                            self.store.update(item.task_id, status="downloaded", title_orig=files[0].name, error="")
                            finished = True
                            continue
                        if item.job.task.source_kind == "image_post":
                            from screator.image_posts import prepare
                            self.store.update(item.task_id, status="validating")
                            prepare(self.store, item.job.task, item.job.work_dir)
                            self.route(item, "upload")
                            continue
                        if item.job.task.source_kind == "local":
                            task = item.job.task
                            source = Path(task.local_path)
                            if not source.is_file(): raise AppError("本地源视频已移动或删除，请恢复文件后重试。")
                            # Copy in cancellable chunks; validation may quarantine or rewrite its input.
                            copied = item.job.work_dir / ("source" + source.suffix.lower())
                            partial = copied.with_suffix(copied.suffix + ".part")
                            with source.open("rb") as reader, partial.open("wb") as writer:
                                while True:
                                    events.check_cancelled()
                                    chunk = reader.read(1024 * 1024)
                                    if not chunk: break
                                    writer.write(chunk)
                            partial.replace(copied)
                            item.job.meta = YoutubeMeta(task.video_id, "", task.title_orig, task.desc_orig, "", None, "", None, "")
                            item.job.meta.save(item.job.work_dir / "meta.json")
                            item.job.source = copied
                            task.video_path = str(copied)
                            self.store.upsert(task)
                            self.route(item, "validate")
                            continue
                        if shutil.disk_usage(item.settings.work_dir).free < 512 * 1024 * 1024:
                            raise AppError("工作磁盘可用空间不足 512 MB。")
                        media.require_ffmpeg()
                        pipeline._download_job(item.settings, self.store, item.job, False, set())
                        self.route(item, "validate")
                    elif stage == "prepare":
                        events.check_cancelled()
                        task = self.store.require(item.task_id)
                        item.job.task = task
                        with pipeline._job_context(item.job):
                            if task.source_kind == "image_post":
                                from screator.image_posts import prepared_paths
                                prepared_paths(task)
                            elif item.mode == "retranslate":
                                from screator.translation.tasks import prepare
                                prepare(item.settings, self.store, task, item.job.meta, item.job.work_dir, force=True)
                            else:
                                pipeline._prepare_assets(item.settings, self.store, task, item.job.meta, item.job.work_dir, Path(task.video_path))
                        events.check_cancelled()
                        item.assets_complete = True
                        publications.prepare(self.store, item.task_id)
                        dy = publications.for_platform(self.store, item.task_id, "douyin")
                        xhs = publications.for_platform(self.store, item.task_id, "xiaohongshu")
                        if xhs and xhs["status"] == "ready":
                            try: self.xiaohongshu.validate_assets(item, json.loads(xhs["snapshot"]))
                            except AppError as exc:
                                publications.change(self.store, xhs["publication_id"], status="blocked_validation", error=str(exc))
                        if dy and dy["status"] == "ready":
                            try: self.douyin.validate_assets(item, dy["text"])
                            except AppError as exc:
                                publications.change(self.store, dy["publication_id"], status="blocked_validation", error=str(exc))
                        if item.mode in ("preview", "retranslate"):
                            self.store.update(item.task_id, status="ready", wait_reason="")
                            finished = True
                        else:
                            self.route(item, "upload")
                    else:
                        if item.job.task.source_kind == "image_post":
                            from screator.image_posts import prepared_paths
                            prepared_paths(item.job.task)
                        else:
                            pipeline._validate_job(item.settings, self.store, item.job)
                        events.check_cancelled()
                        if item.mode == "repair":
                            self.store.update(item.task_id, status=item.payload["original_status"])
                            self.emit("task.repaired", {"task_id": item.task_id, "video_id": item.video_id,
                                                      "account_id": item.job.task.account_id, "path": item.job.task.video_path})
                            finished = True
                        else:
                            self.route(item, "upload")
            except Exception as exc:
                if stage == "validate" and item.job.task.source_kind == "youtube" and item.mode != "submit" and isinstance(exc, InvalidMediaError) and item.job.attempts < pipeline.MAX_MEDIA_ATTEMPTS and not item.cancel.is_set():
                    try:
                        pipeline._reject_job_source(item.job)
                        with self.context(item):
                            self.route(item, "download")
                    except Exception as recovery:
                        self.fail(item, recovery)
                        finished = True
                else:
                    finished = True
                    self.fail(item, exc)
            finally:
                with self.guard:
                    if item.running_action == stage:
                        item.running = False
                        item.running_action = ""
                if finished:
                    self.finish(item)
                self.queues[stage].task_done()

    def fail(self, item, exc):
        if item.platform:
            p = publications.for_platform(self.store, item.task_id, item.platform)
            if p["status"] not in publications.TERMINAL | {"submission_unknown"}:
                state = "submission_unknown" if p["status"] == "creating" else "cancelled" if item.cancel.is_set() else "failed"
                publications.change(self.store, p["publication_id"], status=state, error=str(exc))
            publications.project(self.store, item.task_id)
            return
        current = self.store.require(item.task_id)
        status = item.payload["original_status"] if item.mode == "repair" else (
            current.status if current.status in ("submitted", "submission_unknown") else
            "submission_unknown" if current.status == "uploading" else
            "cancelled" if item.cancel.is_set() else "failed")
        self.store.update(item.task_id, status=status, error=str(exc), wait_reason="")
        if item.mode == "retranslate" and not current.title_zh:
            record = self.store.translation(item.task_id) or {}
            self.store.save_translation(self.store.require(item.task_id), {**record, "state": status})
        if item.mode not in ("repair", "retranslate"):
            for p in publications.items(self.store, item.task_id):
                if p["status"] not in publications.TERMINAL | {"submission_unknown"}:
                    publications.change(self.store, p["publication_id"], status=status, error=str(exc))
        with events.task_context(item.video_id, None, self.emit, task_id=item.task_id,
                                 account_id=item.job.task.account_id, run_id=item.run_id):
            logging.getLogger(__name__).warning("[%s] %s", item.task_id, exc)

    def finish(self, item):
        cleanup = False
        if item.platform:
            with self.guard:
                parent = self.active[item.task_id]
                parent.children.pop(item.platform, None)
                publications.project(self.store, item.task_id)
                if parent.children: return
                item = parent
                cleanup = publications.can_cleanup(self.store, item.task_id)
            if cleanup:
                # Save success first. Closing can leave deletion for next launch.
                self.store.update(item.task_id, cleanup_state="pending")
                if not self.closing:
                    try:
                        self.uploader.cleanup(item.task_id)
                    except OSError:
                        self.store.update(item.task_id, cleanup_state="failed")
        self.persist(item, finished=True)
        with self.guard:
            current = self.store.require(item.task_id)
            if current.cancel_requested and current.status not in ("submitted", "submission_unknown", "uploading"):
                self.store.update(item.task_id, status="cancelled", wait_reason="")
            self.active.pop(item.task_id, None)
            item.lock.__exit__(None, None, None)
        self.emit("queue.changed", self.snapshot())

    def fanout(self, item):
        publications.ensure_bili(self.store, self.store.require(item.task_id))
        if item.mode != "submit": publications.freeze(self.store, item.task_id, item.payload.get("targets"))
        pubs = [p for p in publications.items(self.store, item.task_id) if p["status"] == "queued"]
        if not pubs:
            publications.project(self.store, item.task_id)
            self.finish(item)
            return
        # Parent owns the work lock; independent children never release it.
        with self.guard:
            for p in pubs:
                child = replace(item, platform=p["platform"], cancel=threading.Event(), lock=None,
                                children={}, payload=dict(item.payload), stage="upload", wait_reason="", deadline=None)
                item.children[p["platform"]] = child
            for child in list(item.children.values()):
                ({"douyin": self.douyin_lane, "acfun": self.acfun_lane, "youtube": self.youtube_lane, "xiaohongshu": self.xiaohongshu_lane, **self.social_lanes}.get(child.platform)
                 or self.upload_lanes[item.job.task.account_id]).put(child)

    def snapshot(self):
        with self.guard:
            self.queue_revision += 1
            items = list(self.active.values())
            active = [{"task_id": i.task_id, "video_id": i.video_id, "account_id": i.job.task.account_id,
                       "stage": i.stage, "mode": i.mode, "run_id": i.run_id} for i in items]
            for task, saved, _ in self.store.session_jobs(self.session_id, ("queued",)):
                if task.task_id not in self.active:
                    active.append({"task_id": task.task_id, "video_id": task.video_id, "account_id": task.account_id,
                                   "stage": saved["stage"], "mode": saved["mode"], "run_id": saved["run_id"]})
            def shared(stage):
                selected = [i for i in items if i.stage == stage]
                return {"running_task_id": next((i.task_id for i in selected if i.running), None),
                        "queued_count": sum(i["stage"] == stage and not any(j.task_id == i["task_id"] and j.running for j in selected) for i in active)}
            uploads = []
            for account_id, lane in self.upload_lanes.items():
                selected = list(lane.items)
                current = next((i for i in selected if i.running), None)
                waiting = next((i for i in selected if i.wait_reason), None)
                uploads.append({"account_id": account_id, "running_task_id": current.task_id if current else None,
                    "running_action": current.running_action if current else None,
                    "queued_count": sum(not i.running for i in selected), "wait_reason": waiting.wait_reason if waiting else "",
                    "remaining_seconds": max(0, waiting.deadline-time.monotonic()) if waiting and waiting.deadline else None})
            dy = list(self.douyin_lane.items)
            ac = list(self.acfun_lane.items)
            yt = list(self.youtube_lane.items)
            xhs = list(self.xiaohongshu_lane.items)
            return {"queue_revision": self.queue_revision, "active": active, "download": shared("download"), "validate": shared("validate"), "prepare": shared("prepare"), "uploads": uploads,
                    "xiaohongshu": {"running_task_id": next((i.task_id for i in xhs if i.running), None), "queued_count": sum(not i.running for i in xhs), "wait_reason": next((i.wait_reason for i in xhs if i.wait_reason), "")},
                    "douyin": {"running_task_id": next((i.task_id for i in dy if i.running), None), "queued_count": sum(not i.running for i in dy), "wait_reason": next((i.wait_reason for i in dy if i.wait_reason), "")},
                    "acfun": {"running_task_id": next((i.task_id for i in ac if i.running), None), "queued_count": sum(not i.running for i in ac), "wait_reason": next((i.wait_reason for i in ac if i.wait_reason), "")},
                    "social": {platform: {"running_task_id": next((i.task_id for i in lane.items if i.running), None), "queued_count": sum(not i.running for i in lane.items), "wait_reason": next((i.wait_reason for i in lane.items if i.wait_reason), "")} for platform, lane in self.social_lanes.items()},
                    "youtube": {"running_task_id": next((i.task_id for i in yt if i.running), None), "queued_count": sum(not i.running for i in yt), "wait_reason": next((i.wait_reason for i in yt if i.wait_reason), "")}}

    def prepare_shutdown(self):
        with self.guard:
            self.closing = True
            for root in self.active.values():
                for child in root.children.values():
                    p = publications.for_platform(self.store, child.task_id, child.platform)
                    if p["status"] not in publications.INFLIGHT: child.cancel.set()
            for lane in self.all_lanes(): lane.wake()
        for task, _, inflight in self.store.session_jobs(self.session_id):
            with self.guard:
                root = self.active.get(task.task_id)
                cancellable = not inflight or bool(root and root.children)
            if cancellable:
                try:
                    self.cancel(task.task_id, stop_upload=False)
                except AppError:
                    pass
        self.signal.set()
        return self.shutdown_status()

    def shutdown_status(self):
        with self.guard:
            jobs = self.store.session_jobs(self.session_id)
            pending = [task.task_id for task, _, _ in jobs]
            inflight = [task.task_id for task, _, uploading in jobs if uploading]
            stages = sorted({item.running_action or item.stage for item in self.active.values()
                             if item.task_id not in inflight})
            return {"closing": self.closing, "ready": self.closing and not pending and not self.active,
                    "pending_task_ids": pending, "inflight_task_ids": inflight, "stages": stages}

    def close(self):
        self.prepare_shutdown()
        while not self.shutdown_status()["ready"]:
            self.signal.set()
            time.sleep(.05)
        self.closed.set()
        self.signal.set()
        self.dispatcher.join()
        for stage, queue_ in self.queues.items():
            for _ in range(5 if stage == "prepare" else 1): queue_.put(None)
        for thread in self.threads:
            thread.join()
        for lane in self.all_lanes():
            with lane.condition:
                lane.stopped = True
                lane.condition.notify_all()
            lane.thread.join()
