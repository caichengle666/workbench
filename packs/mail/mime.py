"""MIME 解析：原始邮件字节 -> 统一邮件格式（只用标准库 email，兼容 Python 3.9）。

要点（都是真实邮件里常见的坑）：
- 信头：RFC 2047 编码字（=?GB2312?B?…?=、=?utf-8?Q?…?=），以及**没编码直接塞 8 位字节**的信头（老国产客户端常见，
  按 UTF-8 → GB18030 → Latin-1 依次试）；GB2312 / GBK 一律按超集 GB18030 解，少乱码。
- 正文：multipart/alternative 取第一个 text/plain 和第一个 text/html；multipart/mixed 里多段纯文字拼起来；
  charset 不认识、声明错了都不抛异常（按 UTF-8 → GB18030 → Latin-1 兜底，errors="replace"）。
- 附件：文件名支持 RFC 2231（filename*=UTF-8''…）和 2047；带 Content-ID 的图片当内联图（小的存下来给正文显示）。
- 附件下载按「叶子部件序号 idx」定位：同一封原始邮件用同一个 walk_leaves 走，序号稳定。
- 所有长度都有上限，超过就截断并标 body_state=partial。
"""
import email
import email.header
import email.utils
import html
import re
import time
from email import policy as _policy
from html.parser import HTMLParser

TEXT_MAX = 200 * 1024          # 纯文字正文最多存这么多字
HTML_MAX = 1024 * 1024         # HTML 正文最多存这么多字
SNIPPET_MAX = 200
INLINE_ONE_MAX = 512 * 1024    # 单张内联图最大（超过的不存，正文里显示成占位）
INLINE_TOTAL_MAX = 2 * 1024 * 1024
ATTS_MAX = 50                  # 一封邮件最多列这么多个附件
HEADER_MAX = 2000

_CHARSET_ALIAS = {"gb2312": "gb18030", "gbk": "gb18030", "x-gbk": "gb18030", "gb_2312-80": "gb18030", "cp936": "gb18030",
                  "euc-cn": "gb18030", "x-euc-cn": "gb18030", "hz-gb-2312": "hz", "big5-hkscs": "big5hkscs",
                  "ks_c_5601-1987": "cp949", "x-unknown": "utf-8", "unknown-8bit": "utf-8", "us-ascii": "utf-8",
                  "ascii": "utf-8", "utf8": "utf-8", "iso-8859-8-i": "iso-8859-8", "windows-874": "cp874",
                  "x-mac-roman": "mac_roman", "cp-850": "cp850", "136": "big5", "134": "gb18030"}
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS = re.compile(r"\s+")


def norm_charset(cs):
    cs = str(cs or "").strip().strip('"\'').lower()
    if not cs:
        return ""
    cs = _CHARSET_ALIAS.get(cs, cs)
    import codecs
    try:
        codecs.lookup(cs)
    except LookupError:
        return ""
    return cs


def decode_bytes(b, charset=""):
    """字节 -> 文字，绝不抛异常：声明的 charset → UTF-8 → GB18030 → Latin-1。"""
    if b is None:
        return ""
    if isinstance(b, str):
        return b
    cs = norm_charset(charset)
    if cs:
        try:
            return b.decode(cs)
        except (UnicodeDecodeError, LookupError):
            pass
    for c in ("utf-8", "gb18030"):
        try:
            return b.decode(c)
        except UnicodeDecodeError:
            continue
    try:
        return b.decode(cs or "utf-8", errors="replace")
    except LookupError:
        return b.decode("latin-1")


def _fix_surrogates(s):
    """compat32 解析字节邮件时，信头里没编码的 8 位字节会变成代理字符：还原成字节再按 UTF-8 / GB18030 解。"""
    if not any("\udc80" <= ch <= "\udcff" for ch in s):
        return s
    try:
        raw = s.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return s.encode("utf-8", "replace").decode("utf-8", "replace")
    return decode_bytes(raw)


def clean(s, n):
    s = _CTRL.sub("", str(s or ""))
    return s[:n]


def decode_header_value(v, n=HEADER_MAX):
    """信头值 -> 文字：RFC 2047 编码字 + 没编码的 8 位字节，单个编码字坏了只这一段用兜底。"""
    if v is None:
        return ""
    if isinstance(v, email.header.Header):
        v = str(v)
    s = _fix_surrogates(str(v))
    out = []
    try:
        parts = email.header.decode_header(s)
    except Exception:
        parts = [(s, None)]
    for chunk, cs in parts:
        if isinstance(chunk, bytes):
            out.append(decode_bytes(chunk, cs or ""))
        else:
            out.append(chunk)
    # decode_header 会把编码字之间的空白去掉、普通文字原样保留；把折行的换行收成空格
    text = "".join(out) if len(parts) > 1 else (out[0] if out else "")
    text = _WS.sub(" ", text).strip()
    return clean(text, n)


def parse_addrs(v, n=20):
    """地址头 -> [(名字, 地址)]，名字解码。"""
    if not v:
        return []
    s = _fix_surrogates(str(v))
    out = []
    try:
        pairs = email.utils.getaddresses([s])
    except Exception:
        pairs = []
    for name, addr in pairs[:n]:
        name = decode_header_value(name, 120)
        addr = clean(addr.strip(), 254)
        if not name and not addr:
            continue
        out.append((name, addr))
    if not out and s.strip():
        out.append((decode_header_value(s, 200), ""))
    return out


def fmt_addrs(pairs, n=500):
    rows = []
    for name, addr in pairs:
        if name and addr:
            rows.append("%s <%s>" % (name, addr))
        else:
            rows.append(name or addr)
    return ", ".join(rows)[:n]


def parse_date(v, fallback=None):
    if v:
        try:
            d = email.utils.parsedate_to_datetime(_fix_surrogates(str(v)))
            if d is not None:
                if d.tzinfo is None:
                    import datetime as _dt
                    d = d.replace(tzinfo=_dt.timezone.utc)
                ts = int(d.timestamp())
                if 0 < ts < 4102444800:
                    return ts
        except Exception:
            pass
    return int(fallback if fallback else time.time())


# ---------------------------------------------------------------- HTML -> 纯文字（摘要、搜索、给 Agent）
class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "pre", "hr",
             "section", "article", "header", "footer", "dt", "dd", "ul", "ol"}
    SKIP = {"script", "style", "head", "title", "noscript", "template", "svg"}

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.out = []
        self.skip = 0
        self.n = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag == "td":
            self.out.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip and self.n < TEXT_MAX * 2:
            self.out.append(data)
            self.n += len(data)


def html_to_text(h, n=TEXT_MAX):
    p = _Text()
    try:
        p.feed(str(h or "")[:HTML_MAX])
        p.close()
    except Exception:
        pass
    t = "".join(p.out).replace("\xa0", " ")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return clean(t, n)


def snippet_of(text, n=SNIPPET_MAX):
    s = _WS.sub(" ", str(text or "")).strip()
    return s[:n]


# ---------------------------------------------------------------- 部件
def walk_leaves(msg):
    """按固定顺序列出叶子部件（不进 message/rfc822 附件里面）。附件 idx 就是这里的下标。"""
    out = []

    def go(part, depth):
        if depth > 30 or len(out) > 500:
            return
        if part.is_multipart():
            for sub in part.get_payload() or []:
                if hasattr(sub, "get_content_type"):
                    go(sub, depth + 1)
            return
        out.append(part)
    go(msg, 0)
    return out


def part_filename(part):
    name = None
    try:
        name = part.get_filename()
    except Exception:
        name = None
    if not name:
        try:
            name = part.get_param("name")
            if isinstance(name, tuple):   # RFC 2231
                name = email.utils.collapse_rfc2231_value(name)
        except Exception:
            name = None
    if not name:
        return ""
    name = decode_header_value(name, 255)
    name = re.sub(r"[\\/\x00-\x1f\x7f]", "_", name).strip().strip(".") or ""
    return name[:180]


def part_payload(part):
    try:
        p = part.get_payload(decode=True)
    except Exception:
        p = None
    if p is None:
        raw = part.get_payload()
        if isinstance(raw, str):
            p = raw.encode("utf-8", "surrogateescape") if raw else b""
        else:
            p = b""
    return p


def _disposition(part):
    try:
        d = part.get_content_disposition()
    except Exception:
        d = None
    return (d or "").lower()


def _cid(part):
    v = part.get("Content-ID") or ""
    v = _fix_surrogates(str(v)).strip().strip("<>").strip()
    return v[:200]


def _hdr(msg, name):
    """原样取信头（不让 compat32 把带 8 位字节的值包成 Header 对象、再 str 成乱码）。"""
    low = name.lower()
    try:
        for k, v in msg.raw_items():
            if str(k).lower() == low:
                return v if isinstance(v, str) else str(v)
    except Exception:
        pass
    v = msg.get(name)
    return None if v is None else str(v)


def parse_message(raw, headers_only=False, size=None, internal_date=None):
    """原始邮件字节 -> 统一邮件格式（不含 key / unread，由适配器补）。headers_only=True 时 raw 只是信头。"""
    try:
        msg = email.message_from_bytes(raw or b"", policy=_policy.compat32)
    except Exception:
        msg = email.message_from_bytes(b"", policy=_policy.compat32)
    froms = parse_addrs(_hdr(msg, "From"), 1)
    fname, faddr = froms[0] if froms else ("", "")
    out = {
        "date": parse_date(_hdr(msg, "Date"), internal_date),
        "from_name": fname, "from_addr": faddr,
        "to": fmt_addrs(parse_addrs(_hdr(msg, "To"))),
        "cc": fmt_addrs(parse_addrs(_hdr(msg, "Cc"))),
        "subject": decode_header_value(_hdr(msg, "Subject"), 500),
        "msgid": clean(_fix_surrogates(str(_hdr(msg, "Message-ID") or "")).strip(), 300),
        "size": int(size if size is not None else len(raw or b"")),
        "text": "", "html": "", "atts": [], "inline": {}, "has_att": False,
        "body_state": "lazy" if headers_only else "full", "snippet": "",
    }
    if headers_only:
        ct = (msg.get_content_type() or "").lower()
        out["has_att"] = ct.startswith("multipart/mixed")
        return out
    texts, htmls = [], []
    inline_total = 0
    truncated = False
    for idx, part in enumerate(walk_leaves(msg)):
        ct = (part.get_content_type() or "application/octet-stream").lower()
        disp = _disposition(part)
        fname_p = part_filename(part)
        cid = _cid(part)
        is_text_body = ct in ("text/plain", "text/html") and disp != "attachment" and not fname_p
        if is_text_body:
            body = decode_bytes(part_payload(part), part.get_content_charset() or "")
            body = body.replace("\r\n", "\n")
            if ct == "text/plain":
                texts.append(body)
            else:
                htmls.append(body)
            continue
        data = part_payload(part)
        is_inline_img = ct.startswith("image/") and bool(cid) and disp != "attachment"
        if is_inline_img and len(data) <= INLINE_ONE_MAX and inline_total + len(data) <= INLINE_TOTAL_MAX \
                and ct in ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"):
            out["inline"][cid] = (ct, data)
            inline_total += len(data)
        if len(out["atts"]) < ATTS_MAX:
            name = fname_p
            if not name:
                if ct == "message/rfc822":
                    name = "附带邮件.eml"
                else:
                    ext = ct.split("/", 1)[-1].split("+")[0][:8] or "bin"
                    name = ("图片" if ct.startswith("image/") else "附件") + "-%d.%s" % (idx + 1, re.sub(r"[^a-z0-9]", "", ext) or "bin")
            out["atts"].append({"idx": idx, "name": name, "mime": ct[:100], "size": len(data), "cid": cid,
                                "inline": bool(is_inline_img)})
    text = "\n\n".join(t for t in texts if t.strip())
    hbody = htmls[0] if htmls else ""
    if len(text) > TEXT_MAX:
        text, truncated = text[:TEXT_MAX], True
    if len(hbody) > HTML_MAX:
        hbody, truncated = hbody[:HTML_MAX], True
    out["text"] = clean(text, TEXT_MAX + 1).replace("\x0c", "")
    out["html"] = hbody
    if not out["text"] and hbody:
        out["text"] = html_to_text(hbody)
    out["snippet"] = snippet_of(out["text"])
    out["has_att"] = any(not a["inline"] for a in out["atts"])
    if truncated:
        out["body_state"] = "partial"
    return out


def attachment_from_raw(raw, idx):
    """附件下载：从整封原始邮件里按 idx 取出 (文件名, mime, bytes)；没有返回 None。"""
    msg = email.message_from_bytes(raw or b"", policy=_policy.compat32)
    leaves = walk_leaves(msg)
    if not isinstance(idx, int) or idx < 0 or idx >= len(leaves):
        return None
    part = leaves[idx]
    ct = (part.get_content_type() or "application/octet-stream").lower()
    data = part_payload(part)
    name = part_filename(part) or ("附件-%d" % (idx + 1))
    return name, ct, data


def escape(s):
    return html.escape(str(s or ""), quote=True)
