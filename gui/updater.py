#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基于 GitHub Releases 的应用内版本检查与更新模块（纯标准库 + PySide6，零第三方依赖）。

行为规范：
* 启动时后台静默检查（每天最多 1 次，可在设置中关闭），网络失败仅写日志不弹窗；
* 手动「检查更新」展示清晰状态；发现新版时展示 Markdown 发布说明，支持「跳过此版本」；
* Windows 绿色便携版：流式下载 zip（带进度可取消）→ 校验 SHA-256 → 安全解压到临时目录 →
  生成退出后执行的 ``.bat`` 替换脚本（通过 ``robocopy /E /XD configs`` 严格保留 ``configs/`` 目录）→ 自动重启；
* macOS：下载 ``.dmg`` → 校验 SHA-256 → 自动打开镜像由用户拖入「应用程序」（未签名 App 不做强行自替换）。
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import html as html_mod
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

GITHUB_REPO = "nevergow/fast-blf-converter"
GITHUB_API_LATEST = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_WEB_LATEST = f"https://github.com/{GITHUB_REPO}/releases/latest"
GITHUB_WEB_EXPANDED_ASSETS = f"https://github.com/{GITHUB_REPO}/releases/expanded_assets/{{tag}}"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases"
# 仅在 release 附带 SHA-256 校验值时参与加速回退，校验不通过自动回退直连 GitHub
GITHUB_MIRROR_PREFIXES: tuple[str, ...] = (
    "https://gh-proxy.com/",
    "https://ghfast.top/",
)
CHECK_INTERVAL_SECONDS = 86400.0
USER_AGENT = "FastBLFConverter-Updater/1.1"
_PARALLEL_WORKERS = 4
_PARALLEL_MIN_BYTES = 2 * 1024 * 1024  # >= 2 MiB 且支持 Range 时启用 4 线程分片下载

_HEX64_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")
_TAG_FROM_URL_RE = re.compile(r"/releases/tag/([^/?#]+)")
_ASSET_HREF_RE = re.compile(r'href="(/' + re.escape(GITHUB_REPO) + r'/releases/download/[^"]+)"')


class _MarkdownBodyExtractor(HTMLParser):
    """从 GitHub Release 网页 HTML 中提取第一个 ``markdown-body`` 区块的纯文本（保留换行与表格行）。"""

    _BLOCK_TAGS = frozenset({"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "pre"})

    def __init__(self) -> None:
        super().__init__()
        self._depth = 0
        self._done = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._done:
            return
        if self._depth == 0:
            cls = dict(attrs).get("class") or ""
            if "markdown-body" in cls.split():
                self._depth = 1
                return
        else:
            self._depth += 1
            if tag in ("td", "th"):
                self._parts.append(" | ")
            elif tag == "br":
                self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._done or self._depth == 0:
            return
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")
        self._depth -= 1
        if self._depth == 0:
            self._done = True

    def handle_data(self, data: str) -> None:
        if self._depth > 0 and not self._done:
            self._parts.append(data)

    def text(self) -> str:
        raw = html_mod.unescape("".join(self._parts))
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        cleaned: list[str] = []
        for ln in lines:
            if not ln and (not cleaned or not cleaned[-1]):
                continue
            cleaned.append(ln)
        return "\n".join(cleaned).strip()


def parse_web_release_html(
    final_url: str,
    page_html: str,
    assets_html: str = "",
    *,
    platform_name: str | None = None,
) -> ReleaseInfo | None:
    """从 GitHub Release 网页与 ``expanded_assets`` 片段解析 :class:`ReleaseInfo`（无 API 频率限制）。"""
    m = _TAG_FROM_URL_RE.search(str(final_url or ""))
    if not m:
        return None
    tag = urllib.request.unquote(m.group(1)).strip()
    if not tag:
        return None
    ver = tag[1:] if tag.lower().startswith("v") else tag

    parser = _MarkdownBodyExtractor()
    parser.feed(page_html or "")
    body = parser.text()

    # 从 expanded_assets（或主页面）提取附件下载链接
    hrefs = _ASSET_HREF_RE.findall(assets_html or "") or _ASSET_HREF_RE.findall(page_html or "")
    assets: list[dict] = []
    seen_names: set[str] = set()
    for href in hrefs:
        fname = urllib.request.unquote(href.rsplit("/", 1)[-1]).strip()
        if not fname or fname in seen_names:
            continue
        seen_names.add(fname)
        assets.append({
            "name": fname,
            "browser_download_url": f"https://github.com{href}",
            "size": 0,
        })
    asset = select_platform_asset(assets, platform_name=platform_name)
    asset_name = str(asset.get("name") or "") if asset else ""
    asset_url = str(asset.get("browser_download_url") or "") if asset else ""
    # SHA-256 优先从纯文本正文提取，其次直接在原 HTML 中按文件名就近匹配
    sha = extract_sha256_from_notes(body, asset_name) if asset_name else ""
    if asset_name and not sha:
        sha = extract_sha256_from_notes(page_html or "", asset_name)
    return ReleaseInfo(
        tag_name=tag,
        version=ver,
        name=tag,
        body=body,
        html_url=final_url if final_url.startswith("http") else f"{GITHUB_RELEASES_URL}/tag/{tag}",
        published_at="",
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=0,
        expected_sha256=sha,
    )


def fetch_latest_release_via_web(
    *,
    timeout: float = 8.0,
    web_url: str = GITHUB_WEB_LATEST,
    platform_name: str | None = None,
) -> ReleaseInfo | None:
    """通过 GitHub 网页端点（``/releases/latest`` + ``expanded_assets``）获取最新版本，规避 API 403 限流。"""
    req = urllib.request.Request(
        web_url,
        headers={
            "Accept": "text/html,application/xhtml+xml",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
        final_url = resp.geturl()
        page_html = resp.read().decode("utf-8", errors="replace")

    m = _TAG_FROM_URL_RE.search(str(final_url or ""))
    assets_html = ""
    if m:
        tag = urllib.request.unquote(m.group(1)).strip()
        try:
            req_assets = urllib.request.Request(
                GITHUB_WEB_EXPANDED_ASSETS.format(tag=tag),
                headers={"Accept": "text/html", "User-Agent": USER_AGENT},
            )
            with urllib.request.urlopen(req_assets, timeout=float(timeout)) as resp2:
                assets_html = resp2.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - 附件片段拉取失败仍可回退网页跳转下载
            assets_html = ""
    return parse_web_release_html(
        final_url, page_html, assets_html, platform_name=platform_name
    )


@dataclass(frozen=True)
class ReleaseInfo:
    """GitHub Release 元信息与当前平台对应安装包。"""

    tag_name: str
    version: str
    name: str
    body: str
    html_url: str
    published_at: str = ""
    asset_name: str = ""
    asset_url: str = ""
    asset_size: int = 0
    expected_sha256: str = ""


def parse_version(raw: str) -> tuple[int, ...]:
    """解析语义化版本号 ``v0.11.0`` → ``(0, 11, 0)``。非法输入返回空元组。"""
    text = str(raw or "").strip()
    if text.lower().startswith("v"):
        text = text[1:].strip()
    if not text:
        return ()
    core = text.split("-", 1)[0].split("+", 1)[0]
    nums: list[int] = []
    for part in core.split("."):
        m = re.match(r"^(\d+)", part.strip())
        if not m:
            break
        nums.append(int(m.group(1)))
    return tuple(nums)


def is_newer_version(remote: str, current: str) -> bool:
    """判断 ``remote`` 是否严格高于 ``current``。"""
    rv = parse_version(remote)
    cv = parse_version(current)
    if not rv or not cv:
        return False
    max_len = max(len(rv), len(cv))
    rv_pad = rv + (0,) * (max_len - len(rv))
    cv_pad = cv + (0,) * (max_len - len(cv))
    return rv_pad > cv_pad


def extract_sha256_from_notes(body: str, asset_name: str) -> str:
    """从 GitHub Release 正文（特别是构建流水线生成的校验表）中提取指定产物的 SHA-256。"""
    text = str(body or "")
    target = str(asset_name or "").strip().lower()
    if not text or not target:
        return ""
    for line in text.splitlines():
        if target in line.lower():
            m = _HEX64_RE.search(line)
            if m:
                return m.group(1).lower()
    # 兜底：若目标名后紧跟下一行出现 64 位十六进制哈希
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if target in line.lower() and idx + 1 < len(lines):
            m = _HEX64_RE.search(lines[idx + 1])
            if m:
                return m.group(1).lower()
    return ""


def select_platform_asset(assets: list[dict], platform_name: str | None = None) -> dict | None:
    """按平台挑选对应的官方发布包。"""
    plat = (platform_name or sys.platform).lower()
    valid = [a for a in (assets or []) if isinstance(a, dict) and a.get("browser_download_url")]
    if plat.startswith("win"):
        for a in valid:
            name = str(a.get("name") or "").lower()
            if name == "fastblfconverter-portable.zip":
                return a
        for a in valid:
            name = str(a.get("name") or "").lower()
            if name.endswith(".zip") and ("portable" in name or "win" in name):
                return a
        return None
    if plat == "darwin":
        for a in valid:
            name = str(a.get("name") or "").lower()
            if name == "fastblfconverter-macos-arm64.dmg":
                return a
        for a in valid:
            name = str(a.get("name") or "").lower()
            if name.endswith(".dmg"):
                return a
        return None
    return None


def parse_release_payload(data: dict, *, platform_name: str | None = None) -> ReleaseInfo | None:
    """将 GitHub Releases API JSON 解析为 :class:`ReleaseInfo`。"""
    if not isinstance(data, dict):
        return None
    if data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None
    ver = tag[1:] if tag.lower().startswith("v") else tag
    body = str(data.get("body") or "")
    asset = select_platform_asset(data.get("assets") or [], platform_name=platform_name)
    asset_name = str(asset.get("name") or "") if asset else ""
    asset_url = str(asset.get("browser_download_url") or "") if asset else ""
    asset_size = int(asset.get("size") or 0) if asset else 0
    sha = extract_sha256_from_notes(body, asset_name) if asset_name else ""
    return ReleaseInfo(
        tag_name=tag,
        version=ver,
        name=str(data.get("name") or tag),
        body=body,
        html_url=str(data.get("html_url") or GITHUB_RELEASES_URL),
        published_at=str(data.get("published_at") or ""),
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=asset_size,
        expected_sha256=sha,
    )


def fetch_latest_release(
    *,
    timeout: float = 8.0,
    api_url: str = GITHUB_API_LATEST,
    platform_name: str | None = None,
) -> ReleaseInfo | None:
    """向 GitHub Releases 拉取最新正式版本信息；若 API 遭遇 403/429 限流，自动降级至网页端点。"""
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        return parse_release_payload(data, platform_name=platform_name)
    except urllib.error.HTTPError as exc:
        if api_url == GITHUB_API_LATEST and exc.code in (403, 429, 500, 502, 503, 504):
            return fetch_latest_release_via_web(
                timeout=timeout, platform_name=platform_name
            )
        raise


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_file_sha256(path: Path, expected_sha256: str) -> bool:
    expected = str(expected_sha256 or "").strip().lower()
    if not expected:
        return True
    return compute_file_sha256(path) == expected


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    """安全解压更新 zip（阻止 Zip-Slip 路径穿越），若压缩包含单层根目录则自动剥离返回实际内容目录。"""
    dest = dest_dir.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            name = member.filename
            if not name or name.startswith("/") or name.startswith("\\"):
                raise ValueError(f"更新包包含非法绝对路径：{name!r}")
            target = (dest / name).resolve()
            if dest != target and dest not in target.parents:
                raise ValueError(f"更新包包含越界路径：{name!r}")
        zf.extractall(dest)
    entries = [p for p in dest.iterdir() if p.name not in ("__MACOSX", ".DS_Store")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest


def apply_portable_dir_update(source_dir: Path, app_dir: Path) -> dict[str, int]:
    """将解压后的新版目录覆盖到便携版目录，**严格保留 ``app_dir/configs/``**（供单元测试与回退使用）。"""
    src_root = source_dir.resolve()
    dst_root = app_dir.resolve()
    copied = 0
    skipped_configs = 0
    for item in sorted(src_root.rglob("*")):
        rel = item.relative_to(src_root)
        if rel.parts and rel.parts[0].lower() == "configs":
            skipped_configs += 1
            continue
        target = dst_root / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied += 1
    return {"copied": copied, "skipped_configs": skipped_configs}


def _ps_quote(value: str) -> str:
    """PowerShell 单引号安全转义（单引号内仅需将 ' 替换为 ''，不受 $ / ! / 空格 / 中文影响）。"""
    return "'" + str(value).replace("'", "''") + "'"


def prepare_windows_update_script(
    zip_path: Path,
    app_dir: Path,
    *,
    exe_name: str = "FastBLFConverter.exe",
    pid: int | None = None,
    stage_parent: Path | None = None,
) -> tuple[Path, Path]:
    """解压更新 zip 并生成 Windows 退出后执行的 PowerShell 自更新脚本（UTF-8 BOM）。

    关键修复与不变量：
    * 改用 PowerShell ``.ps1``（UTF-8 with BOM），彻底解决无控制台 ``cmd.exe`` 下 ``chcp 65001`` 失败导致中文用户名/路径变 GBK 乱码的问题；
    * 使用 ``Get-Process`` + ``Start-Sleep`` 精准等待旧进程退出，解决 ``DETACHED_PROCESS`` 下 ``timeout /t 1`` 0ms 立即报错退出导致 DLL 锁定覆盖失败的问题；
    * 使用 ``robocopy $src $dst /E /XD configs /R:8 /W:1``，严格保留便携版 ``configs/`` 目录并检查退出码（0..7 为成功）；
    * 全程写日志 ``%TEMP%\\fblf_update_last.log``；失败时弹窗提示并打开日志与解压目录，绝不静默消失；成功后清理临时 zip 与暂存目录并拉起新版本。
    返回 ``(script_path, content_dir)``。
    """
    parent = Path(stage_parent) if stage_parent is not None else Path(tempfile.gettempdir())
    stage_root = parent / f"fblf_update_{int(time.time())}_{os.getpid()}"
    content_dir = safe_extract_zip(Path(zip_path), stage_root / "payload")
    script_path = stage_root / "apply_update.ps1"
    wait_pid = int(pid if pid is not None else os.getpid())
    src_win = str(content_dir.resolve())
    dst_win = str(Path(app_dir).resolve())
    exe_path = str((Path(app_dir).resolve() / exe_name))
    zip_win = str(Path(zip_path).resolve())
    stage_win = str(stage_root.resolve())
    log_win = str((parent / "fblf_update_last.log").resolve())

    script = (
        "$ErrorActionPreference = 'Continue'\r\n"
        f"$src = {_ps_quote(src_win)}\r\n"
        f"$dst = {_ps_quote(dst_win)}\r\n"
        f"$exe = {_ps_quote(exe_path)}\r\n"
        f"$zipPath = {_ps_quote(zip_win)}\r\n"
        f"$stageRoot = {_ps_quote(stage_win)}\r\n"
        f"$logPath = {_ps_quote(log_win)}\r\n"
        f"$waitPid = {wait_pid}\r\n"
        "\r\n"
        "function Write-Log([string]$msg) {\r\n"
        "    $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')\r\n"
        "    Add-Content -Path $logPath -Value \"[$ts] $msg\" -Encoding UTF8 -ErrorAction SilentlyContinue\r\n"
        "}\r\n"
        "\r\n"
        "Set-Content -Path $logPath -Value \"=== Fast BLF Converter Updater ===\" -Encoding UTF8 -ErrorAction SilentlyContinue\r\n"
        "Write-Log \"Start update: pid=$waitPid src=$src dst=$dst\"\r\n"
        "\r\n"
        "# 1. 等待旧主进程完全退出并释放 DLL 句柄（最多 35 秒）\r\n"
        "for ($i = 0; $i -lt 70; $i++) {\r\n"
        "    $proc = Get-Process -Id $waitPid -ErrorAction SilentlyContinue\r\n"
        "    if (-not $proc) { break }\r\n"
        "    Start-Sleep -Milliseconds 500\r\n"
        "}\r\n"
        "Start-Sleep -Milliseconds 600\r\n"
        "\r\n"
        "# 2. 复制新版程序文件，显式排除 configs 目录以完整保留用户预设与偏好\r\n"
        "Write-Log 'Running robocopy /E /XD configs ...'\r\n"
        "$rcOut = & robocopy $src $dst /E /XD configs /R:8 /W:1 /NFL /NDL /NJH /NJS 2>&1\r\n"
        "$rc = $LASTEXITCODE\r\n"
        "Write-Log \"robocopy exit code: $rc\"\r\n"
        "if ($rc -ge 8) {\r\n"
        "    Write-Log ($rcOut | Out-String)\r\n"
        "    try {\r\n"
        "        $wshell = New-Object -ComObject WScript.Shell\r\n"
        "        $msg = \"自动更新替换程序文件失败（robocopy 退出码 $rc），可能是目录无写入权限或仍有程序占用。`n`n已为您打开新版解压目录与更新日志，可手动覆盖（注意保留 configs 文件夹）。\"\r\n"
        "        $wshell.Popup($msg, 0, 'Fast BLF Converter 自动更新失败', 48) | Out-Null\r\n"
        "    } catch {}\r\n"
        "    Start-Process explorer.exe -ArgumentList $src -ErrorAction SilentlyContinue\r\n"
        "    Start-Process notepad.exe -ArgumentList $logPath -ErrorAction SilentlyContinue\r\n"
        "    exit 1\r\n"
        "}\r\n"
        "\r\n"
        "# 3. 拉起新版本主程序\r\n"
        "if (Test-Path -LiteralPath $exe) {\r\n"
        "    Write-Log \"Launching updated app: $exe\"\r\n"
        "    Start-Process -FilePath $exe -WorkingDirectory $dst\r\n"
        "} else {\r\n"
        "    Write-Log \"ERROR: exe not found after copy: $exe\"\r\n"
        "}\r\n"
        "\r\n"
        "# 4. 清理下载的压缩包与临时解压目录\r\n"
        "Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue\r\n"
        "Start-Sleep -Milliseconds 400\r\n"
        "$cleanupCmd = \"ping 127.0.0.1 -n 3 >nul & rmdir /s /q `\"$stageRoot`\"\"\r\n"
        "Start-Process -FilePath cmd.exe -ArgumentList '/c', $cleanupCmd -WindowStyle Hidden -ErrorAction SilentlyContinue\r\n"
        "Write-Log 'Update finished cleanly.'\r\n"
    )
    script_path.write_text(script, encoding="utf-8-sig")
    return script_path, content_dir


def _clean_updater_env() -> dict[str, str]:
    """剥离 PyInstaller 注入的运行时环境变量，防止新拉起的冻结版 exe 误读旧 _MEIPASS。"""
    return {
        k: v for k, v in os.environ.items()
        if not k.startswith(("_PYI_", "_MEIPASS", "PYINSTALLER_"))
    }


def launch_windows_updater(script_path: Path) -> None:
    """以脱离父进程且无黑框的方式拉起 Windows 更新脚本（支持 .ps1 与 .bat）。"""
    path = Path(script_path)
    flags = 0
    # 严禁同时传 DETACHED_PROCESS 与 CREATE_NO_WINDOW（Win32 会忽略 CREATE_NO_WINDOW 且破坏控制台 API）
    for attr in ("CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
        flags |= int(getattr(subprocess, attr, 0))
    if path.suffix.lower() == ".ps1":
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden",
            "-File", str(path),
        ]
    else:
        cmd = ["cmd.exe", "/c", str(path)]
    subprocess.Popen(
        cmd,
        creationflags=flags,
        close_fds=True,
        env=_clean_updater_env(),
    )


def open_macos_dmg(dmg_path: Path) -> bool:
    """在 macOS 上打开下载好的 .dmg 安装镜像。"""
    if sys.platform == "darwin":
        try:
            subprocess.Popen(["open", str(dmg_path)])
            return True
        except OSError:
            pass
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(dmg_path)))


# ----------------------------------------------------------------- 后台线程 --
class UpdateCheckWorker(QThread):
    """后台非阻塞检查 GitHub Releases 最新版本。"""

    update_available = Signal(object)  # ReleaseInfo
    up_to_date = Signal(str)           # latest version str
    check_failed = Signal(str)

    def __init__(self, current_version: str, *, manual: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current = str(current_version or "").strip()
        self.manual = bool(manual)

    def run(self) -> None:
        try:
            info = fetch_latest_release(timeout=8.0)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            self.check_failed.emit(str(exc))
            return
        if info is None:
            self.check_failed.emit("未获取到有效发布信息")
            return
        if is_newer_version(info.version, self._current):
            self.update_available.emit(info)
        else:
            self.up_to_date.emit(info.version)


def build_download_candidates(asset_url: str, *, use_mirror: bool = False,
                              has_sha256: bool = False) -> list[tuple[str, str]]:
    """构造按优先级排序的 ``[(label, url), ...]`` 下载源列表。

    仅在用户开启加速镜像且具备 SHA-256 校验（或环境变量显式配置自定义镜像）时优先尝试镜像，
    任意镜像失败或校验不通过都会自动回退到 GitHub 直连源。
    """
    candidates: list[tuple[str, str]] = []
    custom = os.environ.get("FBLF_UPDATE_MIRROR", "").strip()
    if custom and asset_url.startswith("https://github.com/"):
        prefix = custom if custom.endswith("/") else (custom + "/")
        candidates.append(("自定义镜像", prefix + asset_url))
    if use_mirror and has_sha256 and asset_url.startswith("https://github.com/"):
        for idx, prefix in enumerate(GITHUB_MIRROR_PREFIXES, start=1):
            candidates.append((f"加速镜像 {idx}", prefix + asset_url))
    candidates.append(("GitHub 直连", asset_url))
    return candidates


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            buf = fh.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest().lower()


class UpdateDownloadWorker(QThread):
    """后台高速下载安装包（支持多镜像回退 + 4 线程 Range 分片 + 断点续传 + SHA-256 校验 + Windows 后台预解压）。"""

    progress = Signal(int, int)          # done_bytes, total_bytes
    stage_status = Signal(str)           # 状态文案（镜像切换 / 校验 / 解压）
    finished_ok = Signal(str)            # downloaded file path (or staged script path when stage_windows=True)
    failed = Signal(str)

    def __init__(
        self,
        info: ReleaseInfo,
        dest_dir: Path | None = None,
        *,
        use_mirror: bool = False,
        stage_windows: bool = False,
        app_dir: Path | None = None,
        exe_name: str = "FastBLFConverter.exe",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._info = info
        self._dest_dir = Path(dest_dir) if dest_dir is not None else Path(tempfile.gettempdir()) / "fblf_updates"
        self._use_mirror = bool(use_mirror)
        self._stage_windows = bool(stage_windows)
        self._app_dir = app_dir
        self._exe_name = exe_name
        self._cancelled = False
        self._last_emit_ts = 0.0

    def cancel(self) -> None:
        self._cancelled = True

    def _emit_progress(self, done: int, total: int, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or (now - self._last_emit_ts) >= 0.08:
            self._last_emit_ts = now
            self.progress.emit(done, total)

    def _probe_range(self, url: str) -> tuple[int, bool]:
        """探测目标 URL 的 Content-Length 与是否支持 HTTP Range 分片下载。"""
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"},
        )
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            status = getattr(resp, "status", 200)
            cr = resp.headers.get("Content-Range") or ""
            m = re.search(r"/(\d+)\s*$", cr)
            if status == 206 and m:
                return int(m.group(1)), True
            cl = int(resp.headers.get("Content-Length") or self._info.asset_size or 0)
            accepts = "bytes" in (resp.headers.get("Accept-Ranges") or "").lower()
            return cl, accepts

    def _download_parallel(self, url: str, part_path: Path, total: int) -> None:
        """4 线程 HTTP Range 分片并发下载，显著提升跨区高延迟链路吞吐。"""
        # 预分配目标文件大小
        with open(part_path, "wb") as fh:
            fh.truncate(total)
        workers = min(_PARALLEL_WORKERS, max(2, total // (1024 * 1024)))
        chunk_span = (total + workers - 1) // workers
        ranges = [
            (i * chunk_span, min(total - 1, (i + 1) * chunk_span - 1))
            for i in range(workers)
            if i * chunk_span < total
        ]
        done_lock = threading.Lock()
        done_bytes = [0]

        def _fetch_slice(start: int, end: int) -> None:
            pos = start
            last_err: Exception | None = None
            for _attempt in range(3):
                if self._cancelled:
                    raise RuntimeError("已取消下载")
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": USER_AGENT, "Range": f"bytes={pos}-{end}"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=25.0) as resp:
                        with open(part_path, "r+b") as fh:
                            fh.seek(pos)
                            while pos <= end:
                                if self._cancelled:
                                    raise RuntimeError("已取消下载")
                                want = min(256 * 1024, end - pos + 1)
                                data = resp.read(want)
                                if not data:
                                    break
                                fh.write(data)
                                pos += len(data)
                                with done_lock:
                                    done_bytes[0] += len(data)
                                    self._emit_progress(done_bytes[0], total)
                    if pos > end:
                        return
                    last_err = RuntimeError("分片提前结束")
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    if self._cancelled:
                        raise
                    time.sleep(0.4)
            raise last_err or RuntimeError("分片下载失败")

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(ranges)) as pool:
            futs = [pool.submit(_fetch_slice, s, e) for s, e in ranges]
            for fut in concurrent.futures.as_completed(futs):
                fut.result()
        self._emit_progress(total, total, force=True)

    def _download_stream(self, url: str, part_path: Path) -> None:
        """单连接流式下载（支持自动断点续传重试 2 次）。"""
        existing = part_path.stat().st_size if part_path.is_file() else 0
        for attempt in range(3):
            if self._cancelled:
                raise RuntimeError("已取消下载")
            headers = {"User-Agent": USER_AGENT}
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30.0) as resp:
                    status = getattr(resp, "status", 200)
                    if existing > 0 and status == 206:
                        mode = "ab"
                        cr = resp.headers.get("Content-Range") or ""
                        m = re.search(r"/(\d+)\s*$", cr)
                        total = int(m.group(1)) if m else (existing + int(resp.headers.get("Content-Length") or 0))
                        done = existing
                    else:
                        mode = "wb"
                        done = 0
                        total = int(resp.headers.get("Content-Length") or self._info.asset_size or 0)
                    with open(part_path, mode) as fh:
                        while True:
                            if self._cancelled:
                                raise RuntimeError("已取消下载")
                            chunk = resp.read(256 * 1024)
                            if not chunk:
                                break
                            fh.write(chunk)
                            done += len(chunk)
                            self._emit_progress(done, total)
                    self._emit_progress(done, total, force=True)
                    return
            except Exception:
                if self._cancelled or attempt >= 2:
                    raise
                existing = part_path.stat().st_size if part_path.is_file() else 0
                time.sleep(0.5)

    def run(self) -> None:
        if not self._info.asset_url or not self._info.asset_name:
            self.failed.emit("当前平台暂无可自动下载的安装包，请在浏览器打开发布页手动下载。")
            return
        self._dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = self._dest_dir / self._info.asset_name
        part_path = out_path.with_name(out_path.name + ".part")

        # 若临时目录里已有完整安装包且通过 SHA-256 校验，直接复用免重复下载
        reuse_existing = False
        if out_path.is_file() and self._info.expected_sha256:
            try:
                if _file_sha256(out_path) == self._info.expected_sha256.lower():
                    reuse_existing = True
                    sz = out_path.stat().st_size
                    self._emit_progress(sz, sz, force=True)
            except OSError:
                reuse_existing = False

        if not reuse_existing:
            candidates = build_download_candidates(
                self._info.asset_url,
                use_mirror=self._use_mirror,
                has_sha256=bool(self._info.expected_sha256),
            )
            last_err: Exception | None = None
            downloaded = False
            for label, url in candidates:
                if self._cancelled:
                    last_err = RuntimeError("已取消下载")
                    break
                try:
                    self.stage_status.emit(f"正在连接 {label}…")
                    total = 0
                    supports_range = False
                    try:
                        total, supports_range = self._probe_range(url)
                    except Exception:
                        supports_range = False
                    if supports_range and total >= _PARALLEL_MIN_BYTES:
                        self.stage_status.emit(f"正在通过 {label} 多线程加速下载…")
                        self._download_parallel(url, part_path, total)
                    else:
                        self.stage_status.emit(f"正在通过 {label} 下载…")
                        self._download_stream(url, part_path)

                    if self._info.expected_sha256:
                        self.stage_status.emit("正在校验安装包完整性 (SHA-256)…")
                        actual = _file_sha256(part_path)
                        if actual != self._info.expected_sha256.lower():
                            raise RuntimeError(
                                f"安装包 SHA-256 校验失败（期望 {self._info.expected_sha256[:12]}…，"
                                f"实际 {actual[:12]}…）"
                            )
                    os.replace(part_path, out_path)
                    downloaded = True
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    try:
                        if part_path.exists():
                            part_path.unlink()
                    except OSError:
                        pass
                    if self._cancelled:
                        break
            if not downloaded:
                self.failed.emit(str(last_err or "下载失败"))
                return

        if self._stage_windows and self._app_dir is not None:
            try:
                self.stage_status.emit("校验通过，正在后台解压更新包并准备自动安装…")
                script_path, _content = prepare_windows_update_script(
                    out_path, self._app_dir, exe_name=self._exe_name, pid=os.getpid()
                )
                self.finished_ok.emit(str(script_path))
                return
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(f"解压或准备自动更新脚本失败：{exc}")
                return
        self.finished_ok.emit(str(out_path))


# --------------------------------------------------------------- 更新对话框 --
class UpdateDialog(QDialog):
    """发现新版本时展示发布说明、下载进度与安装入口。"""

    skip_version_requested = Signal(str)
    windows_update_ready = Signal(str)  # path to .bat script

    def __init__(self, current_version: str, info: ReleaseInfo,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"发现新版本 v{info.version}")
        self.setMinimumSize(500, 420)
        self._current = str(current_version)
        self._info = info
        self._dl_worker: UpdateDownloadWorker | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        title = QLabel(f"新版本可用：v{info.version}  （当前：v{self._current}）", self)
        title.setStyleSheet("font-size: 14px; font-weight: 700;")
        lay.addWidget(title)

        size_mb = (info.asset_size / (1024 * 1024)) if info.asset_size > 0 else 0.0
        asset_desc = (
            f"安装包：{info.asset_name}（{size_mb:.1f} MB）"
            if info.asset_name else "当前平台需前往 GitHub Release 页面下载"
        )
        if info.expected_sha256:
            asset_desc += f" · SHA-256 校验已启用"
        self._lbl_meta = QLabel(asset_desc, self)
        self._lbl_meta.setObjectName("hintLabel")
        lay.addWidget(self._lbl_meta)

        self._notes = QTextBrowser(self)
        self._notes.setOpenExternalLinks(True)
        self._notes.setMarkdown(info.body or f"### {info.name}\n\n详见 [GitHub Release]({info.html_url})")
        lay.addWidget(self._notes, 1)

        self._progress = QProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setVisible(False)
        lay.addWidget(self._progress)

        self._lbl_status = QLabel("", self)
        self._lbl_status.setObjectName("hintLabel")
        self._lbl_status.setWordWrap(True)
        self._lbl_status.setVisible(False)
        lay.addWidget(self._lbl_status)

        self._chk_mirror = QCheckBox("优先使用下载加速镜像（下载后自动校验 SHA-256，失败自动回退 GitHub 直连）", self)
        self._chk_mirror.setChecked(bool(info.expected_sha256))
        self._chk_mirror.setVisible(bool(info.asset_url and info.expected_sha256))
        lay.addWidget(self._chk_mirror)

        self._dl_start_ts: float = 0.0
        self._dl_stage_prefix: str = ""

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self._btn_skip = QPushButton("跳过此版本", self)
        self._btn_skip.setObjectName("ghostButton")
        self._btn_skip.clicked.connect(self._on_skip)
        btn_row.addWidget(self._btn_skip)

        self._btn_browser = QPushButton("打开发布页 ↗", self)
        self._btn_browser.setObjectName("ghostButton")
        self._btn_browser.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._info.html_url)))
        btn_row.addWidget(self._btn_browser)

        btn_row.addStretch(1)

        self._btn_later = QPushButton("稍后再说", self)
        self._btn_later.clicked.connect(self._on_cancel_or_close)
        btn_row.addWidget(self._btn_later)

        can_download = bool(info.asset_url)
        if sys.platform.startswith("win") and getattr(sys, "frozen", False) and can_download:
            primary_text = "下载并自动更新"
        elif sys.platform == "darwin" and can_download:
            primary_text = "下载并打开 .dmg"
        elif can_download:
            primary_text = "下载安装包"
        else:
            primary_text = "前往下载页"
        self._btn_update = QPushButton(primary_text, self)
        self._btn_update.setObjectName("primaryButton")
        self._btn_update.setDefault(True)
        self._btn_update.clicked.connect(self._on_start_update)
        btn_row.addWidget(self._btn_update)
        lay.addLayout(btn_row)

    def _on_skip(self) -> None:
        self.skip_version_requested.emit(self._info.version)
        self.reject()

    def _on_cancel_or_close(self) -> None:
        if self._dl_worker is not None and self._dl_worker.isRunning():
            self._dl_worker.cancel()
            self._lbl_status.setText("正在取消下载…")
            return
        self.reject()

    def _on_start_update(self) -> None:
        if not self._info.asset_url:
            QDesktopServices.openUrl(QUrl(self._info.html_url))
            self.accept()
            return
        self._btn_update.setEnabled(False)
        self._btn_skip.setEnabled(False)
        self._chk_mirror.setEnabled(False)
        self._btn_later.setText("取消下载")
        self._progress.setVisible(True)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._lbl_status.setVisible(True)
        self._lbl_status.setText(f"正在连接并下载 {self._info.asset_name}…")
        self._dl_start_ts = time.monotonic()
        self._dl_stage_prefix = f"正在下载 {self._info.asset_name}"
        is_win_frozen = bool(sys.platform.startswith("win") and getattr(sys, "frozen", False))
        app_dir = Path(sys.executable).resolve().parent if is_win_frozen else None
        exe_name = Path(sys.executable).name if is_win_frozen else "FastBLFConverter.exe"
        self._dl_worker = UpdateDownloadWorker(
            self._info,
            use_mirror=bool(self._chk_mirror.isVisible() and self._chk_mirror.isChecked()),
            stage_windows=is_win_frozen,
            app_dir=app_dir,
            exe_name=exe_name,
            parent=self,
        )
        self._dl_worker.progress.connect(self._on_dl_progress)
        self._dl_worker.stage_status.connect(self._on_dl_stage)
        self._dl_worker.finished_ok.connect(self._on_dl_ok)
        self._dl_worker.failed.connect(self._on_dl_failed)
        self._dl_worker.start()

    def _on_dl_stage(self, msg: str) -> None:
        self._dl_stage_prefix = msg
        self._lbl_status.setText(msg)
        if "解压" in msg or "校验" in msg:
            self._progress.setRange(0, 0)

    def _on_dl_progress(self, done: int, total: int) -> None:
        elapsed = max(0.05, time.monotonic() - self._dl_start_ts)
        speed = done / elapsed
        speed_str = f"{speed / 1048576:.2f} MB/s" if speed >= 1048576 else f"{speed / 1024:.0f} KB/s"
        if total > 0:
            pct = max(0, min(100, int(done * 100 / total)))
            self._progress.setRange(0, 100)
            self._progress.setValue(pct)
            eta_s = int((total - done) / speed) if speed > 1.0 and total > done else 0
            eta_str = f" · 剩余约 {eta_s}s" if eta_s > 0 else ""
            self._lbl_status.setText(
                f"{self._dl_stage_prefix} {done / 1048576:.1f} / {total / 1048576:.1f} MB ({pct}%) · {speed_str}{eta_str}"
            )
        else:
            self._progress.setRange(0, 0)
            self._lbl_status.setText(
                f"{self._dl_stage_prefix} {done / 1048576:.1f} MB · {speed_str}"
            )

    def _on_dl_ok(self, result_path: str) -> None:
        if self._dl_worker is not None and self._dl_worker.isRunning():
            self._dl_worker.wait(3000)
        path = Path(result_path)
        self._progress.setRange(0, 100)
        self._progress.setValue(100)
        if sys.platform.startswith("win") and getattr(sys, "frozen", False):
            self._lbl_status.setText("校验并解压完成，正在退出旧版本并自动替换重启（已保留 configs 目录）…")
            self._btn_later.setEnabled(False)
            script_str = str(path)
            # 延迟 180ms 让状态文案先完成绘制，再触发主窗口退出与更新脚本拉起
            def _trigger() -> None:
                self.windows_update_ready.emit(script_str)
                self.accept()
            QTimer.singleShot(180, _trigger)
            return
        if sys.platform == "darwin" and path.suffix.lower() == ".dmg":
            open_macos_dmg(path)
            self._lbl_status.setText("已打开安装包（.dmg），请将 FastBLFConverter 拖入「应用程序」完成更新。")
            self._btn_later.setText("完成")
            self._btn_update.setVisible(False)
            return
        # 非冻结态（开发态）或其它平台：打开所在目录
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        self._lbl_status.setText(f"安装包已下载并校验通过：{path}")
        self._btn_later.setText("完成")
        self._btn_update.setVisible(False)

    def _on_dl_failed(self, err: str) -> None:
        self._progress.setVisible(False)
        self._lbl_status.setVisible(True)
        self._lbl_status.setText(f"更新失败：{err}")
        self._btn_update.setEnabled(True)
        self._btn_skip.setEnabled(True)
        self._chk_mirror.setEnabled(True)
        self._btn_later.setText("关闭")
