from __future__ import annotations

import json
import re
import sys
import time
from screator import events
from . import prompts
from .config import DEFAULT_MODEL
from .http import request_json
from .types import TranslationError

_MAX_OUTPUT_TOKENS = 3072
_TIMESTAMP = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])")


def _messages(instruction, source):
    return [{"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(source, ensure_ascii=False)}]


def _fit_description(body, messages, budget):
    # Use the UTF-8 byte count as the conservative token budget, reserving space for the template and output.
    while len(json.dumps(messages(body), ensure_ascii=False).encode("utf-8")) > budget:
        if not body:
            raise TranslationError("INPUT_INVALID", "标题超出模型上下文预算。")
        body = body[:max(0, len(body) - max(32, len(body) // 8))].rstrip()
    return body


def _chat(address, config, messages, schema, timeout):
    options = {"temperature": .2, "num_ctx": config["local_llm_num_ctx"], "num_predict": _MAX_OUTPUT_TOKENS}
    if config.get("local_llm_backend") == "cpu":
        options["num_gpu"] = 0
    response = request_json(address, "/api/chat", {
        "model": config["local_llm_model"], "messages": messages,
        "stream": False, "think": False, "format": schema, "keep_alive": "60s",
        "options": options,
    }, timeout=timeout)
    message = response.get("message", {})
    if (response.get("done") is not True or response.get("done_reason") == "length"
            or message.get("tool_calls") or response.get("eval_count", 0) >= _MAX_OUTPUT_TOKENS):
        raise TranslationError("OUTPUT_INVALID", "模型输出未完整结束。", retryable=True)
    try:
        result = json.loads(message["content"])
    except (ValueError, KeyError, TypeError):
        raise TranslationError("OUTPUT_INVALID", "模型未返回规定的翻译格式。", retryable=True) from None
    if (not isinstance(result, dict) or set(result) != set(schema["required"])
            or any(not isinstance(v, str) for v in result.values())):
        raise TranslationError("OUTPUT_INVALID", "模型翻译字段无效。", retryable=True)
    return result


def _check_text(supplied, translated):
    if (supplied.strip() and not translated.strip()) or any(marker in translated for marker in ("<think>", "</think>", "<|im_start|>", "```")):
        raise TranslationError("OUTPUT_INVALID", "模型返回了空译文或非翻译内容。", retryable=True)
    urls = [url.rstrip(".,;:!?)]}") for url in re.findall(r'https?://[^\s<>"，。]+', supplied)]
    if any(url not in translated for url in urls):
        raise TranslationError("OUTPUT_INVALID", "模型输出未保留原文链接。", retryable=True)


def _hy_mt3(address, config, source, title_limit, budget):
    deadline = time.monotonic() + config["local_llm_timeout_seconds"]
    result = {"title": "", "description": ""}
    body = source["description"]
    for key, label in (("title", "标题"), ("description", "简介")):
        supplied = source[key]
        if not supplied.strip():
            continue
        instruction = f"正在翻译视频{label}。\n" + prompts.HY_MT3_SYSTEM
        if key == "title" and title_limit:
            instruction += f"\n译文标题最多 {title_limit} 字，请提炼措辞并保留数字、型号和专名。"

        def messages(text):
            return _messages(instruction, {"text": text})

        if key == "description":
            body = supplied = _fit_description(supplied, messages, budget)
        elif len(json.dumps(messages(supplied), ensure_ascii=False).encode("utf-8")) > budget:
            raise TranslationError("INPUT_INVALID", "标题超出模型上下文预算。")
        events.check_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TranslationError("TIMEOUT", "翻译预算已耗尽。")
        translated = _chat(address, config, messages(supplied), prompts.HY_MT3_SCHEMA, remaining)["translation"]
        _check_text(supplied, translated)
        if set(_TIMESTAMP.findall(supplied)) - set(_TIMESTAMP.findall(translated)):
            raise TranslationError("OUTPUT_INVALID", "模型输出未保留原文时间戳。", retryable=True)
        result[key] = translated
    return result, body


def translate(payload):
    from .runtime import local_session, model_status
    config, source = payload["config"], payload["source"]
    with local_session(config, payload["root"]) as address:
        status = model_status(address, config["local_llm_model"])
        if status["state"] != "ready":
            raise TranslationError(status["code"], status["message"])
        expected = payload.get("expected_digest")
        if expected and status["digest"] != expected:
            raise TranslationError("MODEL_DIGEST_MISMATCH", "模型版本与任务快照不一致，请恢复原模型或使用当前配置重试。")
        budget = config["local_llm_num_ctx"] - _MAX_OUTPUT_TOKENS - 1024
        limit = payload.get("title_limit")
        if config["local_llm_model"] == DEFAULT_MODEL:
            result, body = _hy_mt3(address, config, source, limit, budget)
            prompt_version = prompts.HY_MT3_VERSION
        else:
            instruction = prompts.SYSTEM + (f"\n译文标题最多 {limit} 字，请在翻译时提炼，不要截断数字、型号或专名。" if limit else "")

            def messages(text):
                return _messages(instruction, {**source, "description": text})

            body = _fit_description(source["description"], messages, budget)
            result = _chat(address, config, messages(body), prompts.SCHEMA, config["local_llm_timeout_seconds"])
            _check_text(source["title"], result["title"])
            _check_text(body, result["description"])
            prompt_version = prompts.VERSION
        inference_device = None
        try:
            running = request_json(address, "/api/ps").get("models", [])
            loaded = next((item for item in running if item.get("name") == config["local_llm_model"]
                           or item.get("model") == config["local_llm_model"]
                           or str(item.get("digest", "")).removeprefix("sha256:") == status["digest"]), None)
            if loaded is not None and isinstance(loaded.get("size_vram"), int):
                inference_device = ("Apple GPU (Metal)" if sys.platform == "darwin" else "GPU") if loaded["size_vram"] > 0 else "CPU"
                if (loaded["size_vram"] > 0 and isinstance(loaded.get("size"), int)
                        and loaded["size"] > loaded["size_vram"]):
                    inference_device += " + CPU"
        except TranslationError:
            pass
        return {**result, "provider": "local_llm", "model_digest": status["digest"],
                "runtime_version": status["runtime_version"], "prompt_version": prompt_version,
                "input_truncated": body != source["description"], "inference_device": inference_device}
