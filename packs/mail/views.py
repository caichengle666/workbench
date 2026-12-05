"""邮箱页面（服务端只出骨架；列表、账号、阅读由 static/mail.js 拉 /api/mail/* 渲染）。

分段：收件箱（/?mode=mail）/ 账号（/?mode=mail&view=accounts；Google 登录跳回时带 &oauth=ok|err&oauth_msg=，页面提示后去掉）。阅读、添加 / 编辑账号、设置、删除确认、
Google 登录配置向导（2026-12-02，五步 + 检查配置）都是 3D 弹窗（WBPop），不跳页。
定位参数：?id=<邮件 id> 打开那封邮件（首页卡片、全局搜索、事件里的 url 都用它）；?box=drafts 打开「草稿」，
&draft=<草稿 id> 直接打开那封草稿（Agent 起草提醒、首页卡片用；这两个参数由 mail.js 读 location.search）。
回信（2026-12-02）：读信弹窗「回复」「让 Agent 起草」，草稿编辑弹窗（保存 / 发送 / 删除），发送确认弹窗（列发件账号、收件人、主题，
点「确认发送」才发出）。
附件和转发（2026-12-02 第二版）：读信弹窗加「转发」；草稿编辑弹窗下面是附件区（添加附件 = 选文件流式上传、从快传选、
回复 / 转发时勾选要带的原信附件），从快传选是单独的 3D 弹窗；发送确认框列出附件名和合计大小。
按邮箱类型分组（2026-12-02）：收件箱上面两排 chip——第一排服务商（全部 / Gmail / QQ …，有两种及以上才出现，#wbmPChips），
第二排账号（#wbmChips，只列选中服务商的账号，「全部」时按服务商分组）；账号前面有服务商的字母小徽标（provider 由后端给）。
"""
import re

from wbcore.util import esc_attr

ASSET_VER = "20261205mn1"   # 改了 static/mail.js / mail.css 记得改这里（test_mail_pack 断言）


def mail_html(focus="", view=""):
    focus = focus if isinstance(focus, str) and re.fullmatch(r"m[0-9a-f]{23}", focus) else ""
    tab = "accounts" if view == "accounts" else "inbox"
    on = lambda t: (' class="on" aria-current="page"' if t == tab else '')   # noqa: E731
    return (
        '<link rel="stylesheet" href="/static/mail.css?v=' + ASSET_VER + '">'
        '<div class="wbm" id="wbmApp" data-focus="' + esc_attr(focus) + '" data-tab="' + tab + '">'
        '<nav class="seg-tabs wbm-tabs" id="wbmTabs" aria-label="邮箱分段">'
        '<a href="/?mode=mail" data-tab="inbox"' + on("inbox") + '>收件箱</a>'
        '<a href="/?mode=mail&amp;view=accounts" data-tab="accounts"' + on("accounts") + '>账号</a></nav>'
        '<header class="wbm-head"><div class="wbm-head-t"><h2>邮箱</h2>'
        '<p class="wbm-sub wb-sub-pill" id="wbmSub">多个邮箱统一收件，后台自动同步</p></div>'
        '<div class="wbm-head-b"><button type="button" class="wbm-btn" id="wbmSyncAll">立即同步</button>'
        '<button type="button" class="wbm-btn" id="wbmSetBtn" aria-haspopup="dialog">设置</button></div></header>'
        '<div class="wbm-alerts" id="wbmAlerts" aria-live="polite"></div>'
        # 收件箱
        '<section class="wbm-inbox" id="wbmInbox"' + (' hidden' if tab != "inbox" else '') + '>'
        '<div class="wbm-tools"><input type="search" id="wbmSearch" class="wbm-search" placeholder="搜主题、发件人、摘要" '
        'aria-label="搜邮件" maxlength="200">'
        '<button type="button" class="chip wbm-unread" id="wbmUnread" aria-pressed="false">只看未读</button>'
        '<button type="button" class="chip wbm-dchip" id="wbmDraftChip" aria-pressed="false">草稿<i id="wbmDraftN"></i></button>'
        '<button type="button" class="wbm-btn sm wbm-compose" id="wbmCompose" hidden>写邮件</button></div>'
        '<div class="wbm-chips wbm-pchips" id="wbmPChips" role="group" aria-label="按邮箱类型筛选"></div>'
        '<div class="wbm-chips" id="wbmChips" role="group" aria-label="按账号筛选"></div>'
        '<div class="wbm-chips wbm-tchips" id="wbmTChips" role="group" aria-label="按收件地址筛选"></div>'
        '<div class="wbm-list" id="wbmList" aria-live="polite"><div class="wbm-empty wb-sub-pill">正在加载…</div></div>'
        '<div class="wbm-more"><button type="button" class="wbm-btn" id="wbmMore" hidden>加载更多</button></div>'
        '<p class="wbm-foot wb-sub-pill" id="wbmFoot"></p></section>'
        # 账号
        '<section class="wbm-accts" id="wbmAccts"' + (' hidden' if tab != "accounts" else '') + '>'
        '<div class="wbm-acct-bar"><span class="wbm-acct-n" id="wbmAcctN"></span>'
        '<button type="button" class="wbm-btn pri" id="wbmAdd">添加邮箱</button></div>'
        '<div class="wbm-acct-list" id="wbmAcctList"><div class="wbm-empty wb-sub-pill">正在加载…</div></div>'
        '<p class="wbm-foot wb-sub-pill">密码 / 授权码单独存在服务器上的密钥文件里（权限 600），页面和接口都不回显；编辑时留空就是不改。</p></section>'
        # 阅读
        '<div class="wbm-mask" id="wbmRdMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-rd" role="dialog" aria-modal="true" aria-labelledby="wbmRdTitle">'
        '<div class="wbm-dlg-h"><div class="wbm-dlg-ht"><h3 id="wbmRdTitle"></h3><div class="wbm-rd-meta" id="wbmRdMeta"></div></div>'
        '<button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<div class="wbm-rd-bar" id="wbmRdBar"></div>'
        '<div class="wbm-rd-body" id="wbmRdBody"></div>'
        '<div class="wbm-rd-atts" id="wbmRdAtts" hidden></div>'
        '<div class="wbm-dlg-f wbm-rd-f"><button type="button" class="wbm-btn danger" id="wbmRdDel">删除</button>'
        '<button type="button" class="wbm-btn" id="wbmRdUnread">标为未读</button>'
        '<button type="button" class="wbm-btn" id="wbmRdAsk">交给 Agent</button>'
        '<button type="button" class="wbm-btn" id="wbmRdDraft" aria-haspopup="dialog">让 Agent 起草</button>'
        '<button type="button" class="wbm-btn" id="wbmRdFwd" aria-haspopup="dialog">转发</button>'
        '<button type="button" class="wbm-btn pri" id="wbmRdReply" aria-haspopup="dialog">回复</button></div></div></div>'
        # 账号表单
        '<div class="wbm-mask" id="wbmAcMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-ac" role="dialog" aria-modal="true" aria-labelledby="wbmAcTitle">'
        '<div class="wbm-dlg-h"><h3 id="wbmAcTitle">添加邮箱</h3><button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<form class="wbm-ac-body" id="wbmAcForm" autocomplete="off" novalidate></form>'
        '<div class="wbm-dlg-f"><span class="wbm-msg" id="wbmAcMsg" role="status"></span>'
        '<button type="button" class="wbm-btn" id="wbmAcTest">测试连接</button>'
        '<button type="button" class="wbm-btn pri" id="wbmAcSave">保存</button></div></div></div>'
        # 草稿编辑（2026-12-02）：保存 / 发送 / 删除；发送先弹确认框
        '<div class="wbm-mask" id="wbmDfMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-df" role="dialog" aria-modal="true" aria-labelledby="wbmDfTitle">'
        '<div class="wbm-dlg-h"><div class="wbm-dlg-ht"><h3 id="wbmDfTitle">写邮件</h3><div class="wbm-df-meta" id="wbmDfMeta"></div></div>'
        '<button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<form class="wbm-df-body" id="wbmDfForm" autocomplete="off" novalidate>'
        '<label class="wbm-field"><span>发件账号</span><select id="wbmDfAcct"></select><small id="wbmDfVia"></small></label>'
        '<label class="wbm-field"><span>收件人</span><input id="wbmDfTo" type="text" inputmode="email" maxlength="6800" '
        'placeholder="name@example.com，多个用逗号隔开" spellcheck="false"></label>'
        '<label class="wbm-field"><span>抄送</span><input id="wbmDfCc" type="text" inputmode="email" maxlength="6800" placeholder="可空" spellcheck="false"></label>'
        '<label class="wbm-field"><span>主题</span><input id="wbmDfSubj" type="text" maxlength="300"></label>'
        '<label class="wbm-field wbm-df-tx"><span>正文 <small id="wbmDfN"></small></span><textarea id="wbmDfText" maxlength="16000"></textarea></label>'
        # 附件（2026-12-02 第二版）
        '<section class="wbm-df-atts" id="wbmDfAtts" aria-labelledby="wbmDfAttH"><div class="wbm-df-ah">'
        '<b id="wbmDfAttH">附件</b><small id="wbmDfAttN"></small><span class="wbm-df-ab">'
        '<button type="button" class="wbm-btn sm" id="wbmDfFiles" aria-haspopup="dialog" hidden>从快传选</button>'
        '<button type="button" class="wbm-btn sm" id="wbmDfAdd">添加附件</button></span>'
        '<input type="file" id="wbmDfFile" multiple hidden tabindex="-1" aria-hidden="true"></div>'
        '<div class="wbm-df-orig" id="wbmDfOrig" hidden></div>'
        '<ul class="wbm-df-alist" id="wbmDfAList" aria-live="polite"></ul></section>'
        '</form><div class="wbm-dlg-f"><span class="wbm-msg" id="wbmDfMsg" role="status"></span>'
        '<button type="button" class="wbm-btn danger" id="wbmDfDel">删除</button>'
        '<button type="button" class="wbm-btn" id="wbmDfSave">保存</button>'
        '<button type="button" class="wbm-btn pri" id="wbmDfSend" aria-haspopup="dialog">发送</button></div></div></div>'
        # 发送确认：列出发件账号、收件人、主题，点「确认发送」才真的发
        '<div class="wbm-mask top" id="wbmSdMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-sd" role="alertdialog" aria-modal="true" '
        'aria-labelledby="wbmSdTitle" aria-describedby="wbmSdBody"><div class="wbm-dlg-h"><h3 id="wbmSdTitle">确认发送这封邮件？</h3>'
        '<button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<div class="wbm-sd-body" id="wbmSdBody"></div>'
        '<div class="wbm-dlg-f"><span class="wbm-msg" id="wbmSdMsg" role="status"></span>'
        '<button type="button" class="wbm-btn" data-close>再看看</button>'
        '<button type="button" class="wbm-btn pri" id="wbmSdOk">确认发送</button></div></div></div>'
        # 从快传选附件（2026-12-02 第二版）
        '<div class="wbm-mask top" id="wbmFpMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-fp" role="dialog" aria-modal="true" aria-labelledby="wbmFpTitle">'
        '<div class="wbm-dlg-h"><div class="wbm-dlg-ht"><h3 id="wbmFpTitle">从文件快传选附件</h3>'
        '<p class="wbm-mute wbm-fp-sub">选中的文件会复制一份挂到这封邮件上，快传里的原文件不动。</p></div>'
        '<button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<div class="wbm-fp-tools"><input type="search" id="wbmFpQ" class="wbm-search" placeholder="按文件名搜" aria-label="搜快传文件" maxlength="100"></div>'
        '<div class="wbm-fp-list" id="wbmFpList" role="group" aria-label="快传文件"></div>'
        '<div class="wbm-dlg-f"><span class="wbm-msg" id="wbmFpMsg" role="status"></span>'
        '<button type="button" class="wbm-btn" data-close>取消</button>'
        '<button type="button" class="wbm-btn pri" id="wbmFpOk" disabled>添加</button></div></div></div>'
        # 删除确认
        '<div class="wbm-mask top" id="wbmCfMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-cf" role="alertdialog" aria-modal="true" aria-labelledby="wbmCfTitle">'
        '<div class="wbm-dlg-h"><h3 id="wbmCfTitle">删除邮箱账号</h3><button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<div class="wbm-cf-body" id="wbmCfBody"></div>'
        '<div class="wbm-dlg-f"><button type="button" class="wbm-btn" data-close>取消</button>'
        '<button type="button" class="wbm-btn danger-solid" id="wbmCfOk">删除</button></div></div></div>'
        # 设置
        '<div class="wbm-mask" id="wbmStMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-st" role="dialog" aria-modal="true" aria-labelledby="wbmStTitle">'
        '<div class="wbm-dlg-h"><h3 id="wbmStTitle">邮箱设置</h3><button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<div class="wbm-st-body">'
        # 用 Google 登录（部署者自带 OAuth 客户端）
        '<section class="wbm-gset" aria-labelledby="wbmGTitle"><div class="wbm-gset-h"><b id="wbmGTitle">用 Google 登录（Gmail）</b>'
        '<span class="wbm-gstate" id="wbmGState"></span></div>'
        '<p class="wbm-st-info">填你自己在 Google Cloud 建的 OAuth 客户端，之后添加 Gmail 时可以直接「用 Google 登录」，多个 Gmail 各登录一次。'
        '客户端密钥只存在服务器的密钥文件里（权限 600），不回显。</p>'
        '<div class="wbm-gset-b"><button type="button" class="wbm-btn sm pri" id="wbmGWizard" aria-haspopup="dialog">配置向导（约 10 分钟）</button>'
        '<button type="button" class="wbm-btn sm" id="wbmGCheck" aria-haspopup="dialog">检查配置</button></div>'
        '<label class="wbm-field"><span>客户端 ID</span><input id="wbmGId" autocomplete="off" spellcheck="false" '
        'placeholder="1234567890-xxxx.apps.googleusercontent.com" maxlength="200"></label>'
        '<label class="wbm-field"><span>客户端密钥</span><input id="wbmGSec" type="password" autocomplete="new-password" '
        'spellcheck="false" maxlength="200"></label>'
        '<div class="wbm-field"><span>已获授权的重定向 URI（原样填到 Google Cloud）</span><div class="wbm-copy">'
        '<input id="wbmGUri" readonly aria-label="回调地址"><button type="button" class="wbm-btn sm" id="wbmGCopy">复制</button></div></div>'
        '<p class="wbm-warn" id="wbmGWarn" hidden></p>'
        '<details class="wbm-gguide"><summary>怎么在 Google Cloud 建客户端（约 5 分钟）</summary><ol>'
        '<li>打开 <a href="https://console.cloud.google.com/auth/clients" target="_blank" rel="noopener noreferrer">console.cloud.google.com</a>，'
        '新建（或选）一个项目。<b>不需要</b>启用 Gmail API（收信走 IMAP）。</li>'
        '<li>Google Auth Platform 的「品牌（Branding）」填应用名称和你的邮箱；「受众群体（Audience）」用户类型选<b>外部（External）</b>'
        '——内部 / 个人模式只能用创建者自己一个账号登录，多个 Gmail 不行。</li>'
        '<li>还是在「受众群体（Audience）」里点<b>发布应用（Publish app）</b>，发布状态改成<b>正式版（In production）</b>：'
        '停在「测试（Testing）」时 refresh token 7 天就失效，而且只有列在测试用户里的账号能登。不到 100 个用户不用 Google 审核。</li>'
        '<li>「客户端（Clients）→ 创建客户端」，应用类型选<b>Web 应用（Web application）</b>，在「已获授权的重定向 URI（Authorized redirect URIs）」'
        '里添加上面这个地址（一字不差），创建后把客户端 ID 和客户端密钥填到这里。</li>'
        '<li>每个 Gmail 第一次登录会看到「Google 未验证此应用（Google hasn’t verified this app）」，点「高级 → 前往…（不安全）」继续即可——这是你自己的应用。</li></ol></details>'
        '<button type="button" class="wbm-btn sm danger" id="wbmGClear" hidden>清除客户端设置</button></section>'
        '<label class="wbm-check"><input type="checkbox" id="wbmStAgent"> <span><b>允许 Agent 和插件读取邮件</b><br>'
        '<small>关着时，Agent 只能读你点「交给 Agent」交给它的那几封；打开后 Agent 能用 mail.list / mail.search / mail.get 查全部缓存的邮件。'
        '每次读取都记审计。</small></span></label>'
        '<label class="wbm-field"><span>本地缓存上限（MB，超过从最旧的删起）</span>'
        '<input type="number" id="wbmStCache" min="50" max="20480" step="10" inputmode="numeric"></label>'
        '<p class="wbm-st-info" id="wbmStInfo"></p>'
        '<p class="wbm-st-info">想让重要发件人的来信推到手机：到 <a href="/?mode=plugins&amp;view=_rules">插件 → 联动</a> 新建规则：当「收到新邮件」且 发件人邮箱 包含 xx → 发手机通知。</p>'
        '</div><div class="wbm-dlg-f"><span class="wbm-msg" id="wbmStMsg" role="status"></span>'
        '<button type="button" class="wbm-btn" data-close>取消</button><button type="button" class="wbm-btn pri" id="wbmStSave">保存</button></div></div></div>'
        # Google 登录配置向导（内容由 mail.js 按 /api/mail/accounts 的 google.wizard 渲染）
        '<div class="wbm-mask" id="wbmWzMask" aria-hidden="true"><div class="wbm-dlg wb-solid wbm-wz" role="dialog" aria-modal="true" aria-labelledby="wbmWzTitle">'
        '<div class="wbm-dlg-h"><div class="wbm-dlg-ht"><h3 id="wbmWzTitle">Google 登录配置向导</h3>'
        '<ol class="wbm-wz-steps" id="wbmWzSteps" aria-label="步骤"></ol></div>'
        '<button type="button" class="wbm-x" data-close aria-label="关闭">×</button></div>'
        '<div class="wbm-wz-body" id="wbmWzBody" aria-live="polite"></div>'
        '<div class="wbm-dlg-f"><span class="wbm-msg" id="wbmWzMsg" role="status"></span>'
        '<button type="button" class="wbm-btn" id="wbmWzPrev">上一步</button>'
        '<button type="button" class="wbm-btn pri" id="wbmWzNext">下一步</button></div></div></div>'
        # 删除后的「撤销」提示条（2026-12-03：移到垃圾箱成功后出几秒）
        '<div class="wbm-undo" id="wbmUndo" role="status" aria-live="polite" hidden><span id="wbmUndoT"></span>'
        '<button type="button" class="wbm-btn sm" id="wbmUndoBtn">撤销</button></div>'
        '</div><script src="/static/mail.js?v=' + ASSET_VER + '" defer></script>')
