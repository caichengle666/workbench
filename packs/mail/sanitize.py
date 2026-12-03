"""邮件 HTML 清洗（白名单，html.parser，纯标准库）。

清洗后的 HTML 只在沙箱 iframe 里显示（响应头 CSP sandbox、没有 allow-scripts / allow-same-origin，
default-src 'none'），这里是第二道防线：
- 标签白名单；script / iframe / object / embed / form 控件 / svg / math / meta / link / base 等连内容一起丢；
  不认识的标签只丢标签、保留文字。
- 属性白名单；on* 事件、id、name、srcset、formaction、xmlns 之类一律丢。
- 链接只认 http / https / mailto / tel，一律 target=_blank rel="noopener noreferrer nofollow"。
- 图片：cid: 换成已存的内联图（data: URI）；data:image/（png|jpeg|gif|webp|bmp） 留下（有大小上限）；
  http(s) 远程图默认拦掉（追踪像素、泄露已读），只有用户点「显示图片」时才留（allow_remote=True）。
- CSS（style 属性和 <style>）：去掉 expression()、behavior、-moz-binding、@import、javascript:，
  url() 只在允许远程图时保留 http(s)/data:image，否则换成 none。
返回 (清洗后的 HTML, 拦掉的远程图片数)。
"""
import base64
import html
import re
from html.parser import HTMLParser

ALLOWED = {
    "a", "abbr", "address", "article", "b", "bdi", "bdo", "big", "blockquote", "br", "caption", "center", "cite", "code",
    "col", "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt", "em", "figcaption", "figure", "font", "footer",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "i", "img", "ins", "kbd", "label", "li", "main", "mark", "nav",
    "ol", "p", "pre", "q", "rp", "rt", "ruby", "s", "samp", "section", "small", "span", "strike", "strong", "sub",
    "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "time", "tr", "tt", "u", "ul", "var", "wbr",
}
VOID = {"br", "hr", "img", "col", "wbr"}
# 连同里面的内容一起丢
DROP = {"script", "noscript", "iframe", "frame", "frameset", "object", "embed", "applet", "template", "svg", "math",
        "title", "head", "meta", "link", "base", "input", "button", "select", "textarea", "option", "optgroup",
        "datalist", "keygen", "output", "audio", "video", "source", "track", "canvas", "map", "area", "param",
        "xml", "portal", "dialog", "picture", "slot"}
# 不允许嵌套的「容器」标签：html/body 只丢标签
UNWRAP = {"html", "body", "form", "fieldset", "legend", "o:p", "center"}

GLOBAL_ATTRS = {"style", "class", "title", "dir", "lang", "align", "valign", "width", "height", "bgcolor", "color",
                "border"}
TAG_ATTRS = {
    "a": {"href"},
    "img": {"src", "alt", "hspace", "vspace"},
    "font": {"face", "size"},
    "table": {"cellpadding", "cellspacing", "summary", "background", "rules", "frame"},
    "td": {"colspan", "rowspan", "nowrap", "background", "headers", "scope", "abbr"},
    "th": {"colspan", "rowspan", "nowrap", "background", "headers", "scope", "abbr"},
    "tr": {"background"},
    "tbody": {"background"}, "thead": {"background"}, "tfoot": {"background"},
    "col": {"span"}, "colgroup": {"span"},
    "ol": {"start", "type", "reversed"}, "ul": {"type"}, "li": {"value", "type"},
    "blockquote": {"cite"}, "q": {"cite"}, "del": {"cite", "datetime"}, "ins": {"cite", "datetime"},
    "time": {"datetime"}, "details": {"open"}, "div": {"background"},
}
URL_SCHEMES = ("http://", "https://", "mailto:", "tel:")
DATA_IMG = re.compile(r"data:image/(png|jpe?g|gif|webp|bmp);base64,[A-Za-z0-9+/=\s]+\Z", re.I)
DATA_IMG_MAX = 2 * 1024 * 1024
OUT_MAX = 3 * 1024 * 1024
DEPTH_MAX = 200
_CSS_BAD = re.compile(r"expression\s*\(|behavio(u)?r\s*:|-moz-binding|javascript\s*:|vbscript\s*:|@import|"
                      r"@charset|@namespace|\\[0-9a-f]{1,6}|position\s*:\s*fixed", re.I)
_CSS_URL = re.compile(r"url\s*\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _clean_url(u):
    u = _CTRL.sub("", html.unescape(str(u or ""))).strip()
    return re.sub(r"\s+", "", u) if u.lower().startswith(("http", "mailto:", "tel:", "data:", "cid:")) else u


def sanitize_css(css, allow_remote, counter):
    css = _CTRL.sub("", str(css or ""))
    # 注释里能藏东西：先去掉
    css = re.sub(r"/\*.*?\*/", " ", css, flags=re.S)
    if _CSS_BAD.search(css):
        css = _CSS_BAD.sub("x-blocked:", css)

    def fix(m):
        u = m.group(2).strip()
        low = u.lower()
        if low.startswith("data:image/") and DATA_IMG.match(u) and len(u) <= DATA_IMG_MAX:
            return "url(%s)" % u
        if low.startswith(("http://", "https://")):
            if allow_remote:
                return 'url("%s")' % u.replace('"', "%22").replace("\\", "%5C").replace("\n", "")
            counter[0] += 1
            return "none"
        return "none"
    css = _CSS_URL.sub(fix, css)
    return css.replace("<", "").replace(">", "")


class _Clean(HTMLParser):
    def __init__(self, allow_remote, inline):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.allow_remote = allow_remote
        self.inline = inline or {}
        self.out = []
        self.size = 0
        self.drop = 0          # 正在丢弃的标签层数（DROP 内部）
        self.drop_tag = []
        self.stack = []
        self.in_style = False
        self.style_buf = []
        self.blocked = [0]

    def _w(self, s):
        if self.size < OUT_MAX:
            self.out.append(s)
            self.size += len(s)

    def _img_src(self, v):
        u = _clean_url(v)
        low = u.lower()
        if low.startswith("cid:"):
            cid = u[4:].strip("<>")
            hit = self.inline.get(cid)
            if hit:
                mime, data = hit
                return "data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii"))
            return None
        if low.startswith("data:image/"):
            return u if DATA_IMG.match(u) and len(u) <= DATA_IMG_MAX else None
        if low.startswith(("http://", "https://")) or low.startswith("//"):
            if self.allow_remote:
                return ("https:" + u) if u.startswith("//") else u
            self.blocked[0] += 1
            return None
        return None

    def _attrs(self, tag, attrs):
        ok = GLOBAL_ATTRS | TAG_ATTRS.get(tag, set())
        out = []
        for k, v in attrs:
            k = (k or "").lower()
            if k not in ok or v is None and k not in ("nowrap", "open", "reversed"):
                continue
            v = "" if v is None else str(v)
            if k == "style":
                v = sanitize_css(v, self.allow_remote, self.blocked)
                if not v.strip():
                    continue
            elif k == "href":
                u = _clean_url(v)
                if not u.lower().startswith(URL_SCHEMES):
                    continue
                v = u
            elif k == "background":
                src = self._img_src(v)
                if not src:
                    continue
                v = src
            elif k == "src":
                src = self._img_src(v)
                if not src:
                    continue
                v = src
            elif k in ("cite",):
                u = _clean_url(v)
                if not u.lower().startswith(("http://", "https://")):
                    continue
                v = u
            else:
                v = _CTRL.sub("", v)[:500]
            out.append((k, v))
        if tag == "a" and any(k == "href" for k, _ in out):
            out.append(("target", "_blank"))
            out.append(("rel", "noopener noreferrer nofollow"))
        if tag == "img" and not any(k == "src" for k, _ in out):
            return None
        return out

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.drop:
            if tag in DROP and tag not in VOID and tag not in ("meta", "link", "base", "input", "source", "track",
                                                                 "param", "area", "keygen"):
                self.drop += 1
            return
        if tag == "style":
            self.in_style = True
            self.style_buf = []
            return
        if tag in DROP:
            if tag not in ("meta", "link", "base", "input", "source", "track", "param", "area", "keygen", "img"):
                self.drop = 1
            return
        if tag in UNWRAP or tag not in ALLOWED:
            return
        if len(self.stack) >= DEPTH_MAX and tag not in VOID:
            return
        a = self._attrs(tag, attrs)
        if a is None:
            return
        self._w("<" + tag + "".join(' %s="%s"' % (k, html.escape(v, quote=True)) for k, v in a) + ">")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if tag in VOID:
            self.handle_starttag(tag, attrs)
        else:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.drop:
            if tag in DROP:
                self.drop -= 1
            return
        if tag == "style":
            if self.in_style:
                css = sanitize_css("".join(self.style_buf), self.allow_remote, self.blocked)
                if css.strip():
                    self._w("<style>" + css.replace("</", "<\\/") + "</style>")
            self.in_style = False
            return
        if tag in VOID or tag not in self.stack:
            return
        while self.stack:
            t = self.stack.pop()
            self._w("</" + t + ">")
            if t == tag:
                break

    def handle_data(self, data):
        if self.drop:
            return
        if self.in_style:
            self.style_buf.append(data)
            return
        self._w(html.escape(_CTRL.sub("", data), quote=False))

    def handle_comment(self, data):
        return

    def handle_decl(self, decl):
        return

    def handle_pi(self, data):
        return

    def unknown_decl(self, data):
        return

    def result(self):
        while self.stack:
            self._w("</" + self.stack.pop() + ">")
        return "".join(self.out)


def sanitize_html(src, allow_remote=False, inline=None):
    p = _Clean(bool(allow_remote), inline)
    try:
        p.feed(str(src or ""))
        p.close()
    except Exception:
        pass
    return p.result(), p.blocked[0]


def text_to_html(text):
    """纯文字邮件 -> 安全 HTML：转义、保留换行，网址变成链接。"""
    t = html.escape(str(text or ""), quote=False)

    def link(m):
        u = m.group(0)
        return '<a href="%s" target="_blank" rel="noopener noreferrer nofollow">%s</a>' % (u.replace('"', "%22"), u)
    t = re.sub(r"https?://[^\s<>\"']{3,500}", link, t)
    return '<div class="wbm-plain">' + t + "</div>"


DOC_CSS = ("html{background:#fff}body{margin:0;padding:14px 16px;color:#1e293b;background:#fff;"
           "font:14px/1.65 -apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;"
           "overflow-wrap:anywhere;word-break:break-word}img{max-width:100%;height:auto}table{max-width:100%}"
           "pre{white-space:pre-wrap}.wbm-plain{white-space:pre-wrap}a{color:#0f766e}"
           "blockquote{margin:0 0 0 .6em;padding-left:.8em;border-left:3px solid #cbd5e1;color:#475569}")


def document(body_html):
    return ('<!doctype html><html><head><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<style>' + DOC_CSS + '</style></head><body>' + body_html + '</body></html>')


def csp(allow_remote):
    img = "data:" + (" https: http:" if allow_remote else "")
    return ("sandbox allow-popups allow-popups-to-escape-sandbox; default-src 'none'; style-src 'unsafe-inline'; "
            "img-src %s; font-src data:; form-action 'none'; base-uri 'none'; frame-ancestors 'self'" % img)
