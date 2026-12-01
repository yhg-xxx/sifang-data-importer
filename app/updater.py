"""自动更新核心逻辑 - GitHub Releases 整包替换。

设计约束（与发版/更新方案一致）：
- 仅依赖标准库（urllib + hashlib + subprocess），不引入 requests
- onefile 打包：运行中的 exe 不能自覆盖，由 PowerShell 接力脚本在主进程
  退出后完成「旧 exe 改名 .bak → 新 exe 归位 → 拉起新版 → 失败回滚」
- 接力脚本只操作 exe 本身，local.db / backgrounds/ 等用户数据零接触
- 网络失败由调用方（UI 层）静默处理，本模块只抛带中文信息的异常
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from app.version import __version__

# ── GitHub 仓库坐标（公开仓库，匿名访问 Releases） ──
GITHUB_OWNER = "yhg-xxx"
GITHUB_REPO = "sifang-data-importer"
RELEASES_LATEST_REDIRECT = (
    f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
)
RELEASES_PAGE = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

_USER_AGENT = f"sifang-importer/{__version__}"
_CHECK_TIMEOUT = 8          # 检查更新接口超时（秒），超时即放弃，不打扰用户
_DOWNLOAD_TIMEOUT = 30      # 单次 socket 读超时（秒）
_CHUNK = 64 * 1024          # 下载分块
_STAGING_DIR_NAME = "sifang-update"
_RELAY_SCRIPT_NAME = "relay_update.ps1"
_BACKUP_SUFFIX = ".bak"
_WAIT_EXIT_SECONDS = 60      # 接力脚本等待主进程退出的最长时间
_HEALTH_TIMEOUT_SECONDS = 45  # 等待新版写入启动标记的最长时间，超时判定失败并回滚

# PyInstaller onefile 私有环境变量。运行中的 onefile 程序会把这些变量传给
# 它启动的所有子进程（PowerShell 再传给 Start-Process 拉起的新 exe）。
# PyInstaller 6.10+ 的 bootloader 只要发现继承来的 _PYI_ARCHIVE_FILE 与自身
# 路径相同，就把自己当成旧程序的 worker 子进程：跳过解压，直接去继承来的
# _PYI_APPLICATION_HOME_DIR（旧 _MEI 目录）加载 python DLL。旧进程退出时该
# 目录已被删除，于是新版本启动即报：
#   Failed to load Python DLL '...\_MEIxxxxx\python313.dll'
#   LoadLibrary: 找不到指定的模块
# 所以启动接力脚本前必须剥离这些变量，并按官方文档设置
# PYINSTALLER_RESET_ENVIRONMENT=1，让新进程按顶层进程重新解压。
_PYI_PRIVATE_ENV_VARS = (
    "_PYI_APPLICATION_HOME_DIR",
    "_PYI_ARCHIVE_FILE",
    "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_SPLASH_IPC",
    "_MEIPASS",
    "_MEIPASS2",
)
_PYI_RESET_ENV_VAR = "PYINSTALLER_RESET_ENVIRONMENT"


class UpdateError(RuntimeError):
    """更新流程各阶段的统一异常类型，消息可直接展示给用户。"""


# ═══════════════════════════════════════════════════
# 版本号
# ═══════════════════════════════════════════════════

def parse_version(text: str) -> tuple:
    """把 'v1.2.3' / '1.2.3' 解析为可比较的整数元组 (1, 2, 3)。

    非数字片段按 0 处理，位数不足补 0；无法解析时抛 UpdateError。
    """
    text = (text or "").strip().lstrip("vV")
    parts = text.split(".")
    if not parts:
        raise UpdateError(f"无法解析版本号：{text!r}")
    nums = []
    for p in parts[:3]:
        m = re.match(r"\d+", p)
        nums.append(int(m.group()) if m else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def is_newer(remote_version: str, local_version: str = __version__) -> bool:
    """远端版本严格大于本地版本才返回 True。"""
    return parse_version(remote_version) > parse_version(local_version)


# ═══════════════════════════════════════════════════
# 环境守卫
# ═══════════════════════════════════════════════════

def is_frozen() -> bool:
    """是否为 PyInstaller 打包环境（开发态不允许实际替换）。"""
    return bool(getattr(sys, "frozen", False))


def in_protected_dir() -> bool:
    """检测 exe 是否位于 Program Files 等普通用户无写权限的目录。"""
    if not is_frozen():
        return False
    exe_low = os.path.normcase(sys.executable)
    roots = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
    ]
    return any(
        exe_low.startswith(os.path.normcase(r) + os.sep)
        for r in roots if r
    )


def ensure_update_allowed() -> None:
    """应用更新前的环境校验，不满足条件直接抛 UpdateError。"""
    if not is_frozen():
        raise UpdateError("开发环境下不支持自动更新，请在打包后的 exe 中操作。")
    if sys.platform != "win32":
        raise UpdateError("自动更新仅支持 Windows 系统。")
    if in_protected_dir():
        raise UpdateError(
            "程序位于 Program Files 等受保护目录，没有写入权限无法自动更新。\n"
            "请把整个程序文件夹移动到桌面或 D 盘自建目录后再试。"
        )


# ═══════════════════════════════════════════════════
# 暂存目录
# ═══════════════════════════════════════════════════

def staging_dir() -> str:
    """返回更新暂存目录（%TEMP%\\sifang-update），不负责创建。"""
    return os.path.join(tempfile.gettempdir(), _STAGING_DIR_NAME)


def cleanup_staging() -> None:
    """启动时清理上次更新遗留的暂存文件，静默失败。"""
    path = staging_dir()
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


# ═══════════════════════════════════════════════════
# 启动成功确认（供接力脚本判定"新版真的起来了"）
# ═══════════════════════════════════════════════════

def launch_flag_path() -> str:
    """启动成功标记文件路径。

    放在 %TEMP% 根目录而不是暂存目录内：接力脚本结束时会整体删除暂存目录，
    标记必须独立存在，供脚本判断新版本是否完成启动。
    """
    return os.path.join(tempfile.gettempdir(), "sifang-update-ok.flag")


def mark_launch_success() -> None:
    """新进程启动后写标记，接力脚本据此确认更新成功。

    只有真正跑起来、执行到这里的进程才会写，因此可区分
    「启动成功」与「弹出 DLL 加载错误框但进程仍存活」两种情况。
    """
    with open(launch_flag_path(), "w", encoding="utf-8") as f:
        f.write(f"{__version__} {os.getpid()}")


def cleanup_stale_backup() -> None:
    """清理上一次更新遗留的 <exe>.bak。

    能执行到这里说明当前 exe 已经正常启动，旧的备份已无保留价值。
    删除失败（文件被占用等）静默忽略。
    """
    if not is_frozen():
        return
    bak = sys.executable + _BACKUP_SUFFIX
    if os.path.isfile(bak):
        try:
            os.remove(bak)
        except OSError:
            pass


def _prepare_staging() -> str:
    """每次下载前清空并重建暂存目录。"""
    path = staging_dir()
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


# ═══════════════════════════════════════════════════
# 网络：检查更新 + 下载
# ═══════════════════════════════════════════════════

def _http_request(url: str, timeout: int):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _resolve_latest_tag() -> str:
    """通过 releases/latest 的网页重定向拿到最新 tag，不走 API。

    为什么不查 api.github.com：匿名请求限额只有 60 次/小时/IP。办公网内多台
    机器共用一个出口 IP 时很容易被 403 限流，更新功能会整体失效。网页重定向
    属于普通网页流量，不受该限额影响。
    """
    try:
        with _http_request(RELEASES_LATEST_REDIRECT, _CHECK_TIMEOUT) as resp:
            final_url = resp.geturl()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("仓库尚未发布任何正式版本。") from e
        raise UpdateError(f"访问 GitHub 发布页失败（HTTP {e.code}），请稍后再试。") from e
    except urllib.error.URLError as e:
        raise UpdateError(f"无法连接 GitHub 检查更新：{e.reason}") from e
    except OSError as e:
        raise UpdateError(f"检查更新时网络异常：{e}") from e

    match = re.search(r"/releases/tag/([^/?#]+)/?$", final_url)
    if not match:
        raise UpdateError(f"无法从 GitHub 返回地址中解析版本号：{final_url}")
    return urllib.parse.unquote(match.group(1))


def _release_asset_url(tag: str, filename: str) -> str:
    return (f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
            f"/releases/download/{tag}/{filename}")


def _fetch_release_notes(tag: str) -> str:
    """读取 Release 附带的 manifest.json 更新说明，失败返回空串。

    属于可选增强：没有 manifest.json 的版本照样能更新，只是不展示更新内容。
    """
    try:
        with _http_request(_release_asset_url(tag, "manifest.json"),
                           _CHECK_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        notes = data.get("notes")
        if isinstance(notes, list):
            return "\n".join(str(n).strip() for n in notes if str(n).strip())
        return (notes or "").strip()
    except Exception:
        return ""


def check_latest_release() -> dict:
    """查询最新 Release（不依赖 GitHub API，避免匿名限流）。

    资产名由发版流水线固定生成，因此下载地址可以直接拼出来：
        sifang-importer-<version>.exe / .exe.sha256 / manifest.json

    返回:
        {"version": "1.2.3", "tag_name": "v1.2.3", "notes": str,
         "html_url": str, "exe_url": str, "sha256_url": str, "size": 0}
    """
    tag = _resolve_latest_tag()
    version = tag.lstrip("vV")
    if not version:
        raise UpdateError(f"Release 标签格式异常：{tag}")

    exe_url = _release_asset_url(tag, f"sifang-importer-{version}.exe")

    return {
        "version": version,
        "tag_name": tag,
        "notes": _fetch_release_notes(tag),
        "html_url": f"{RELEASES_PAGE}/tag/{tag}",
        "exe_url": exe_url,
        "sha256_url": exe_url + ".sha256",
        "size": 0,
    }


def download_file(url: str, dest: str, progress_cb=None) -> None:
    """流式下载到 dest，progress_cb(done_bytes, total_bytes) 可选。

    下载失败不留半成品：异常时删除目标文件。
    """
    try:
        with _http_request(url, _DOWNLOAD_TIMEOUT) as resp:
            total = int(resp.headers.get("Content-Length", 0))
            done = 0
            with open(dest, "wb") as f:
                while True:
                    chunk = resp.read(_CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress_cb is not None:
                        progress_cb(done, total)
    except (urllib.error.URLError, OSError) as e:
        if os.path.exists(dest):
            try:
                os.remove(dest)
            except OSError:
                pass
        raise UpdateError(f"下载失败：{e}") from e


def _extract_sha256(text: str) -> str:
    """从旁车校验文件内容中提取 64 位十六进制 hash。"""
    m = re.search(r"[0-9a-fA-F]{64}", text or "")
    if not m:
        raise UpdateError("校验文件内容格式不正确，无法提取 SHA256。")
    return m.group().lower()


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_download(exe_path: str, sha256_url: str) -> None:
    """下载旁车 .sha256 并校验本地 exe，不一致即删文件并抛异常。"""
    if not sha256_url:
        raise UpdateError("Release 中缺少 .sha256 校验文件，为安全起见中止更新。")

    sidecar = exe_path + ".sha256"
    try:
        download_file(sha256_url, sidecar)
        with open(sidecar, "r", encoding="utf-8", errors="ignore") as f:
            expected = _extract_sha256(f.read())
        actual = sha256_of(exe_path)
    finally:
        if os.path.exists(sidecar):
            try:
                os.remove(sidecar)
            except OSError:
                pass

    if actual != expected:
        if os.path.exists(exe_path):
            try:
                os.remove(exe_path)
            except OSError:
                pass
        raise UpdateError(
            "安装包完整性校验失败（SHA256 不一致），文件可能已损坏或被篡改，已中止更新。"
        )


def stage_update(release: dict, progress_cb=None, log_cb=None) -> str:
    """下载并校验新版本，返回暂存目录中的新 exe 绝对路径。"""
    def _log(msg):
        if log_cb is not None:
            log_cb(msg)

    stage = _prepare_staging()
    dest = os.path.join(stage, "sifang-importer-update.exe")

    _log(f"正在下载新版本 v{release['version']} …")
    download_file(release["exe_url"], dest, progress_cb)

    _log("正在校验安装包完整性 …")
    verify_download(dest, release["sha256_url"])
    return dest


# ═══════════════════════════════════════════════════
# PowerShell 接力替换
# ═══════════════════════════════════════════════════

def _relay_process_env() -> dict:
    """构造接力脚本的干净环境，避免新版本被误判为旧程序的 worker 子进程。

    见 _PYI_PRIVATE_ENV_VARS 注释：剥离 PyInstaller 私有变量，并显式设置
    PYINSTALLER_RESET_ENVIRONMENT=1（PyInstaller 官方用于「重启自身」的机制）。
    该环境会被 PowerShell 继承，再传给 Start-Process 拉起的新 exe。
    """
    env = {k: v for k, v in os.environ.items()
           if k not in _PYI_PRIVATE_ENV_VARS}
    env[_PYI_RESET_ENV_VAR] = "1"
    return env


def _ps_quote(path: str) -> str:
    """把路径包成 PowerShell 单引号字面量（内部单引号双写转义）。"""
    return "'" + path.replace("'", "''") + "'"


def _build_relay_script(
    new_exe: str,
    target_exe: str | None = None,
    target_pid: int | None = None,
    wait_exit_seconds: int = _WAIT_EXIT_SECONDS,
    health_timeout_seconds: int = _HEALTH_TIMEOUT_SECONDS,
) -> str:
    """生成接力脚本内容。

    流程：等主进程退出 → 旧 exe 改名 .bak → 新 exe 归位 → 启动新版
         → 等待新版写入启动标记：成功则删 .bak，失败则杀进程、还原旧版并重启

    用「启动标记」而不是「进程是否存活」判定成功：新版若弹出运行时错误框
    （如 Failed to load Python DLL），进程依然存活，只看存活会误判成功并删掉
    备份，程序就此彻底不可用。

    target_exe / target_pid 可显式传入，以便脱离打包环境做端到端测试。

    注意：脚本文件必须以 UTF-8 BOM 保存，否则 Windows PowerShell 5.1
    会按 ANSI 代码页解析，中文路径（四方信息源入库.exe）会乱码。
    """
    target_exe = target_exe or sys.executable
    exe_dir = os.path.dirname(target_exe)
    bak_path = target_exe + _BACKUP_SUFFIX
    pid = target_pid if target_pid is not None else os.getpid()
    flag_path = launch_flag_path()

    return f"""# 四方信息源入库 - 自动更新接力脚本（由程序自动生成，可删除）
$ErrorActionPreference = 'Stop'
$targetExe = {_ps_quote(target_exe)}
$exeDir    = {_ps_quote(exe_dir)}
$newExe    = {_ps_quote(new_exe)}
$bakPath   = {_ps_quote(bak_path)}
$targetPid = {pid}
$stagingDir = {_ps_quote(staging_dir())}
$flagPath   = {_ps_quote(flag_path)}

function Write-Step($msg) {{ Write-Output $msg }}

# 1. 等待主进程退出（最长 {wait_exit_seconds} 秒）
$deadline = (Get-Date).AddSeconds({wait_exit_seconds})
while ((Get-Process -Id $targetPid -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $deadline)) {{
    Start-Sleep -Milliseconds 300
}}
if (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) {{
    Write-Step '主进程未在限定时间内退出，更新中止。'
    exit 2
}}
Start-Sleep -Milliseconds 500

# 2. 清理历史备份，旧 exe 改名 .bak（Windows 允许重命名刚退出的 exe）
if (Test-Path -LiteralPath $bakPath) {{
    Remove-Item -LiteralPath $bakPath -Force -ErrorAction SilentlyContinue
}}
Rename-Item -LiteralPath $targetExe -NewName ([System.IO.Path]::GetFileName($bakPath))

$started = $null
try {{
    # 3. 新 exe 归位（保持原文件名，业务人员桌面快捷方式不受影响）
    Move-Item -LiteralPath $newExe -Destination $targetExe

    # 4. 拉起新版，工作目录设为程序目录。必须 -PassThru 才能拿到进程对象
    Remove-Item -LiteralPath $flagPath -Force -ErrorAction SilentlyContinue
    $started = Start-Process -FilePath $targetExe -WorkingDirectory $exeDir -PassThru
    Write-Step ('已启动新版本，PID=' + $started.Id + '，等待启动确认…')

    # 5. 等新版写出启动标记（最长 {health_timeout_seconds} 秒）
    $ok = $false
    $limit = (Get-Date).AddSeconds({health_timeout_seconds})
    while ((Get-Date) -lt $limit) {{
        if (Test-Path -LiteralPath $flagPath) {{ $ok = $true; break }}
        if (-not (Get-Process -Id $started.Id -ErrorAction SilentlyContinue)) {{
            Write-Step '新版本进程已退出，等待启动标记失败。'
            break
        }}
        Start-Sleep -Milliseconds 500
    }}

    if (-not $ok) {{ throw '新版本未能在限定时间内完成启动确认。' }}

    Write-Step '新版本启动确认成功，清理旧版本备份。'
    Remove-Item -LiteralPath $bakPath -Force -ErrorAction SilentlyContinue
}} catch {{
    # 6. 回滚：杀残留进程 → 删掉坏的新 exe（等待锁释放）→ .bak 改回原名并重启
    Write-Step ('更新失败，正在回滚：' + $_.Exception.Message)
    if ($started -ne $null) {{
        Stop-Process -Id $started.Id -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 800
    }}
    for ($i = 0; $i -lt 15; $i++) {{
        try {{
            if (Test-Path -LiteralPath $targetExe) {{
                Remove-Item -LiteralPath $targetExe -Force -ErrorAction Stop
            }}
            break
        }} catch {{
            Start-Sleep -Milliseconds 500
        }}
    }}
    if (Test-Path -LiteralPath $bakPath) {{
        Rename-Item -LiteralPath $bakPath -NewName ([System.IO.Path]::GetFileName($targetExe))
        Start-Process -FilePath $targetExe -WorkingDirectory $exeDir
        Write-Step '已恢复旧版本。'
    }} else {{
        Write-Step '备份文件缺失，无法自动恢复，请手动重新安装。'
    }}
}} finally {{
    # 脚本自身在暂存目录中；解析完成后文件不锁定，可整体清理
    Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
}}
"""


def launch_relay(new_exe: str) -> str:
    """写接力脚本并以隐藏窗口启动，返回脚本路径。

    调用方应在此函数返回后立即退出整个应用（QApplication.quit()），
    由接力脚本守候进程消失并完成替换。
    """
    ensure_update_allowed()
    if not os.path.isfile(new_exe):
        raise UpdateError(f"暂存的新安装包不存在：{new_exe}")

    script_path = os.path.join(staging_dir(), _RELAY_SCRIPT_NAME)
    # utf-8-sig：带 BOM，保证 Windows PowerShell 5.1 正确识别中文路径
    with open(script_path, "w", encoding="utf-8-sig") as f:
        f.write(_build_relay_script(new_exe))

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden",
            "-File", script_path,
        ],
        creationflags=creation_flags,
        close_fds=True,
        env=_relay_process_env(),
    )
    return script_path
