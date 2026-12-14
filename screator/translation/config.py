from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from screator.exceptions import AppError

DEFAULT_MODEL = "hy-mt3:1.8b-q8_0"
LEGACY_MODELS = ("qwen3.5:4b", "qwen3:8b")

DEFAULTS = {
    "translation_primary": "local_llm",
    "translation_fallback_enabled": True,
    "local_llm_mode": "managed",
    "local_llm_base_url": "http://127.0.0.1:11435",
    "local_llm_model": DEFAULT_MODEL,
    "local_llm_backend": "auto",
    "local_llm_num_ctx": 8192,
    # Preserve the existing bounded timeout until Qwen3.5 is measured locally.
    "local_llm_timeout_seconds": 300,
    "translation_total_timeout_seconds": 420,
}


def validate(values):
    result = {**DEFAULTS, **{k: v for k, v in values.items() if k in DEFAULTS}}
    if result["translation_primary"] not in ("local_llm", "deepl"):
        raise AppError("请选择本地大模型或 DeepL。")
    if type(result["translation_fallback_enabled"]) is not bool:
        raise AppError("自动切换必须是开关值。")
    if result["local_llm_mode"] not in ("managed", "external"):
        raise AppError("本地运行模式无效。")
    if result["local_llm_backend"] not in ("auto", "vulkan", "cpu"):
        raise AppError("请选择自动、Vulkan 或 CPU 推理。")
    if result["local_llm_mode"] == "external" and result["local_llm_backend"] == "vulkan":
        raise AppError("外部模式请在 Ollama 服务中启用 Vulkan，应用内选择自动推理。")
    if result["local_llm_model"] not in (DEFAULT_MODEL, *LEGACY_MODELS):
        raise AppError("当前支持的模型为 Hy-MT3-1.8B Q8，历史任务可继续使用原 Qwen 模型。")
    for name, low, high in (("local_llm_num_ctx", 8192, 32768),
                            ("local_llm_timeout_seconds", 15, 600),
                            ("translation_total_timeout_seconds", 30, 1200)):
        if type(result[name]) is not int or not low <= result[name] <= high:
            raise AppError(f"{name} 必须在 {low}～{high} 之间。")
    if result["translation_total_timeout_seconds"] <= result["local_llm_timeout_seconds"]:
        raise AppError("翻译总限时必须大于本地翻译限时。")
    address = result["local_llm_base_url"]
    try:
        parsed = urlsplit(address)
        if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "::1")
                or not parsed.port or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise AppError("本地模型地址必须为带端口的回环 HTTP 地址，例如 http://127.0.0.1:11434。") from None
    result["local_llm_base_url"] = address.rstrip("/")
    if result["local_llm_mode"] == "managed" and address.rstrip("/") != DEFAULTS["local_llm_base_url"]:
        raise AppError("应用管理模式使用固定地址 http://127.0.0.1:11435。")
    return result


def from_env():
    values = {}
    for key, default in DEFAULTS.items():
        raw = os.getenv(key.upper())
        if raw is None or not raw.strip():
            continue
        raw = raw.strip()
        if type(default) is bool:
            if raw.lower() not in ("true", "false", "1", "0"):
                raise AppError(f"{key.upper()} 必须为 true 或 false。")
            values[key] = raw.lower() in ("true", "1")
        elif type(default) is int:
            try:
                values[key] = int(raw)
            except ValueError:
                raise AppError(f"{key.upper()} 必须为整数。") from None
        else:
            values[key] = raw
    if values.get("local_llm_mode") == "external" and "local_llm_base_url" not in values:
        values["local_llm_base_url"] = "http://127.0.0.1:11434"
    return validate(values)


def snapshot(settings):
    return validate({key: getattr(settings, key, default) for key, default in DEFAULTS.items()})


def legacy_snapshot(value):
    result = dict(value)
    if "translation_primary" not in result:
        result.update(translation_primary="deepl", translation_fallback_enabled=False)
    return {**DEFAULTS, **result}


def component_root(settings=None):
    explicit = getattr(settings, "translation_root", None)
    if explicit:
        return Path(explicit)
    from screator.paths import AppPaths
    return AppPaths.default().root / "translation"
