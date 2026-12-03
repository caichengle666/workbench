"""随手记的 Markdown → HTML（服务端安全渲染，纯标准库）。

原则：所有文字先转义再拼标签；只生成白名单里的标签，不透传任何原始 HTML；
链接只认 http / https / mailto；图片只认调用方 resolver 认可的地址（随手记自己的图片），其余显示成文字。
编辑器预览和公开页用的是同一个函数，所以两边看到的一样。

支持：标题、段落（单个换行保留为 <br>）、**粗体**、*斜体*、~~删除线~~、`行内代码`、``` 代码块、> 引用、
- / 1. 列表（可嵌套、- [ ] 任务）、--- 分隔线、表格（| a | b |）、[文字](链接)、裸链接、![说明](图片)。

媒体块（2026-11-28，单独一行，前后可有空格；不是这个格式的行照旧按普通文字处理）：
  ::audio[标题](/api/jot/media?id=<32 位十六进制>)   上传的音频
  ::audio[标题](song:<Navidrome 曲目 id>)            曲库里的歌
  ::video[标题](/api/jot/media?id=<32 位十六进制>)   上传的视频
  ::embed[标题](https://外站链接)                    白名单外站（B 站/YouTube/腾讯视频/优酷/网易云/QQ 音乐），见 embed.py
上传的音视频和曲库歌曲由调用方的 media_resolver(kind, ref) 决定地址：返回地址 = 显示播放器；返回 "" = 整块隐藏
（比如公开页曲库连不上）；返回 None = 显示「[音频：标题]」占位文字。没有 media_resolver（旧调用）时媒体行照旧当普通文字。
embed 认不出来（域名不在白名单、id 不对、javascript: 等）也当普通文字。代码块的服务端输出不变，
高亮和复制按钮由 static/notes-code.js 在浏览器里加（编辑预览和公开页是同一份脚本）。
"""
import re

from packs.notes import embed as _embed

MAX_DEPTH = 6          # 引用/列表嵌套最多几层
SPAN = 2000            # 行内成对标记最远找这么多字（防病态输入拖慢）


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


_URL_BAD = re.compile(r"[\x00-\x20\x7f<>\"'`\\]")


def safe_url(u):
    """链接白名单：http / https / mailto。返回清理后的地址或 None。"""
    u = (u or "").strip()
    if not u or len(u) > 2000 or _URL_BAD.search(u):
        return None
    low = u.lower()
    if low.startswith("http://") or low.startswith("https://"):
        if len(u) <= 8 or u[low.index("//") + 2:][:1] in ("", "/"):
            return None
        return u
    if low.startswith("mailto:") and re.fullmatch(r"mailto:[^@\s]+@[^@\s]+", u, re.I):
        return u
    return None


MEDIA_RE = re.compile(r"^[ \t]{0,3}::(audio|video|embed)\[([^\]\n]{0,200})\]\(\s*([^\s()<>]{1,2000})\s*\)[ \t]*$")
MEDIA_REF_RE = re.compile(r"^/api/jot/media\?id=([0-9a-f]{32})$")
SONG_REF_RE = re.compile(r"^song:([A-Za-z0-9_.:-]{1,256})$")
KIND_NAME = {"audio": "音频", "video": "视频", "embed": "嵌入"}


def media_ref(kind, ref):
    """媒体行的引用 → ("upload", 媒体 id) / ("song", 曲目 id) / ("embed", embed.parse 结果) / None（认不出）。"""
    if kind in ("audio", "video"):
        m = MEDIA_REF_RE.match(ref)
        if m:
            return "upload", m.group(1)
        m = SONG_REF_RE.match(ref) if kind == "audio" else None
        if m and ".." not in m.group(1):
            return "song", m.group(1)
        return None
    if kind == "embed":
        e = _embed.parse(ref)
        return ("embed", e) if e else None
    return None


def media_lines(text):
    """正文里认得出的媒体行：[(kind, 标题, ref, media_ref 结果)]，按出现顺序（不看是否在代码块里，宁多不漏）。"""
    out = []
    for line in str(text or "").replace("\r", "\n").split("\n"):
        if "::" not in line:
            continue
        m = MEDIA_RE.match(line.replace("\t", "    "))
        if m:
            r = media_ref(m.group(1), m.group(3))
            if r:
                out.append((m.group(1), m.group(2).strip(), m.group(3), r))
    return out


class Renderer(object):
    def __init__(self, img_resolver=None, link_attrs=' rel="noopener noreferrer nofollow ugc" target="_blank"',
                 media_resolver=None):
        self.img_resolver = img_resolver
        self.link_attrs = link_attrs
        self.media_resolver = media_resolver
        self.images = []        # 渲染到的图片（resolver 认可的）按出现顺序：[(原地址, 实际地址)]
        self.frames = set()     # 用到的嵌入 iframe 源（公开页按这个放 CSP frame-src）
        self.media = []         # 渲染出来的媒体块：[(kind, 标题, 地址)]

    # ---------------- 行内 ----------------
    _ESCAPABLE = "\\`*_{}[]()#+-.!~|>"
    _RE_CODE = re.compile(r"(`+)(.+?)\1", re.S)
    _RE_IMG = re.compile(r"!\[([^\]\n]{0,300})\]\(\s*([^\s()<>]{1,2000})(?:\s+\"[^\"\n]{0,200}\")?\s*\)")
    _RE_LINK = re.compile(r"\[((?:[^\[\]\n]|\[[^\[\]\n]*\]){1,500})\]\(\s*([^\s()<>]{1,2000})(?:\s+\"[^\"\n]{0,200}\")?\s*\)")
    _RE_AUTO = re.compile(r"(?:https?://|mailto:)[^\s<>\"'`）】」』，。；！？、]{1,2000}", re.I)
    _RE_STRONG = re.compile(r"(\*\*|__)(?=\S)(.{1,%d}?)(?<=\S)\1" % SPAN, re.S)
    _RE_STRIKE = re.compile(r"~~(?=\S)(.{1,%d}?)(?<=\S)~~" % SPAN, re.S)
    _RE_EM = re.compile(r"\*(?=[^\s*])(.{1,%d}?)(?<=[^\s*])\*" % SPAN, re.S)

    def inline(self, s, depth=0, links=True):
        out, buf, i, n = [], [], 0, len(s)

        def flush():
            if buf:
                out.append(esc("".join(buf)))
                del buf[:]

        while i < n:
            c = s[i]
            if c == "\\" and i + 1 < n and s[i + 1] in self._ESCAPABLE:
                buf.append(s[i + 1])
                i += 2
                continue
            if c == "\n":
                flush()
                out.append("<br>")
                i += 1
                continue
            m = None
            if c == "`":
                m = self._RE_CODE.match(s, i)
                if m:
                    flush()
                    out.append("<code>" + esc(m.group(2).strip("\n")) + "</code>")
                    i = m.end()
                    continue
            if c == "!" and s.startswith("![", i):
                m = self._RE_IMG.match(s, i)
                if m:
                    flush()
                    out.append(self.image(m.group(1), m.group(2)))
                    i = m.end()
                    continue
            if c == "[" and links:
                m = self._RE_LINK.match(s, i)
                if m:
                    url = safe_url(m.group(2))
                    flush()
                    inner = self.inline(m.group(1), depth + 1, links=False) if depth < 8 else esc(m.group(1))
                    if url:
                        out.append('<a href="' + esc(url) + '"' + self.link_attrs + '>' + inner + '</a>')
                    else:
                        out.append(inner)
                    i = m.end()
                    continue
            if links and c in "hHmM" and (i == 0 or not s[i - 1].isalnum()):
                m = self._RE_AUTO.match(s, i)
                if m:
                    raw = m.group(0).rstrip(".,;:!?)]")
                    url = safe_url(raw)
                    if url:
                        flush()
                        out.append('<a href="' + esc(url) + '"' + self.link_attrs + '>' + esc(raw) + '</a>')
                        i += len(raw)
                        continue
            if c in "*_" and depth < 8:
                m = self._RE_STRONG.match(s, i)
                if m and not (c == "_" and i > 0 and s[i - 1].isalnum()):
                    flush()
                    out.append("<strong>" + self.inline(m.group(2), depth + 1, links) + "</strong>")
                    i = m.end()
                    continue
                if c == "*":
                    m = self._RE_EM.match(s, i)
                    if m:
                        flush()
                        out.append("<em>" + self.inline(m.group(1), depth + 1, links) + "</em>")
                        i = m.end()
                        continue
            if c == "~" and depth < 8:
                m = self._RE_STRIKE.match(s, i)
                if m:
                    flush()
                    out.append("<del>" + self.inline(m.group(1), depth + 1, links) + "</del>")
                    i = m.end()
                    continue
            buf.append(c)
            i += 1
        flush()
        return "".join(out)

    def image(self, alt, src):
        url = self.img_resolver(src) if self.img_resolver else None
        alt = alt.strip()
        if not url:
            return '<span class="md-noimg">' + esc("[图片" + ("：" + alt if alt else "") + "]") + '</span>'
        self.images.append((src, url))
        return '<img src="' + esc(url) + '" alt="' + esc(alt) + '" loading="lazy" decoding="async">'

    # ---------------- 块 ----------------
    _RE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([A-Za-z0-9_+#.-]{0,20})\s*$")
    _RE_H = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t#]*$")
    _RE_HR = re.compile(r"^ {0,3}((\*[ \t]*){3,}|(-[ \t]*){3,}|(_[ \t]*){3,})$")
    _RE_QUOTE = re.compile(r"^ {0,3}> ?(.*)$")
    _RE_LI = re.compile(r"^( {0,12})([-*+]|\d{1,9}[.)])[ \t]+(.*)$")
    _RE_LI_EMPTY = re.compile(r"^( {0,12})([-*+]|\d{1,9}[.)])$")
    _RE_TSEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")

    def render(self, text):
        text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
        text = text.replace("\t", "    ")
        return self.blocks(text.split("\n"), 0)

    def _starts_block(self, line):
        return bool(self._RE_FENCE.match(line) or self._RE_H.match(line) or self._RE_HR.match(line)
                    or self._RE_QUOTE.match(line) or self._RE_LI.match(line) or self._media_match(line))

    def _media_match(self, line):
        """认得出的媒体行 → (kind, 标题, ref 解析结果)；否则 None（照旧当普通文字）。"""
        if self.media_resolver is None or "::" not in line:
            return None
        m = MEDIA_RE.match(line)
        if not m:
            return None
        r = media_ref(m.group(1), m.group(3))
        return (m.group(1), m.group(2).strip(), r) if r else None

    def media_block(self, kind, title, r):
        cap = esc(title) if title else ""
        if r[0] == "embed":
            e = r[1]
            self.frames.add(e["frame"])
            self.media.append(("embed", title, e["embed"]))
            name = title or e["name"]
            return ('<figure class="md-media md-embed' + (" md-embed-audio" if e["audio"] else "") + '">'
                    '<div class="md-embed-box"><iframe src="' + esc(e["embed"]) + '" title="' + esc(name) + '" loading="lazy" '
                    'sandbox="allow-scripts allow-same-origin allow-presentation allow-popups" '
                    'referrerpolicy="strict-origin-when-cross-origin" allow="fullscreen; encrypted-media; picture-in-picture" '
                    'allowfullscreen></iframe></div><figcaption>' + (cap + " · " if cap else "") + esc(e["name"]) + '</figcaption></figure>')
        url = self.media_resolver(kind, r)
        if url == "":
            return ""
        if not url:
            return '<p class="md-nomedia">' + esc("[" + KIND_NAME[kind] + ("：" + title if title else "") + "]") + '</p>'
        self.media.append((kind, title, url))
        if kind == "audio":
            return ('<figure class="md-media md-audio' + (" md-song" if r[0] == "song" else "") + '"><figcaption>♪ '
                    + (cap or "音频") + '</figcaption><audio controls preload="none" src="' + esc(url) + '"></audio></figure>')
        return ('<figure class="md-media md-video"><video controls preload="metadata" playsinline src="' + esc(url)
                + '"></video>' + ('<figcaption>' + cap + '</figcaption>' if cap else "") + '</figure>')

    def blocks(self, lines, depth):
        out, i, n = [], 0, len(lines)
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            m = self._RE_FENCE.match(line)
            if m:
                fence, lang = m.group(1), m.group(2)
                j, code = i + 1, []
                while j < n and not re.match(r"^ {0,3}" + re.escape(fence[0]) + "{%d,}\\s*$" % len(fence), lines[j]):
                    code.append(lines[j])
                    j += 1
                cls = (' class="lang-' + esc(lang.lower()) + '"') if lang else ""
                out.append("<pre><code" + cls + ">" + esc("\n".join(code)) + "</code></pre>")
                i = j + 1
                continue
            m = self._RE_H.match(line)
            if m:
                lv = min(6, len(m.group(1)) + 1)   # 正文里的 # 是二级标题（文章标题才是 h1）
                out.append("<h%d>%s</h%d>" % (lv, self.inline(m.group(2), 1), lv))
                i += 1
                continue
            if self._RE_HR.match(line):
                out.append("<hr>")
                i += 1
                continue
            m = self._RE_QUOTE.match(line)
            if m:
                q = []
                while i < n and lines[i].strip():
                    mm = self._RE_QUOTE.match(lines[i])
                    q.append(mm.group(1) if mm else lines[i])
                    i += 1
                inner = self.blocks(q, depth + 1) if depth < MAX_DEPTH else "<p>" + self.inline("\n".join(q)) + "</p>"
                out.append("<blockquote>" + inner + "</blockquote>")
                continue
            if self._RE_LI.match(line):
                html, i = self.list_block(lines, i, depth)
                out.append(html)
                continue
            if "|" in line and i + 1 < n and self._RE_TSEP.match(lines[i + 1]) and "-" in lines[i + 1]:
                html, i = self.table(lines, i)
                out.append(html)
                continue
            mm = self._media_match(line)
            if mm:
                out.append(self.media_block(*mm))
                i += 1
                continue
            para = [line.strip()]
            i += 1
            while i < n and lines[i].strip() and not self._starts_block(lines[i]):
                if "|" in lines[i] and i + 1 < n and self._RE_TSEP.match(lines[i + 1]) and "-" in lines[i + 1]:
                    break
                para.append(lines[i].strip())
                i += 1
            out.append("<p>" + self.inline("\n".join(para)) + "</p>")
        return "".join(out)

    def list_block(self, lines, i, depth):
        first = self._RE_LI.match(lines[i])
        base = len(first.group(1))
        ordered = first.group(2)[0].isdigit()
        start = int(first.group(2)[:-1]) if ordered else 1
        items, n = [], len(lines)

        def indent(x):
            return len(x) - len(x.lstrip(" "))
        while i < n:
            m = self._RE_LI.match(lines[i])
            if not m or len(m.group(1)) != base or m.group(2)[0].isdigit() != ordered:
                break
            content = [m.group(3)]
            i += 1
            while i < n:
                ln = lines[i]
                if not ln.strip():
                    nxt = lines[i + 1] if i + 1 < n else ""
                    if nxt.strip() and indent(nxt) > base:   # 空行后还缩进的算这一项的延续
                        content.append("")
                        i += 1
                        continue
                    break
                ind = indent(ln)
                if ind > base:                               # 缩进的内容（含嵌套列表）
                    content.append(ln[min(ind, base + 2):])
                    i += 1
                    continue
                if self._starts_block(ln):
                    break
                content.append(ln.strip())                   # 懒惰续行
                i += 1
            items.append(content)
        lis = []
        for c in items:
            head = c[0]
            box = ""
            t = re.match(r"^\[([ xX])\][ \t]+(.*)$", head)
            if t:
                box = '<span class="md-task">' + ("☑" if t.group(1) in "xX" else "☐") + '</span> '
                c = [t.group(2)] + c[1:]
            if depth >= MAX_DEPTH:
                inner = self.inline("\n".join(x for x in c if x is not None))
            else:
                inner = self.blocks(c, depth + 1)
                if inner.startswith("<p>") and inner.count("<p>") == 1:   # 紧凑列表：去掉段落
                    end = inner.index("</p>")
                    inner = inner[3:end] + inner[end + 4:]
            lis.append("<li>" + box + inner + "</li>")
        if ordered:
            tag = "<ol" + ((' start="%d"' % start) if start != 1 else "") + ">"
            return tag + "".join(lis) + "</ol>", i
        return "<ul>" + "".join(lis) + "</ul>", i

    def table(self, lines, i):
        def cells(row):
            row = row.strip()
            if row.startswith("|"):
                row = row[1:]
            if row.endswith("|") and not row.endswith("\\|"):
                row = row[:-1]
            return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]
        head = cells(lines[i])[:30]
        aligns = []
        for c in cells(lines[i + 1])[:len(head)]:
            c = c.strip()
            aligns.append("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":") else "left" if c.startswith(":") else "")
        aligns += [""] * (len(head) - len(aligns))

        def td(tag, txt, a):
            st = (' class="al-%s"' % a[0]) if a else ""     # 不用 style 属性：公开页 CSP 不允许内联样式属性
            return "<%s%s>%s</%s>" % (tag, st, self.inline(txt), tag)
        h = "<tr>" + "".join(td("th", c, aligns[k]) for k, c in enumerate(head)) + "</tr>"
        rows, j, n = [], i + 2, len(lines)
        while j < n and lines[j].strip() and "|" in lines[j] and len(rows) < 1000:
            cs = cells(lines[j])[:len(head)]
            cs += [""] * (len(head) - len(cs))
            rows.append("<tr>" + "".join(td("td", c, aligns[k]) for k, c in enumerate(cs)) + "</tr>")
            j += 1
        return ('<div class="md-table"><table><thead>' + h + "</thead><tbody>" + "".join(rows) + "</tbody></table></div>"), j


def render(text, img_resolver=None, public=False, media_resolver=None, info=None):
    """返回 (html, 用到的图片列表)。传了 info（dict）时另外填 frames（嵌入用到的 iframe 源）和 media。"""
    r = Renderer(img_resolver, media_resolver=media_resolver)
    html = r.render(text)
    if info is not None:
        info["frames"] = sorted(r.frames)
        info["media"] = r.media
    return html, r.images


_STRIP = [
    (re.compile(r"```.*?```", re.S), " "),
    (re.compile(r"^[ \t]{0,3}::(audio|video|embed)\[([^\]\n]{0,200})\]\([^()\s<>]{1,2000}\)[ \t]*$", re.M),
     lambda m: "[%s%s]" % (KIND_NAME[m.group(1)], ("：" + m.group(2).strip()) if m.group(2).strip() else "")),
    (re.compile(r"!\[([^\]]*)\]\([^)]*\)"), " "),
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"^ {0,3}#{1,6}\s*", re.M), ""),
    (re.compile(r"^ {0,3}>\s?", re.M), ""),
    (re.compile(r"^\s*([-*+]|\d+[.)])\s+(\[[ xX]\]\s+)?", re.M), ""),
    (re.compile(r"(\*\*|__|~~|`)"), ""),
    (re.compile(r"(?<!\w)\*(?!\s)|(?<!\s)\*(?!\w)"), ""),
    (re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$", re.M), " "),
    (re.compile(r"\|"), " "),
]


def plain(text, limit=160):
    """给列表摘要、og:description 用的纯文字。"""
    s = str(text or "")[:limit * 20]
    for rx, rep in _STRIP:
        s = rx.sub(rep, s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] + ("…" if len(s) > limit else "")
