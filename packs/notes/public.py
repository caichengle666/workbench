"""随手记公开分享页：/n/<token>（不要登录、只读）。

挂在内核 public_get(prefix=True) 的 "/n/" 前缀下，只认下面几个地址，其余一律 404：
  /n/<token>                 文章页（服务端安全渲染 Markdown）
  /n/<token>/img/<图片 id>   本篇的图片（图片归属必须是这一篇）
  /n/<token>/audio           本篇配乐（服务端代理 Navidrome，支持 Range，只能放这一首）
  /n/<token>/art             配乐封面
  /n/<token>/media/<id>      正文里插入的音频/视频（归属本篇且正文里引用到，Range）
  /n/<token>/song/<曲目 id>  正文里插入的曲库歌曲（正文里有 ::audio[…](song:<id>) 才放，服务端代理 Navidrome）
  /n/-/cover.png             默认分享封面（600×600，随包附带）
安全：CSP（脚本/样式只认本页 nonce，图片/音频只认同源）、nosniff、noindex、no-referrer（token 不经 Referer 外泄）、
不缓存（关掉分享后旧链接立刻 404）。页面里不出现工作台名称、地址或任何其他接口。
"""
import os
import re
import secrets

from packs.notes import core, embed, md, media, music, wechat

STATIC = os.path.join(os.path.dirname(__file__), "static")
_PATH = re.compile(r"/n/([A-Za-z0-9_-]{1,64})(?:/(img/([0-9a-f]{32})|audio|art|media/([0-9a-f]{32})|song/([A-Za-z0-9_.:-]{1,256})))?/?")
_CODE_JS = []


def code_js():
    """static/notes-code.js（代码块高亮 + 复制按钮），公开页用 nonce 内联同一份脚本。"""
    if not _CODE_JS:
        try:
            with open(os.path.join(STATIC, "notes-code.js"), encoding="utf-8") as f:
                _CODE_JS.append(f.read().replace("</", "<\\/"))
        except OSError:
            _CODE_JS.append("")
    return _CODE_JS[0]

CSS = """
:root{--bg:#f6f5f1;--card:#fff;--ink:#1f2933;--mute:#6b7280;--line:#e7e5df;--acc:#0f766e;--code:#f2f1ec}
@media (prefers-color-scheme:dark){:root{--bg:#0f141c;--card:#161d29;--ink:#e5e7eb;--mute:#9aa3b2;--line:#253041;--acc:#2dd4bf;--code:#1c2432}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.85 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif;word-wrap:break-word;overflow-wrap:anywhere}
.wxc{display:none}
.pg{max-width:720px;margin:0 auto;padding:20px 16px 40px}
article{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:26px 22px 30px;box-shadow:0 10px 30px rgba(15,23,42,.06)}
.hero{display:block;width:100%;height:auto;max-height:380px;object-fit:cover;border-radius:12px;margin:0 0 18px;background:var(--code)}
.cat{display:inline-block;font-size:12.5px;line-height:22px;padding:0 10px;border-radius:999px;background:rgba(15,118,110,.1);color:var(--acc);font-weight:600}
h1{font-size:26px;line-height:1.4;margin:10px 0 6px;letter-spacing:.01em}
.meta{color:var(--mute);font-size:13.5px;display:flex;flex-wrap:wrap;gap:4px 12px}
.meta .tg{color:var(--acc)}
.music{display:flex;align-items:center;gap:12px;margin:18px 0 6px;padding:12px;border:1px solid var(--line);border-radius:14px;background:var(--code)}
.music .art{width:56px;height:56px;border-radius:10px;object-fit:cover;flex:none;background:var(--line)}
.music .mi{flex:1;min-width:0}.music b{display:block;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.music small{display:block;color:var(--mute);font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.music audio{display:block;width:100%;height:40px;margin-top:6px}
.music.gone{display:none}
.md{margin-top:18px}
.md p{margin:0 0 1em}.md h2,.md h3,.md h4,.md h5,.md h6{line-height:1.45;margin:1.5em 0 .6em}.md h2{font-size:22px}.md h3{font-size:19px}.md h4,.md h5,.md h6{font-size:17px}
.md a{color:var(--acc);text-decoration:underline;text-underline-offset:3px}
.md img{display:block;max-width:100%;height:auto;margin:14px auto;border-radius:10px}
.md blockquote{margin:1em 0;padding:4px 14px;border-left:4px solid var(--acc);color:var(--mute);background:var(--code);border-radius:0 10px 10px 0}
.md code{font:14px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--code);padding:1px 5px;border-radius:5px}
.md pre{background:var(--code);padding:12px 14px;border-radius:10px;overflow:auto;-webkit-overflow-scrolling:touch}
.md pre code{padding:0;background:none;white-space:pre}
.md blockquote>:last-child,.md li>:last-child{margin-bottom:0}.md ul,.md ol{padding-left:1.4em;margin:0 0 1em}.md li{margin:.2em 0}
.md hr{border:0;border-top:1px solid var(--line);margin:1.6em 0}
.md-table{overflow-x:auto;-webkit-overflow-scrolling:touch;margin:0 0 1em}
.md table{border-collapse:collapse;min-width:100%;font-size:15px}.md th,.md td{border:1px solid var(--line);padding:6px 10px;text-align:left}
.md th{background:var(--code)}.md .al-c{text-align:center}.md .al-r{text-align:right}
.md-noimg,.md-nomedia{color:var(--mute);font-size:14px}.md-task{color:var(--acc)}
.md-media{margin:16px 0;padding:0;min-width:0}.md-media figcaption{color:var(--mute);font-size:13.5px;margin:6px 2px}
.md-audio{padding:10px 12px;border:1px solid var(--line);border-radius:12px;background:var(--code)}
.md-audio figcaption{margin:0 0 6px;color:var(--ink);font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.md-audio audio{display:block;width:100%;height:40px}
.md-video video{display:block;width:100%;max-height:70vh;border-radius:10px;background:#000}
.md-embed-box{position:relative;width:100%;aspect-ratio:16/9;border-radius:10px;overflow:hidden;background:var(--code)}
.md-embed-audio .md-embed-box{aspect-ratio:auto;height:86px}
.md-embed-box iframe{position:absolute;inset:0;width:100%;height:100%;border:0}
.md-media.gone{display:none}
.md-code{position:relative;margin:0 0 1em}.md-code pre{margin:0}
.md-code-bar{display:flex;align-items:center;gap:8px;justify-content:flex-end;position:absolute;top:6px;right:8px}
.md-code-lang{font-size:11.5px;color:var(--mute);text-transform:lowercase}
.md-copy{font:12px/1 inherit;border:1px solid var(--line);background:var(--card);color:var(--mute);border-radius:6px;padding:4px 8px;cursor:pointer}
.md-code pre{padding-top:30px}
.tk-k{color:#7c3aed}.tk-s{color:#0f766e}.tk-c{color:#8a8f98;font-style:italic}.tk-n{color:#c2410c}.tk-t{color:#2563eb}
@media (prefers-color-scheme:dark){.tk-k{color:#c4b5fd}.tk-s{color:#5eead4}.tk-n{color:#fdba74}.tk-t{color:#93c5fd}}
footer{text-align:center;color:var(--mute);font-size:12.5px;margin-top:18px}
@media (max-width:480px){body{font-size:16.5px}.pg{padding:12px 10px 28px}article{padding:20px 16px 24px;border-radius:14px}h1{font-size:23px}}
"""


def base_url(h):
    b = public_url()
    if b:
        return b
    host = h.headers.get("Host", "") or "localhost"
    if not re.fullmatch(r"[A-Za-z0-9.:\[\]-]{1,255}", host):
        host = "localhost"
    proto = "https" if (h.headers.get("X-Forwarded-Proto") == "https" or "https" in h.headers.get("CF-Visitor", "")) else "http"
    return proto + "://" + host


def _headers(h, code, ctype, length, extra=()):
    h.send_response(code)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(length))
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
    h.send_header("Referrer-Policy", "no-referrer")
    for k, v in extra:
        h.send_header(k, v)
    h.end_headers()


def not_found(h, msg="这个分享链接已失效或不存在"):
    nonce = secrets.token_urlsafe(12)
    body = ('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="robots" content="noindex,nofollow"><title>链接已失效</title><style nonce="%s">'
            'body{margin:0;font:16px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#f6f5f1;color:#1f2933;'
            'display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center;padding:20px}'
            '@media (prefers-color-scheme:dark){body{background:#0f141c;color:#e5e7eb}}</style></head>'
            '<body><div><h2>%s</h2><p>可能已被作者关闭，或者链接复制不完整。</p></div></body></html>') % (nonce, md.esc(msg))
    b = body.encode("utf-8")
    _headers(h, 404, "text/html; charset=utf-8", len(b), [("Content-Security-Policy", "default-src 'none'; style-src 'nonce-%s'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % nonce)])
    if h.command != "HEAD":
        h.wfile.write(b)


def handle(h, u, q):
    """public_get 前缀 /n/ 的入口。"""
    path = u.path
    if path == "/n/-/cover.png":
        return _default_cover(h)
    m = _PATH.fullmatch(path)
    if not m:
        return not_found(h)
    token, sub, imgid, mid, sid = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
    it = core.find_by_token(token)
    if not it:
        return not_found(h)
    if not sub:
        return page(h, it, token)
    if imgid:
        return _image(h, it, imgid)
    if mid:
        mm = media.meta(mid)
        if not mm or mm.get("owner") != it["id"] or mid not in media.item_media_ids(it):   # 只给本篇引用的
            return not_found(h, "文件不存在")
        return media.serve(h, mm, public=True)
    if sid:
        if sid not in _song_refs(it):
            return not_found(h, "文件不存在")
        return music.stream(h, sid)
    song = it.get("song") or {}
    if sub == "audio":
        if not song.get("id"):
            return not_found(h, "这篇没有配乐")
        return music.stream(h, song["id"])
    if sub == "art":
        return music.cover(h, song.get("coverArt") or "")
    return not_found(h)


def _default_cover(h):
    try:
        with open(os.path.join(STATIC, "default-cover.png"), "rb") as f:
            b = f.read()
    except OSError:
        return not_found(h)
    h.send_response(200)
    h.send_header("Content-Type", "image/png")
    h.send_header("Content-Length", str(len(b)))
    h.send_header("Cache-Control", "public, max-age=86400")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.end_headers()
    h.wfile.write(b)


def _song_refs(it):
    return {r[1] for kind, _t, _ref, r in md.media_lines(it.get("body") or "") if r[0] == "song"}


def _image(h, it, imgid):
    m = core.img_meta(imgid)
    if not m or m.get("owner") != it["id"] or core.is_media(m):      # 只给本篇的图
        return not_found(h, "图片不存在")
    try:
        with open(core.img_path(imgid), "rb") as f:
            b = f.read()
    except OSError:
        return not_found(h, "图片不存在")
    h.send_response(200)
    h.send_header("Content-Type", m.get("mime") or "application/octet-stream")
    h.send_header("Content-Length", str(len(b)))
    h.send_header("Cache-Control", "private, no-cache")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
    h.send_header("X-Robots-Tag", "noindex")
    h.send_header("Referrer-Policy", "no-referrer")
    h.end_headers()
    h.wfile.write(b)


def page_html(it, token, base, wx=None):
    """生成公开页 HTML（纯函数，测试直接调）。返回 (html, nonce)。"""
    nonce = secrets.token_urlsafe(16)
    pre = "/n/" + token

    def resolver(src):
        mm = core.IMG_URL_RE.fullmatch((src or "").strip())
        if not mm:
            return None
        im = core.img_meta(mm.group(1))
        if not im or im.get("owner") != it["id"] or core.is_media(im):
            return None
        return pre + "/img/" + mm.group(1)

    def mresolver(kind, r):
        if r[0] == "upload":
            mm = media.meta(r[1])
            if not mm or mm.get("owner") != it["id"] or mm.get("kind") != kind:
                return None
            return pre + "/media/" + r[1]
        if r[0] == "song":
            return (pre + "/song/" + r[1]) if music.available(r[1]) else ""     # 曲库连不上：整块不显示
        return None
    info = {}
    body_html, _imgs = md.render(it.get("body") or "", resolver, media_resolver=mresolver, info=info)
    title = it.get("title") or md.plain(it.get("body") or "", 30) or "随手记"
    desc = md.plain(it.get("body") or "", 120) or title
    cover_id, chosen = core.cover_for(it)
    cover_abs = base + (pre + "/img/" + cover_id if cover_id else "/n/-/cover.png")
    cover_rel = (pre + "/img/" + cover_id) if cover_id else "/n/-/cover.png"
    page_url = base + pre
    cat = core.cat_name(it.get("cat"))
    tags = "".join('<span class="tg">#%s</span>' % md.esc(t) for t in (it.get("tags") or []))
    song = it.get("song") or {}
    player = ""
    if song.get("id") and music.available(song["id"]):
        art = ('<img class="art" src="%s/art" alt="" width="56" height="56">' % pre) if song.get("coverArt") else ""
        player = ('<section class="music" id="mu" aria-label="配乐">%s<div class="mi"><b>%s</b><small>%s</small>'
                  '<audio id="au" controls preload="none" src="%s/audio"></audio></div></section>') % (
            art, md.esc("♪ " + (song.get("title") or "配乐")), md.esc(" · ".join(x for x in (song.get("artist"), song.get("album")) if x) or "点播放键收听"),
            pre)
    hero = ('<img class="hero" src="%s" alt="%s" width="600" height="600">' % (md.esc(cover_rel), md.esc(title))) if chosen else \
        ('<div class="wxc"><img src="%s" alt="" width="600" height="600"></div>' % md.esc(cover_rel))
    scripts, script_src = "", ""
    if player:
        scripts += ("(function(){var a=document.getElementById('au'),m=document.getElementById('mu');"
                    "if(a&&m){a.addEventListener('error',function(){m.className+=' gone';});}})();")
    if info.get("media") or "<pre><code" in body_html:
        scripts += code_js() + "if(window.NBCode){NBCode.enhance(document);NBCode.media(document);}"
    if wx:
        script_src = " " + wechat.SDK_URL
        cfg = {"debug": False, "appId": wx["appId"], "timestamp": int(wx["timestamp"]), "nonceStr": wx["nonceStr"],
               "signature": wx["signature"], "jsApiList": ["updateAppMessageShareData", "updateTimelineShareData"]}
        share = {"title": title, "desc": desc, "link": page_url, "imgUrl": cover_abs}
        import json
        scripts_wx = ("(function(){if(!window.wx)return;var s=%s;wx.config(%s);wx.ready(function(){"
                      "try{wx.updateAppMessageShareData(s);wx.updateTimelineShareData({title:s.title,link:s.link,imgUrl:s.imgUrl});}catch(e){}});"
                      "wx.error(function(){});})();") % (
            json.dumps(share, ensure_ascii=False).replace("</", "<\\/"), json.dumps(cfg).replace("</", "<\\/"))
    else:
        scripts_wx = ""
    when = it.get("date") or ""
    h = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">',
         '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">',
         '<meta name="robots" content="noindex,nofollow,noarchive"><meta name="referrer" content="no-referrer">',
         '<meta name="format-detection" content="telephone=no">',
         '<title>%s</title>' % md.esc(title),
         '<meta name="description" content="%s">' % md.esc(desc),
         '<meta property="og:type" content="article">',
         '<meta property="og:title" content="%s">' % md.esc(title),
         '<meta property="og:description" content="%s">' % md.esc(desc),
         '<meta property="og:image" content="%s">' % md.esc(cover_abs),
         '<meta property="og:url" content="%s">' % md.esc(page_url),
         '<meta itemprop="name" content="%s">' % md.esc(title),
         '<meta itemprop="description" content="%s">' % md.esc(desc),
         '<meta itemprop="image" content="%s">' % md.esc(cover_abs),
         '<meta name="twitter:card" content="summary">',
         '<style nonce="%s">%s</style></head><body>' % (nonce, CSS),
         "" if chosen else hero,                      # 没自选封面：body 最前面放一张隐藏（父元素 display:none）的封面给微信取图
         '<main class="pg"><article>',
         hero if chosen else "",                      # 自选封面：文章最上面显示出来（仍是页面第一张图）
         '<header><span class="cat">%s</span><h1>%s</h1><div class="meta"><span>%s</span>%s</div></header>' % (
             md.esc(cat), md.esc(title), md.esc(when), tags),
         player,
         '<div class="md">%s</div>' % body_html,
         '</article><footer>只读分享 · 随手记</footer></main>']
    if script_src:
        h.append('<script src="%s" nonce="%s"></script>' % (wechat.SDK_URL, nonce))
    if scripts or scripts_wx:
        h.append('<script nonce="%s">%s%s</script>' % (nonce, scripts, scripts_wx))
    h.append('</body></html>')
    if info.get("frames"):
        return "".join(h), nonce, bool(script_src), info["frames"]
    return "".join(h), nonce, bool(script_src)


def csp(nonce, wx=False, frames=()):
    src = (" " + wechat.SDK_URL) if wx else ""
    fr = ("frame-src %s; " % " ".join(f for f in frames if f in embed.FRAME_HOSTS.values())) if frames else ""
    return ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'nonce-%s'; script-src 'nonce-%s'%s; "
            "%sbase-uri 'none'; form-action 'none'; frame-ancestors 'none'" % (nonce, nonce, src, fr))


def page(h, it, token):
    base = base_url(h)
    wx = None
    if wechat.configured():
        try:
            wx = wechat.config_for(base + h.path.split("#", 1)[0])
        except Exception:
            wx = None
    r = page_html(it, token, base, wx)
    html, nonce, has_wx = r[:3]
    frames = r[3] if len(r) > 3 else ()
    b = html.encode("utf-8")
    _headers(h, 200, "text/html; charset=utf-8", len(b), [("Content-Security-Policy", csp(nonce, has_wx, frames))])
    h.wfile.write(b)
    core.record_view(it["id"], token)


from wbcore.agent import public_url  # noqa: E402
