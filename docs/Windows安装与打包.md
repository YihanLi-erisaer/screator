# Windows 应用与安装包

适用于 Windows 10/11 x64。版本为 `v1.0.0alpha`。

## 安装和运行

- **安装版**：运行 `screator_1.0.0-alpha_x64-setup.exe`，按向导安装，随后从开始菜单的 StarDazz 文件夹启动。
- **免安装版**：完整解压 `screator_1.0.0-alpha_x64-portable.zip`，双击 `screator/screator.exe`。也可以直接运行构建输出 `dist/windows/screator/screator.exe`。必须保留相邻的 `worker` 和 `bin` 文件夹，不能只复制主 EXE。
- 已包含 Python 后台、FFmpeg、ffprobe、biliup 和 Node.js，无需安装开发工具。界面仍需要 Microsoft WebView2 Runtime；安装版会在缺失时联网安装，免安装版需要电脑已有此运行时。
- 本地翻译模型首次使用时在应用内安装，模型不包含在安装包里。DeepL 为可选项。抖音官方同步仍需要单独配置授权服务。
- 本次安装包未做代码签名。

## 用户数据

安装版与免安装版默认共用 `%LOCALAPPDATA%/StarDazz/screator/`，其中保存设置、任务和凭据；默认素材也存放在该目录。免安装指程序无需安装，数据不会跟随应用目录移动。不要同时运行开发版和发布版处理同一份数据。

可通过 Windows“已安装的应用”卸载安装版。卸载时会删除 `%LOCALAPPDATA%/StarDazz/screator/` 和旧版 `%LOCALAPPDATA%/StarDazz/yt2bili/` 中由 screator 管理的翻译模型及其安装记录，静默和被动卸载也会清理。卸载确认页的“删除应用数据”默认不勾选，此时运行时、运行时下载缓存、历史记录、设置和素材会保留。勾选后会再次确认，永久清理这两个数据目录。确认选择“否”会取消整个卸载。清理失败会停止卸载并保留程序以便重试，部分数据可能已被清理。

清理前须退出桌面应用及命令行任务。自定义素材目录、自定义数据目录、外部 Ollama 和系统凭据库不会删除。`/UPDATE` 模式保留模型和其他用户数据。安装版和免安装版共用标准数据目录，卸载时会清理其中共用的模型。没有配置自动更新，升级时先退出应用，再运行新的安装包并选择覆盖安装。

## 重复构建

需要 Windows x64、Node.js 22、Rust/MSVC、Visual Studio C++ 构建工具，以及安装了 `requirements-desktop-lock.txt` 的 Python 3.12 环境。仓库 `bin/` 中须有 `ffmpeg.exe`、`ffprobe.exe`、`biliup.exe`，前端先在 `desktop` 下运行 `npm ci`。

在仓库根目录：

```powershell
$env:SCREATOR_BUILD_PYTHON = 'C:\path\to\python.exe'
node desktop/scripts/package-windows.mjs
```

也可双击根目录 `打包Windows.cmd`。未设置解释器时优先使用 `.desktop-dev/package-python`，其次 `.desktop-venv`。构建会冻结后台、构建前端与 Tauri release、生成 NSIS 安装包、检查随包工具和原生通信，再压缩免安装版并计算 SHA-256。输出在 `dist/windows/`。

发布配置：`desktop/src-tauri/tauri.windows-release.conf.json`。安装包使用当前用户安装模式，支持简体中文、繁体中文、英文。构建首次运行可能需要联网获取 NSIS 等组件。Tauri 安装器说明：https://v2.tauri.app/distribute/windows-installer/

自动化检查覆盖本机启动与通信，不代表干净 Windows 虚拟机兼容性验证，也不代表真实账号上传或真实模型质量验收。

## 任务管理器中的名称和进程

主程序文件、窗口标题与产品名为 `screator`。自有后台文件保留 `screator-worker.exe`，其 Windows 文件描述和图标使用 `screator`。根目录 `启动桌面版.cmd` 直接启动打包版；开发服务单独通过 `启动开发版.cmd` 启动。

主程序启动 WebView2 和后台，后台再启动 FFmpeg、上传和应用管理的翻译工具。父子归属用于生命周期管理和应用内资源统计，并不能强制 Windows 任务管理器将所有不同的可执行文件合并成一个条目。外部独立启动的 Ollama 也不属于该应用进程树。

任务管理器的“进程”页可先按“名称”排序检查；其他列排序可能影响 WebView2 的父级分组。新版 Windows 11 仍会显示 WebView2 的子进程角色，且存在 Tauri/WebView2 被单独列组的上游问题。“详细信息”页会保留 `msedgewebview2.exe`、`ffmpeg.exe` 等真实文件名。参见 [微软说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/end-user-faq) 与 [WebView2 分组问题](https://github.com/MicrosoftEdge/WebView2Feedback/issues/5628)。
