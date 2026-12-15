"""Run with the desktop virtual environment; outputs an onedir worker."""
import json
import os
from pathlib import Path
import subprocess
import sys
from sysconfig import get_path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))


def windows_branding_options():
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable,
        VarFileInfo, VarStruct, VSVersionInfo,
    )

    version = json.loads((root / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))["version"]
    numeric_version = (*map(int, version.split("-", 1)[0].split("+", 1)[0].split(".")), 0)
    info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=numeric_version, prodvers=numeric_version,
                          flags=0x2 if "-" in version else 0),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "StarDazz"),
                StringStruct("FileDescription", "screator"),
                StringStruct("FileVersion", version),
                StringStruct("InternalName", "screator-worker"),
                StringStruct("OriginalFilename", "screator-worker.exe"),
                StringStruct("ProductName", "screator"),
                StringStruct("ProductVersion", version),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )
    version_file = root / "build/worker-version-info.txt"
    version_file.parent.mkdir(parents=True, exist_ok=True)
    version_file.write_text(str(info), encoding="utf-8")
    return ["--version-file", str(version_file), "--icon", str(root / "desktop/src-tauri/icons/icon.ico")]


command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console",
           "--name", "screator-worker", "--paths", str(root),
           "--distpath", str(root / "packaging/staging"), "--workpath", str(root / "build/worker"),
           "--specpath", str(root / "build"), "--collect-all", "gallery_dl", "--collect-all", "yt_dlp", "--collect-all", "yt_dlp_ejs",
           "--collect-all", "keyring", "--collect-all", "qrcode", "--collect-all", "playwright", "--collect-all", "screator.translation"]
if sys.platform == "win32":
    command.extend(windows_branding_options())
license_url = os.environ.get("SCREATOR_LICENSE_URL", "").strip()
license_key = os.environ.get("SCREATOR_LICENSE_PUBLIC_KEY", "").strip()
if license_url or license_key:
    from screator.license import license_config
    license_config(license_url, license_key)
    if not license_url.startswith("https://"):
        raise ValueError("Packaged licensing requires HTTPS")
license_build = root / "build/worker-config"
license_build.mkdir(parents=True, exist_ok=True)
(license_build / "_screator_license_build.py").write_text(
    f"URL = {license_url!r}\nPUBLIC_KEY = {license_key!r}\n", encoding="utf-8"
)
command.extend(["--paths", str(license_build)])
# The Codex Python runtime loads this PEM beside ssl.py when creating a TLS context.
rejected_cas = Path(get_path("stdlib")) / "codex-rejected-cas.pem"
if rejected_cas.is_file():
    command.extend(["--add-data", f"{rejected_cas}:."])
command.append(str(root / "packaging/worker_entry.py"))
subprocess.run(command, cwd=root, check=True)
print("Worker built at", root / "packaging/staging/screator-worker")
