from __future__ import annotations

import csv
import logging
import platform
import shutil
import sys
import tarfile
import zipfile
import io
import json
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from urllib.request import Request, urlopen

from screator.config import Settings
from screator.exceptions import AppError
from screator import events, process_manager

logger = logging.getLogger(__name__)

_GITHUB_LATEST = "https://api.github.com/repos/biliup/biliup/releases/latest"
_BV_RE = re.compile(r"\b(BV[0-9A-Za-z]+)\b")
_MEDIA_FINISHED = re.compile(r"(?:^|: )(?:Upload completed: |Skipping already uploaded file: )")
_CONFIRMED_BV = re.compile(r'(?:^|: )ResponseData \{ code: 0, [^\n]*"bvid": String\("(BV[0-9A-Za-z]+)"\)', re.M)
_ANSI_STYLE = re.compile(r"\x1b\[[0-9;]*m")
_CERT_FAIL = (
    "invalid peer certificate",
    "certificate: expired",
    "tls certificate",
)
_FALLBACK_LINES = ("tx", "bda2", "qn", "ws", "txa")


def find_biliup(settings: Settings) -> Path:
    if settings.biliup_bin:
        path = settings.biliup_bin
        if not path.is_absolute():
            path = settings.root / path
        if path.is_file():
            return path
        raise AppError(f"BILIUP_BIN 指向的文件不存在：{path}")

    for candidate in (
        settings.bin_dir / "biliup.exe",
        settings.bin_dir / "biliup",
    ):
        if candidate.is_file():
            return candidate

    for name in ("biliup.exe", "biliup"):
        found = shutil.which(name)
        if found:
            return Path(found)

    package_hint = ("biliupR-*-aarch64-macos.tar.xz，解压后把 biliup 放到 bin/ 目录。"
                    if sys.platform == "darwin" and platform.machine().lower() in {"arm64", "aarch64"}
                    else "biliupR-*-x86_64-windows.zip，解压后把 biliup.exe 放到 bin/ 目录。")
    raise AppError(
        "未找到 biliup 命令行工具。\n"
        "请运行：python -m screator setup\n"
        "或从 https://github.com/biliup/biliup/releases/latest 下载 "
        + package_hint
    )


def setup_biliup(settings: Settings) -> Path:
    settings.bin_dir.mkdir(parents=True, exist_ok=True)
    try:
        return find_biliup(settings)
    except AppError:
        pass

    logger.info("正在从 GitHub 下载最新 biliupR ...")
    asset_name, asset_url = _select_asset(_latest_release())
    logger.info("下载 %s", asset_name)
    data = _http_bytes(asset_url)
    exe_name = "biliup.exe" if sys.platform == "win32" else "biliup"
    dest = settings.bin_dir / exe_name
    _extract_biliup(data, asset_name, dest)
    dest.chmod(dest.stat().st_mode | 0o111)
    logger.info("已安装到 %s", dest)
    return dest


def login(settings: Settings) -> None:
    biliup = find_biliup(settings)
    settings.bili_cookies.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(biliup), "-u", str(settings.bili_cookies), "login"]
    logger.info("启动 B 站扫码登录：%s", " ".join(cmd))
    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise AppError("B 站登录失败。请确认已用 App 扫码并点击确认。")
    if not settings.bili_cookies.is_file():
        raise AppError(f"登录完成但未找到 Cookie 文件：{settings.bili_cookies}")


def renew(settings: Settings) -> None:
    biliup = find_biliup(settings)
    _require_cookies(settings)
    cmd = [str(biliup), "-u", str(settings.bili_cookies), "renew"]
    result = process_manager.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        logger.warning(
            "刷新 Cookie 失败，将继续使用现有登录态：%s",
            (result.stderr or result.stdout or "").strip(),
        )
    else:
        logger.info("已刷新 B 站登录态。")


def upload(
    settings: Settings,
    video: Path,
    cover: Path,
    title: str,
    description: str,
    source_url: str,
    on_started=None,
) -> str:
    biliup = find_biliup(settings)
    _require_cookies(settings)
    if not video.is_file():
        raise AppError(f"视频不存在：{video}")
    if not cover.is_file():
        raise AppError(f"封面不存在：{cover}")

    last_output = ""
    for line_name in _line_order(settings.bili_line):
        cmd = [
            str(biliup),
            "-u",
            str(settings.bili_cookies),
            "upload",
            str(video),
            "--submit",
            "web",
            "--line",
            line_name,
            "--copyright",
            "1",
            "--no-reprint",
            "0",
            "--extra-fields",
            json.dumps({"web_os": 3, "recreate": -1}, ensure_ascii=False),
            "--tid",
            str(settings.bili_tid),
            "--cover",
            str(cover),
            # Bind free-form values to their options so leading '-' characters
            # are not interpreted as biliup flags (e.g. description separators).
            f"--title={title}",
            f"--desc={description}",
            f"--tag={settings.bili_tags}",
        ]
        logger.info(
            "开始上传到 B 站（分区 tid=%s，线路 %s，Web投稿，创作声明：内容无需标注）",
            settings.bili_tid,
            line_name,
        )
        code, output = _run_logged(cmd, on_started=on_started, progress_total=video.stat().st_size)
        last_output = output
        if code == 0:
            bv = _parse_bv(output)
            if bv:
                logger.info("投稿已提交：%s", bv)
                return bv
            logger.info("投稿命令成功，但输出里没有解析到 BV 号。")
            return ""
        if _is_cert_failure(output) and not on_started:
            logger.warning("线路 %s TLS 校验失败，尝试下一条上传线路。", line_name)
            continue
        raise AppError(
            "B 站投稿失败。若提示未登录请运行 python -m screator login；"
            "若提示上传过快请等待数分钟后 retry。\n"
            f"{output.strip()[-2000:]}"
        )
    raise AppError(
        "B 站投稿失败：多条上传线路的 TLS 证书校验都未通过。"
        "可在 .env 设置 BILI_LINE=bda2 后再试。\n"
        f"{last_output.strip()[-2000:]}"
    )


def _line_order(preferred: str) -> list[str]:
    preferred = preferred.strip().lower()
    seen: list[str] = []
    for name in (preferred, *_FALLBACK_LINES):
        if name and name not in seen and name != "bldsa":
            seen.append(name)
    return seen


def _is_cert_failure(output: str) -> bool:
    text = output.lower()
    return any(token in text for token in _CERT_FAIL)


def _process_upload_bytes(pid: int) -> int | None:
    if sys.platform == "darwin":
        # macOS has no /proc I/O counters. Read this uploader's network bytes
        # instead; disk reads would miss video data already in the file cache.
        try:
            result = subprocess.run(
                ["/usr/bin/nettop", "-P", "-L", "1", "-n", "-x",
                 "-J", "bytes_out", "-p", str(pid)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1,
            )
            if result.returncode == 0:
                rows = csv.reader(io.StringIO(result.stdout))
                header = next(rows, [])
                column = header.index("bytes_out")
                for row in rows:
                    # nettop names rows as <process name>.<pid>. Match the PID
                    # too, so another process can never inflate this speed.
                    if len(row) > column and row[0].endswith(f".{pid}"):
                        return max(0, int(row[column]))
        except (OSError, subprocess.TimeoutExpired, ValueError, csv.Error):
            pass
        return None
    # Existing Windows/Linux fallback estimates throughput from file reads.
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessIoCounters.argtypes = (wintypes.HANDLE, ctypes.POINTER(IO_COUNTERS))
        kernel32.GetProcessIoCounters.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            counters = IO_COUNTERS()
            return counters.ReadTransferCount if kernel32.GetProcessIoCounters(handle, ctypes.byref(counters)) else None
        finally:
            kernel32.CloseHandle(handle)
    if sys.platform.startswith("linux"):
        try:
            for line in Path(f"/proc/{pid}/io").read_text(encoding="ascii").splitlines():
                if line.startswith("rchar:"):
                    return int(line.split(":", 1)[1])
        except (OSError, ValueError):
            return None
    return None


def _monitor_upload(pid: int, stop, report, total: int) -> None:
    previous = _process_upload_bytes(pid)
    previous_time = time.monotonic()
    samples = deque([(previous_time, 0)])
    uploaded = 0
    last_sample = None
    while not stop.wait(1):
        current = _process_upload_bytes(pid)
        now = time.monotonic()
        if stop.is_set():
            return
        if current is None or previous is None or current < previous:
            samples.clear()
        else:
            if not samples:
                samples.append((previous_time, uploaded))
            uploaded += current - previous
            samples.append((now, uploaded))
            while len(samples) > 1 and now - samples[0][0] > 4:
                samples.popleft()
        start_time, start_bytes = samples[0] if samples else (now, uploaded)
        speed = (uploaded - start_bytes) / (now - start_time) if uploaded > start_bytes and now > start_time else None
        # Process counters can include buffered reads or protocol overhead.
        # Leave completion to the uploader's own log or exit status.
        sample = (min(99, uploaded * 100 / total) if uploaded else None, speed)
        if sample != last_sample and (uploaded or last_sample is not None):
            report(percent=sample[0], speed=sample[1], estimated=True)
            last_sample = sample
        previous, previous_time = current, now


def _run_logged(cmd: list[str], on_started=None, progress_total=None) -> tuple[int, str]:
    events.check_cancelled()
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **process_manager.creation_options(),
    )
    chunks: list[str] = []
    stop = threading.Event()
    monitor = None
    report = events.capture_progress("uploading_media") if progress_total else None
    report_creating = events.capture_progress("creating") if report else None
    try:
        if on_started:
            on_started(process.pid)
        with process_manager.watch(process):
            if report:
                report()
                monitor = threading.Thread(target=_monitor_upload,
                                           args=(process.pid, stop, report, progress_total),
                                           name="upload-progress", daemon=True)
                monitor.start()
            assert process.stdout is not None
            for line in process.stdout:
                logger.info("%s", line.rstrip())
                chunks.append(line)
                if monitor and _MEDIA_FINISHED.search(_ANSI_STYLE.sub("", line)):
                    stop.set()
                    monitor.join()
                    monitor = None
                    report_creating(percent=100)
            code = process.wait()
        if code != 0:
            cancel = events.cancellation_event()
            if cancel and cancel.is_set():
                # A cancellation can kill biliup after the server reply reached stdout.
                receipt = _CONFIRMED_BV.search(_ANSI_STYLE.sub("", "".join(chunks))) if progress_total else None
                if receipt:
                    return 0, receipt.group(1)
                events.check_cancelled()
        elif monitor:
            stop.set()
            monitor.join()
            report(percent=100)
        return code, "".join(chunks)
    finally:
        stop.set()
        if monitor:
            monitor.join(2)
        # Do not release the UID lock while a failed log reader leaves biliup alive.
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdout:
            process.stdout.close()



def _require_cookies(settings: Settings) -> None:
    if not settings.bili_cookies.is_file():
        raise AppError(
            f"未找到 B 站 Cookie：{settings.bili_cookies}\n"
            "请先运行：python -m screator login"
        )


def _parse_bv(text: str) -> str:
    matches = _BV_RE.findall(text)
    return matches[-1] if matches else ""


def _latest_release() -> dict:
    raw = _http_bytes(_GITHUB_LATEST, accept="application/vnd.github+json")
    return json.loads(raw.decode("utf-8"))


def _select_asset(release: dict) -> tuple[str, str]:
    assets = release.get("assets") or []
    for needle in _asset_needles():
        for asset in assets:
            name = asset.get("name") or ""
            if needle in name:
                return name, asset["browser_download_url"]
    names = ", ".join(a.get("name", "") for a in assets)
    raise AppError(
        f"GitHub Release 里没有匹配当前系统的 biliupR 包。可用文件：{names}"
    )


def _asset_needles() -> list[str]:
    machine = platform.machine().lower()
    arm = machine in {"arm64", "aarch64"}
    if sys.platform == "win32":
        return ["x86_64-windows.zip"]
    if sys.platform == "darwin":
        return (
            ["aarch64-macos.tar.xz", "arm64-macos.tar.xz"]
            if arm
            else ["x86_64-macos.tar.xz"]
        )
    if arm:
        return ["aarch64-linux.tar.xz", "x86_64-linux.tar.xz"]
    return ["x86_64-linux.tar.xz"]


def _extract_biliup(data: bytes, asset_name: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    names = ("biliup.exe", "biliup")
    if asset_name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            member = _find_member(zf.namelist(), names)
            dest.write_bytes(zf.read(member))
        return
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        member_name = _find_member(tf.getnames(), names)
        extracted = tf.extractfile(member_name)
        if extracted is None:
            raise AppError("解压 biliup 失败。")
        dest.write_bytes(extracted.read())


def _find_member(names: list[str], wanted: tuple[str, ...]) -> str:
    for name in names:
        if Path(name).name in wanted and not name.endswith("/"):
            return name
    raise AppError(f"压缩包里没有找到 {wanted}。")


def _http_bytes(url: str, accept: str | None = None) -> bytes:
    headers = {"User-Agent": "screator"}
    if accept:
        headers["Accept"] = accept
    req = Request(url, headers=headers)
    try:
        with urlopen(req, timeout=120) as resp:
            return resp.read()
    except Exception as exc:
        raise AppError(f"下载失败 {url}：{exc}") from exc
