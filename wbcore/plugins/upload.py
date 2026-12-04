"""Bounded ZIP intake for user plugins. Never writes to plugins/ or executes uploaded code."""
import io
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile

from wbcore.plugins import packs as _ext
from wbcore.plugins import host as _ph
from wbcore.plugins import page as _pui
from wbcore.preflight import RETIRED_PLUGIN_IDS

ARCHIVE_MAX = 8 * 1024 * 1024
UNPACKED_MAX = 8 * 1024 * 1024
FILE_MAX = 2 * 1024 * 1024
FILES_MAX = 50
README_MAX = 256 * 1024
SEG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}")
PAGE_EXT = {"." + x.lower() for x in _pui.TYPES}


class UploadError(ValueError):
    def __init__(self, message, problems=None, status=400):
        super().__init__(message)
        self.problems = list(problems or [message])
        self.status = status


def _safe_path(info):
    name = info.filename
    if not isinstance(name, str) or not name or "\x00" in name or "\\" in name or name.startswith("/"):
        raise UploadError("压缩包里有不安全的路径")
    is_dir = info.is_dir() or name.endswith("/")
    parts = name.rstrip("/").split("/")
    if not parts or any(not p or p in (".", "..") or not SEG_RE.fullmatch(p) for p in parts):
        raise UploadError("压缩包里有不安全的路径：%s" % name[:100])
    mode = (info.external_attr >> 16) & 0xFFFF
    kind = stat.S_IFMT(mode)
    if kind == stat.S_IFLNK:
        raise UploadError("插件包不能包含符号链接：%s" % name[:100])
    if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise UploadError("插件包不能包含特殊文件：%s" % name[:100])
    if is_dir:
        if kind not in (0, stat.S_IFDIR) or parts[0] != "page" or len(parts) > 5:
            raise UploadError("插件包只允许 page/ 下的目录")
        return "/".join(parts) + "/", True
    if kind == stat.S_IFDIR or len(parts) > 5:
        raise UploadError("插件包文件层级不合法：%s" % name[:100])
    path = "/".join(parts)
    if path in ("manifest.json", "plugin.py", "README.md"):
        return path, False
    if parts[0] == "page" and len(parts) >= 2:
        ext = "." + parts[-1].rsplit(".", 1)[-1].lower() if "." in parts[-1] else ""
        if ext in PAGE_EXT and len(parts) <= 5:
            return path, False
    raise UploadError("不支持的插件包文件：%s" % path[:100])


def looks_like_bundle(raw):
    """是不是扩展包（根目录有 bundle.json、没有 manifest.json）：扩展包不走用户插件上传（2026-12-04）。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            names = set(zf.namelist()[:2000])
    except Exception:
        return False
    return "bundle.json" in names and "manifest.json" not in names


def stage_zip(raw, draft_root):
    """Validate a root-manifest ZIP and unpack it to a hidden temporary directory under draft_root.

    Return {pid, manifest, warnings, stage_root, candidate, needs_test}. The caller must remove
    stage_root after atomically moving candidate into the approved draft directory.
    """
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise UploadError("请选择一个 ZIP 插件包")
    if len(raw) > ARCHIVE_MAX:
        raise UploadError("ZIP 文件最大为 8MB", status=413)
    os.makedirs(draft_root, exist_ok=True)
    stage_root = tempfile.mkdtemp(prefix=".upload-", dir=draft_root)
    try:
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw), "r")
        except (zipfile.BadZipFile, OSError, ValueError):
            raise UploadError("文件不是有效的 ZIP 插件包")
        with zf:
            infos = zf.infolist()
            if len(infos) > FILES_MAX + 50:
                raise UploadError("ZIP 目录项太多")
            files = {}
            seen = set()
            total = 0
            for info in infos:
                if info.flag_bits & 0x1:
                    raise UploadError("不接受加密 ZIP，请先解密后重新打包")
                path, is_dir = _safe_path(info)
                if is_dir:
                    continue
                key = path.casefold()
                if key in seen:
                    raise UploadError("ZIP 里有重名文件：%s" % path)
                seen.add(key)
                if len(files) >= FILES_MAX:
                    raise UploadError("一个插件包最多包含 %d 个文件" % FILES_MAX)
                limit = _ph.MANIFEST_MAX if path == "manifest.json" else _ph.CODE_MAX if path == "plugin.py" else README_MAX if path == "README.md" else FILE_MAX
                if info.file_size < 0 or info.file_size > limit:
                    raise UploadError("文件 %s 超过允许大小" % path, status=413)
                total += info.file_size
                if total > UNPACKED_MAX:
                    raise UploadError("解压后的文件总量不能超过 8MB", status=413)
                try:
                    with zf.open(info, "r") as src:
                        data = src.read(limit + 1)
                except (OSError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile):
                    raise UploadError("读取 ZIP 文件失败：%s" % path)
                if len(data) != info.file_size or len(data) > limit:
                    raise UploadError("ZIP 文件大小信息不一致：%s" % path)
                files[path] = data
        if "manifest.json" not in files:
            raise UploadError("ZIP 根目录必须直接包含 manifest.json（不要再套一层文件夹）")
        try:
            manifest = json.loads(files["manifest.json"].decode("utf-8"))
        except Exception:
            raise UploadError("manifest.json 不是有效的 UTF-8 JSON")
        pid = manifest.get("id") if isinstance(manifest, dict) else None
        if not isinstance(pid, str) or not _ph.ID_RE.fullmatch(pid):
            raise UploadError("manifest.json 的 id 不合法")
        if pid in _ext.PACKS:
            raise UploadError("这个 ID 属于随项目发布的内置插件包，不能作为用户插件上传")
        if pid in RETIRED_PLUGIN_IDS:
            raise UploadError("这个 ID（%s）已退役，不能再作为用户插件上传，请换一个 id" % pid)
        if any(path.startswith("page/") for path in files) and "page/index.html" not in files:
            raise UploadError("插件包包含 page/ 资源时，必须提供 page/index.html")

        candidate = os.path.join(stage_root, pid)
        os.makedirs(candidate)
        for path, data in files.items():
            target = os.path.join(candidate, *path.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(data)
        entry = _ph._scan_one(pid, stage_root)
        problems = (entry.get("errors") or []) + (entry.get("code_errors") or [])
        if problems:
            raise UploadError("插件包静态校验未通过", problems=problems)
        manifest = entry.get("manifest") or manifest
        needs_test = bool(entry.get("has_code") and _ph.needs_code(manifest))
        return {"pid": pid, "manifest": manifest, "warnings": entry.get("warnings") or [],
                "stage_root": stage_root, "candidate": candidate, "needs_test": needs_test,
                "file_count": len(files), "unpacked_bytes": total}
    except Exception:
        shutil.rmtree(stage_root, ignore_errors=True)
        raise
