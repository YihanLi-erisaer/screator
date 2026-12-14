from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from screator.config import Settings
from screator.exceptions import AppError
from screator.translation.config import DEFAULTS, LEGACY_MODELS, validate as validate_translation, legacy_snapshot
from screator.media import VALIDATION_HWACCELS

DISPLAY_SETTINGS = {"theme", "ui_language"}


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
    if os.name != "nt":
        path.chmod(0o600)


class DesktopSettings:
    def __init__(self, paths, vault=None):
        self.paths = paths
        self.path = paths.root / "settings.json"
        if vault is None:
            import keyring
            vault = keyring
        self.vault = vault
        service = "StarDazz.yt2bili:" if paths.root.name == "yt2bili" else "StarDazz.screator:"
        self.vault_service = service + str(paths.root)
        self.translation_upgrade_notice = False
        self.values = dict(work_dir=str(paths.root / "work"), bili_tid=171, bili_tags="转载", acfun_channel_id=0,
                           youtube_category_id="22", youtube_privacy_status="private", youtube_made_for_kids=False,
                           youtube_max_height=0, youtube_audio_language="auto",
                           bili_line="tx", upload_gap_seconds=20, theme="system", ui_language="zh-CN",
                           hwaccel="auto", validation_cache=True, douyin_broker_url="", **DEFAULTS)
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                self.translation_upgrade_notice = "translation_primary" not in saved
                if isinstance(saved, dict):
                    saved.pop("acfun_experimental_enabled", None)
                if isinstance(saved, dict) and saved.get("local_llm_model") in LEGACY_MODELS:
                    saved["local_llm_model"] = DEFAULTS["local_llm_model"]
                self.values.update(self.validate(saved))
            except (ValueError, TypeError, AppError) as exc:
                raise AppError("设置文件无效，请从备份恢复 settings.json。") from exc

    def key(self):
        try:
            return self.vault.get_password(self.vault_service, "deepl") or ""
        except Exception as exc:
            raise AppError("无法读取系统凭据存储，请检查系统登录状态。") from exc

    def set_key(self, value):
        if not isinstance(value, str) or len(value) > 512:
            raise AppError("密钥格式无效。")
        try:
            if value.strip():
                self.vault.set_password(self.vault_service, "deepl", value.strip())
            elif self.key():
                self.vault.delete_password(self.vault_service, "deepl")
        except Exception as exc:
            raise AppError("系统凭据保存失败，未将密钥写入普通设置文件。") from exc

    def service_status(self):
        try:
            has_key, vault_error = bool(self.key()), ""
        except AppError as exc:
            has_key, vault_error = False, str(exc)
        from screator.translation.runtime import status
        local_ready = status(self.values, self.paths.root / "translation")["state"] == "ready"
        primary_ready = local_ready if self.values["translation_primary"] == "local_llm" else has_key
        ready = primary_ready or (self.values["translation_fallback_enabled"] and (local_ready or has_key))
        return {"has_deepl_key": has_key, "vault_error": vault_error,
                "translation_ready": bool(ready), "readiness_pending": False}

    def public(self, check_services=True):
        if type(check_services) is not bool:
            raise AppError("服务检测参数无效。")
        services = self.service_status() if check_services else {
            "has_deepl_key": False, "vault_error": "", "translation_ready": False, "readiness_pending": True}
        return {**self.values, **services,
                "local_llm_backends": ["auto", "vulkan", "cpu"] if sys.platform == "win32" else ["auto", "cpu"],
                "translation_upgrade_notice": self.translation_upgrade_notice,
                "data_dir": str(self.paths.root), "youtube_cookies": (self.paths.root / "secrets/youtube_cookies.txt").is_file(),
                "instagram_cookies": (self.paths.root / "secrets/instagram_cookies.txt").is_file()}

    def validate(self, incoming):
        if not isinstance(incoming, dict) or set(incoming) - set(self.values):
            raise AppError("包含不支持的设置项。")
        merged = {**self.values, **incoming}
        if not isinstance(merged["youtube_category_id"], str) or not re.fullmatch(r"[1-9][0-9]{0,4}", merged["youtube_category_id"]):
            raise AppError("YouTube 分类 ID 无效。")
        if merged["youtube_privacy_status"] not in ("private", "unlisted", "public") or type(merged["youtube_made_for_kids"]) is not bool:
            raise AppError("YouTube 可见性或儿童内容设置无效。")
        if not isinstance(merged["douyin_broker_url"], str):
            raise AppError("抖音服务地址格式无效。")
        if merged["douyin_broker_url"]:
            from urllib.parse import urlsplit
            url = urlsplit(merged["douyin_broker_url"])
            if url.scheme != "https" or not url.hostname or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment:
                raise AppError("抖音服务地址必须为 HTTPS 源地址，不能携带凭据、路径或查询参数。")
        merged.update(validate_translation(merged))
        for name, lo, hi in (("bili_tid", 1, 65535), ("acfun_channel_id", 0, 65535), ("upload_gap_seconds", 0, 600)):
            if type(merged[name]) is not int or not lo <= merged[name] <= hi:
                raise AppError(f"{name} 必须在 {lo}～{hi} 之间。")
        if type(merged["youtube_max_height"]) is not int or merged["youtube_max_height"] not in (0, 360, 480, 720, 1080, 1440, 2160):
            raise AppError("请选择支持的 YouTube 下载分辨率。")
        if merged["youtube_audio_language"] not in ("auto", "original", "zh", "en", "ja", "ko", "es", "fr", "de", "hi"):
            raise AppError("请选择支持的 YouTube 配音语言。")
        if merged["theme"] not in ("system", "dark", "light") or merged["hwaccel"] not in VALIDATION_HWACCELS:
            raise AppError("主题或校验模式无效。")
        if merged["ui_language"] not in ("zh-CN", "zh-HK", "en"):
            raise AppError("请选择支持的界面语言。")
        if merged["bili_line"] not in ("tx", "bda2", "qn", "ws", "txa"):
            raise AppError("请选择支持的上传线路。")
        if not isinstance(merged["bili_tags"], str) or not merged["bili_tags"].strip() or len(merged["bili_tags"]) > 200:
            raise AppError("请填写有效标签（不超过 200 字）。")
        if type(merged["validation_cache"]) is not bool:
            raise AppError("校验缓存必须为开关值。")
        if "work_dir" in incoming:
            if not isinstance(merged["work_dir"], str) or not Path(merged["work_dir"]).is_absolute():
                raise AppError("工作目录必须为绝对路径。")
            target = Path(merged["work_dir"]).resolve()
            if target == target.parent:
                raise AppError("请选择专用工作文件夹，不能使用磁盘根目录。")
            merged["work_dir"] = str(target)
        return merged

    def update(self, incoming):
        value = self.validate(incoming)
        if incoming.keys() - DISPLAY_SETTINGS:
            folder = Path(value["work_dir"])
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".screator-write-test"
            with open(probe, "xb") as handle:
                handle.write(b"ok")
            probe.unlink()
        atomic_json(self.path, value)
        self.values = value
        self.translation_upgrade_notice = False
        return self.public()

    def snapshot(self):
        return dict(self.values)

    def build(self, snapshot=None):
        value = legacy_snapshot(snapshot) if snapshot else self.values
        root = self.paths.root
        cookie = root / "secrets/youtube_cookies.txt"
        return Settings(root=root, deepl_auth_key="", deepl_key_provider=self.key,
                        bili_cookies=root / "secrets/bili_cookies.json", biliup_bin=None,
                        youtube_cookies=cookie if cookie.is_file() else None, youtube_cookies_from_browser=None,
                        bili_tid=value["bili_tid"], bili_tags=value["bili_tags"], bili_line=value["bili_line"],
                        youtube_max_height=value.get("youtube_max_height", 0),
                        youtube_audio_language=value.get("youtube_audio_language", "auto"),
                        upload_gap_seconds=value["upload_gap_seconds"], work_dir=Path(value["work_dir"]),
                        data_dir=root / "data", bin_dir=self.paths.resources / "bin",
                        translation_root=root / "translation", **validate_translation(value))
