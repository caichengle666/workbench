"""聊天文件本地存储。

从 app.py 拆出的内核模块。
"""
import base64, uuid, queue
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math

from wbcore.chat import CHAT_DIR


# ---- 聊天文件本地存储（V2 第2条：替代 imgloc 公开图床；需登录鉴权）----
CHAT_UPLOAD_DIR = os.path.join(CHAT_DIR, "uploads")
CHAT_UPLOAD_MAX = 10 * 1024 * 1024          # 单文件 ≤10MB
CHAT_UPLOAD_TOTAL_MAX = 500 * 1024 * 1024   # 上传目录总量 ≤500MB（系统盘紧张）
CHAT_UPLOAD_EXTS = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp",
    "heic": "image/heic", "heif": "image/heif", "avif": "image/avif",
    "tif": "image/tiff", "tiff": "image/tiff",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "doc": "application/msword",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ppt": "application/vnd.ms-powerpoint",
    "txt": "text/plain", "md": "text/markdown", "csv": "text/csv",
    "py": "text/x-python", "js": "text/javascript", "ts": "text/typescript",
    "jsx": "text/javascript", "tsx": "text/typescript",
    "java": "text/x-java-source", "c": "text/x-csrc", "h": "text/x-chdr",
    "cpp": "text/x-c++src", "hpp": "text/x-c++hdr",
    "go": "text/x-go", "rs": "text/x-rustsrc", "rb": "text/x-ruby",
    "php": "text/x-php", "html": "text/html", "css": "text/css",
    "json": "application/json", "xml": "text/xml",
    "yaml": "text/yaml", "yml": "text/yaml", "toml": "text/plain",
    "sh": "text/x-sh", "sql": "text/x-sql", "log": "text/plain",
    "ini": "text/plain", "cfg": "text/plain",
    "zip": "application/zip",
}
CHAT_UPLOAD_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "heic", "heif", "avif", "tif", "tiff"}
CHAT_UPLOAD_INLINE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "application/pdf"}

def _chat_upload_total_size():
    total = 0
    try:
        for name in os.listdir(CHAT_UPLOAD_DIR):
            fp = os.path.join(CHAT_UPLOAD_DIR, name)
            if os.path.isfile(fp):
                total += os.path.getsize(fp)
    except Exception:
        pass
    return total

def chat_upload_save(name, mime, data):
    """保存一个上传文件。返回 (stored, url, size, kind, mime)。失败抛 ValueError。"""
    ext = ""
    if "." in name:
        ext = name.rsplit(".", 1)[-1].lower()
    if ext not in CHAT_UPLOAD_EXTS:
        raise ValueError("不支持的文件类型")
    mime = CHAT_UPLOAD_EXTS[ext]
    if len(data) == 0 or len(data) > CHAT_UPLOAD_MAX:
        raise ValueError("文件过大（单文件上限 10MB）")
    if mime.startswith("image/") and not _check_image(data, mime):
        raise ValueError("图片内容与格式不符")
    os.makedirs(CHAT_UPLOAD_DIR, exist_ok=True)
    if _chat_upload_total_size() + len(data) > CHAT_UPLOAD_TOTAL_MAX:
        raise ValueError("上传空间已满（上限 500MB），请联系管理员清理")
    stored = uuid.uuid4().hex + "." + ext
    tmp = os.path.join(CHAT_UPLOAD_DIR, stored + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, os.path.join(CHAT_UPLOAD_DIR, stored))
    kind = "image" if ext in CHAT_UPLOAD_IMAGE_EXTS else "file"
    return stored, "/api/chat/file/" + stored, len(data), kind, mime


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.agent import _check_image
