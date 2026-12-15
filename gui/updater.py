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

import hashlib
import html as html_mod
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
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
CHECK_INTERVAL_SECONDS = 86400.0
USER_AGENT = "FastBLFConverter-Updater/1.0"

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


def prepare_windows_update_script(
    zip_path: Path,
    app_dir: Path,
    *,
    exe_name: str = "FastBLFConverter.exe",
    pid: int | None = None,
    stage_parent: Path | None = None,
) -> tuple[Path, Path]:
    """解压更新 zip 并生成 Windows 退出后执行的 ``.bat`` 自更新脚本。

    关键不变量：使用 ``robocopy /E /XD configs``，绝不覆盖或删除便携版 ``configs/`` 目录！
    返回 ``(script_path, content_dir)``。
    """
    parent = Path(stage_parent) if stage_parent is not None else Path(tempfile.gettempdir())
    stage_root = parent / f"fblf_update_{int(time.time())}_{os.getpid()}"
    content_dir = safe_extract_zip(Path(zip_path), stage_root / "payload")
    script_path = stage_root / "apply_update.bat"
    wait_pid = int(pid if pid is not None else os.getpid())
    src_win = str(content_dir.resolve())
    dst_win = str(Path(app_dir).resolve())
    exe_path = str((Path(app_dir).resolve() / exe_name))
    script = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal enabledelayedexpansion\r\n"
        f'set "SRC={src_win}"\r\n'
        f'set "DST={dst_win}"\r\n'
        f'set "EXE={exe_path}"\r\n'
        f"set PID={wait_pid}\r\n"
        "set /a TRIES=0\r\n"
        ":wait_loop\r\n"
        'tasklist /FI "PID eq %PID%" 2>nul | find /I "%PID%" >nul\r\n'
        "if errorlevel 1 goto do_copy\r\n"
        "set /a TRIES+=1\r\n"
        "if %TRIES% GEQ 40 goto do_copy\r\n"
        "timeout /t 1 /nobreak >nul\r\n"
        "goto wait_loop\r\n"
        ":do_copy\r\n"
        "rem 复制新版程序文件，显式排除 configs 目录以完整保留用户预设与偏好\r\n"
        'robocopy "%SRC%" "%DST%" /E /XD configs /R:3 /W:1 /NFL /NDL /NJH /NJS >nul\r\n'
        'if exist "%EXE%" (\r\n'
        '    start "" "%EXE%"\r\n'
        ")\r\n"
        f'rmdir /s /q "{stage_root.resolve()}" >nul 2>&1\r\n'
        "endlocal\r\n"
    )
    script_path.write_text(script, encoding="utf-8")
    return script_path, content_dir


def launch_windows_updater(script_path: Path) -> None:
    """以脱离父进程的方式拉起 Windows 更新批处理脚本。"""
    flags = 0
    for attr in ("CREATE_NEW_PROCESS_GROUP", "DETACHED_PROCESS", "CREATE_NO_WINDOW"):
        flags |= int(getattr(subprocess, attr, 0))
    subprocess.Popen(
        ["cmd.exe", "/c", str(script_path)],
        creationflags=flags,
        close_fds=True,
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


class UpdateDownloadWorker(QThread):
    """后台流式下载安装包并校验 SHA-256（支持随时取消）。"""

    progress = Signal(int, int)   # done_bytes, total_bytes
    finished_ok = Signal(str)     # downloaded file path
    failed = Signal(str)

    def __init__(self, info: ReleaseInfo, dest_dir: Path | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._info = info
        self._dest_dir = Path(dest_dir) if dest_dir is not None else Path(tempfile.gettempdir()) / "fblf_updates"
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        if not self._info.asset_url or not self._info.asset_name:
            self.failed.emit("当前平台暂无可自动下载的安装包，请在浏览器打开发布页手动下载。")
            return
        self._dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = self._dest_dir / self._info.asset_name
        part_path = out_path.with_name(out_path.name + ".part")
        req = urllib.request.Request(
            self._info.asset_url,
            headers={"User-Agent": USER_AGENT},
        )
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                total = int(resp.headers.get("Content-Length") or self._info.asset_size or 0)
                done = 0
                h = hashlib.sha256()
                with open(part_path, "wb") as fh:
                    while True:
                        if self._cancelled:
                            raise RuntimeError("已取消下载")
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        h.update(chunk)
                        done += len(chunk)
                        self.progress.emit(done, total)
            if self._info.expected_sha256:
                actual = h.hexdigest().lower()
                if actual != self._info.expected_sha256.lower():
                    raise RuntimeError(
                        f"安装包 SHA-256 校验失败（期望 {self._info.expected_sha256[:12]}…，"
                        f"实际 {actual[:12]}…），已中止安装。"
                    )
            os.replace(part_path, out_path)
            self.finished_ok.emit(str(out_path))
        except Exception as exc:  # noqa: BLE001
            try:
                if part_path.exists():
                    part_path.unlink()
            except OSError:
                pass
            self.failed.emit(str(exc))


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
        self._btn_later.setText("取消下载")
        self._progress.setVisible(True)
        self._progress.setValue(0)
        self._lbl_status.setVisible(True)
        self._lbl_status.setText(f"正在下载 {self._info.asset_name}…")
        self._dl_worker = UpdateDownloadWorker(self._info, parent=self)
        self._dl_worker.progress.connect(self._on_dl_progress)
        self._dl_worker.finished_ok.connect(self._on_dl_ok)
        self._dl_worker.failed.connect(self._on_dl_failed)
        self._dl_worker.start()

    def _on_dl_progress(self, done: int, total: int) -> None:
        if total > 0:
            pct = max(0, min(100, int(done * 100 / total)))
            self._progress.setRange(0, 100)
            self._progress.setValue(pct)
            self._lbl_status.setText(
                f"正在下载 {self._info.asset_name}… {done / 1048576:.1f} / {total / 1048576:.1f} MB ({pct}%)"
            )
        else:
            self._progress.setRange(0, 0)
            self._lbl_status.setText(f"正在下载 {self._info.asset_name}… {done / 1048576:.1f} MB")

    def _on_dl_ok(self, file_path: str) -> None:
        path = Path(file_path)
        self._progress.setRange(0, 100)
        self._progress.setValue(100)
        if sys.platform.startswith("win") and getattr(sys, "frozen", False):
            try:
                app_dir = Path(sys.executable).resolve().parent
                exe_name = Path(sys.executable).name
                script_path, _content = prepare_windows_update_script(
                    path, app_dir, exe_name=exe_name, pid=os.getpid()
                )
                self._lbl_status.setText("校验通过，即将退出并自动替换程序文件（已保留 configs 目录）…")
                self.windows_update_ready.emit(str(script_path))
                self.accept()
                return
            except Exception as exc:  # noqa: BLE001
                self._on_dl_failed(f"准备自动更新脚本失败：{exc}")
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
        self._lbl_status.setText(f"下载失败：{err}")
        self._btn_update.setEnabled(True)
        self._btn_skip.setEnabled(True)
        self._btn_later.setText("关闭")
