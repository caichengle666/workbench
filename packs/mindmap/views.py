"""第一方思维导图页面。"""


def mindmap_html():
    return '''<link rel="stylesheet" href="/static/mindmap.css?v=20261203mm19">
<div class="mm-page" id="mindmapApp">
  <div class="mm-mapbar" role="group" aria-label="导图切换">
    <button type="button" class="mm-map-pick" id="mmMapPick" aria-haspopup="dialog" aria-controls="mmMapsMask" title="切换导图、新建、改名、复制或删除">
      <svg class="mm-ico mm-map-ico" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M2.5 3.5h11M2.5 8h11M2.5 12.5h7"/></svg>
      <span class="mm-map-pick-text"><span class="mm-map-pick-label">我的导图 <span id="mmMapCount"></span></span><strong id="mmMapName">正在加载…</strong></span>
      <span class="mm-map-caret" aria-hidden="true">▾</span>
    </button>
    <button type="button" class="mm-btn mm-map-new" id="mmMapNew" title="新建一张空白导图，或从一段文字生成">＋ 新建导图</button>
  </div>
  <div class="mm-gen-banner" id="mmGenBanner" role="status" aria-live="polite" hidden><span class="mm-gen-banner-text" id="mmGenBannerText"></span><button type="button" class="mm-btn mm-primary" id="mmGenBannerBtn">预览并创建</button></div>
  <header class="mm-header">
    <div class="mm-title-box">
      <div class="mm-eyebrow wb-sub-pill">工作台工具</div>
      <label class="mm-title-label wb-sub-pill" for="mmTitle">导图名称</label>
      <input id="mmTitle" class="mm-title" type="text" maxlength="80" value="新建思维导图" autocomplete="off">
    </div>
    <div class="mm-actions" role="toolbar" aria-label="思维导图操作">
      <button type="button" class="mm-btn mm-primary" id="mmAdd" title="添加节点">＋ 节点</button>
      <button type="button" class="mm-btn" id="mmConnect" aria-pressed="false" title="依次选择两个节点建立连线">↔ 连线</button>
      <button type="button" class="mm-btn mm-danger" id="mmDeleteEdge" title="删除选中的连线" hidden>删除连线</button>
      <button type="button" class="mm-btn" id="mmDelete" title="删除选中节点">删除节点</button>
      <button type="button" class="mm-btn mm-fork-tool" id="mmForkBtn" title="选中一个节点后，让 Agent 只在它下面分叉（也可右键或长按节点）" disabled><svg class="mm-ico" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4.5 2v12M4.5 9.5c0-3 2-4.5 5-4.5h3M10.5 3l2 2-2 2"/></svg>Agent 分叉</button>
      <span class="mm-action-gap"></span>
      <button type="button" class="mm-btn mm-export" id="mmExportJson">导出 JSON</button>
      <button type="button" class="mm-btn mm-export" id="mmExportPng">导出 PNG</button>
    </div>
  </header>
  <div class="mm-subhead">
    <p class="wb-sub-pill">选择节点后可编辑文字和颜色；拖动节点调整位置。更改会自动保存，也可点击“立即保存”。</p>
    <div class="mm-save-area"><div class="mm-save-wrap">
      <span id="mmStatus" role="status" aria-live="polite" data-state="loading">正在加载…</span>
      <button type="button" id="mmSaveNow" class="mm-btn mm-save-now" title="立即保存当前思维导图" disabled>立即保存</button>
      <button type="button" id="mmReload" class="mm-reload" hidden>加载服务器版本</button>
    </div><span id="mmNotice" class="mm-notice" role="status" aria-live="polite"></span></div>
  </div>
  <div class="mm-layout">
    <section class="mm-board" aria-label="导图画布">
      <div class="mm-canvas-wrap" id="mmCanvasWrap">
        <svg id="mmCanvas" viewBox="0 0 1200 800" role="img" aria-label="思维导图画布" tabindex="0">
          <g id="mmWorld"><g id="mmEdges"></g><g id="mmNodes"></g></g>
        </svg>
        <div class="mm-canvas-empty" id="mmEmpty"><span class="wb-sub-pill">点击「＋ 节点」开始整理想法</span></div>
        <div class="mm-zoom" aria-label="画布缩放">
          <button type="button" id="mmZoomOut" aria-label="缩小">−</button>
          <span id="mmZoomLabel">100%</span>
          <button type="button" id="mmZoomIn" aria-label="放大">＋</button>
          <button type="button" id="mmFit">适应画布</button>
        </div>
      </div>
      <div class="mm-board-note"><span class="wb-sub-pill">提示：在「连线」模式下依次点选两个节点。右键（手机长按）节点可让 Agent 在它下面分叉。移动端可用按钮缩放，并拖动画布。</span></div>
    </section>
    <aside class="mm-inspector" id="mmInspector" aria-label="节点编辑器">
      <div class="mm-inspector-empty" id="mmInspectorEmpty">
        <span class="mm-inspector-mark">◇</span>
        <strong>节点编辑</strong>
        <p>选择一个节点后，在这里修改文字与颜色。</p>
      </div>
      <div id="mmInspectorForm" hidden>
        <div class="mm-inspector-head"><div><div class="mm-eyebrow">选中节点</div><h3>编辑内容</h3></div><button type="button" class="mm-clear" id="mmClearSelection" aria-label="关闭节点编辑">×</button></div>
        <label class="mm-field-label" for="mmNodeText">节点文字</label>
        <textarea id="mmNodeText" maxlength="180" rows="4" placeholder="写下一个想法…"></textarea>
        <div class="mm-count"><span id="mmTextCount">0</span> / 180</div>
        <div class="mm-field-label mm-color-label">节点颜色</div>
        <div class="mm-palettes" role="group" aria-label="节点颜色">
          <button type="button" class="mm-swatch" data-color="teal" aria-label="青绿" title="青绿"></button>
          <button type="button" class="mm-swatch" data-color="blue" aria-label="蓝色" title="蓝色"></button>
          <button type="button" class="mm-swatch" data-color="amber" aria-label="琥珀" title="琥珀"></button>
          <button type="button" class="mm-swatch" data-color="rose" aria-label="玫瑰" title="玫瑰"></button>
          <button type="button" class="mm-swatch" data-color="violet" aria-label="紫色" title="紫色"></button>
        </div>
        <div class="mm-inspector-foot"><span>节点位置会随画布自动保存</span><button type="button" class="mm-btn mm-danger" id="mmDeleteNode">删除节点</button></div>
      </div>
    </aside>
  </div>

  <section class="mm-agent-panel" aria-labelledby="mmAgentHeading">
    <div class="mm-agent-heading">
      <div><div class="mm-eyebrow">可选的第一方 Agent 建议</div><h2 id="mmAgentHeading">让 Agent 提建议，由你审核后应用</h2></div>
      <button type="button" class="mm-btn mm-danger" id="mmUndo" hidden>撤销上一次 Agent 应用</button>
    </div>
    <p class="mm-agent-limit">任务通过现有聊天队列运行。关闭浏览器不会删除已发送的聊天消息，但目前没有可恢复、可取消的导图任务中心，也不能保证 Agent 离线或服务重启时继续；结果仍留在对应 Agent 的聊天中。</p>
    <div class="mm-agent-status" id="mmAgentStatus" role="status" aria-live="polite">正在读取可用 Agent…</div>
    <fieldset class="mm-source-box"><legend>1. 选择建议 Agent（可多选）</legend><div id="mmAgentChoices" class="mm-choice-grid"></div></fieldset>
    <fieldset class="mm-source-box"><legend>2. 选择上下文（默认不读取聊天）</legend>
      <label class="mm-source-toggle"><input type="checkbox" id="mmSourceMap" checked> 当前思维导图（用于理解和提出结构修改）</label>
      <div class="mm-source-grid">
        <details class="mm-source-card"><summary>工作记录 <span>可选；点开后再加载</span></summary><div class="mm-source-tools"><button type="button" class="mm-btn" id="mmLoadRecords">加载可选工作记录</button><div id="mmRecordsList" class="mm-pick-list"></div></div></details>
        <details class="mm-source-card"><summary>便签 <span>可选；点开后再加载</span></summary><div class="mm-source-tools"><button type="button" class="mm-btn" id="mmLoadNotes">加载可选便签</button><div id="mmNotesList" class="mm-pick-list"></div></div></details>
        <details class="mm-source-card"><summary>日历待办 <span>可选；按月份加载</span></summary><div class="mm-source-tools"><div class="mm-inline-tools"><input type="month" id="mmTodoMonth" aria-label="日历待办月份"><button type="button" class="mm-btn" id="mmLoadTodos">加载该月待办</button></div><div id="mmTodosList" class="mm-pick-list"></div></div></details>
      </div>
      <details class="mm-source-card mm-chat-source"><summary>私聊消息 <span>默认关闭；必须逐条勾选消息</span></summary><div id="mmPrivateChats" class="mm-chat-list"></div></details>
      <details class="mm-source-card mm-chat-source"><summary>群聊消息 <span>与私聊分开；默认关闭，必须逐条勾选</span></summary><div id="mmGroupChats" class="mm-chat-list"></div></details>
    </fieldset>
    <div class="mm-agent-actions"><button type="button" class="mm-btn mm-primary" id="mmPreviewBtn">生成并预览实际上下文</button><button type="button" class="mm-btn mm-primary" id="mmSendBtn" disabled>审核预览后发送给 Agent</button></div>
    <div id="mmPreview" class="mm-preview-list" aria-live="polite"></div>
    <div id="mmResults" class="mm-agent-results" aria-live="polite"></div>
  </section>
  <div class="mm-ctx-menu" id="mmCtxMenu" role="menu" aria-label="节点操作" hidden>
    <div class="mm-ctx-title" id="mmCtxTitle"></div>
    <button type="button" role="menuitem" data-act="fork" class="mm-ctx-fork"><svg class="mm-ico" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4.5 2v12M4.5 9.5c0-3 2-4.5 5-4.5h3M10.5 3l2 2-2 2"/></svg>让 Agent 分叉</button>
    <button type="button" role="menuitem" data-act="add">＋ 添加子节点</button>
    <button type="button" role="menuitem" data-act="delete" class="mm-ctx-danger">删除节点</button>
  </div>
  <div class="mm-fork-mask" id="mmForkMask" aria-hidden="true">
    <div class="mm-fork-box" id="mmForkBox" role="dialog" aria-modal="true" aria-labelledby="mmForkTitle">
      <div class="mm-fork-head">
        <div class="mm-fork-head-text"><div class="mm-eyebrow">让 Agent 分叉</div><h3 id="mmForkTitle">在「<span id="mmForkNode"></span>」下分叉</h3><div class="mm-fork-path" id="mmForkPath"></div></div>
        <button type="button" class="mm-clear" id="mmForkClose" aria-label="关闭分叉弹窗">×</button>
      </div>
      <div class="mm-fork-body">
        <p class="mm-fork-note">整张导图会作为上下文发给 Agent，但 Agent 只能在这个节点下面<strong>新增</strong>子节点；修改、删除或连到其他节点的操作会被服务端丢弃、永远不会应用（其余合法分支照常进入预览，由你逐个勾选）。新节点位置由工作台排版，颜色跟随该节点。</p>
        <fieldset class="mm-fork-field"><legend>选择 Agent（可多选）</legend><div id="mmForkAgents" class="mm-choice-grid"></div></fieldset>
        <fieldset class="mm-fork-field"><legend>上下文</legend>
          <label class="mm-source-toggle"><input type="checkbox" checked disabled> 整张思维导图（必带）</label>
          <label class="mm-source-toggle"><input type="checkbox" id="mmForkWithCtx"> <span>同时带上下方「2. 选择上下文」里已勾选的工作记录 / 便签 / 日历 / 聊天消息 <small id="mmForkCtxSummary" class="mm-fork-hint"></small></span></label>
        </fieldset>
        <label class="mm-field-label" for="mmForkDir">想往哪个方向分（可留空）</label>
        <textarea id="mmForkDir" maxlength="200" rows="2" placeholder="例如：按客户类型拆分；或留空让 Agent 自己判断"></textarea>
        <div class="mm-count"><span id="mmForkDirCount">0</span> / 200</div>
        <div class="mm-fork-row">
          <label class="mm-fork-opt"><span class="mm-field-label">分几个</span><select id="mmForkCount">
            <option value="1-2">1–2 个</option><option value="2-3">2–3 个</option><option value="3-5" selected>3–5 个（默认）</option><option value="4-6">4–6 个</option><option value="5-8">5–8 个</option><option value="8-12">8–12 个</option><option value="10-15">10–15 个</option><option value="15-20">15–20 个</option><option value="20-20">20 个（上限）</option>
          </select></label>
          <div class="mm-fork-opt" role="radiogroup" aria-label="分几层"><span class="mm-field-label">分几层</span><div class="mm-fork-seg">
            <label><input type="radio" name="mmForkDepth" value="1" checked> 1 层</label><label><input type="radio" name="mmForkDepth" value="2"> 2 层</label><label><input type="radio" name="mmForkDepth" value="3"> 3 层</label>
          </div></div>
        </div>
        <div id="mmForkPreview" class="mm-preview-list" aria-live="polite"></div>
      </div>
      <div class="mm-fork-foot">
        <span id="mmForkStatus" class="mm-fork-status" role="status" aria-live="polite"></span>
        <button type="button" class="mm-btn" id="mmForkPreviewBtn">预览提示词</button>
        <button type="button" class="mm-btn mm-primary" id="mmForkSendBtn" disabled>确认发送</button>
      </div>
    </div>
  </div>
  <div class="mm-dlg-mask" id="mmMapsMask" aria-hidden="true">
    <div class="mm-dlg-box mm-maps-box" id="mmMapsBox" role="dialog" aria-modal="true" aria-labelledby="mmMapsTitle">
      <div class="mm-fork-head">
        <div class="mm-fork-head-text"><div class="mm-eyebrow">我的导图 · <span id="mmMapsCount"></span></div><h3 id="mmMapsTitle">切换导图</h3></div>
        <button type="button" class="mm-clear" data-close aria-label="关闭导图列表">×</button>
      </div>
      <div class="mm-maps-tools">
        <div class="mm-chips" role="tablist" aria-label="导图筛选">
          <button type="button" class="mm-chip on" role="tab" aria-selected="true" data-view="all" id="mmChipAll">全部导图</button>
          <button type="button" class="mm-chip" role="tab" aria-selected="false" data-view="trash" id="mmChipTrash">最近删除</button>
        </div>
        <input type="search" id="mmMapsSearch" class="mm-maps-search" placeholder="按名称筛选" aria-label="按名称筛选导图" maxlength="80" autocomplete="off">
      </div>
      <div class="mm-maps-body"><div id="mmMapsList" class="mm-maps-list" aria-live="polite"></div></div>
      <div class="mm-fork-foot">
        <span id="mmMapsStatus" class="mm-fork-status" role="status" aria-live="polite"></span>
        <button type="button" class="mm-btn" id="mmMapsGen">✦ 从文字生成</button>
        <button type="button" class="mm-btn mm-primary" id="mmMapsNew">＋ 新建空白导图</button>
      </div>
    </div>
  </div>
  <div class="mm-dlg-mask mm-dlg-top" id="mmNameMask" aria-hidden="true">
    <form class="mm-dlg-box mm-small-box" id="mmNameBox" role="dialog" aria-modal="true" aria-labelledby="mmNameTitle" novalidate>
      <div class="mm-fork-head"><div class="mm-fork-head-text"><div class="mm-eyebrow" id="mmNameEyebrow">思维导图</div><h3 id="mmNameTitle">新建导图</h3></div>
        <button type="button" class="mm-clear" data-close aria-label="关闭">×</button></div>
      <div class="mm-fork-body">
        <label class="mm-field-label" for="mmNameInput">导图名称</label>
        <input type="text" id="mmNameInput" class="mm-name-input" maxlength="80" autocomplete="off" placeholder="例如：2027 年度计划">
        <div class="mm-count"><span id="mmNameCount">0</span> / 80</div>
        <p class="mm-fork-hint" id="mmNameHint"></p>
        <div class="mm-gen-entry" id="mmNameGenRow" hidden><span>有一段文字或会议纪要？</span><button type="button" class="mm-btn" id="mmNameGen">✦ 从文字生成…</button></div>
      </div>
      <div class="mm-fork-foot">
        <span id="mmNameStatus" class="mm-fork-status" role="status" aria-live="polite"></span>
        <button type="button" class="mm-btn" data-close>取消</button>
        <button type="submit" class="mm-btn mm-primary" id="mmNameOk">确定</button>
      </div>
    </form>
  </div>
  <div class="mm-dlg-mask" id="mmGenMask" aria-hidden="true">
    <div class="mm-dlg-box mm-gen-box" id="mmGenBox" role="dialog" aria-modal="true" aria-labelledby="mmGenTitle">
      <div class="mm-fork-head">
        <div class="mm-fork-head-text"><div class="mm-eyebrow">新建导图</div><h3 id="mmGenTitle">从文字生成导图</h3></div>
        <button type="button" class="mm-clear" data-close aria-label="关闭从文字生成">×</button>
      </div>
      <div class="mm-fork-body" id="mmGenBody">
        <div id="mmGenTasks" class="mm-gen-tasks" aria-live="polite"></div>
        <div id="mmGenResult" class="mm-gen-result" aria-live="polite" hidden></div>
        <div id="mmGenForm">
          <p class="mm-fork-note">粘贴一段文字或会议纪要，交给 Agent 整理成「中心主题 + 多层分支」。文字只作为资料发给你选的 Agent；Agent 只返回结构，<strong>你预览确认后才会新建一张导图</strong>，不会改动已有导图。</p>
          <label class="mm-field-label" for="mmGenText">文字内容</label>
          <textarea id="mmGenText" rows="8" placeholder="例如：周会纪要、方案草稿、读书笔记……（最多 20000 字）"></textarea>
          <div class="mm-count" id="mmGenCountBox"><span id="mmGenCount">0</span> / 20000</div>
          <label class="mm-field-label" for="mmGenName">导图名称（可留空，默认用中心主题）</label>
          <input type="text" id="mmGenName" class="mm-name-input" maxlength="80" autocomplete="off" placeholder="例如：11 月周会纪要">
          <fieldset class="mm-fork-field"><legend>交给哪位 Agent（可多选，每位各出一份草稿）</legend><div id="mmGenAgents" class="mm-choice-grid"></div></fieldset>
          <div id="mmGenPreview" class="mm-preview-list" aria-live="polite"></div>
        </div>
      </div>
      <div class="mm-fork-foot">
        <span id="mmGenStatus" class="mm-fork-status" role="status" aria-live="polite"></span>
        <button type="button" class="mm-btn" id="mmGenLocalBtn" title="不用 Agent：按标题、编号、列表符号和段落拆出一份初稿">本地初稿</button>
        <button type="button" class="mm-btn" id="mmGenHandoff" title="文字较短时，也可以发到聊天里让 Agent 用 mindmap.create 建图">在聊天里交给 Agent</button>
        <button type="button" class="mm-btn" id="mmGenPreviewBtn">预览提示词</button>
        <button type="button" class="mm-btn mm-primary" id="mmGenSendBtn" disabled>确认发送</button>
      </div>
    </div>
  </div>
  <div class="mm-dlg-mask mm-dlg-top" id="mmAskMask" aria-hidden="true">
    <div class="mm-dlg-box mm-small-box" id="mmAskBox" role="alertdialog" aria-modal="true" aria-labelledby="mmAskTitle" aria-describedby="mmAskMsg">
      <div class="mm-fork-head"><div class="mm-fork-head-text"><div class="mm-eyebrow">请确认</div><h3 id="mmAskTitle"></h3></div>
        <button type="button" class="mm-clear" data-close aria-label="关闭">×</button></div>
      <div class="mm-fork-body"><p class="mm-ask-msg" id="mmAskMsg"></p></div>
      <div class="mm-fork-foot mm-ask-foot">
        <button type="button" class="mm-btn" data-close id="mmAskCancel">取消</button>
        <button type="button" class="mm-btn" id="mmAskAlt" hidden></button>
        <button type="button" class="mm-btn mm-primary" id="mmAskOk">确定</button>
      </div>
    </div>
  </div>
  <p class="mm-privacy-note">只有你勾选的资料和具体聊天消息会进入预览。私聊默认只发给该私聊所属且已选中的 Agent；跨 Agent 分享必须在该私聊来源内明确同意并指定收件人。Agent 只能返回受限候选操作，导图须经你逐项审核和确认后才会保存；保存使用 revision 冲突保护。</p>
</div>
<script src="/static/mindmap.js?v=20261203mm19" defer></script>'''
