"""文件快传页面（服务端只出骨架，列表由 static/files.js 拉 /api/files/list 渲染；剪贴板分段由 static/files-clip.js 拉 /api/files/clip）。"""
from wbcore.util import esc_attr

ASSET_VER = "20261202ag3"   # 改了 static/files.js / files-clip.js / files.css 记得改这里


CLIP_HTML = (
    '<section class="fq-clip" id="fqClipView" aria-label="剪贴板"%s>'
    '<div class="fq-cin" id="fqCin">'
    '<textarea id="fqClipText" class="fq-ctext" rows="4" spellcheck="false" aria-label="要发到剪贴板的文字" '
    'placeholder="粘贴文字或截图（Ctrl/⌘+V），点「发送」；手机上点「粘贴并发送」。也可以把图片拖进来。"></textarea>'
    '<div class="fq-cbar"><span class="fq-chint" id="fqClipHint" role="status"></span>'
    '<button type="button" class="fq-btn" id="fqClipPaste">粘贴并发送</button>'
    '<button type="button" class="fq-btn pri" id="fqClipSend">发送</button></div></div>'
    '<div class="fq-ctools"><span class="fq-seln" id="fqClipCount"></span>'
    '<button type="button" class="fq-btn sm danger" id="fqClipClear">清空未置顶</button></div>'
    '<div class="fq-clist" id="fqClipList" aria-live="polite"><div class="fq-empty wb-sub-pill">正在加载…</div></div>'
    '<p class="fq-foot wb-sub-pill" id="fqClipFoot"></p></section>')


def files_html(focus="", view=""):
    focus = focus if isinstance(focus, str) and len(focus) == 32 and all(c in "0123456789abcdef" for c in focus) else ""
    tab = "clip" if view == "clip" else "files"
    on = lambda t: (' class="on" aria-current="page"' if t == tab else '')   # noqa: E731
    return ('<link rel="stylesheet" href="/static/files.css?v=' + ASSET_VER + '">'
            '<div class="fq" id="fqApp" data-focus="' + esc_attr(focus) + '" data-tab="' + tab + '">'
            '<nav class="seg-tabs fq-tabs" id="fqTabs" aria-label="文件快传分段">'
            '<a href="/?mode=files" data-tab="files"' + on("files") + '>文件</a>'
            '<a href="/?mode=files&amp;view=clip" data-tab="clip"' + on("clip") + '>剪贴板</a></nav>'
            '<header class="fq-head"><div class="fq-head-t"><h2>文件快传</h2>'
            '<p class="fq-sub wb-sub-pill" id="fqSub">手机和电脑之间传文件，到期自动清理</p></div>'
            '<button type="button" class="fq-btn" id="fqSetBtn" aria-haspopup="dialog">设置</button></header>'
            '<div class="fq-files" id="fqFilesView"' + (' hidden' if tab == "clip" else '') + '>'
            '<section class="fq-drop" id="fqDrop" tabindex="0" aria-label="上传文件：拖到这里、点选择文件，或粘贴截图">'
            '<svg class="fq-drop-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15V4M7.5 8.5 12 4l4.5 4.5"/><path d="M4 14v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/></svg>'
            '<div class="fq-drop-t"><b>拖文件到这里</b><span class="fq-pc">，或按 Ctrl+V 粘贴截图</span></div>'
            '<div class="fq-drop-b"><button type="button" class="fq-btn pri" id="fqPick">选择文件</button>'
            '<button type="button" class="fq-btn" id="fqCam">拍照</button></div>'
            '<input type="file" id="fqInput" multiple hidden>'
            '<input type="file" id="fqCamInput" accept="image/*" capture="environment" hidden></section>'
            '<section class="fq-queue" id="fqQueue" aria-label="上传队列" hidden></section>'
            '<div class="fq-tools"><input type="search" id="fqSearch" class="fq-search" placeholder="按名称搜索" aria-label="按名称搜索" maxlength="80">'
            '<div class="fq-chips" id="fqChips" role="group" aria-label="筛选">'
            '<button type="button" class="chip on" data-kind="">全部</button><button type="button" class="chip" data-kind="image">图片</button>'
            '<button type="button" class="chip" data-kind="doc">文档</button><button type="button" class="chip" data-kind="media">音视频</button>'
            '<button type="button" class="chip" data-kind="other">其他</button><button type="button" class="chip" data-kind="pinned">永久保存</button></div></div>'
            '<div class="fq-selbar" id="fqSelbar"><label class="fq-all"><input type="checkbox" id="fqAll"> 全选</label>'
            '<span class="fq-seln" id="fqSelN">未选择</span>'
            '<button type="button" class="fq-btn" id="fqAskSel" disabled>交给 Agent</button>'
            '<button type="button" class="fq-btn danger" id="fqDelSel" disabled>删除所选</button></div>'
            '<div class="fq-list" id="fqList" aria-live="polite"><div class="fq-empty wb-sub-pill">正在加载…</div></div>'
            '<p class="fq-foot wb-sub-pill" id="fqFoot"></p></div>'
            + (CLIP_HTML % (' hidden' if tab != "clip" else '')) +
            # 预览
            '<div class="fq-mask" id="fqPvMask" aria-hidden="true"><div class="fq-dlg wb-solid fq-pv" id="fqPvBox" role="dialog" aria-modal="true" aria-labelledby="fqPvTitle">'
            '<div class="fq-dlg-h"><div class="fq-dlg-ht"><h3 id="fqPvTitle"></h3><div class="fq-dlg-sub" id="fqPvSub"></div></div>'
            '<button type="button" class="fq-x" data-close aria-label="关闭">×</button></div>'
            '<div class="fq-pv-body" id="fqPvBody"></div>'
            '<div class="fq-dlg-f"><a class="fq-btn" id="fqPvDl" href="#">下载</a><button type="button" class="fq-btn pri" id="fqPvAsk">交给 Agent</button></div></div></div>'
            # 确认
            '<div class="fq-mask" id="fqCfMask" aria-hidden="true"><div class="fq-dlg wb-solid fq-cf" id="fqCfBox" role="alertdialog" aria-modal="true" aria-labelledby="fqCfTitle">'
            '<div class="fq-dlg-h"><h3 id="fqCfTitle">删除文件</h3><button type="button" class="fq-x" data-close aria-label="关闭">×</button></div>'
            '<div class="fq-cf-body" id="fqCfBody"></div>'
            '<div class="fq-dlg-f"><button type="button" class="fq-btn" data-close>取消</button><button type="button" class="fq-btn danger-solid" id="fqCfOk">删除</button></div></div></div>'
            # 设置
            '<div class="fq-mask" id="fqStMask" aria-hidden="true"><div class="fq-dlg wb-solid fq-st" id="fqStBox" role="dialog" aria-modal="true" aria-labelledby="fqStTitle">'
            '<div class="fq-dlg-h"><h3 id="fqStTitle">文件快传设置</h3><button type="button" class="fq-x" data-close aria-label="关闭">×</button></div>'
            '<div class="fq-st-body">'
            '<label class="fq-field"><span>单个文件上限（MB）</span><input type="number" id="fqStMax" min="1" max="4096" step="1" inputmode="numeric"></label>'
            '<label class="fq-field"><span>保留天数（到期自动删除，永久保存的不删）</span><input type="number" id="fqStDays" min="1" max="3650" step="1" inputmode="numeric"></label>'
            '<label class="fq-field"><span>磁盘保留余量（MB，不够就拒绝上传）</span><input type="number" id="fqStRes" min="0" max="1048576" step="1" inputmode="numeric"></label>'
            '<label class="fq-field"><span>剪贴板保留天数（0 = 不过期，置顶的不过期）</span><input type="number" id="fqStClipDays" min="0" max="365" step="1" inputmode="numeric"></label>'
            '<label class="fq-check"><input type="checkbox" id="fqStClipNotify"> 剪贴板通知：新内容推送到已开启手机通知的设备</label>'
            '<div class="fq-check" id="fqStAw">Agent 能给任何文件写回新版本（挂在原件下面，原件不动），每次写回都记在首页「Agent 最近做了什么」，7 天内能撤销；想让它每次先问你，到系统设置关掉「让 Agent 直接动手」。</div>'
            '<p class="fq-st-info" id="fqStInfo"></p></div>'
            '<div class="fq-dlg-f"><span class="fq-st-msg" id="fqStMsg" role="status"></span><button type="button" class="fq-btn" data-close>取消</button>'
            '<button type="button" class="fq-btn pri" id="fqStSave">保存</button></div></div></div>'
            '</div><script src="/static/files.js?v=' + ASSET_VER + '" defer></script>'
            '<script src="/static/files-clip.js?v=' + ASSET_VER + '" defer></script>')
