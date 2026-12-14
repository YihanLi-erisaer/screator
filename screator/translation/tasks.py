from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from screator import events, publications, translate
from .config import snapshot
from .service import translate as translate_group, source_hash
from .types import TranslationError


def sync_files(task, folder):
    for name, content in (("title.txt", task.title_zh), ("desc.txt", task.desc_zh)):
        target = Path(folder) / name
        temporary = target.with_suffix(".tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(target)


def prepare(settings, store, task, meta, folder, *, force=False):
    record = store.translation(task.task_id) or {}
    has_acfun = publications.for_platform(store, task.task_id, "acfun") is not None
    if not force and (record.get("state") in ("complete", "edited", "legacy_preserved", "skipped") or task.title_zh):
        if not record.get("state"):
            record.update(state="legacy_preserved", provider="unknown", user_edited=False)
            store.save_translation(task, record)
        sync_files(task, folder)
        return
    config = snapshot(settings) if force else record.get("config_snapshot") or snapshot(settings)
    # Preserve the policy before I/O, including for failures and CLI tasks.
    if not force:
        record["config_snapshot"] = config
        store.save_translation(task, record)
    has_xiaohongshu = publications.for_platform(store, task.task_id, "xiaohongshu") is not None
    description_limit = min(settings.desc_limit, 1000) if has_acfun or has_xiaohongshu else settings.desc_limit
    reserve = 32 + len(meta.uploader)

    def update_status(status):
        if task.status != status:
            task.status = store.update(task.task_id, status=status).status

    try:
        result = translate_group(settings, meta.title, meta.description, meta.language,
                                 settings.title_limit, max(200, description_limit-reserve),
                                 config=config, on_status=update_status)
        acfun_result = (translate_group(settings, meta.title, "", meta.language, 50, 200,
                                       config=config, on_status=update_status)
                        if has_acfun else None)
    except TranslationError as exc:
        store.translation_attempt(task.task_id, getattr(exc, "attempts", [{"code": exc.code}]))
        raise
    events.check_cancelled()
    new_record = {**asdict(result), "state": "skipped" if result.skipped_reason else "complete",
                  "config_snapshot": {**config, **({"model_digest": result.model_digest} if result.model_digest else {})},
                  "source_hash": source_hash(meta.title, meta.description, meta.language),
                  "postprocess_version": 1, "user_edited": False, "revision": record.get("revision", 0) + 1}
    if acfun_result:
        new_record["acfun_title"] = acfun_result.title
        new_record["acfun_title_provider"] = acfun_result.provider
        new_record["acfun_title_attempts"] = acfun_result.attempts
    title_before, desc_before = task.title_zh, task.desc_zh
    task.title_zh = result.title
    task.desc_zh = translate.build_description(result.description, meta.uploader, description_limit)
    try:
        store.save_translation(task, new_record)
    except Exception:
        task.title_zh, task.desc_zh = title_before, desc_before
        raise
    store.translation_attempt(task.task_id, result.attempts)
    sync_files(task, folder)
