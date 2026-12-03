"""随手记页面骨架（服务端只出结构，列表/编辑器/弹窗由 static/notes.js 驱动）。"""
import re

from packs.notes import core
from wbcore.util import esc, esc_attr

ASSET_VER = "20261202lv2"   # 改了 static/notes.js / notes.css / qrcode.js / notes-code.js 记得改这里

def cat_chips():
    """分类筛选 chip：全部 + 当前配置（data/notes/cats.json，用户在「管理」里增删改）。"""
    return [("", "全部")] + [(c["id"], c["name"]) for c in core.load_cats()]


INSERT_ITEMS = (("music", "♪", "音乐", "曲库里的歌，或上传音频"), ("video", "▶", "视频", "上传 mp4 / webm / mov"),
                ("embed", "⧉", "链接嵌入", "B 站、YouTube、腾讯视频、优酷、网易云、QQ 音乐"),
                ("code", "{ }", "代码块", "选语言，等宽显示、可复制"))

WORK_SUB = ("客户跟进", "报价/订单", "采购/供应商", "生产/交付", "售后服务", "内部事务", "其他")


def _ok_id(v):
    return v if isinstance(v, str) and (re.fullmatch(r"[0-9a-f]{32}", v) or re.fullmatch(r"wr-[0-9a-f]{32}", v)) else ""


def _dlg(mid, box_cls, label, inner, role="dialog"):
    return ('<div class="nb-mask" id="' + mid + '" aria-hidden="true"><div class="nb-dlg ' + box_cls + '" role="' + role
            + '" aria-modal="true" aria-label="' + esc_attr(label) + '">' + inner + '</div></div>')


def notes_html(focus="", cat="", view=""):
    focus = _ok_id(focus)
    chips_l = cat_chips()
    cat = cat if cat in dict(chips_l) else ""
    q_on = next((k for k, _ in chips_l if k and k != core.WORK), "")
    view = view if view in ("versions", "share", "edit", "new") else ""   # new：首页小卡「写一篇」（2026-11-30）
    chips = "".join('<button type="button" class="chip%s" data-cat="%s">%s<i></i></button>'
                    % (" on" if k == cat else "", esc_attr(k), esc(t)) for k, t in chips_l)
    qcats = "".join('<button type="button" class="nb-qc%s" role="radio" aria-checked="%s" data-cat="%s">%s</button>'
                    % (" on" if k == q_on else "", "true" if k == q_on else "false", esc_attr(k), esc(t))
                    for k, t in chips_l if k)
    edcats = "".join('<option value="%s">%s</option>' % (esc_attr(k), esc(t)) for k, t in chips_l if k)
    subs = "".join('<option value="%s">%s</option>' % (esc_attr(x), esc(x)) for x in WORK_SUB)
    tb = "".join('<button type="button" class="nb-tb" data-md="%s" title="%s" aria-label="%s">%s</button>' % (esc_attr(k), esc_attr(t), esc_attr(t), lab)
                 for k, t, lab in (("b", "粗体", "<b>B</b>"), ("i", "斜体", "<i>I</i>"), ("h", "小标题", "H"),
                                   ("ul", "列表", "•≡"), ("ol", "编号列表", "1."), ("q", "引用", "❝"), ("code", "代码", "&lt;/&gt;"),
                                   ("link", "链接", "🔗")))
    editor = (
        '<div class="nb-ed-h">'
        '<select id="nbEdCat" class="nb-sel" aria-label="分类">' + edcats + '</select>'
        '<input id="nbEdTitle" class="nb-title" maxlength="200" placeholder="标题（可不写）" aria-label="标题">'
        '<span class="nb-st" id="nbEdSt" role="status"></span>'
        '<button type="button" class="nb-x" data-close aria-label="关闭">×</button></div>'
        '<div class="nb-ed-banner" id="nbEdBanner" hidden></div>'
        '<div class="nb-ed-meta"><label class="nb-f nb-f-date"><span>日期</span><input type="date" id="nbEdDate"></label>'
        '<label class="nb-f nb-f-tags"><span>标签</span><input id="nbEdTags" maxlength="400" placeholder="空格或逗号分隔，如：读书 产品"></label>'
        '<div class="nb-tagpick" id="nbEdTagPick" role="group" aria-label="已有标签，点一下加上" hidden></div></div>'
        '<div class="nb-ed-work" id="nbEdWork" hidden>'
        '<label class="nb-f"><span>工作分类</span><select id="nbWrSub" class="nb-sel">' + subs + '</select></label>'
        '<label class="nb-f"><span>提醒日期</span><input type="date" id="nbWrRemind"></label>'
        '<label class="nb-f nb-f-wide"><span>工作结果</span><textarea id="nbWrResult" rows="2" maxlength="3000"></textarea></label>'
        '<label class="nb-f nb-f-wide"><span>下一步</span><textarea id="nbWrNext" rows="2" maxlength="3000"></textarea></label></div>'
        '<div class="nb-tbar"><div class="nb-tbs" role="toolbar" aria-label="格式">'
        '<button type="button" class="nb-tb" id="nbImgBtn" title="插入图片（也可以直接粘贴）" aria-label="插入图片">🖼</button>'
        '<button type="button" class="nb-tb nb-ins-btn" id="nbInsBtn" title="插入音乐、视频、链接嵌入、代码块" aria-label="插入" aria-haspopup="menu" aria-expanded="false">＋插入</button>'
        '<button type="button" class="nb-tb" id="nbSongBtn" title="配乐" aria-label="配乐">♪</button>' + tb +
        '<input type="file" id="nbImgInput" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden>'
        '<input type="file" id="nbMediaInput" multiple hidden></div>'
        '<nav class="seg-tabs nb-mtabs" aria-label="编辑或预览"><a href="#" class="on" data-pane="edit">编辑</a><a href="#" data-pane="pv">预览</a></nav></div>'
        '<div class="nb-song" id="nbEdSong" hidden></div>'
        '<div class="nb-upq" id="nbUpQ" aria-live="polite" hidden></div>'
        '<div class="nb-panes" id="nbPanes"><textarea id="nbEdBody" class="nb-body" spellcheck="false" placeholder="正文，支持 Markdown。可以直接粘贴图片。Ctrl/⌘+S 保存" aria-label="正文"></textarea>'
        '<div class="nb-pv md" id="nbEdPv" aria-label="预览"></div></div>'
        '<div class="nb-ed-f"><button type="button" class="nb-btn sm" id="nbEdVers">版本</button>'
        '<button type="button" class="nb-btn sm" id="nbEdShare">分享</button>'
        '<button type="button" class="nb-btn sm ag" id="nbEdAsk">交给 Agent</button>'
        '<button type="button" class="nb-btn sm danger" id="nbEdDel">删除</button>'
        '<span class="nb-grow"></span><span class="nb-cnt" id="nbEdCnt"></span>'
        '<button type="button" class="nb-btn pri" id="nbEdDone">完成</button></div>')
    share = (
        '<div class="nb-dlg-h"><h3>公开分享</h3><button type="button" class="nb-x" data-close aria-label="关闭">×</button></div>'
        '<div class="nb-dlg-b" id="nbShBody"></div>')
    vers = (
        '<div class="nb-dlg-h"><h3 id="nbVsTitle">版本</h3><button type="button" class="nb-x" data-close aria-label="关闭">×</button></div>'
        '<div class="nb-dlg-b" id="nbVsBody"></div>')
    song = (
        '<div class="nb-dlg-h"><h3>选一首配乐</h3><button type="button" class="nb-x" data-close aria-label="关闭">×</button></div>'
        '<div class="nb-dlg-b"><input type="search" id="nbSgQ" class="nb-search" placeholder="搜歌名或歌手" maxlength="120" aria-label="搜歌名或歌手">'
        '<div class="nb-sg-list" id="nbSgList"></div></div>'
        '<div class="nb-dlg-f"><button type="button" class="nb-btn" id="nbSgNone">不要配乐</button><span class="nb-grow"></span>'
        '<button type="button" class="nb-btn" data-close>取消</button></div>')
    insmenu = ('<div class="nb-ins-menu" id="nbInsMenu" role="menu" aria-label="插入" hidden>' + "".join(
        '<button type="button" role="menuitem" class="nb-ins-it" data-ins="%s"><i aria-hidden="true">%s</i><b>%s</b><small>%s</small></button>'
        % (k, ic, esc(t), esc(d)) for k, ic, t, d in INSERT_ITEMS) + '</div>')
    ins = (
        '<div class="nb-dlg-h"><h3 id="nbInTitle">插入</h3><button type="button" class="nb-x" data-close aria-label="关闭">×</button></div>'
        '<div class="nb-dlg-b" id="nbInBody"></div>'
        '<div class="nb-dlg-f" id="nbInFoot" hidden></div>')
    manage = (
        '<div class="nb-dlg-h"><h3>管理</h3>'
        '<nav class="seg-tabs nb-mg-tabs" aria-label="管理分类或标签"><a href="#" class="on" data-seg="cats">分类</a><a href="#" data-seg="tags">标签</a></nav>'
        '<button type="button" class="nb-x" data-close aria-label="关闭">×</button></div>'
        '<div class="nb-dlg-b" id="nbMgBody"></div>')
    confirm = (
        '<div class="nb-dlg-h"><h3 id="nbCfTitle">确认</h3><button type="button" class="nb-x" data-close aria-label="关闭">×</button></div>'
        '<div class="nb-dlg-b" id="nbCfBody"></div>'
        '<div class="nb-dlg-f"><span class="nb-grow"></span><button type="button" class="nb-btn" data-close>取消</button>'
        '<button type="button" class="nb-btn danger-solid" id="nbCfOk">确定</button></div>')
    return ('<link rel="stylesheet" href="/static/notes.css?v=' + ASSET_VER + '">'
            '<div class="nb" id="nbApp" data-focus="' + esc_attr(focus) + '" data-cat="' + esc_attr(cat) + '" data-view="' + esc_attr(view) + '">'
            '<header class="nb-head"><div class="nb-head-t"><h2>随手记</h2>'
            '<p class="nb-sub wb-sub-pill">写下就自动保存；分类和标签点「管理」自己增删改</p></div>'
            '<button type="button" class="nb-btn pri" id="nbNew">＋ 写一篇</button></header>'
            '<section class="nb-quick" aria-label="快速记一条">'
            '<textarea id="nbQuick" rows="3" maxlength="100000" placeholder="想到什么，直接写…（Ctrl/⌘+S 保存）" aria-label="快速记一条"></textarea>'
            '<div class="nb-quick-f"><div class="nb-qcats" role="radiogroup" aria-label="分类">' + qcats + '</div>'
            '<span class="nb-msg" id="nbQuickMsg" role="status"></span>'
            '<button type="button" class="nb-btn" id="nbQuickOpen">展开编辑</button>'
            '<button type="button" class="nb-btn pri" id="nbQuickSave">保存</button></div></section>'
            '<div class="nb-tools"><input type="search" id="nbSearch" class="nb-search" placeholder="搜标题、正文、标签" maxlength="120" aria-label="搜索">'
            '<select id="nbMonth" class="nb-sel" aria-label="按月份归档"><option value="">全部月份</option></select></div>'
            # 只在「工作记录」分类显示：补齐旧「工作记录档案」的筛选（客户/项目、工作分类、提醒、日期范围），2026-11-28
            '<div class="nb-wrf" id="nbWrf" role="group" aria-label="工作记录筛选"' + ('' if cat == core.WORK else ' hidden') + '>'
            '<select id="nbWfCust" class="nb-sel" aria-label="客户 / 项目"><option value="">全部客户 / 项目</option></select>'
            '<select id="nbWfSub" class="nb-sel" aria-label="工作分类"><option value="">全部工作分类</option></select>'
            '<select id="nbWfDue" class="nb-sel" aria-label="提醒"><option value="">提醒不限</option><option value="has">有提醒</option>'
            '<option value="overdue">已逾期</option><option value="soon">未来 7 天</option></select>'
            '<label class="nb-wf-d"><span>从</span><input type="date" id="nbWfFrom" aria-label="工作日期从"></label>'
            '<label class="nb-wf-d"><span>到</span><input type="date" id="nbWfTo" aria-label="工作日期到"></label>'
            '<button type="button" class="nb-btn sm" id="nbWfReset">清除</button></div>'
            '<div class="nb-chips-w"><div class="nb-chips" id="nbCats" role="group" aria-label="分类筛选">' + chips + '</div>'
            '<button type="button" class="nb-btn sm nb-mg-open" id="nbManage" title="自己增删改分类和标签" aria-label="管理分类和标签">'
            '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"/></svg>管理</button></div>'
            '<div class="nb-tags" id="nbTags" role="group" aria-label="标签"></div>'
            '<div class="nb-bar"><span id="nbCount" class="nb-count"></span>'
            '<button type="button" class="nb-btn sm ag" id="nbAskAll" title="把当前筛选出来的（最多 20 篇）一起交给 Agent，比如整理成周报">筛选结果交给 Agent</button></div>'
            '<div class="nb-list" id="nbList" aria-live="polite"><div class="nb-empty wb-sub-pill">正在加载…</div></div>'
            '<div class="nb-more-w"><button type="button" class="nb-btn" id="nbMore" hidden>加载更多</button></div>'
            + _dlg("nbEdMask", "nb-ed", "编辑随手记", editor)
            + _dlg("nbShMask", "nb-sh", "公开分享", share)
            + _dlg("nbVsMask", "nb-vs", "版本", vers)
            + _dlg("nbSgMask", "nb-sg", "选配乐", song)
            + _dlg("nbMgMask", "nb-mg", "管理分类和标签", manage)
            + _dlg("nbInMask", "nb-in", "插入", ins) + insmenu
            + _dlg("nbCfMask", "nb-cf", "确认", confirm, "alertdialog")
            + '</div><script src="/static/qrcode.js?v=' + ASSET_VER + '" defer></script>'
            '<script src="/static/notes-code.js?v=' + ASSET_VER + '" defer></script>'
            '<script src="/static/notes.js?v=' + ASSET_VER + '" defer></script>')
