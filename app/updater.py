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
import urllib.request

from app.version import __version__

# ── GitHub 仓库坐标（公开仓库，匿名访问 Releases） ──
GITHUB_OWNER = "yhg-xxx"
GITHUB_REPO = "sifang-data-importer"
API_LATEST = (
    f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
)
RELEASES_PAGE = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

_USER_AGENT = f"sifang-importer/{__version__}"
_CHECK_TIMEOUT = 8          # 检查更新接口超时（秒），超时即放弃，不打扰用户
_DOWNLOAD_TIMEOUT = 30      # 单次 socket 读超时（秒）
_CHUNK = 64 * 1024          # 下载分块
_STAGING_DIR_NAME = "sifang-update"
_RELAY_SCRIPT_NAME = "relay_update.ps1"
_BACKUP_SUFFIX = ".bak"
_WAIT_EXIT_SECONDS = 60     # 接力脚本等待主进程退出的最长时间
_HEALTH_CHECK_SECONDS = 4   # 新版启动后的存活观察期，秒退判定为启动失败并回滚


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
        headers={
            "User-Agent": _USER_AGENT,          # GitHub API 强制要求 UA
            "Accept": "application/vnd.github+json",
        },
    )
    return urllib.request.urlopen(req, timeout=timeout)


def check_latest_release() -> dict:
    """查询 GitHub 最新 Release。

    /releases/latest 天然只返回非 draft、非 prerelease 的最新版本，
    无需在客户端额外过滤预发布。

    返回:
        {"version": "1.2.3", "tag_name": "v1.2.3", "notes": str,
         "html_url": str, "exe_url": str, "sha256_url": str,
         "size": int}
    """
    try:
        with _http_request(API_LATEST, _CHECK_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise UpdateError(f"GitHub 接口返回错误（HTTP {e.code}），请稍后再试。") from e
    except urllib.error.URLError as e:
        raise UpdateError(f"无法连接 GitHub 检查更新：{e.reason}") from e
    except (json.JSONDecodeError, OSError) as e:
        raise UpdateError(f"更新信息解析失败：{e}") from e

    tag_name = data.get("tag_name") or ""
    if not tag_name:
        raise UpdateError("Release 信息缺少 tag_name。")

    exe_url = sha256_url = ""
    size = 0
    for asset in data.get("assets", []):
        name = asset.get("name", "")
        if name.endswith(".sha256"):
            sha256_url = asset.get("browser_download_url", "")
        elif name.endswith(".exe"):
            exe_url = asset.get("browser_download_url", "")
            size = int(asset.get("size", 0))

    if not exe_url:
        raise UpdateError("最新 Release 中未找到 exe 资产，请联系开发人员。")

    return {
        "version": tag_name.lstrip("vV"),
        "tag_name": tag_name,
        "notes": (data.get("body") or "").strip(),
        "html_url": data.get("html_url") or RELEASES_PAGE,
        "exe_url": exe_url,
        "sha256_url": sha256_url,
        "size": size,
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

def _ps_quote(path: str) -> str:
    """把路径包成 PowerShell 单引号字面量（内部单引号双写转义）。"""
    return "'" + path.replace("'", "''") + "'"


def _build_relay_script(new_exe: str) -> str:
    """生成接力脚本内容。

    流程：等主进程退出 → 旧 exe 改名 .bak → 新 exe 归位 → 启动新版
         → 存活观察：成功删 .bak，秒退则回滚旧版并重启
    注意：脚本文件必须以 UTF-8 BOM 保存，否则 Windows PowerShell 5.1
    会按 ANSI 代码页解析，中文路径（四方信息源入库.exe）会乱码。
    """
    target_exe = sys.executable
    exe_dir = os.path.dirname(target_exe)
    bak_path = target_exe + _BACKUP_SUFFIX
    pid = os.getpid()

    return f"""# 四方信息源入库 - 自动更新接力脚本（由程序自动生成，可删除）
$ErrorActionPreference = 'Stop'
$targetExe = {_ps_quote(target_exe)}
$exeDir    = {_ps_quote(exe_dir)}
$newExe    = {_ps_quote(new_exe)}
$bakPath   = {_ps_quote(bak_path)}
$targetPid = {pid}
$stagingDir = {_ps_quote(staging_dir())}

function Write-Step($msg) {{ Write-Output $msg }}

# 1. 等待主进程退出（最长 {_WAIT_EXIT_SECONDS} 秒）
$deadline = (Get-Date).AddSeconds({_WAIT_EXIT_SECONDS})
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
    Remove-Item -LiteralPath $bakPath -Force
}}
Rename-Item -LiteralPath $targetExe -NewName ([System.IO.Path]::GetFileName($bakPath))

try {{
    # 3. 新 exe 归位（保持原文件名，业务人员桌面快捷方式不受影响）
    Move-Item -LiteralPath $newExe -Destination $targetExe

    # 4. 拉起新版，工作目录设为程序目录
    $proc = Start-Process -FilePath $targetExe -WorkingDirectory $exeDir
    Start-Sleep -Seconds {_HEALTH_CHECK_SECONDS}

    $alive = Get-Process -Id $proc.Id -ErrorAction SilentlyContinue
    if ($alive -and ((& {{ try {{ $alive.Path }} catch {{ '' }} }}) -eq $targetExe)) {{
        # 5a. 新版存活：删除备份，清理暂存目录
        Write-Step '新版本启动成功，清理旧版本。'
        Remove-Item -LiteralPath $bakPath -Force -ErrorAction SilentlyContinue
    }} else {{
        throw '新版本启动后立即退出，触发回滚。'
    }}
}} catch {{
    # 5b. 回滚：删掉损坏的新 exe，.bak 改回原名并重启旧版
    Write-Step ('更新失败，正在回滚：' + $_.Exception.Message)
    if (Test-Path -LiteralPath $targetExe) {{
        Remove-Item -LiteralPath $targetExe -Force
    }}
    Rename-Item -LiteralPath $bakPath -NewName ([System.IO.Path]::GetFileName($targetExe))
    Start-Process -FilePath $targetExe -WorkingDirectory $exeDir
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
    )
    return script_path
