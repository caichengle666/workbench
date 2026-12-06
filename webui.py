"""工作台 · 前端常量：页面公共样式和各页脚本（纯字符串，不含逻辑）。
从 app.py 拆出来，app.py 只管数据和路由。这些常量会被 ext_assets() 抽成按内容哈希命名的
/assets/ 文件，浏览器缓存一年；改这里的内容，哈希自动变，不用手动改版本号。
兼容 py3.9：只有 r 三引号字符串字面量。
"""

UI_CSS = r"""
:root{color-scheme:light;--bg:#f4f6f9;--panel:#fff;--panel2:#f8fafc;--line:#e5e8ee;--text:#1e293b;--muted:#64748b;--faint:#94a3b8;
--brand:#0f766e;--brand-soft:#e6f4f2;--up:#dc2626;--up-soft:#fdecec;--down:#16a34a;--down-soft:#e8f6ed;--warn:#d97706;--warn-soft:#fef5e6;
--r:12px;--shadow:0 1px 2px rgba(15,23,42,.04),0 1px 3px rgba(15,23,42,.06)}
[data-theme=dark]{color-scheme:dark;--bg:#0b1120;--panel:#121a2b;--panel2:#0f1726;--line:#1f2a3e;--text:#e2e8f0;--muted:#94a3b8;--faint:#64748b;
--brand:#2dd4bf;--brand-soft:#0f2e2c;--up:#f87171;--up-soft:#3a1717;--down:#4ade80;--down-soft:#11301d;--warn:#fbbf24;--warn-soft:#352a10;--shadow:none}
[data-theme=dark] ::placeholder{color:var(--muted);opacity:1}
*{box-sizing:border-box}
html,body{margin:0}
body{background:var(--bg);color:var(--text);font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
/* 原生下拉弹出层显式跟随主题，避免深色文字落在浅色选项底色上 */
select{color-scheme:inherit;color:var(--text)}option,optgroup{background-color:var(--panel);color:var(--text)}
a{color:var(--brand);text-decoration:none}a:hover{text-decoration:underline}
.num,.mk-table td,.kpi .v,.kc-v{font-variant-numeric:tabular-nums}
svg.i{width:18px;height:18px;flex:none;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.app{display:flex;min-height:100vh}
.nav{width:224px;flex:none;position:sticky;top:0;height:100vh;background:var(--panel);border-right:1px solid var(--line);display:flex;flex-direction:column;padding:16px 12px;overflow-y:auto;transition:width .15s}
.brand{display:flex;align-items:center;gap:10px;padding:4px 8px 18px;font-weight:700;font-size:16px;color:var(--text)}
.brand:hover{text-decoration:none}.brand .logo{width:30px;height:30px;border-radius:8px;display:block;flex:none}
[data-theme=dark] .brand .logo{color:#04201d}
.nav-sec{font-size:11px;color:var(--faint);letter-spacing:.06em;padding:14px 10px 6px}
.nav-a{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:8px;color:var(--muted);font-weight:500;margin-bottom:2px}
.nav-a:hover{background:var(--panel2);color:var(--text);text-decoration:none}
.nav-a.on{background:var(--brand-soft);color:var(--brand)}
.nav-ext{font-size:13px}.nav-ext small{margin-left:auto;color:var(--faint)}
.nav-foot{margin-top:auto;padding-top:12px;border-top:1px solid var(--line);display:flex;gap:4px}
.icon-btn{border:0;background:transparent;color:var(--muted);width:34px;height:34px;border-radius:8px;display:inline-grid;place-items:center;cursor:pointer;font-size:15px}
.icon-btn:hover{background:var(--panel2);color:var(--text);text-decoration:none}
.app.collapsed .nav{width:68px}
.app.collapsed .nav .lbl,.app.collapsed .nav-sec,.app.collapsed .nav-ext,.app.collapsed .brand .lbl{display:none}
.app.collapsed .nav-foot{flex-direction:column;align-items:center}
.main{flex:1;min-width:0;display:flex;flex-direction:column}
.topbar{position:sticky;top:0;z-index:20;height:58px;display:flex;align-items:center;gap:14px;padding:0 24px;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.topbar h1{font-size:17px;margin:0;font-weight:650;white-space:nowrap}
.strip{margin-left:auto;display:flex;align-items:center;gap:6px;flex-wrap:nowrap;overflow:hidden}
.pill{display:inline-flex;align-items:center;gap:6px;height:30px;padding:0 11px;border:1px solid var(--line);background:var(--panel);border-radius:999px;font-size:12.5px;color:var(--muted);white-space:nowrap}
.pill b{color:var(--text);font-weight:600}a.pill:hover{text-decoration:none;color:var(--text)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--faint);display:inline-block}.dot.ok{background:var(--down)}.dot.bad{background:var(--up)}.dot.warn{background:var(--warn)}
.content{padding:22px 24px 48px;flex:1;min-width:0}
.app.agent-mode .content{display:flex;flex-direction:column;height:calc(100vh - 58px);padding-bottom:16px}
/* 网格 */
.g12{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:16px;margin-bottom:16px}
.s3{grid-column:span 3}.s4{grid-column:span 4}.s6{grid-column:span 6}.s8{grid-column:span 8}
/* 卡片 */
.widget,.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow);display:flex;flex-direction:column;min-width:0}
.card{padding:16px;margin-bottom:16px}.card h3{margin:0 0 12px;font-size:15px}
.widget-h{display:flex;align-items:center;gap:8px;padding:14px 16px 8px;min-height:48px}
.widget-h h2{margin:0;font-size:14.5px;font-weight:650;display:flex;align-items:center;gap:8px}
.widget-h .k{display:none}
.widget-h .more{margin-left:auto;font-size:12.5px;color:var(--muted)}
.widget-b{padding:4px 16px 16px;flex:1;min-width:0}
.meta,.src-row{color:var(--faint);font-size:12px;margin-top:10px}
.src-row a{color:var(--muted)}
/* KPI */
.kc{padding:16px 18px}.kpi-priv:not(.shown) .kc-v,.kpi-priv:not(.shown) .kc-s{filter:blur(9px);user-select:none;transition:filter .2s}.kpi-priv:not(.shown) .widget{cursor:pointer}
.kc-l{font-size:12.5px;color:var(--muted);display:flex;align-items:center;gap:6px}
.kc-v{font-size:26px;font-weight:680;letter-spacing:-.01em;margin:6px 0 2px;line-height:1.2}
.kc-v small{font-size:14px;font-weight:500;color:var(--muted);margin-left:2px}
.kc-s{font-size:12px;color:var(--faint)}
.kc.alert{border-color:color-mix(in srgb,var(--up) 35%,var(--line));background:linear-gradient(0deg,var(--up-soft),var(--panel) 70%)}
.kc.alert .kc-v{color:var(--up)}.kc.good .kc-v{color:var(--down)}
.tag{display:inline-flex;align-items:center;height:20px;padding:0 7px;border-radius:5px;font-size:11.5px;font-weight:600;background:var(--panel2);color:var(--muted);border:1px solid var(--line)}
.tag.up{background:var(--up-soft);color:var(--up);border-color:transparent}.tag.down{background:var(--down-soft);color:var(--down);border-color:transparent}.tag.warn{background:var(--warn-soft);color:var(--warn);border-color:transparent}
/* 表格 */
.mk-wrap{overflow-x:auto;background:var(--panel);border:1px solid var(--line);border-radius:var(--r)}
.mk-wrap .mk-table th:first-child,.mk-wrap .mk-table td:first-child{padding-left:16px}
.mk-table{width:100%;border-collapse:collapse;font-size:13.5px}
.mk-table th{font-weight:500;color:var(--faint);font-size:12px;text-align:right;padding:8px 10px;border-bottom:1px solid var(--line);white-space:nowrap}
.mk-table td{padding:10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
.mk-table th:first-child,.mk-table td:first-child{text-align:left;padding-left:0}
.mk-table tr:last-child td{border-bottom:0}
.mk-table tr[data-q]:hover td{background:var(--panel2)}
.mk-table .cat{display:inline-block;min-width:38px;text-align:center;font-size:11px;padding:1px 6px;border-radius:4px;background:var(--brand-soft);color:var(--brand);margin-right:8px;font-weight:600}
.mk-table .nm{font-weight:500}
.mk-table b{font-weight:650}
.mk-sub td{font-size:12px;color:var(--muted);white-space:normal;text-align:left!important;background:var(--panel2)}
.mk-up{color:var(--up);font-weight:600}.mk-down{color:var(--down);font-weight:600}.mk-flat{color:var(--faint)}
.rng{display:inline-block;position:relative;width:90px;height:6px;border-radius:3px;background:var(--panel2);border:1px solid var(--line);vertical-align:middle}
.rng i{position:absolute;top:-3px;width:3px;height:10px;border-radius:2px;background:var(--brand)}
/* 工具条 */
.d-head{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin-bottom:14px}
.d-head h2{display:none}.d-head{margin-top:-6px}.d-head .sub{color:var(--muted);font-size:12.5px}
.mk-tools{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
.mk-tools input{flex:1;min-width:220px;max-width:420px;height:36px;border:1px solid var(--line);border-radius:8px;padding:0 12px;background:var(--panel);color:var(--text);font:inherit}
.mk-tools input:focus{outline:2px solid var(--brand-soft);border-color:var(--brand)}
.chip{display:inline-flex;align-items:center;height:30px;padding:0 12px;border-radius:999px;border:1px solid var(--line);background:var(--panel);color:var(--muted);font-size:12.5px}
.chip:hover{color:var(--text);text-decoration:none}.chip.on{background:var(--brand);border-color:var(--brand);color:#fff}
[data-theme=dark] .chip.on{color:#04201d}
.empty{padding:40px;text-align:center;color:var(--muted);background:var(--panel);border:1px dashed var(--line);border-radius:var(--r)}
body.has-bg .wb-solid{background:rgba(255,255,255,.96)}
[data-theme=dark] body.has-bg .wb-solid{background:rgba(18,26,43,.96)}
body.has-bg .wb-sub-pill{display:table;max-width:100%;margin-left:auto;margin-right:auto;padding:3px 10px;border:1px solid rgba(100,116,139,.22);border-radius:999px;background:rgba(255,255,255,.92);color:var(--text);line-height:1.5;text-align:center;overflow-wrap:anywhere}
[data-theme=dark] body.has-bg .wb-sub-pill{border-color:rgba(148,163,184,.24);background:rgba(18,26,43,.92);color:var(--text)}
.back{display:inline-block;margin-bottom:12px;color:var(--muted)}
/* 资讯 */
.nw-item{border-bottom:1px solid var(--line)}.nw-item:last-child{border-bottom:0}
.mk-wrap .nw-item a{padding:12px 16px}
.nw-item a{display:block;padding:10px 0;color:var(--text)}.nw-item a:hover{text-decoration:none}.nw-item a:hover .t{color:var(--brand)}
.nw-item .t{font-weight:500;line-height:1.45;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.nw-item .m{font-size:12px;color:var(--faint);margin-top:3px}
.nw-tag{display:inline-block;font-size:11px;font-weight:600;padding:0 6px;border-radius:4px;margin-right:6px;vertical-align:1px}
.nw-tag.bull{background:var(--up-soft);color:var(--up)}.nw-tag.bear{background:var(--down-soft);color:var(--down)}.nw-tag.neu{background:var(--panel2);color:var(--muted)}
.lv{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:7px;vertical-align:2px;background:var(--faint)}
.lv.red{background:#ef4444}.lv.orange{background:#f97316}.lv.blue{background:#3b82f6}.lv.green{background:#22c55e}
.nw-body{white-space:pre-wrap;line-height:1.8;margin-top:12px}
/* 插件包页面（KPI 等）通用样式 */
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px;margin-bottom:16px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:14px 16px}
.kpi .l{font-size:12px;color:var(--muted)}.kpi .v{font-size:21px;font-weight:650;margin-top:4px}
.kpi.warn{border-color:color-mix(in srgb,var(--up) 35%,var(--line))}.kpi.warn .v{color:var(--up)}
/* Agent */
.ag-row{display:flex;align-items:center;gap:10px;padding:9px 0;border-bottom:1px solid var(--line)}
.ag-row:last-of-type{border-bottom:0}
.ag-av{width:34px;height:34px;border-radius:50%;background:var(--brand-soft);color:var(--brand);display:grid;place-items:center;font-weight:700;position:relative;flex:none;overflow:hidden}
.ag-av img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.ag-av .dot{position:absolute;right:0;bottom:0;border:2px solid var(--panel);width:10px;height:10px;z-index:2}
.ag-av .dot.bad{background:#9ca3af}
.ag-av.off{filter:grayscale(1) brightness(.72);box-shadow:0 0 0 2px #64748b;transition:filter .3s}
[data-theme=dark] .ag-av.off{box-shadow:0 0 0 2px #cbd5e1}
.ag-off{display:inline-flex;align-items:center;margin-left:6px;border-radius:5px;padding:0 6px;background:#475569;color:#fff;font-size:11px;font-weight:700;line-height:18px;vertical-align:1px}
.ag-off[hidden]{display:none}
[data-theme=dark] .ag-off{background:#cbd5e1;color:#0f172a}
.ag-tx{min-width:0;flex:1}.ag-tx b{font-weight:600}.ag-tx .s{font-size:12px;color:var(--faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ag-st{font-size:11.5px;color:var(--muted);white-space:nowrap}
.ag-send{display:flex;gap:6px;margin-top:12px}
.ag-send select,.ag-send input,.notes-add input{height:34px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--text);font:inherit;padding:0 10px;min-width:0}
.ag-send input,.notes-add input{flex:1}
.btn{height:34px;padding:0 14px;border-radius:8px;border:0;background:var(--brand);color:#fff;font:inherit;font-weight:600;cursor:pointer;white-space:nowrap}
[data-theme=dark] .btn{color:#04201d}
.btn:hover{filter:brightness(1.05)}
.ag-msg{font-size:12px;color:var(--muted);margin-top:6px;min-height:18px}
.embed-frame{flex:1;width:100%;min-height:0;border:1px solid var(--line);border-radius:var(--r);background:var(--panel)}
.embed-note{font-size:12px;color:var(--faint);margin-top:8px}
/* 页面顶部分段切换（Agent 的聊天/指挥中心/接入、插件页） */
.seg-tabs{display:flex;gap:2px;flex:none;width:max-content;max-width:100%;margin:0 0 14px;padding:3px;border:1px solid var(--line);border-radius:11px;background:var(--panel2);overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch}
.seg-tabs::-webkit-scrollbar{display:none}
.seg-tabs a{position:relative;flex:none;padding:6px 16px;border-radius:8px;font-size:13px;line-height:1.4;color:var(--muted);text-decoration:none;white-space:nowrap;transition:background .15s,color .15s}
.seg-tabs a:hover{color:var(--text)}
.seg-tabs a.on{background:var(--panel);color:var(--brand);font-weight:600;box-shadow:0 1px 3px rgba(15,23,42,.1)}
.seg-tabs .rd{position:absolute;top:5px;right:6px;width:7px;height:7px;border-radius:50%;background:#ef4444;box-shadow:0 0 0 2px var(--panel2)}
.seg-tabs a.on .rd{box-shadow:0 0 0 2px var(--panel)}
/* 便签（首页内核卡 memo） */
.notes-add{display:flex;gap:6px;margin-bottom:8px}
.notes-status{font-size:12px;color:var(--warn)}
.note-row{display:flex;align-items:center;gap:8px;padding:7px 0;border-bottom:1px solid var(--line)}
.note-row:last-child{border-bottom:0}
.note-check,.note-del{border:1px solid var(--line);background:var(--panel);color:var(--faint);width:22px;height:22px;border-radius:6px;cursor:pointer;font-size:11px;flex:none;padding:0}
.note-del{border:0;opacity:0}.note-row:hover .note-del{opacity:1}
.note-text{flex:1;min-width:0;word-break:break-all}
.note-row.done .note-text{text-decoration:line-through;color:var(--faint)}.note-row.done .note-check{background:var(--down);color:#fff;border-color:var(--down)}
/* 更多区 */
.more-h{display:flex;align-items:center;gap:10px;margin:28px 0 12px;color:var(--muted);font-size:13px;font-weight:600;cursor:pointer;user-select:none}
.more-h:after{content:"";flex:1;height:1px;background:var(--line)}
.more-h.more-top{margin:0 0 14px}.more-closed .more-h.more-top{margin-bottom:16px}.home-wrap>#homeGrid{margin-bottom:18px}.more-h .ar{transition:transform .15s}.more-closed .more-h .ar{transform:rotate(-90deg)}.more-closed #homeGrid{display:none}
.home-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px;align-items:start}
.home-grid.masonry{grid-auto-rows:2px;row-gap:0}
.home-card.dragging{opacity:.4}
.drag-handle{cursor:grab;color:var(--faint);font-size:12px;letter-spacing:-2px}
/* 首页布局（2026-11-30）：标题旁「编辑首页」、下方一行只剩一张时占满、标准小卡（docs/PLUGIN_DEV.md §18） */
.hl-head{display:flex;align-items:center;gap:8px;margin:0 0 14px}.hl-head .more-h.more-top{margin:0;flex:1;min-width:0}.more-closed .hl-head{margin-bottom:16px}
.hl-tt{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hl-edit{flex:none;height:28px;padding:0 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--muted);font:inherit;font-size:12.5px;cursor:pointer;white-space:nowrap}.hl-edit:hover,.hl-edit:focus-visible{border-color:var(--brand);color:var(--brand)}
@media (max-width:600px){.hl-drag{display:none}}
.g12.hl-one>.widget{grid-column:1/-1}
.hc-list li{min-width:0}.hc-list a{display:block;color:inherit;text-decoration:none}.hc-list a:hover .hc-t{color:var(--brand)}
.hc-row{display:flex;align-items:center;gap:6px;min-width:0}.hc-t{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hc-b{flex:none;font-size:11px;line-height:18px;padding:0 6px;border-radius:999px;border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.hc-mk{flex:none;display:inline-flex;align-items:center;justify-content:center;min-width:16px;height:16px;padding:0 2px;border-radius:4px;color:#fff;font-size:10px;font-weight:700;line-height:1;font-style:normal;box-sizing:border-box}
.hc-mk+.hc-b{margin-left:-2px}
.plh-l small.hc-s,.hc-list small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hc-metric{display:block;color:inherit;text-decoration:none}.hc-empty,.hc-err{font-size:13px;padding:6px 0}
.hc-foot{display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap;min-width:0}.hc-act{font-size:12.5px;line-height:26px;padding:0 10px;border-radius:999px;border:1px solid var(--brand);color:var(--brand);text-decoration:none;white-space:nowrap}
.hc-note{margin-left:auto;font-size:11.5px;color:var(--faint);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* 天气 */
.wx-now{display:flex;align-items:center;gap:14px}.wx-temp{font-size:36px;font-weight:650;line-height:1}
.wx-cond{font-size:13px}.wx-cond small{color:var(--faint)}
.wx-week{display:grid;grid-template-columns:repeat(7,1fr);gap:2px;margin-top:14px;text-align:center}
.wx-day{font-size:11.5px;color:var(--muted);min-width:0}.wd-nm{white-space:nowrap;overflow:hidden;text-overflow:clip}.wd-ic{font-size:17px;margin:3px 0}.wd-t{font-size:11px;color:var(--faint);white-space:nowrap;line-height:1.35;font-variant-numeric:tabular-nums}.wd-t b{display:block;font-weight:600;color:var(--muted)}.wd-t span{display:block}
/* 倒计时 */
.cd-card{cursor:pointer}.cd-set-hint{margin-left:auto;font-size:12px;color:var(--faint)}
.cd-row{display:flex;justify-content:space-between;align-items:baseline;padding:8px 0;border-bottom:1px solid var(--line)}.cd-row:last-child{border-bottom:0}
.cd-num{font-size:20px;font-weight:650;font-variant-numeric:tabular-nums}.cd-num small{font-size:12px;color:var(--muted);font-weight:400}
.cd-modal{display:none;position:fixed;inset:0;background:rgba(15,23,42,.45);z-index:50;align-items:center;justify-content:center}
.cd-modal.open{display:flex}
.cd-modal-box{background:var(--panel);border-radius:14px;padding:20px;width:min(440px,92vw);border:1px solid var(--line)}
.cd-modal-box h3{margin:0 0 4px}.cd-modal-box .sub{font-size:12.5px;color:var(--muted);margin-bottom:12px}
.cd-item{display:flex;gap:10px;align-items:center;padding:6px 0;border-bottom:1px solid var(--line)}.cd-item .nm{flex:1}.cd-item .dt{color:var(--muted);font-size:12px}
.cd-item .del{border:0;background:transparent;color:var(--faint);cursor:pointer}
.cd-item .del:hover{color:#ef4444}.cd-item.off .nm{color:var(--faint);text-decoration:line-through}
.cd-back{border:1px solid var(--line);background:transparent;color:var(--brand);border-radius:6px;padding:2px 8px;cursor:pointer;font:inherit;font-size:12px}
.cd-sec{font-size:12px;color:var(--muted);margin:10px 0 2px}.cd-msg{min-height:18px;font-size:12.5px;color:var(--muted)}.cd-msg.bad{color:#ef4444}
.cd-reset{border:0;background:transparent;color:var(--faint);font:inherit;font-size:12px;cursor:pointer;padding:0;margin:0 0 8px;text-decoration:underline}.cd-empty{padding:10px 0;color:var(--faint);font-size:13px}
.cd-add{display:flex;gap:6px;margin:12px 0}.cd-add input{flex:1;min-width:0;height:34px;border:1px solid var(--line);border-radius:8px;padding:0 8px;background:var(--panel);color:var(--text)}
.cd-add button,.cd-close{height:34px;border:0;border-radius:8px;background:var(--brand);color:#fff;padding:0 12px;cursor:pointer;font:inherit}
[data-theme=dark] .cd-add button{color:#04201d}
.cd-close{width:100%;background:var(--panel2);color:var(--text);border:1px solid var(--line)}
/* 日历 */
.cal{width:100%;border-collapse:collapse;text-align:center;table-layout:fixed}
.cal th{font-size:11.5px;color:var(--faint);font-weight:500;padding:4px 0}
.cal td{padding:3px 0;border-radius:8px}.cal td.cal-pad{border:0;background:none;padding:0}.cal .cal-day{font-size:13px;font-weight:500}.cal .cal-sub{font-size:10px;color:var(--faint);white-space:nowrap;overflow:hidden}
.cal .cal-sub.hol{color:var(--up)}.cal .cal-sub.term{color:var(--down)}
.cal td.today{background:var(--brand);color:#fff}.cal td.today .cal-sub{color:rgba(255,255,255,.85)}
[data-theme=dark] .cal td.today{color:#04201d}[data-theme=dark] .cal td.today .cal-sub{color:rgba(4,32,29,.78)}
.cal td.cal-pick{cursor:pointer}.cal td.cal-pick:not(.today):hover{background:var(--panel2)}.cal td.today.cal-pick:hover{filter:brightness(1.08)}.cal td.sel:not(.today){box-shadow:inset 0 0 0 1.5px var(--brand)}
.cal-nav{display:flex;gap:4px;margin-left:auto}.cal-nav button{font:inherit;font-size:13px;min-width:26px;height:24px;padding:0 6px;border:1px solid var(--line);border-radius:6px;background:var(--panel2);color:var(--muted);cursor:pointer}.cal-nav button:hover{color:var(--text)}
.alm{margin-top:10px;padding-top:10px;border-top:1px solid var(--line);font-size:12px;line-height:1.5}.alm:empty{display:none}
.alm-h{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}.alm-h b{font-size:14px;color:var(--text)}.alm-h span{color:var(--muted)}
.alm-gz{color:var(--muted);margin:2px 0 6px}
.alm-row{display:flex;gap:8px;align-items:flex-start;margin:5px 0}.alm-row em{flex:none;font-style:normal;font-weight:700;color:#fff;width:22px;height:22px;border-radius:6px;display:grid;place-items:center;font-size:12px}
.alm-row.yi em{background:#16a34a}.alm-row.ji em{background:#dc2626}
.alm-row div{display:flex;flex-wrap:wrap;gap:4px 10px;padding-top:2px}.alm-row i{font-style:normal;color:var(--text)}
.alm-meta{display:flex;flex-wrap:wrap;gap:2px 12px;color:var(--muted);margin-top:6px}.alm-pz{color:var(--faint);font-size:11px;margin-top:3px}
/* 快捷入口 */
.ql{display:flex;flex-direction:column;padding:9px 0;border-bottom:1px solid var(--line);color:var(--text)}.ql:last-child{border-bottom:0}
.ql:hover{text-decoration:none}.ql:hover b{color:var(--brand)}.ql b{font-weight:600;font-size:13.5px}.ql span{font-size:12px;color:var(--faint)}
/* 系统 */
.st-row{display:flex;align-items:center;gap:10px;padding:6px 0;font-size:13px}
.st-nm{width:76px;color:var(--muted);flex:none}.st-bar{flex:1;height:6px;border-radius:3px;background:var(--panel2);overflow:hidden;border:1px solid var(--line)}
.st-bar i{display:block;height:100%}.st-bar i.ok{background:var(--down)}.st-bar i.warn{background:var(--warn)}.st-bar i.bad{background:var(--up)}
.st-vl{margin-left:auto;font-variant-numeric:tabular-nums;white-space:nowrap}
.dot-ok{color:var(--down)}.dot-bad{color:var(--up)}.dot-warn{color:var(--warn)}
/* 接入调试 */
.cx-wrap{flex:1;min-height:0;overflow:auto}
.cx-card{margin-bottom:14px}.cx-card .widget-h{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}
.cx-st{font-size:12px;color:var(--muted)}
.cx-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:6px 0}
.cx-row code{font-size:12px;background:var(--panel2);border:1px solid var(--line);padding:3px 8px;border-radius:6px;word-break:break-all}
.cx-card button{border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:4px 10px;cursor:pointer;font:inherit;font-size:12px}
.cx-card button:hover{border-color:var(--brand);color:var(--brand)}.cx-card button.warn{color:var(--up)}.cx-card button.warn:hover{border-color:var(--up)}
.cx-pre{background:#0f172a;color:#e2e8f0;padding:10px 12px;border-radius:8px;font-size:12px;overflow:auto;white-space:pre}
.cx-card summary{cursor:pointer;margin:8px 0;font-size:13px;color:var(--muted)}.cx-card summary::marker{color:var(--brand)}.cx-res{font-size:13px}
.cx-edit input{border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:5px 9px;font:inherit;font-size:13px}.cx-edit .cx-row b{min-width:4em}
.cx-card button.cx-add,.cx-row button.cx-add{border:1px dashed var(--brand);background:var(--panel);color:var(--brand);border-radius:8px;padding:6px 14px;cursor:pointer;font:inherit;font-size:13px}
/* 背景面板 */
.bg-set-panel{display:none;position:fixed;left:12px;bottom:64px;z-index:60;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;width:220px;box-shadow:0 8px 24px rgba(0,0,0,.12)}
.bg-set-panel.open{display:block}.bg-set-t{font-weight:600;margin-bottom:8px}.bg-set-panel input{width:100%}
.bg-set-v{display:flex;justify-content:space-between;font-size:11.5px;color:var(--muted)}
[data-theme=dark] body{background:var(--bg)!important}
.tbl-scroll{overflow-x:auto}
.star{border:0;background:none;cursor:pointer;color:var(--faint);font-size:15px;padding:0 6px 0 0;vertical-align:-1px}.star.on{color:#f59e0b}
.spark{display:block}.spark polyline{fill:none;stroke-width:1.6;stroke:var(--faint)}.spark.up polyline{stroke:var(--up)}.spark.down polyline{stroke:var(--down)}
.spark-none{font-size:11px;color:var(--faint)}
.nw-tag.tp-chem{background:var(--brand-soft);color:var(--brand)}.nw-tag.tp-oil{background:var(--warn-soft);color:var(--warn)}.nw-tag.tp-macro{background:var(--panel2);color:var(--muted);border:1px solid var(--line)}.nw-tag.tp-geo{background:var(--panel2);color:var(--faint);border:1px solid var(--line)}.nw-tag.tp-plant{background:var(--up-soft);color:var(--up)}.nw-hint{margin:0 0 10px;padding:8px 12px;border-radius:12px;background:var(--panel);border:1px solid var(--line);line-height:1.6}
.card.s6{margin-bottom:16px}
.pill .mk-up,.pill .mk-down{font-weight:600}
/* 手机 */
.bottombar{display:none}
/* 导航固定（wbcore/navpins.py）：pc-off 只在宽屏隐藏；mb-in 已在手机底栏，窄屏「更多」抽屉里不重复 */
@media (min-width:861px){.nav .nav-a.pc-off{display:none}}
@media (max-width:860px){.nav .nav-a.mb-in{display:none}.bottombar a{min-width:0}.bottombar a span{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:0 2px}}
/* 底栏固定位最多 6 个（加首页、更多共 8 个）：7 个及以上字缩小，极窄屏只留图标；高度不变，播放器位置不受影响 */
@media (max-width:860px){.bottombar.bb-dense a{font-size:10px;letter-spacing:-.02em}.bottombar.bb-dense a span{padding:0 1px}}
@media (max-width:340px){.bottombar.bb-dense a span{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}.bottombar.bb-dense a{gap:0}}
@media (max-width:1180px){.s8,.s4{grid-column:span 12}.s3{grid-column:span 6}}
@media (max-width:860px){
 .nav{display:none}.topbar{padding:0 14px}.content{padding:14px 14px 84px}
 .strip .hide-m{display:none}
 .s3{grid-column:span 6}.kc{padding:12px 14px}.kc-v{font-size:20px}.kc-s{display:none}.hide-m{display:none}.strip .pill:nth-child(2){display:none}
 .bottombar{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:30;background:var(--panel);border-top:1px solid var(--line);padding-bottom:env(safe-area-inset-bottom)}
 .bottombar a{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px;padding:8px 0 6px;color:var(--muted);font-size:11px}
 .bottombar a.on{color:var(--brand)}.bottombar a:hover{text-decoration:none}
 .app.agent-mode .content{flex:none;height:calc(100dvh - 52px - 56px - env(safe-area-inset-top) - env(safe-area-inset-bottom));padding:0}
 .app.agent-mode{min-height:0}
 .app.agent-mode .embed-frame{border:0;border-radius:0}
 .app.agent-mode .embed-note,.app.agent-mode .d-head{display:none}
 .app.agent-mode .seg-tabs{display:flex;width:auto;margin:8px 12px}
 .app.agent-mode .seg-tabs a{flex:1;text-align:center;padding:7px 6px}
 body.agent-in-conv .app.agent-mode .seg-tabs{display:none}
 .app.agent-mode .cx-wrap{overflow:auto;padding:0 12px 16px;min-height:0;flex:1}
 .topbar{height:52px;gap:10px;padding-top:env(safe-area-inset-top);height:calc(52px + env(safe-area-inset-top))}
 .topbar h1{font-size:16px;display:flex;align-items:center;gap:8px;min-width:0;overflow:hidden;text-overflow:ellipsis}
 .topbar .tb-logo{display:block}
 .strip{gap:4px}.strip .pill{height:28px;padding:0 9px;font-size:12px}
 .strip .pill.clk{display:none}
 #sysPill .st-t{display:none}#sysPill{padding:0 10px}
 .bottombar a{min-height:56px;justify-content:center}
 .mk-tools{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch;margin-left:-14px;margin-right:-14px;padding:0 14px}
 .mk-tools::-webkit-scrollbar{display:none}
 .nav-mask{display:none;position:fixed;inset:0;z-index:39;background:rgba(15,23,42,.38)}
 body.nav-sheet .nav-mask{display:block}
 body.nav-sheet .nav{display:flex;position:fixed;left:0;right:0;top:auto;bottom:0;z-index:40;width:auto;height:auto;max-height:82dvh;border-right:0;border-top:1px solid var(--line);border-radius:18px 18px 0 0;padding:10px 14px calc(14px + env(safe-area-inset-bottom));box-shadow:0 -8px 30px rgba(0,0,0,.15);background:var(--panel);animation:shUp .18s ease-out}
 body.nav-sheet .nav:before{content:"";display:block;width:38px;height:4px;border-radius:2px;background:var(--line);margin:0 auto 10px;flex:none;order:-2}
 @keyframes shUp{from{transform:translateY(40px);opacity:.4}to{transform:none;opacity:1}}
 .nav .brand{padding-bottom:10px}
 .nav .nav-a{padding:10px 10px}
 .nav-foot{order:-1;margin:0 0 6px;padding:4px 0 10px;border-top:0;border-bottom:1px solid var(--line);justify-content:space-between}
 .nav-foot #collapseBtn{display:none}
 .nav-foot .icon-btn{flex:1;width:auto;height:auto;flex-direction:column;display:flex;align-items:center;gap:4px;padding:8px 0;font-size:11.5px}
 .nav-foot .icon-btn:after{content:attr(data-l)}
 .nav-foot .icon-btn svg.i{width:20px;height:20px}
 .bg-set-panel{bottom:calc(76px + env(safe-area-inset-bottom));left:50%;transform:translateX(-50%);z-index:60}.mk-tools .chip{flex:none}.mk-tools input{min-width:0}
 #mkTable th:nth-child(n+5),#mkTable tr:not(.mk-sub) td:nth-child(n+5){display:none}
 #mkTable td:first-child{white-space:normal;min-width:150px}
 #mkTable th,#mkTable td{padding-left:8px;padding-right:8px}
 .mk-sub td{font-size:11.5px}
 .d-head .sub{font-size:12px}
 .more-h{font-size:12.5px}
}
.tb-logo{display:none;width:24px;height:24px;border-radius:6px;flex:none}
@media (max-width:480px){.g12{gap:10px}}
.widget-h h2 svg.i,.card h3 svg.i{width:17px;height:17px;color:var(--brand)}
.card h3 svg.i{vertical-align:-3px;margin-right:6px}
.collapsed #collapseBtn svg.i{transform:rotate(180deg)}
.pl-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 14px}.pl-bar .meta{flex:1;min-width:200px}
.pl-card .widget-h{display:flex;align-items:center;gap:10px}.pl-card .widget-h h2{flex:1;min-width:0}
.pl-st{font-size:12px;white-space:nowrap}.pl-st.on{color:var(--down)}.pl-st.off{color:var(--muted)}.pl-st.bad{color:var(--up)}
.pl-desc{font-size:13.5px;margin:0 0 6px}.pl-meta{font-size:12px;color:var(--muted)}
.pl-prob{margin:8px 0 0;padding:8px 10px 8px 26px;border-radius:8px;background:rgba(239,68,68,.08);color:var(--up);font-size:12.5px;line-height:1.6}
.pl-note{margin-top:8px;font-size:12.5px;color:var(--warn)}
.pl-sec{margin-top:12px;border-top:1px dashed var(--line);padding-top:10px}.pl-sec>b{display:block;font-size:12.5px;color:var(--muted);font-weight:600;margin-bottom:6px}
.pl-act{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:4px 0;font-size:13px}.pl-act code{font-size:12px;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:1px 6px}
.pl-act .tag{font-size:11px;border-radius:999px;padding:1px 7px;border:1px solid var(--line);color:var(--muted)}.pl-act .tag.w{color:var(--warn);border-color:var(--warn)}.pl-act .tag.h{color:var(--up);border-color:var(--up)}
.pl-act .sp{flex:1}.pl-form{display:flex;gap:6px;flex-wrap:wrap;width:100%;padding:4px 0 2px}.pl-form input{flex:1;min-width:120px;font:inherit;font-size:12.5px;padding:6px 9px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text)}
.pl-out{width:100%;margin:4px 0 0;max-height:220px;overflow:auto;font-size:12px;background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px 10px;white-space:pre-wrap;word-break:break-all}
.pl-log summary{cursor:pointer;font-size:12.5px;color:var(--muted)}.pl-log pre{max-height:200px;overflow:auto;font-size:11.5px;background:var(--panel2);border-radius:8px;padding:8px 10px;margin:6px 0 0;white-space:pre-wrap;word-break:break-all}
.pl-card button[disabled]{opacity:.55;cursor:default}
.pl-bar button{border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:6px 11px;cursor:pointer;font:inherit;font-size:12.5px}.pl-bar button:hover{border-color:var(--brand);color:var(--brand)}.pl-bar .meta{margin:0}
.pl-bar .btn{border-color:transparent;background:var(--brand);color:#fff;font-weight:600}.pl-bar .btn:hover{color:#fff;filter:brightness(1.08)}[data-theme=dark] .pl-bar .btn,[data-theme=dark] .pl-bar .btn:hover{color:#04201d}
.hs{grid-column:span 6}@media (max-width:1180px){.hs{grid-column:span 12}}
.pl-home.s12{grid-column:1/-1}.pl-home .widget-h{display:flex;align-items:center;gap:8px}.pl-home .widget-h h2{flex:1;min-width:0}.pl-home .more{font-size:12px;color:var(--muted);text-decoration:none;white-space:nowrap}
.plh-b{min-height:40px}.plh-f{font-size:11px;color:var(--faint);margin-top:8px}.plh-f.bad{color:var(--up)}
.plh-m{font-size:30px;font-weight:700;line-height:1.2}.plh-m small{font-size:13px;font-weight:400;color:var(--muted);margin-left:4px}.plh-ml{font-size:12.5px;color:var(--muted);margin-top:2px}
.plh-l{list-style:none;margin:0;padding:0}.plh-l li{padding:7px 0;border-bottom:1px dashed var(--line);font-size:13px;line-height:1.5;overflow:hidden;text-overflow:ellipsis}.plh-l li:last-child{border-bottom:0}.plh-l small{display:block;color:var(--muted);font-size:11.5px}
.plh-t{width:100%;border-collapse:collapse;font-size:12.5px}.plh-t th,.plh-t td{padding:5px 6px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap;max-width:220px;overflow:hidden;text-overflow:ellipsis}.plh-t th{color:var(--muted);font-weight:500}.plh-tw{overflow-x:auto}
.plh-x{font-size:13px;line-height:1.7;white-space:pre-wrap;word-break:break-word}
.pl-outw{width:100%;margin-top:6px}.pl-res{font-size:13px;margin:2px 0 6px}.pl-res.ok{color:var(--down)}.pl-res.bad{color:var(--up)}
.pl-tw{width:100%;max-height:360px;overflow:auto;border:1px solid var(--line);border-radius:8px}
.pl-tb{width:100%;border-collapse:collapse;font-size:12.5px}.pl-tb th,.pl-tb td{padding:5px 9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;word-break:break-word}
.pl-tb thead th{position:sticky;top:0;background:var(--panel2);font-weight:600;color:var(--muted)}.pl-kv{margin-top:6px}.pl-kv th{width:30%;color:var(--muted);font-weight:500}
.pl-ol{margin:4px 0;padding-left:22px;font-size:13px;line-height:1.7}.pl-raw summary{cursor:pointer;font-size:12px;color:var(--faint);margin-top:6px}
.sy-form{display:grid;grid-template-columns:1fr 1fr;gap:8px 14px;margin-bottom:10px}@media (max-width:700px){.sy-form{grid-template-columns:1fr}}
.sy-form .sy-wide{grid-column:1/-1}.sy-form label{display:flex;align-items:center;gap:10px;font-size:13px;color:var(--faint);white-space:nowrap}
.sy-in{flex:1;min-width:0;font:inherit;font-size:13px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text);outline:none}.sy-in:focus{border-color:var(--brand)}
.sy-row{display:flex;gap:6px;align-items:center;margin-bottom:6px}.sy-row .w1{flex:1 1 110px}.sy-row .w2{flex:2 1 160px}.ak-row .w1{flex:1 1 90px;min-width:80px}.ak-row .w2{flex:3 1 220px}
@media (max-width:700px){.sy-row{flex-wrap:wrap;padding-bottom:6px;border-bottom:1px dashed var(--line)}.sy-row .w1,.sy-row .w2{flex:1 1 100%}}
.ak-card .sy-ic{padding:5px 9px;font-size:12px;line-height:1}.ak-card .sy-ic[disabled]{opacity:.35;cursor:default}.ak-card .sy-del:hover{color:var(--up);border-color:var(--up)}
.sy-sub{font-size:12.5px;color:var(--muted);font-weight:600;margin-bottom:6px}.sy-more summary{cursor:pointer;font-size:12.5px;color:var(--muted);margin-top:8px}
.sy-found{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}.ak-card .sy-found button{text-align:left}.sy-found small{color:var(--muted)}
.pl-help{font-size:11.5px;color:var(--muted);margin:-4px 0 8px 0}
.st-sec{font-size:11.5px;color:var(--faint);font-weight:600;letter-spacing:.04em;margin:10px 0 2px;padding-top:8px;border-top:1px dashed var(--line)}
a.st-link{color:inherit;text-decoration:none;border-radius:6px}a.st-link:hover .st-nm{color:var(--brand)}.st-k{font-size:10.5px;color:var(--faint);border:1px solid var(--line);border-radius:999px;padding:0 5px;margin-left:4px;font-weight:400}
.dot-warn{color:var(--warn)}
.pl-set label{display:flex;align-items:center;gap:10px;margin:0 0 8px;font-size:13px;color:var(--faint);flex-wrap:wrap}.pl-set label input{flex:1;min-width:180px;font:inherit;font-size:13px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text);outline:none}.pl-set label input:focus{border-color:var(--brand)}.pl-set label input[disabled]{opacity:.6}
.pl-set label button{border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:6px 11px;cursor:pointer;font:inherit;font-size:12.5px}.pl-set label .ak-ok,.pl-set label .ak-no{font-size:11.5px}
.pl-dr .pl-files{font-size:12px;color:var(--muted);margin-top:6px;line-height:1.7}.pl-dr .pl-files code{margin-right:8px}
.pl-st.wait{color:#d97706}
.pl-miss{font-size:12px;color:var(--up);white-space:nowrap}
.widget.sy-plgo{display:flex;flex-direction:row;flex-wrap:wrap;justify-content:flex-start;text-align:left;align-items:center;gap:4px 12px;margin:0 0 14px;padding:13px 18px;color:var(--text);font-size:13.5px;text-decoration:none}.widget.sy-plgo:hover{color:var(--brand);text-decoration:none}.sy-plgo .ak-no{font-size:12.5px}.sy-plgo .go{margin-left:auto;color:var(--muted)}
.pl-card.ak-card button.pl-del{color:var(--up);border-color:transparent;background:transparent}.pl-card.ak-card button.pl-del:hover{border-color:var(--up);color:var(--up)}
.pl-trash>summary{cursor:pointer;list-style:none}.pl-trash>summary::-webkit-details-marker{display:none}.pl-trash>summary h2{font-size:14px;color:var(--muted)}
.pl-pagew{padding:0;overflow:hidden;margin-bottom:16px}.pl-frame{display:block;width:100%;height:70vh;border:0;background:transparent}
.pl-pv{position:fixed;inset:0;z-index:9000;background:rgba(15,23,42,.45);display:flex;align-items:center;justify-content:center;padding:16px}
.pl-pvb{background:var(--panel,#fff);border-radius:14px;width:min(1100px,100%);height:min(86vh,900px);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 20px 60px rgba(0,0,0,.25)}
.pl-pvh{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--line)}.pl-pvh .meta{flex:1;font-size:12px}.pl-pvh button{border:1px solid var(--line);background:transparent;color:inherit;border-radius:8px;padding:5px 12px;cursor:pointer}
.pl-pvb iframe{flex:1;width:100%;border:0;background:#fff}
.pl-sw{display:inline-flex;align-items:center;gap:6px;font-size:13px;margin:4px 0 6px;cursor:pointer}.pl-sw input{width:16px;height:16px}
.pl-h{font-size:14px;margin:6px 0 10px;font-weight:600}.pl-h small{font-weight:400;color:var(--muted);margin-left:6px;font-size:12px}
.ak-card{margin-bottom:14px}.ak-card .btn[disabled]{opacity:.45;cursor:not-allowed}.pu-prefs{display:flex;flex-wrap:wrap;gap:6px 18px;margin:12px 0 8px}.pu-prefs label{display:flex;align-items:center;gap:6px;font-size:13px;cursor:pointer}.pu-devs{border-top:1px solid var(--line);margin-top:6px}.pu-dev{display:flex;align-items:center;gap:8px;padding:9px 0;border-bottom:1px solid var(--line)}.pu-dn{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}.pu-dn small{color:var(--muted);font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.pu-tip{margin-top:8px;padding:8px 10px;border-radius:10px;background:var(--warn-soft);color:var(--text)}.ak-card .widget-h{display:flex;justify-content:space-between;align-items:center}
.ak-ok{color:var(--down);font-size:12px}.ak-no{color:var(--warn);font-size:12px}
.nd-form label{display:flex;align-items:center;gap:10px;margin:0 0 8px;font-size:13px;color:var(--faint)}.nd-form label input{flex:1;min-width:0;font:inherit;font-size:13px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text);outline:none}.nd-form label input:focus{border-color:var(--brand)}
.ak-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
/* 音乐源卡片（设置页，2026-11-29） */
.ms-list{display:flex;flex-direction:column;gap:8px;margin-bottom:8px}.ms-row{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;border:1px solid var(--line);border-radius:12px;background:var(--panel2)}.ms-row.on{border-color:var(--brand);box-shadow:0 0 0 1px var(--brand-soft) inset}
.ms-ic{width:32px;height:32px;flex:none;border-radius:9px;background:var(--brand-soft);color:var(--brand);display:grid;place-items:center;font-size:16px}.ms-main{flex:1;min-width:0}.ms-name{display:flex;align-items:center;gap:6px;flex-wrap:wrap}.ms-name b{font-size:14px;overflow-wrap:anywhere}
.ms-cur{font-size:11px;padding:1px 7px;border-radius:999px;background:var(--brand);color:var(--brand-ink,#fff)}.ms-sub{font-size:12px;color:var(--muted);margin-top:2px;overflow-wrap:anywhere}.ms-muted{color:var(--muted);font-size:12px}
.ms-acts{display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;flex:none;max-width:46%}.ak-card button.ms-del:not(.btn):hover{color:var(--up);border-color:var(--up)}
.ms-ne{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:8px;font-size:13px}.ms-av{width:26px;height:26px;border-radius:50%;object-fit:cover;flex:none}.ms-av0{display:grid;place-items:center;background:var(--brand-soft);color:var(--brand)}.ms-vip{font-size:10.5px;font-weight:700;padding:1px 6px;border-radius:6px;background:#f5c542;color:#4a3300}
.ms-box{width:min(480px,94vw);max-height:90vh;overflow:auto}.ms-field{display:flex;align-items:center;gap:10px;margin:0 0 9px;font-size:13px;color:var(--muted)}.ms-field>span{flex:0 0 78px}.ms-field>span i{color:var(--up);font-style:normal}
.ms-field input,.ms-field select{flex:1;min-width:0;font:inherit;font-size:13px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text);outline:none}.ms-field input:focus,.ms-field select:focus{border-color:var(--brand)}
.ms-pw,.ms-field>.ms-pw{flex:1 1 auto;display:flex;gap:6px;min-width:0}.ms-pw input{flex:1;min-width:0}.ms-pw button{flex:none}.ms-chk{display:flex;align-items:flex-start;gap:8px;font-size:13px;margin:4px 0 10px;cursor:pointer}.ms-chk small{display:block;color:var(--muted);font-size:11.5px}
.ms-note{font-size:12px;line-height:1.6;padding:8px 10px;border-radius:10px;background:var(--warn-soft);margin:6px 0}.ms-foot{justify-content:flex-end;margin-top:10px}
.ms-qr{display:flex;justify-content:center;margin:12px 0}.ms-qr img{width:200px;height:200px;image-rendering:pixelated;background:#fff;padding:8px;border-radius:12px;border:1px solid var(--line)}.ms-qr-url{font-size:12px;word-break:break-all}.ms-qr-st{text-align:center;font-size:13px;color:var(--muted)}.ms-qr-st.ok{color:var(--down)}
@media (max-width:640px){.ms-row{flex-wrap:wrap}.ms-acts{max-width:none;width:100%;justify-content:flex-start;padding-left:42px}.ms-field{flex-direction:column;align-items:stretch;gap:4px}.ms-field>span{flex:none}.ms-box{width:100vw;max-width:100vw}}
.ak-v{flex:1;min-width:200px;font-size:12.5px;background:var(--panel2);border:1px solid var(--line);padding:7px 10px;border-radius:8px;word-break:break-all;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.ak-v i{color:var(--faint);font-style:normal;font-family:inherit}
.ak-row input{flex:1;min-width:220px;font:inherit;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text);outline:none}
.ak-row input:focus{border-color:var(--brand)}
.ak-card button:not(.btn){border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:6px 11px;cursor:pointer;font:inherit;font-size:12.5px}
.ak-card button:not(.btn):hover{border-color:var(--brand);color:var(--brand)}
.ak-card .ak-ic{padding:5px 8px;display:inline-flex}
.ak-res{font-size:13px;margin-top:8px;min-height:0}.ak-res.ok{color:var(--down)}.ak-res.bad{color:var(--up)}
.ak-meta{font-size:12px;color:var(--muted);margin-top:8px}

/* 全局 Navidrome 小播放器 */
.wbp-player{position:fixed;left:242px;bottom:18px;z-index:36;width:min(470px,calc(100vw - 260px));font-size:13px;color:var(--text)}
.app.collapsed~.wbp-player{left:86px;width:min(470px,calc(100vw - 104px))}
#wbpPlaylistSelect{width:100%;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text);font:inherit}
@media(max-width:860px){.wbp-player,.app.collapsed~.wbp-player{left:12px;right:12px;bottom:calc(72px + env(safe-area-inset-bottom));width:auto;max-width:470px}}

.icon-btn.on{color:var(--brand);background:var(--brand-soft)}
"""

SIMPLE_CSS = r"""
:root{color-scheme:light;--bg:#f4f6f9;--panel:#fff;--panel2:#f8fafc;--line:#e5e8ee;--text:#1e293b;--muted:#64748b;--brand:#0f766e;--brand-ink:#fff;--up:#dc2626;--up-soft:#fdecec}
[data-theme=dark]{color-scheme:dark;--bg:#0b1120;--panel:#121a2b;--panel2:#0f1726;--line:#1f2a3e;--text:#e2e8f0;--muted:#94a3b8;--brand:#2dd4bf;--brand-ink:#04201d;--up:#f87171;--up-soft:#3a1717}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{background:var(--bg);color:var(--text);font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",sans-serif;-webkit-font-smoothing:antialiased;display:flex;align-items:flex-start;justify-content:center;padding:12vh 16px 24px}
a{color:var(--brand);text-decoration:none}a:hover{text-decoration:underline}
.login{width:100%;max-width:360px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:28px 26px;box-shadow:0 1px 2px rgba(15,23,42,.04),0 8px 24px rgba(15,23,42,.06)}
.login .brandrow{display:flex;align-items:center;gap:10px;margin-bottom:18px}
.login .logo{width:34px;height:34px;border-radius:10px;background:var(--brand);color:var(--brand-ink);display:grid;place-items:center;font-weight:700;font-size:16px}
.login .brandrow b{font-size:16px}
.login h2{margin:0 0 4px;font-size:18px}
.login p{margin:0 0 16px;color:var(--muted);font-size:13px}
.login input{display:block;width:100%;margin:0 0 10px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--panel2);color:var(--text);font:inherit;outline:none}
.login input:focus{border-color:var(--brand);background:var(--panel);box-shadow:0 0 0 3px color-mix(in srgb,var(--brand) 18%,transparent)}
.login button{display:block;width:100%;margin-top:6px;padding:10px;border:0;border-radius:10px;background:var(--brand);color:var(--brand-ink);font:inherit;font-weight:600;cursor:pointer}
.login button:hover{filter:brightness(1.08)}
.err{background:var(--up-soft);color:var(--up);border-radius:8px;padding:8px 10px;margin:0 0 12px;font-size:13px}
"""

TOP_JS = r"""<script>(function(){
var app=document.querySelector(".app");
try{if(localStorage.getItem("wbp_nav_collapsed")==="1"){app.classList.add("collapsed");}}catch(e){}
var cb=document.getElementById("collapseBtn");if(cb){cb.addEventListener("click",function(){app.classList.toggle("collapsed");try{localStorage.setItem("wbp_nav_collapsed",app.classList.contains("collapsed")?"1":"0");}catch(e){}});}
var tb=document.getElementById("themeBtn");if(tb){tb.addEventListener("click",function(){var d=document.documentElement,n=d.getAttribute("data-theme")==="dark"?"light":"dark";d.setAttribute("data-theme",n);try{localStorage.setItem("wbp_theme",n);}catch(e){}});}
var ck=document.getElementById("topClock");function p(x){return (x<10?"0":"")+x;}function tick(){var n=new Date();if(ck){ck.textContent=p(n.getHours())+":"+p(n.getMinutes());}}tick();setInterval(tick,10000);
var sd=document.getElementById("sysPill");
function sys(){var W=window;if(!W.__wbSysP||Date.now()-W.__wbSysT>5000){W.__wbSysT=Date.now();W.__wbSysP=fetch("/api/system-status").then(function(r){return r.json();});}W.__wbSysP.then(function(d){if(!d.ok||!sd){return;}var s=d.status,bad=0,tot=0;(s.services||[]).forEach(function(x){tot++;if(!x.up){bad++;}});if(s.plugins){s.plugins.forEach(function(x){tot++;if(!x.ok){bad++;}});}else{(s.sources||[]).forEach(function(x){tot++;if(!x.ok||x.err){bad++;}});}(s.disks||[]).concat(s.mem?[s.mem]:[]).forEach(function(x){if(x.pct>=90){bad++;}});
sd.innerHTML='<span class="dot '+(bad?"bad":"ok")+'"></span>'+(bad?"<b>"+bad+"</b><span class=\"st-t\"> 项异常</span>":"<span class=\"st-t\">服务正常</span>");sd.title=bad?"点开看哪一项":"系统、监控的网站和已启用的插件都正常";}).catch(function(){});}
var sysAt=0;function sysQ(){if(document.hidden){return;}sysAt=Date.now();sys();}
sysQ();setInterval(sysQ,60000);document.addEventListener("visibilitychange",function(){if(!document.hidden&&Date.now()-sysAt>30000){sysQ();}});
})();</script>"""

NEWS_POP = r"""<style>
.nw-pop{position:fixed;inset:0;z-index:120;display:none;align-items:center;justify-content:center;background:rgba(15,23,42,.42);padding:16px}
.nw-pop.open{display:flex}
.nw-pop-box{position:relative;width:min(680px,94vw);max-height:84dvh;overflow:auto;border-radius:16px;padding:20px 22px 22px;color:var(--text);
background:rgba(255,255,255,.93);border:1px solid var(--line);box-shadow:0 24px 70px rgba(0,0,0,.35);
-webkit-backdrop-filter:blur(24px) saturate(1.2);backdrop-filter:blur(24px) saturate(1.2)}
[data-theme=dark] .nw-pop-box{background:rgba(15,23,42,.9)}
.nw-pop-box h3{margin:0 30px 6px 0;font-size:17px;line-height:1.45}
.nw-pop-box .meta{font-size:12.5px;color:var(--muted)}.nw-pop-box .meta a{color:var(--brand);margin-left:6px}
.nw-pop-box .nw-body{white-space:pre-wrap;line-height:1.8;margin-top:12px;font-size:14.5px}
.nw-pop-box.wide{width:min(980px,96vw)}.nw-pop-box .card{margin:12px 0 0}.nw-pop-box .kpis{margin-top:12px}.nw-pop-box .more-link{display:inline-block;margin-top:14px;color:var(--brand)}
.nw-pop-x{position:absolute;top:12px;right:12px;width:30px;height:30px;border-radius:50%;border:1px solid var(--line);background:transparent;color:var(--muted);font-size:16px;line-height:1;cursor:pointer}
.nw-pop-x:hover{color:var(--brand);border-color:var(--brand)}
</style>
<div class="nw-pop" id="nwPop"><div class="nw-pop-box" role="dialog" aria-modal="true"><button class="nw-pop-x" id="nwPopX" type="button" aria-label="关闭">✕</button><div id="nwPopC"></div></div></div>
<script>(function(){
var m=document.getElementById("nwPop"),box=m.firstElementChild,c=document.getElementById("nwPopC"),from=null;
function esc(s){return WBC.esc(s)}
function show(){box.scrollTop=0;if(window.WBPop){WBPop.open(m,box,from);}else{m.classList.add("open");}}
function hide(){if(window.WBPop){WBPop.close(m,box,from);}else{m.classList.remove("open");}}
function fill(n){var t=String(n.title||"").replace(/^[\u{1F534}\u{1F7E0}\u{1F535}\u{1F7E2}]\s*/u,"");
var src=/^https?:/.test(n.url||"")?'<a href="'+esc(n.url)+'" target="_blank" rel="noopener">原文 ↗</a>':"";
c.innerHTML='<h3><span class="lv '+esc(n.level)+'"></span>'+esc(t)+'</h3><div class="meta">'+esc(n.source)+' · '+esc(n.time)+src+'</div><div class="nw-body">'+esc(n.content||"（没有正文）")+'</div>';}
document.addEventListener("click",function(e){
var a=e.target.closest&&e.target.closest(".nw-item a[href]");if(!a||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey){return;}
var id;try{id=new URL(a.href,location.href).searchParams.get("id");}catch(err){return;}if(!id){return;}
e.preventDefault();from=a;box.classList.remove("wide");c.innerHTML='<div class="meta">加载中…</div>';show();
fetch("/api/news/item?id="+encodeURIComponent(id),{headers:{"X-WB":"1"}}).then(function(r){return r.json();}).then(function(d){
if(from!==a){return;}if(d.ok&&d.item){fill(d.item);}else{c.innerHTML='<div class="meta">'+esc(d.msg||"没取到")+'</div>';}})
.catch(function(){c.innerHTML='<div class="meta">网络抖了一下，再点一次</div>';});},true);/* 捕获阶段且先注册：抢在外壳的切页拦截前 preventDefault */
/* 首页插件卡片等：data-pop="选择器|选择器"，抓目标页面里这几块弹出来；Ctrl/中键照常跳页 */
document.addEventListener("click",function(e){
var a=e.target.closest&&e.target.closest("a[data-pop]");if(!a||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey){return;}
e.preventDefault();from=a;box.classList.add("wide");var t=a.getAttribute("data-pop-t")||"",sels=(a.getAttribute("data-pop")||"").split("|"),href=a.getAttribute("href");
c.innerHTML='<h3>'+esc(t)+'</h3><div class="meta">加载中…</div>';show();
var fu;try{fu=new URL(href,location.href);fu.searchParams.set("_wb_player_frame","1");fu=fu.pathname+fu.search;}catch(err){fu=href;}
fetch(fu,{headers:{"X-WB":"1"}}).then(function(r){return r.text();}).then(function(h){if(from!==a){return;}
var doc=new DOMParser().parseFromString(h,"text/html"),out="";sels.forEach(function(s){Array.prototype.forEach.call(doc.querySelectorAll(s),function(el){out+=el.outerHTML;});});
c.innerHTML='<h3>'+esc(t)+'</h3>'+(out||'<div class="meta">这块数据还没取到</div>')+'<a class="more-link" href="'+esc(href)+'">打开完整页面 →</a>';})
.catch(function(){c.innerHTML='<div class="meta">网络抖了一下，再点一次</div>';});},true);
m.addEventListener("click",function(e){if(e.target===m){hide();}});
document.getElementById("nwPopX").addEventListener("click",hide);
document.addEventListener("keydown",function(e){if(e.key==="Escape"){hide();}});
})();</script>"""

HOME_JS = r"""<script>(function(){
var grid=document.getElementById("homeGrid");
if(grid){var K="wbp_home_order_v1",HB={};try{HB=JSON.parse((document.getElementById("hlBoot")||{}).textContent||"{}")||{};}catch(e){HB={};}
/* 首页布局（2026-11-30）：顺序存服务器 /api/home/layout（所有设备同步），出页时服务端已排好；拖完把这一区的新顺序写回服务器 */
function gridIds(){return Array.prototype.map.call(grid.querySelectorAll(".home-card"),function(c){return c.getAttribute("data-card");});}
var saveN=0;function save(){var o=gridIds(),n=++saveN;if(!window.WBC){return;}WBC.post("/api/home/layout",{order:o},{soft:1}).then(function(d){if(n===saveN&&(!d||!d.ok)){WBC.toast((d&&d.msg)||"顺序没保存上，再拖一次");}});}
/* 旧版拖动排序只存在这台浏览器（localStorage）：服务器还没有排序时先照它排，再搬到服务器一次（跟倒计时的迁移一样；本地那份不删） */
if(!HB.saved){try{var order=JSON.parse(localStorage.getItem(K)||"null");if(order&&order.length){var map={};Array.prototype.forEach.call(grid.querySelectorAll(".home-card"),function(c){map[c.getAttribute("data-card")]=c;});var rest=Array.prototype.filter.call(grid.querySelectorAll(".home-card"),function(c){return order.indexOf(c.getAttribute("data-card"))<0;});
order.forEach(function(k){if(map[k]){grid.appendChild(map[k]);}});rest.forEach(function(c){grid.appendChild(c);});
if(window.WBC){WBC.post("/api/home/layout",{migrate:true,order:order},{soft:1});}}}catch(e){}}
Array.prototype.forEach.call(grid.querySelectorAll(".home-card .widget-h"),function(h){var s=document.createElement("span");s.className="drag-handle";s.textContent="⋮⋮";s.title="拖我换位置";h.insertBefore(s,h.firstChild);});
var drag=null;
Array.prototype.forEach.call(grid.querySelectorAll(".home-card"),function(card){
card.addEventListener("dragstart",function(e){drag=card;card.classList.add("dragging");e.dataTransfer.effectAllowed="move";try{e.dataTransfer.setData("text/plain","x");}catch(err){}});
card.addEventListener("dragend",function(){card.classList.remove("dragging");drag=null;save();});
card.addEventListener("dragover",function(e){if(!drag||drag===card){return;}e.preventDefault();var r=card.getBoundingClientRect();var after=(e.clientX-r.left)>r.width/2;grid.insertBefore(drag,after?card.nextSibling:card);});
card.addEventListener("drop",function(e){e.preventDefault();});});
/* 瀑布流：按每张卡片实际高度占行，卡片上下紧挨、不被同排高卡撑出空隙 */
var GAP=16;function lay(){if(!grid.offsetParent){return;}if(!grid.classList.contains("masonry")){grid.classList.add("masonry");}Array.prototype.forEach.call(grid.querySelectorAll(".home-card"),function(c){var h=c.getBoundingClientRect().height;if(h>0){c.style.gridRowEnd="span "+Math.ceil((h+GAP)/2);}});}
var lt=0;function relay(){if(lt){return;}lt=requestAnimationFrame(function(){lt=0;lay();});}
if(window.ResizeObserver){var ro=new ResizeObserver(relay);Array.prototype.forEach.call(grid.querySelectorAll(".home-card"),function(c){ro.observe(c);});ro.observe(grid);}
window.addEventListener("resize",relay);window.addEventListener("load",relay);grid.addEventListener("dragover",relay);grid.addEventListener("drop",relay);lay();}
function esc(s){return WBC.esc(s)}
/* 倒计时：数据在服务器（/api/countdowns），节日可隐藏、自己加的可删；改完立刻保存，失败就退回并提示 */
var CK="wbp_custom_countdowns";
var cdB={};try{cdB=JSON.parse((document.getElementById("cdBoot")||{}).textContent||"{}")||{};}catch(e){cdB={};}
var cdS={hidden:(cdB.hidden||[]).slice(),items:(cdB.items||[]).slice()},cdBusy=false;
function left(ds){var d=new Date(ds+"T00:00:00");var t=new Date();t.setHours(0,0,0,0);return Math.round((d-t)/86400000);}
function cdNum(d){return d<0?"已过 "+(-d)+"<small> 天</small>":(d===0?"就是今天":d+"<small> 天</small>");}
function cdMsg(m,bad){var e=document.getElementById("cdMsg");if(!e){return;}e.textContent=m||"";e.className="cd-msg"+(bad?" bad":"");if(m&&!bad){setTimeout(function(){if(e.textContent===m){e.textContent="";}},2500);}}
function renderC(){var rows=document.getElementById("cdRows");if(!rows){return;}var h="",hid=cdS.hidden;
(cdB.builtin||[]).forEach(function(b){if(hid.indexOf(b.name)<0){h+='<div class="cd-row"><span class="cd-nm">'+esc(b.name)+'</span><span class="cd-num">'+cdNum(left(b.date))+'</span></div>';}});
var cus=[];cdS.items.forEach(function(c){var d=left(c.date);if(!isNaN(d)){cus.push({n:c.name,d:d});}});
cus.sort(function(a,b){return ((a.d<0)-(b.d<0))||(Math.abs(a.d)-Math.abs(b.d));});
cus.forEach(function(c){h+='<div class="cd-row custom"><span class="cd-nm">'+esc(c.n)+'</span><span class="cd-num">'+cdNum(c.d)+'</span></div>';});
rows.innerHTML=h||'<div class="cd-empty">没有倒计时，点这里添加</div>';}
function cdSave(next,ok){if(cdBusy){return;}cdBusy=true;var prev={hidden:cdS.hidden.slice(),items:cdS.items.slice()};cdS=next;renderC();renderL();
return fetch("/api/countdowns/save",{method:"POST",headers:{"Content-Type":"application/json","X-WB":"1"},body:JSON.stringify(next)}).then(function(r){return r.json();}).then(function(d){cdBusy=false;
if(!d||!d.ok){cdS=prev;renderC();renderL();cdMsg((d&&d.msg)||"没保存上",true);return false;}cdS={hidden:d.countdowns.hidden,items:d.countdowns.items};cdB.saved=true;renderC();renderL();if(ok){cdMsg(ok);}return true;})
.catch(function(){cdBusy=false;cdS=prev;renderC();renderL();cdMsg("网络抖了一下，没保存上，再点一次",true);return false;});}
function renderL(){var bl=document.getElementById("cdBuiltin"),list=document.getElementById("cdList");if(!list){return;}
if(bl){var bh="",vis=(cdB.builtin||[]).filter(function(b){return cdS.hidden.indexOf(b.name)<0;});vis.forEach(function(b){bh+='<div class="cd-item"><span class="nm">'+esc(b.name)+'</span><span class="dt">'+esc(b.date)+'</span><button class="del" data-n="'+esc(b.name)+'" type="button" title="删除">✕</button></div>';});bl.innerHTML=bh;
var sec=document.getElementById("cdBiSec");if(sec){sec.style.display=vis.length?"":"none";}bl.style.display=vis.length?"":"none";
var rs=document.getElementById("cdReset");if(rs){rs.style.display=cdS.hidden.length?"":"none";}
Array.prototype.forEach.call(bl.querySelectorAll("button"),function(b){b.addEventListener("click",function(){var n=b.getAttribute("data-n"),h=cdS.hidden.slice();h.push(n);cdSave({hidden:h,items:cdS.items.slice()},"已删「"+n+"」");});});}
var h="";cdS.items.forEach(function(c,i){h+='<div class="cd-item"><span class="nm">'+esc(c.name)+'</span><span class="dt">'+esc(c.date)+'</span><button class="del" data-i="'+i+'" type="button" title="删除">✕</button></div>';});list.innerHTML=h||'<div class="sub">还没有，下面可以加，比如交货日、合同到期、展会。</div>';
Array.prototype.forEach.call(list.querySelectorAll(".del"),function(b){b.addEventListener("click",function(){var l=cdS.items.slice(),i=parseInt(b.getAttribute("data-i"),10),nm=(l[i]||{}).name;l.splice(i,1);cdSave({hidden:cdS.hidden.slice(),items:l},"已删「"+nm+"」");});});}
/* 以前自定义倒计时只存在这台浏览器里：搬到服务器一次（去重），成功后清掉本地的 */
(function(){var old=[];try{old=JSON.parse(localStorage.getItem(CK)||"[]");}catch(e){old=[];}if(!Array.isArray(old)||!old.length||!document.getElementById("cdRows")){return;}
var l=cdS.items.slice(),seen={};l.forEach(function(c){seen[c.name+"|"+c.date]=1;});old.forEach(function(c){if(c&&c.name&&c.date&&!seen[c.name+"|"+c.date]&&l.length<50){seen[c.name+"|"+c.date]=1;l.push({name:String(c.name).slice(0,20),date:String(c.date)});}});
if(l.length===cdS.items.length){try{localStorage.removeItem(CK);}catch(e){}return;}
var p=cdSave({hidden:cdS.hidden.slice(),items:l});if(p){p.then(function(ok){if(ok){try{localStorage.removeItem(CK);}catch(e){}}});}})();
var modal=document.getElementById("cdModal"),cdCard=document.getElementById("cdCard");
/* 弹窗 3D 弹出：共用 static/wb-pop.js；它没加载到就直接显示/隐藏 */
function popIn(m,from){if(window.WBPop){WBPop.open(m,m.firstElementChild,from);}else{m.classList.add("open");}}
function popOut(m,from){if(window.WBPop){WBPop.close(m,m.firstElementChild,from);}else{m.classList.remove("open");}}
if(cdCard&&modal){cdCard.addEventListener("click",function(e){if(e.target.closest("a")){return;}cdMsg("");renderL();popIn(modal,cdCard);});
modal.addEventListener("click",function(e){if(e.target===modal){popOut(modal,cdCard);}});
document.getElementById("cdCloseBtn").addEventListener("click",function(){popOut(modal,cdCard);});
function cdAdd(){var nm=document.getElementById("cdName"),dt=document.getElementById("cdDate"),v=nm.value.trim();if(!v){cdMsg("先写个名称",true);nm.focus();return;}if(!dt.value){cdMsg("先选日期",true);dt.focus();return;}if(cdS.items.length>=50){cdMsg("最多 50 个，先删掉几个",true);return;}
var l=cdS.items.slice();l.push({name:v,date:dt.value});var p=cdSave({hidden:cdS.hidden.slice(),items:l},"已添加「"+v+"」");if(p){p.then(function(ok){if(ok){nm.value="";dt.value="";}});}}
document.getElementById("cdAddBtn").addEventListener("click",cdAdd);var cdR=document.getElementById("cdReset");if(cdR){cdR.addEventListener("click",function(){cdSave({hidden:[],items:cdS.items.slice()},"已恢复元旦、春节");});}
document.getElementById("cdName").addEventListener("keydown",function(e){if(e.key==="Enter"){cdAdd();}});}
renderC();
/* 实时更新（2026-12-02）：倒计时在别的页面或设备上改了，重读；正在保存时先不动 */
if(WBC.onData){WBC.onData(["countdown"],function(){if(cdBusy){return;}fetch("/api/countdowns",{credentials:"same-origin"}).then(function(r){return r.json();}).then(function(d){if(cdBusy||!d||!d.ok||!d.countdowns){return;}cdS={hidden:(d.countdowns.hidden||[]).slice(),items:(d.countdowns.items||[]).slice()};renderC();if(modal&&modal.classList.contains("open")){renderL();}}).catch(function(){});});}
/* 时钟 */
var t=document.getElementById("clockTime");function tick(){var n=new Date();var p=function(x){return (x<10?"0":"")+x;};if(t){t.textContent=p(n.getHours())+":"+p(n.getMinutes())+":"+p(n.getSeconds());}}tick();setInterval(tick,1000);
/* 便签（首页内核卡 memo） */
var list=document.getElementById("notesList"),input=document.getElementById("notesInput"),st=document.getElementById("notesStatus");
function say(m){if(st){st.textContent=m;setTimeout(function(){st.textContent="";},4000);}}
function post(u,b){return WBC.post(u,b,{soft:1}).then(function(d){if(d.net)throw new Error(d.msg);return d;});}
function renderN(ns){if(!ns.length){list.innerHTML="<div class='meta'>还没有便签，写一句吧。</div>";return;}var h="";ns.forEach(function(n){h+="<div class='note-row"+(n.done?" done":"")+"'><button class='note-check' data-id='"+n.id+"'>✓</button><span class='note-text'>"+esc(n.text)+"</span><button class='note-del' data-id='"+n.id+"'>✕</button></div>";});list.innerHTML=h;
Array.prototype.forEach.call(list.querySelectorAll(".note-check"),function(b){b.addEventListener("click",function(){post("/api/notes/toggle",{id:+b.getAttribute("data-id")}).then(loadN);});});
Array.prototype.forEach.call(list.querySelectorAll(".note-del"),function(b){b.addEventListener("click",function(){post("/api/notes/delete",{id:+b.getAttribute("data-id")}).then(loadN);});});}
function loadN(){fetch("/api/notes").then(function(r){return r.json();}).then(function(d){if(d.ok){renderN(d.notes||[]);}});}
function addN(){var v=input.value.trim();if(!v){return;}post("/api/notes/add",{text:v}).then(function(d){if(d.ok){input.value="";loadN();}else{say("没保存上，再点一次");}}).catch(function(){say("网络抖了一下，再点一次");});}
if(list){document.getElementById("notesAddBtn").addEventListener("click",addN);input.addEventListener("keydown",function(e){if(e.key==="Enter"){addN();}});loadN();
if(WBC.onData){WBC.onData(["memo"],loadN);}}   /* 实时更新（2026-12-02）：别处改了便签马上重读（输入框里没提交的字不动） */
/* 插件与系统状态 */
var sl=document.getElementById("statusList");
function gb(b){return (b/1073741824).toFixed(1)+"G";}function dot(ok){return ok?"<span class='dot-ok'>●</span>":"<span class='dot-bad'>●</span>";}function bc(p){return p>=90?"bad":(p>=80?"warn":"ok");}
function ago(at){if(!at){return "未取到";}var s=Math.floor(Date.now()/1000-at);return s<90?"刚刚":(s<3600?Math.floor(s/60)+" 分钟前":Math.floor(s/3600)+" 小时前");}
function sec(t){return "<div class='st-sec'>"+t+"</div>";}
function renderS(d){var h="";
(d.disks||[]).forEach(function(x){h+="<div class='st-row'><span class='st-nm'>"+esc(x.label)+"</span><span class='st-bar'><i class='"+bc(x.pct)+"' style='width:"+x.pct+"%'></i></span><span class='st-vl'>"+gb(x.used)+" / "+gb(x.total)+"</span></div>";});
if(d.mem){h+="<div class='st-row'><span class='st-nm'>内存</span><span class='st-bar'><i class='"+bc(d.mem.pct)+"' style='width:"+d.mem.pct+"%'></i></span><span class='st-vl'>"+d.mem.pct+"%</span></div>";}
var up=d.uptime_sec||0;h+="<div class='st-row'><span class='st-nm'>本机已运行</span><span class='st-vl'>"+Math.floor(up/86400)+" 天 "+Math.floor(up%86400/3600)+" 小时</span></div>";
if((d.services||[]).length){h+=sec("网站");(d.services||[]).forEach(function(s){h+="<div class='st-row'><span class='st-nm'>"+esc(s.name)+"</span><span class='st-vl'>"+dot(s.up)+(s.up?"在线":"连不上")+"</span></div>";});}
if(d.plugins){h+=sec("插件");if(!d.plugins.length){h+="<div class='st-row'><span class='st-nm'>还没有启用插件</span><a class='st-vl' href='/?mode=plugins'>去看看 →</a></div>";}
d.plugins.forEach(function(p){var st=p.ok?"<span class='dot-ok'>●</span>":(p.warn?"<span class='dot-warn'>●</span>":"<span class='dot-bad'>●</span>");
var tx=p.text||(p.has_src?"数据 "+ago(p.at):(p.at?"上次运行 "+ago(p.at):(p.ok?"正常":(p.warn?"最近出过错":"有问题"))));
if(p.kind==="内置"&&!p.ok&&p.err&&p.err.indexOf("还没填")===0){tx="缺密钥";}
h+="<a class='st-row st-link' href='/?mode=plugins&view="+encodeURIComponent(p.id)+"' title='"+esc(p.err||"")+"'><span class='st-nm'>"+esc(p.name)+(p.kind==="我的"?" <small class='st-k'>我的</small>":"")+"</span><span class='st-vl'>"+st+esc(tx)+"</span></a>";});}
else{(d.sources||[]).forEach(function(s){h+="<div class='st-row'><span class='st-nm'>"+esc(s.name)+"数据</span><span class='st-vl' title='"+esc(s.err||"")+"'>"+dot(s.ok&&!s.err)+ago(s.at)+"</span></div>";});}
sl.innerHTML=h;}
function loadS(){var W=window;if(!W.__wbSysP||Date.now()-W.__wbSysT>5000){W.__wbSysT=Date.now();W.__wbSysP=fetch("/api/system-status").then(function(r){return r.json();});}W.__wbSysP.then(function(d){if(d.ok){renderS(d.status);}});}
if(sl){var sAt=0,q=function(){if(document.hidden){return;}sAt=Date.now();loadS();};q();setInterval(q,60000);document.addEventListener("visibilitychange",function(){if(!document.hidden&&Date.now()-sAt>30000){q();}});
if(WBC.onData){WBC.onData(["plugin","plugin:*","settings"],function(){window.__wbSysT=0;q();});}}   /* 实时更新：插件启停、设置改了，状态卡跟着变 */
})();</script>"""

CAL_JS = r"""<script>(function(){
var C=window.__CAL;if(!C){return;}
var tb=document.getElementById("calTable"),alm=document.getElementById("calAlm"),tt=document.getElementById("calTitle");
/* 「今天」以这台设备的系统时间为准（2026-12-06）：浏览器本地日期；C.today 只是服务器出页时按上报时区算的，取不到本地日期才用 */
function localT(){var s=(window.WBC&&WBC.ymd)?WBC.ymd():C.today;return String(s||C.today).split("-").map(Number);}
var T=localT(),M=C.month,sel=(M.y===T[0]&&M.m===T[1])?T[2]:1;
function selectedDate(){return M.y+"-"+(M.m<10?"0":"")+M.m+"-"+(sel<10?"0":"")+sel;}
function calendarChanged(){window.dispatchEvent(new CustomEvent("wb-calendar-change",{detail:{date:selectedDate(),year:M.y,month:M.m,day:sel}}));}
window.WBCalendar={getSelectedDate:selectedDate,goDate:goDate};
/* 跳到某一天（全局搜索的 ?date= / ?todo=，2026-11-30）：同月直接选中，别的月先取那个月 */
function goDate(ds){var p=/^(\d{4})-(\d{2})-(\d{2})$/.exec(ds||"");if(!p){return;}var y=+p[1],m=+p[2],d=+p[3];if(y<1901||y>2099||m<1||m>12){return;}
if(M.y===y&&M.m===m){sel=Math.min(d,M.days.length)||1;grid();return;}
fetch("/api/calendar?y="+y+"&m="+m).then(function(r){return r.json();}).then(function(x){if(x&&x.ok){M=x.month;sel=Math.min(d,M.days.length)||1;grid();}}).catch(function(){});}
function e(s){return WBC.esc(s)}
function grid(){var h='<tr><th>日</th><th>一</th><th>二</th><th>三</th><th>四</th><th>五</th><th>六</th></tr>',cells=[],i;
for(i=0;i<M.lead;i++){cells.push('<td class="cal-pad" aria-hidden="true"></td>');}
M.days.forEach(function(it){var c="cal-pick";if(M.y===T[0]&&M.m===T[1]&&it.d===T[2]){c+=" today";}if(it.d===sel){c+=" sel";}cells.push('<td class="'+c+'" data-d="'+it.d+'"><div class="cal-day">'+it.d+'</div><div class="cal-sub '+e(it.sc)+'">'+e(it.sub)+'</div></td>');});
while(cells.length%7){cells.push('<td class="cal-pad" aria-hidden="true"></td>');}
for(i=0;i<cells.length;i+=7){h+="<tr>"+cells.slice(i,i+7).join("")+"</tr>";}
tb.innerHTML=h;tt.textContent=M.y+"年"+M.m+"月";show();calendarChanged();}
function tags(a){return(a&&a.length)?a.map(function(x){return"<i>"+e(x)+"</i>";}).join(""):"<i>诸事不宜</i>";}
function show(){var it=M.days[sel-1];if(!it||!it.gz){alm.innerHTML="";return;}
alm.innerHTML='<div class="alm-h"><b>'+M.m+'月'+it.d+'日 '+e(it.week)+'</b><span>农历'+e(it.lunar)+' · 属'+e(it.sx)+'</span></div>'
+'<div class="alm-gz">'+e(it.gz)+'</div>'
+'<div class="alm-row yi"><em>宜</em><div>'+tags(it.yi)+'</div></div>'
+'<div class="alm-row ji"><em>忌</em><div>'+tags(it.ji)+'</div></div>'
+'<div class="alm-meta"><span>'+e(it.cs)+'</span><span>'+e(it.cai)+'</span><span>值神 '+e(it.ts)+'</span><span>建除 '+e(it.zx)+'</span></div>'
+'<div class="alm-pz">彭祖百忌：'+e(it.pz)+'</div>';}
tb.addEventListener("click",function(ev){var td=ev.target.closest?ev.target.closest("td.cal-pick"):null;if(!td){return;}sel=parseInt(td.getAttribute("data-d"),10);Array.prototype.forEach.call(tb.querySelectorAll("td.sel"),function(x){x.classList.remove("sel");});td.classList.add("sel");show();calendarChanged();});
var busy=false;function go(dir){if(busy){return;}var y=M.y,m=M.m;if(dir===0){y=T[0];m=T[1];}else{m+=dir;if(m<1){m=12;y--;}if(m>12){m=1;y++;}}
busy=true;fetch("/api/calendar?y="+y+"&m="+m).then(function(r){return r.json();}).then(function(d){if(d&&d.ok){M=d.month;sel=(M.y===T[0]&&M.m===T[1])?T[2]:1;grid();}}).catch(function(){}).then(function(){busy=false;});}
Array.prototype.forEach.call(document.querySelectorAll(".cal-nav button"),function(b){b.addEventListener("click",function(ev){ev.stopPropagation();go(parseInt(b.getAttribute("data-cal"),10));});b.addEventListener("mousedown",function(ev){ev.stopPropagation();});});
grid();
/* 出页时服务器的月份和本机「今天」不是同一个月（时区不同 / 跨月零点）：取本机今天所在的月；页面开着过了零点也跟着换「今天」 */
if(M.y!==T[0]||M.m!==T[1]){go(0);}
setInterval(function(){var n=localT();if(n[0]===T[0]&&n[1]===T[1]&&n[2]===T[2]){return;}var was=(M.y===T[0]&&M.m===T[1]&&sel===T[2]);T=n;
if(M.y===T[0]&&M.m===T[1]){if(was){sel=T[2];}grid();}else if(was){go(0);}},60000);
})();</script>"""

AG_JS = r"""<script>(function(){var box=document.querySelector(".ag-row");if(!box||!window.fetch){return;}function upd(){if(document.hidden){return;}fetch("/api/chat/agents",{credentials:"same-origin",headers:{"X-WB":"1"}}).then(function(r){return r.json();}).then(function(d){if(!d||!d.ok){return;}(d.agents||[]).forEach(function(a){var row=document.querySelector('.ag-row[data-id="'+String(a.id).replace(/["\\]/g,"")+'"]');if(!row){return;}var off=a.status==="offline",av=row.querySelector(".ag-av"),dot=row.querySelector(".ag-av .dot"),tag=row.querySelector(".ag-off"),st=row.querySelector(".ag-st");if(av){av.classList.toggle("off",off);if(off){av.setAttribute("title","已掉线");}else{av.removeAttribute("title");}}if(dot){dot.className="dot "+(a.status==="live"?"ok":(off?"bad":"warn"));}if(tag){if(off){tag.removeAttribute("hidden");}else{tag.setAttribute("hidden","");}}if(st){st.textContent=String(a.statusText||"").split("·")[0].trim();}});}).catch(function(){});}setInterval(upd,30000);document.addEventListener("visibilitychange",function(){if(!document.hidden){upd();}});})();(function(){document.addEventListener("click",function(e){var kr=e.target&&e.target.closest?e.target.closest("#kpiRow"):null;if(kr&&!kr.classList.contains("shown")){e.preventDefault();kr.classList.add("shown");kr.removeAttribute("title");}},true);})();(function(){var b=document.getElementById("agBtn");if(!b){return;}var i=document.getElementById("agInput"),s=document.getElementById("agSel"),m=document.getElementById("agMsg");
function go(){var v=i.value.trim();if(!v){return;}b.disabled=true;fetch("/api/chat/send",{method:"POST",headers:{"Content-Type":"application/json","X-WB":"1"},body:JSON.stringify({agent:s.value,text:v})}).then(function(r){return r.json();}).then(function(d){b.disabled=false;if(d.ok){i.value="";m.innerHTML='已发给 '+s.options[s.selectedIndex].text+'，<a href="/?mode=agent">去聊天看回复 →</a>';}else{m.textContent="没发出去："+(d.msg||"");}}).catch(function(){b.disabled=false;m.textContent="网络抖了一下，再点一次";});}
var bn=document.getElementById("briefNow");if(bn){bn.addEventListener("click",function(e){e.preventDefault();bn.textContent="发送中…";fetch("/api/brief/send",{method:"POST",headers:{"Content-Type":"application/json","X-WB":"1"},body:"{}"}).then(function(r){return r.json();}).then(function(d){bn.outerHTML=d.ok?'已发，<a href="/?mode=agent">去聊天看 →</a>':"没发出去";});});}
b.addEventListener("click",go);i.addEventListener("keydown",function(e){if(e.key==="Enter"&&!e.isComposing){go();}});
})();
/* 顶部卡片区折叠（2026-11-30 从上面挪出来：Agent 卡片隐藏 / 没有 Agent 时也要能折叠） */
(function(){var w=document.querySelector(".home-wrap"),h=document.getElementById("moreH");if(!w||!h){return;}try{if(localStorage.getItem("wbp_more_closed")==="1"){w.classList.add("more-closed");}}catch(e){}
h.addEventListener("click",function(){w.classList.toggle("more-closed");try{localStorage.setItem("wbp_more_closed",w.classList.contains("more-closed")?"1":"0");}catch(e){}});
})();</script>"""

# 各插件包页面的脚本随包放在 packs/<id>/ 里

CONNECT_JS = r"""
(function(){
var $=function(id){return document.getElementById(id)};
var esc=WBC.esc;   // 公共库 static/wb-common.js
var origin=location.origin, pub="", tokens={}, shown={}, edit=null;
function base(){return pub||origin}
function post(u,b){return WBC.post(u,b,{soft:1})}
function get(u){return fetch(u,{credentials:"same-origin"}).then(function(r){return r.json()})}
function mask(t){return t?t.slice(0,6)+"••••••••••••"+t.slice(-4):"—"}
function cmds(aid){var t=tokens[aid]||"<令牌>";
 return "export WB_URL="+base()+"\nexport WB_AGENT_TOKEN="+t+"\n\n# 只监听（每条消息一行 JSON）\npython3 agent_listen.py\n\n# 自动回复（stdin 收消息 JSON，stdout 即回复）\npython3 agent_listen.py --exec \"python3 reply.py\"\n\n# 不装脚本，直接用 curl 看长连\ncurl -N -H \"Authorization: Bearer $WB_AGENT_TOKEN\" $WB_URL/api/agent/stream\n\n# curl 回一条\ncurl -X POST -H \"Authorization: Bearer $WB_AGENT_TOKEN\" -H \"Content-Type: application/json\" -d '{\"text\":\"收到\"}' $WB_URL/api/agent/reply";}
function install(aid){var t=tokens[aid]||"<令牌>";
 return "给你装「"+(document.title||"工作台")+"」值班（和微信助手同一种连法）。照下面一步步做：\n1. mkdir -p muse-workbench && cd muse-workbench\n2. (umask 077; printf 'WB_URL="+base()+"\\nWB_AGENT_TOKEN="+t+"\\n' > wb.env)\n3. curl -fsS -H \"Authorization: Bearer "+t+"\" -o skill.tgz "+base()+"/api/agent/skill && tar xzf skill.tgz && rm skill.tgz\n4. 读完 SKILL.md，再跑 python3 watch.py setup，把输出原样发我；然后按它最后一行在你的平台建一个每 10 秒的 hook。\n（令牌等于工作台聊天的控制权，只写进 wb.env，别外发。）";}
function winfo(a){var w=a.watch||{};if(!w.online&&!w.pending&&!w.task)return '<div class="cx-row"><b>值班</b><span>未上岗 · 用下面「给 AI 的安装话」装</span></div>';
 return '<div class="cx-row"><b>值班</b><span>'+(w.online?'<span class="dot-ok">●</span> 在线 '+w.online+' 台'+(w.hosts&&w.hosts[0]?'（'+esc(w.hosts.join("、"))+'）':''):'<span class="dot-bad">●</span> 不在线')+' · 待领 '+(w.pending||0)+(w.task?' · 手里 1 条（'+w.task.held+' 秒）':'')+(w.dup?' · <span class="dot-warn">同名冲突 '+w.dup+' 台（后上岗的不派任务）</span>':'')+(w.build&&w.skill&&w.build!==w.skill?' · <span class="dot-warn">skill 落后，让它跑 watch.py update</span>':'')+'</span></div>'}
function form(a){var n=!a.id;a=a||{};
	 return '<div class="widget wb-glass cx-card cx-edit"><div class="widget-h"><h2>'+(n?'新增 Agent':'编辑 '+esc(a.name))+'</h2></div><div class="widget-b">'+
	 '<div class="cx-row"><b>编号</b><input id="ed-id" value="'+esc(a.id||'')+'" placeholder="如 muse-3" maxlength="20"><span class="cx-st">小写字母开头，只能用小写字母、数字和 -，最多 20 位；改号会保留聊天和令牌</span></div>'+
	 '<div class="cx-row"><b>名字</b><input id="ed-name" maxlength="20" value="'+esc(a.name||"")+'" placeholder="群里 @ 用这个"></div>'+
	 '<div class="cx-row"><b>头像字</b><input id="ed-ini" maxlength="2" style="width:4em" value="'+esc(a.initial||"")+'" placeholder="留空取名字首字"></div>'+
	 '<div class="cx-row"><b>职责</b><input id="ed-role" maxlength="40" style="flex:1;min-width:12em" value="'+esc(a.role||"")+'" placeholder="一句话说明它干什么"></div>'+
 '<div class="cx-row"><button data-act="esave" data-a="'+esc(a.id||"")+'">保存</button><button data-act="ecancel">取消</button>'+(n?'':'<button data-act="edel" data-a="'+esc(a.id)+'" class="warn" style="margin-left:auto">删除这个 Agent</button>')+'<span class="cx-res" id="ed-res"></span></div>'+
 '</div></div>'}
function render(agents){
 if(edit!==null){var ea=edit?agents.filter(function(x){return x.id===edit})[0]:{};$("cx-list").innerHTML=form(ea||{});var f=$("ed-id")||$("ed-name");if(f)f.focus();return}
 $("cx-list").innerHTML='<div class="cx-row" style="margin:0 0 10px"><button class="cx-add" data-act="eadd">＋ 新增 Agent</button></div>'+agents.map(function(a){
  var live=a.status==="live";
  return '<div class="widget wb-glass cx-card"><div class="widget-h"><h2><span class="'+(live?'dot-ok':(a.status==='offline'?'dot-bad':'dot-warn'))+'">●</span> '+esc(a.name)+' <small style="font-weight:400;opacity:.7">'+esc(a.role)+'</small></h2><span class="cx-st">'+esc(a.statusText)+' <button data-act="eopen" data-a="'+esc(a.id)+'">改编号 / 名字 / 编辑</button></span></div><div class="widget-b">'+
  '<div class="cx-row"><b>令牌</b><code id="tk-'+esc(a.id)+'">'+esc(shown[a.id]?tokens[a.id]:mask(tokens[a.id]))+'</code>'+
  '<button data-act="show" data-a="'+esc(a.id)+'">'+(shown[a.id]?'隐藏':'显示')+'</button><button data-act="copy" data-a="'+esc(a.id)+'">复制</button><button data-act="rotate" data-a="'+esc(a.id)+'" class="warn">重新生成</button></div>'+
  winfo(a)+'<details><summary>给 AI 的安装话（推荐，值班长轮询）</summary><pre class="cx-pre">'+esc(install(a.id))+'</pre><button data-act="copyinst" data-a="'+esc(a.id)+'">复制安装话</button></details>'+
  '<details><summary>连接命令（旧：SSE 长连）</summary><pre class="cx-pre">'+esc(cmds(a.id))+'</pre><button data-act="copycmd" data-a="'+esc(a.id)+'">复制命令</button></details>'+
  '<div class="cx-row"><button data-act="ping" data-a="'+esc(a.id)+'">发一条测试消息</button><span class="cx-res" id="res-'+esc(a.id)+'"></span></div>'+
  '</div></div>'}).join("");
}
function showPub(){var e=$("cx-pub");if(!e)return;e.innerHTML='<div class="widget-b" style="padding:12px 16px"><div class="cx-row"><b>正式地址</b><code>'+esc(pub||"未设置")+'</code><button id="cx-pub-edit">修改</button></div><div class="cx-st">'+(pub?(pub!==origin?'你现在是从 '+esc(origin)+' 打开的；安装话照样写正式地址。':'安装话和值班都用这个地址。'):'没设置时安装话用你现在打开的地址（'+esc(origin)+'）。')+' 改了以后，已装好的 AI 下次领活时自动换过去，不用重装；换服务器时旧地址已经连不上，就在 AI 那边跑 <code>python3 watch.py url 新地址</code>。</div></div>'}
function load(){Promise.all([get("/api/agent-admin/tokens"),get("/api/chat/agents")]).then(function(r){if(r[0].ok){tokens=r[0].tokens;pub=r[0].public_url||"";showPub()}if(r[1].ok){window._ags=r[1].agents;render(r[1].agents)}})}
function copy(t,btn){(navigator.clipboard?navigator.clipboard.writeText(t):Promise.reject()).then(function(){btn.textContent="已复制";setTimeout(function(){load()},1200)},function(){prompt("手动复制：",t)})}
document.addEventListener("click",function(e){var b=e.target.closest("button[data-act]");if(!b)return;var a=b.dataset.a,act=b.dataset.act;
 if(act==="eopen"){edit=a;render(window._ags||[])}
 else if(act==="eadd"){edit="";render(window._ags||[])}
 else if(act==="ecancel"){edit=null;render(window._ags||[])}
 else if(act==="esave"){var body={old_id:a||"",id:($("ed-id").value||"").trim(),name:$("ed-name").value.trim(),initial:$("ed-ini").value.trim(),role:$("ed-role").value.trim()};b.disabled=true;
  post("/api/agent-admin/agent/save",body).then(function(r){b.disabled=false;if(!r.ok){$("ed-res").textContent="✗ "+(r.msg||"保存失败");return}tokens=r.tokens||tokens;if(!a){shown[body.id]=false}edit=null;load()})}
 else if(act==="edel"){if(!confirm("删除 "+a+"？\n令牌立即作废（它那边的值班会断开），从所有群里移出，聊天记录改名留底不再显示。"))return;if(!confirm("再确认一次：真的删除 "+a+"？"))return;
  post("/api/agent-admin/agent/delete",{id:a}).then(function(r){if(!r.ok){$("ed-res").textContent="✗ "+(r.msg||"删除失败");return}edit=null;load()})}
 else if(act==="show"){shown[a]=!shown[a];render(window._ags||[])}
 else if(act==="copy"){copy(tokens[a]||"",b)}
 else if(act==="copyinst"){var s2=shown[a];shown[a]=true;var c2=install(a);shown[a]=s2;copy(c2,b)}
 else if(act==="copycmd"){var s=shown[a];shown[a]=true;var c=cmds(a);shown[a]=s;copy(c,b)}
 else if(act==="rotate"){if(!confirm("重新生成 "+a+" 的令牌？旧令牌立即作废，已连着的会被断开，需要换新令牌重连。"))return;post("/api/agent-admin/rotate",{agent:a}).then(function(r){if(r.ok){tokens[a]=r.token;shown[a]=true;render(window._ags||[])}else alert(r.msg||"失败")})}
 else if(act==="ping"){var res=$("res-"+a),t0=Date.now();res.textContent="已发出，等回复…";
  post("/api/chat/send",{agent:a,text:"[调试] ping "+new Date().toLocaleTimeString()}).then(function(r){if(!r.ok){res.textContent="发送失败："+(r.msg||"");return}var sent=r.id,n=0;
   var iv=setInterval(function(){get("/api/chat/messages?agent="+encodeURIComponent(a)).then(function(m){var rep=(m.messages||[]).filter(function(x){return x.id>sent&&x.from!=="user"})[0];
    if(rep){clearInterval(iv);res.innerHTML="✅ "+((Date.now()-t0)/1000).toFixed(2)+" 秒收到回复："+esc((rep.text||"").slice(0,60))}
    else if(++n>100){clearInterval(iv);res.textContent="❌ 30 秒没回复：检查 agent_listen 是否在跑、令牌对不对"}})},300)})}
});
document.addEventListener("click",function(e){if(!e.target||e.target.id!=="cx-pub-edit")return;var v=prompt("工作台的正式地址（AI 用它连进来），例如 https://你的域名",pub||origin);if(v===null)return;
 post("/api/agent-admin/public-url",{url:v}).then(function(r){if(r.ok){pub=r.url||"";showPub();render(window._ags||[])}else alert(r.msg||"保存失败")})});
load();setInterval(function(){if(document.hidden){return;}get("/api/chat/agents").then(function(r){if(r.ok){window._ags=r.agents;var open=[].map.call(document.querySelectorAll("details[open]"),function(d){return d.closest(".cx-card")});if(edit===null&&!open.length&&!document.querySelector(".cx-res:not(:empty)"))render(r.agents)}})},5000);
})();
"""

SETTINGS_JS = r"""
(function(){
var $=function(id){return document.getElementById(id)};
var esc=WBC.esc;   // 公共库 static/wb-common.js
var shown={},vals={},editing={};
function post(u,b){return WBC.post(u,b,{soft:1})}
function get(u){return fetch(u,{credentials:"same-origin"}).then(function(r){return r.json()})}
var EYE='<svg class="i" viewBox="0 0 24 24"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
var EYEOFF='<svg class="i" viewBox="0 0 24 24"><path d="M3 3l18 18M10.6 5.1A10 10 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3.2 4M6.6 6.6A17 17 0 0 0 2 12s3.6 7 10 7a9.6 9.6 0 0 0 4.4-1"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>';
function card(k){
 var st=k.has?'<span class="ak-ok">● 已填</span>':'<span class="ak-no">● 未填</span>';
 var val=shown[k.id]&&vals[k.id]!=null?esc(vals[k.id]):(k.has?esc(k.masked):'<i>还没填</i>');
 var body=editing[k.id]
  ?'<div class="ak-row"><input id="in-'+k.id+'" type="text" autocomplete="off" spellcheck="false" placeholder="粘贴 '+esc(k.name)+'"><button class="btn" data-act="save" data-k="'+k.id+'">保存</button><button data-act="cancel" data-k="'+k.id+'">取消</button></div>'
  :'<div class="ak-row"><code class="ak-v">'+val+'</code>'+(k.has?'<button class="ak-ic" data-act="eye" data-k="'+k.id+'" title="'+(shown[k.id]?'隐藏':'查看')+'">'+(shown[k.id]?EYEOFF:EYE)+'</button><button data-act="copy" data-k="'+k.id+'">复制</button>':'')+'<button data-act="edit" data-k="'+k.id+'">'+(k.has?'修改':'填写')+'</button>'+(k.has?'<button data-act="test" data-k="'+k.id+'">测试连接</button>':'')+'</div>';
 return '<div class="widget wb-glass ak-card"><div class="widget-h"><h2>'+esc(k.name)+'</h2>'+st+'</div><div class="widget-b">'+body+
  '<div class="ak-res" id="res-'+k.id+'"></div>'+
  '<div class="ak-meta">用于：'+esc(k.use)+' · 去哪拿：'+esc(k.where)+(k.updated?' · 更新于 '+new Date(k.updated*1000).toLocaleString():'')+(k.env?' · <b>当前由环境变量提供，页面修改不生效</b>':'')+'</div></div></div>';
}
var keys=[];
function render(){$("ak-list").innerHTML=keys.map(card).join("");var i=document.querySelector(".ak-card input");if(i)i.focus()}
function load(){get("/api/settings/keys").then(function(r){if(r.ok){keys=r.keys;render()}})}
document.addEventListener("click",function(e){var b=e.target.closest("button[data-act]");if(!b)return;var k=b.dataset.k,act=b.dataset.act,res=$("res-"+k);
 if(act==="eye"){if(shown[k]){shown[k]=false;render();return}get("/api/settings/reveal?id="+k).then(function(r){if(r.ok){vals[k]=r.value;shown[k]=true;render()}})}
 else if(act==="copy"){var go=function(v){(navigator.clipboard?navigator.clipboard.writeText(v):Promise.reject()).then(function(){b.textContent="已复制";setTimeout(function(){b.textContent="复制"},1200)},function(){prompt("手动复制：",v)})};
  if(vals[k]!=null)go(vals[k]);else get("/api/settings/reveal?id="+k).then(function(r){if(r.ok){vals[k]=r.value;go(r.value)}})}
 else if(act==="edit"){editing[k]=true;render()}
 else if(act==="cancel"){editing[k]=false;render()}
 else if(act==="save"){var v=$("in-"+k).value.trim();if(!v)return;b.disabled=true;post("/api/settings/save",{id:k,value:v}).then(function(r){if(!r.ok){alert(r.msg||"保存失败");b.disabled=false;return}editing[k]=false;shown[k]=false;vals[k]=null;keys=r.keys;render();var rr=$("res-"+k);rr.textContent="已保存，测试中…";
  post("/api/settings/test",{id:k}).then(function(t){rr.className="ak-res "+(t.ok?"ok":"bad");rr.textContent=(t.ok?"✓ ":"✗ ")+t.msg+(t.ok?"，数据正在刷新，稍后回对应页面就能看到":"")})})}
 else if(act==="test"){res.className="ak-res";res.textContent="测试中…";post("/api/settings/test",{id:k}).then(function(t){res.className="ak-res "+(t.ok?"ok":"bad");res.textContent=(t.ok?"✓ ":"✗ ")+t.msg})}
});
document.addEventListener("keydown",function(e){if(e.key==="Enter"&&e.target.matches(".ak-card input")){var b=e.target.parentNode.querySelector('[data-act=save]');if(b)b.click()}});
load();
})();
"""


# 系统设置页（/?mode=settings）：工作台自己的配置。插件的参数和密钥不在这里，在各插件页里
SYSTEM_JS = r"""
(function(){
var $=function(id){return document.getElementById(id)};
var esc=WBC.esc;   // 公共库 static/wb-common.js
function post(u,b){return WBC.post(u,b,{soft:1,net:"网络断了，稍后再试"})}
function get(u){return fetch(u,{credentials:"same-origin",cache:"no-store"}).then(function(r){return r.json().catch(function(){return {ok:false,msg:"服务器返回 "+r.status}})},function(){return {ok:false,msg:"网络断了，稍后再试"}})}
var S=null,L={links:[],services:[],disks:[]},found=[],qwEdit=false;
function res(id,ok,msg){var r=$(id);if(!r)return;r.className="ak-res "+(ok?"ok":"bad");r.textContent=(ok?"✓ ":"✗ ")+msg}
function card(id,title,sub,body){return '<div class="widget wb-glass ak-card sy-card" id="sy-'+id+'"><div class="widget-h"><h2>'+title+'</h2>'+(sub||'')+'</div><div class="widget-b">'+body+'<div class="ak-res" id="sy-r-'+id+'"></div></div></div>'}
function inp(id,v,ph,cls){return '<input class="sy-in '+(cls||'')+'" id="'+id+'" value="'+esc(v)+'" placeholder="'+esc(ph||'')+'" autocomplete="off" spellcheck="false">'}
// 可增删排序的行：kind = links / services / disks；cols = [[字段名, 占位, 宽度类]]
var COLS={links:[["名称","如 公司内网","w1"],["地址","https://…","w2"],["说明（可空）","一句话说明","w2"]],services:[["名称","如 官网","w1"],["地址","https://…","w2"]],disks:[["名称","如 数据盘","w1"],["挂载点","/data","w2"]]};
function rows(kind){var cs=COLS[kind],list=L[kind];
 var h=list.map(function(r,i){return '<div class="sy-row">'+cs.map(function(c,j){return '<input class="sy-in '+c[2]+'" data-k="'+kind+'" data-i="'+i+'" data-j="'+j+'" value="'+esc(r[j]||'')+'" placeholder="'+esc(c[1])+'" autocomplete="off" spellcheck="false">'}).join('')+
  '<button class="sy-ic" data-sy="up" data-k="'+kind+'" data-i="'+i+'" title="上移"'+(i?'':' disabled')+'>↑</button><button class="sy-ic" data-sy="down" data-k="'+kind+'" data-i="'+i+'" title="下移"'+(i<list.length-1?'':' disabled')+'>↓</button><button class="sy-ic sy-del" data-sy="del" data-k="'+kind+'" data-i="'+i+'" title="删掉">✕</button></div>'}).join('');
 return '<div class="sy-rows" id="sy-rows-'+kind+'">'+(h||'<div class="meta">还没有</div>')+'</div><div class="ak-row sy-add"><button data-sy="add" data-k="'+kind+'">＋ 加一条</button></div>'}
function hours(sel){var h='';for(var i=0;i<24;i++)h+='<option value="'+i+'"'+(i===sel?' selected':'')+'>每天 '+i+' 点</option>';return h}
function render(){if(!S)return;var c=S.city,q=S.qweather,h='';
 // 插件的启用、参数、密钥、删除都在「插件」页（2026-11-25 从这里移走，接口里的 plugin_cfg 仍保留）
 var pm=(S.plugin_cfg||[]).reduce(function(n,p){return n+(p.missing||0)},0);
 h+='<a class="widget wb-glass sy-plgo" href="/?mode=plugins"><span>插件的启用、参数、密钥和删除都在「插件」页</span>'+(pm?'<span class="ak-no">有 '+pm+' 个密钥没填</span>':'')+'<span class="go">→</span></a>';
 h+=card("basic","工作台名称",'','<div class="sy-form"><label>名称'+inp("sy-title",S.title,"如 某某工作台")+'</label><label>简称'+inp("sy-short",S.short_name,"手机桌面图标下的名字，最多 12 字")+'</label><label class="sy-wide">给 Agent 的身份说明'+inp("sy-owner",S.owner,"如 某某公司，张三（Agent 会把自己当成这位用户的助手）")+'</label></div>'+
  '<div class="ak-row"><button class="btn" data-sy="save" data-s="basic">保存</button></div><div class="ak-meta">名称显示在左上角、浏览器标题和手机桌面图标上（刷新页面生效）；身份说明写进 Agent 的值班手册，值班程序会自动更新</div>');
 var fl=found.length?'<div class="sy-found">'+found.map(function(x,i){return '<button data-sy="pick" data-i="'+i+'"><b>'+esc(x.name)+'</b> <small>'+esc([x.admin,x.country].filter(Boolean).join(' · '))+'</small></button>'}).join('')+'</div>':'';
 h+=card("city","天气城市",'<span class="ak-ok">● '+esc(c.name)+'</span>','<div class="ak-row"><input class="sy-in w2" id="sy-cq" placeholder="输入城市名，如 苏州、宁波、Ho Chi Minh" autocomplete="off"><button class="btn" data-sy="search">搜索</button></div>'+fl+
  '<details class="sy-more"><summary>直接填经纬度</summary><div class="ak-row" style="margin-top:8px">'+inp("sy-cn",c.name,"显示的名字","w1")+inp("sy-clat",c.lat,"纬度","w1")+inp("sy-clon",c.lon,"经度","w1")+'<button data-sy="save" data-s="city">保存</button></div></details>'+
  '<div class="ak-meta">当前：'+esc(c.name)+'（'+c.lat+', '+c.lon+'）· 顶栏和首页天气卡片立即换成新城市</div>');
 var qb=qwEdit?'<div class="sy-form"><label>API Host'+inp("sy-qh",q.host,"abc123.re.qweatherapi.com")+'</label><label>密钥<input class="sy-in" id="sy-qk" type="password" autocomplete="new-password" placeholder="'+(q.has?'已存，留空不改':'和风 API KEY')+'"></label></div><div class="ak-row"><button class="btn" data-sy="qsave">保存并测试</button><button data-sy="qcancel">取消</button></div>'
  :'<div class="ak-row"><code class="ak-v">'+(q.has?esc(q.masked)+' · '+esc(q.host||'没填 Host'):'<i>没填，用免费的 open-meteo</i>')+'</code><button data-sy="qedit">'+(q.has?'修改':'填写')+'</button>'+(q.has?'<button data-sy="qtest">测试连接</button><button data-sy="qclear">清除</button>':'')+'</div>';
 h+=card("qw","和风天气（可选）",q.has?'<span class="ak-ok">● 已填</span>':'<span class="ak-no">● 未填</span>',qb+'<div class="ak-meta">填了更准（含国内城市搜索）；不填也能用免费源。去哪拿：和风天气控制台 → 项目管理（密钥）和 设置（API Host）</div>');
 h+=card("links","外部链接",'','<div class="ak-meta" style="margin:0 0 8px">侧栏「外部链接」和首页「快捷入口」显示这些，点了在新窗口打开</div>'+rows("links")+'<div class="ak-row" style="margin-top:8px"><button class="btn" data-sy="save" data-s="links">保存</button></div>');
 var ps=(S.pack_services||[]).map(function(x){return esc(x.name)}).join('、');
 h+=card("monitor","状态监控",'','<div class="sy-sub">要探测是否在线的网站</div>'+rows("services")+(ps?'<div class="ak-meta">插件自带的：'+ps+'（地址在「插件」页对应插件的设置里改）</div>':'')+
  '<div class="sy-sub" style="margin-top:14px">要看用量的磁盘</div>'+rows("disks")+'<div class="ak-row" style="margin-top:8px"><button class="btn" data-sy="save" data-s="monitor">保存</button></div><div class="ak-meta">结果显示在首页「插件与系统状态」和顶栏状态小标</div>');
 var ag=(S.agents||[]).map(function(a){return '<option value="'+esc(a.id)+'"'+(a.id===S.notify_agent?' selected':'')+'>'+esc(a.name)+'</option>'}).join('');
 h+=card("notify","提醒与每早简报",'','<div class="sy-form"><label>每早简报<select class="sy-in" id="sy-bh"'+(S.brief_env?' disabled':'')+'>'+hours(S.brief_hour)+'</select></label>'+
  '<label>发给<select class="sy-in" id="sy-na"'+(S.notify_env?' disabled':'')+'>'+ag+'</select></label></div><div class="ak-row"><button class="btn" data-sy="save" data-s="notify"'+(S.brief_env&&S.notify_env?' disabled':'')+'>保存</button></div>'+
  '<div class="ak-meta">插件的提醒（如自选涨跌）和每早简报都发到这个 Agent 的聊天里'+(S.has_brief?'':'；目前没有启用会写简报的插件')+(S.brief_env||S.notify_env?' · <b>部分由环境变量指定，页面修改不生效</b>':'')+'</div>');
 $("sy-list").innerHTML=h}
function load(){get("/api/settings/system").then(function(r){if(!r.ok){$("sy-list").innerHTML='<div class="meta">读不到设置：'+esc(r.msg||'')+'</div>';return}apply(r.system)})}
function apply(sys){S=sys;L.links=(S.quick_links||[]).map(function(x){return x.slice()});L.services=(S.services||[]).map(function(x){return x.slice()});L.disks=(S.disks||[]).map(function(x){return x.slice()});render()}
function collect(kind){return L[kind].map(function(r){return r.map(function(x){return String(x||"").trim()})}).filter(function(r){return r.join("")!==""})}
function save(sec,vals,btn){if(btn)btn.disabled=true;return post("/api/settings/system/save",{section:sec,values:vals}).then(function(r){if(btn)btn.disabled=false;if(!r.ok){res("sy-r-"+sec,false,r.msg||"没保存上");return r}var keep=found;apply(r.system);found=sec==="city"?[]:keep;render();res("sy-r-"+sec,true,"已保存"+(sec==="basic"?"，刷新页面后左上角和标题生效":(sec==="city"?"，天气正在换成 "+r.system.city.name:"")));return r})}
document.addEventListener("input",function(e){var t=e.target;if(!t.getAttribute||!t.getAttribute("data-k"))return;var k=t.getAttribute("data-k"),i=+t.getAttribute("data-i"),j=+t.getAttribute("data-j");if(L[k]&&L[k][i])L[k][i][j]=t.value});
document.addEventListener("keydown",function(e){if(e.key==="Enter"&&e.target.id==="sy-cq"){e.preventDefault();var b=document.querySelector('[data-sy=search]');if(b)b.click()}});
document.addEventListener("click",function(e){var b=e.target.closest&&e.target.closest("[data-sy]");if(!b)return;e.preventDefault();var a=b.getAttribute("data-sy"),k=b.getAttribute("data-k"),i=+b.getAttribute("data-i");
 if(a==="add"){L[k].push(COLS[k].map(function(){return ""}));render();var ins=document.querySelectorAll('#sy-rows-'+k+' .sy-row:last-child input');if(ins[0])ins[0].focus();return}
 if(a==="del"){L[k].splice(i,1);render();return}
 if(a==="up"&&i>0){var t=L[k][i];L[k][i]=L[k][i-1];L[k][i-1]=t;render();return}
 if(a==="down"&&i<L[k].length-1){var t2=L[k][i];L[k][i]=L[k][i+1];L[k][i+1]=t2;render();return}
 if(a==="search"){var qv=($("sy-cq").value||"").trim();if(!qv)return;b.disabled=true;b.textContent="搜索中…";get("/api/settings/city-search?q="+encodeURIComponent(qv)).then(function(r){found=r.ok?(r.cities||[]):[];render();var c=$("sy-cq");if(c)c.value=qv;if(!r.ok)res("sy-r-city",false,r.msg||"搜索失败");else if(!found.length)res("sy-r-city",false,"没找到「"+qv+"」，换个写法或直接填经纬度")});return}
 if(a==="pick"){var x=found[i];if(!x)return;save("city",{name:x.name,lat:x.lat,lon:x.lon},b);return}
 if(a==="qedit"){qwEdit=true;render();var hq=$("sy-qh");if(hq)hq.focus();return}
 if(a==="qcancel"){qwEdit=false;render();return}
 if(a==="qsave"){b.disabled=true;post("/api/settings/qweather",{key:$("sy-qk").value.trim(),host:$("sy-qh").value.trim()}).then(function(r){b.disabled=false;if(!r.ok){res("sy-r-qw",false,r.msg||"没保存上");return}qwEdit=false;apply(r.system);var rr=$("sy-r-qw");rr.className="ak-res";rr.textContent="已保存，测试中…";post("/api/settings/qweather/test").then(function(t){res("sy-r-qw",t.ok,t.msg)})});return}
 if(a==="qtest"){var rr2=$("sy-r-qw");rr2.className="ak-res";rr2.textContent="测试中…";post("/api/settings/qweather/test").then(function(t){res("sy-r-qw",t.ok,t.msg)});return}
 if(a==="qclear"){if(!confirm("清除和风密钥？天气会改用免费的 open-meteo。"))return;post("/api/settings/qweather",{clear:true}).then(function(r){if(r.ok){apply(r.system);res("sy-r-qw",true,"已清除，改用免费源")}});return}
 if(a==="save"){var sec=b.getAttribute("data-s"),v={};
  if(sec==="basic")v={title:$("sy-title").value,short_name:$("sy-short").value,owner:$("sy-owner").value};
  else if(sec==="city")v={name:$("sy-cn").value,lat:$("sy-clat").value,lon:$("sy-clon").value};
  else if(sec==="links")v={quick_links:collect("links")};
  else if(sec==="monitor")v={services:collect("services"),disks:collect("disks")};
  else if(sec==="notify")v={brief_hour:+$("sy-bh").value,notify_agent:$("sy-na").value};
  save(sec,v,b)}
});
load();
})();
"""

NAVIDROME_SETTINGS_JS = r"""
(function(){
/* 音乐源卡片（2026-11-29，原「Navidrome 音源」卡片）：源列表 + 新增/编辑弹窗（按类型显示字段，字段可带 show_if）+ 测试连接 + 设为当前 + 网易云扫码登录。
   密码 / API Key 不回显（只说「已保存」，留空沿用），输入时可点「显示」看自己正在填的；cookie 从不到前端。ES5，用 WBC，弹窗 cd-modal + WBPop。 */
var $=function(id){return document.getElementById(id)};
var esc=WBC.esc;   // 公共库 static/wb-common.js
function post(u,b){return WBC.post(u,b,{soft:1})}
var S={sources:[],types:[]},res={},qrTimer=null,qrSid="",qrLast="",lastFrom=null;
var TYPE_ICON={subsonic:"♫",jellyfin:"◎",netease:"☁"};
function typeOf(t){for(var i=0;i<S.types.length;i++){if(S.types[i].type===t)return S.types[i]}return null}
function srcOf(id){for(var i=0;i<S.sources.length;i++){if(S.sources[i].id===id)return S.sources[i]}return null}
function stateText(s){
 if(!s.configured)return '<span class="ak-no">● 未配置完整</span>';
 if(s.type==="netease"){var st=s.status||{};if(!st.logged_in)return '<span class="ak-no">● 未登录'+(st.expired?'（已失效）':'')+'</span>';}
 var r=res[s.id];if(r)return r.ok?'<span class="ak-ok">● 连接正常</span>':'<span class="ak-no">● 连不上</span>';
 return '<span class="ms-muted">● 已配置</span>';
}
function neBox(s){
 var st=s.status||{};
 if(!st.logged_in)return '<div class="ms-ne"><span class="ms-muted">网易云账号：未登录</span><button data-ms="qr" data-id="'+esc(s.id)+'">扫码登录</button></div>';
 var av=st.avatar?'<img class="ms-av" alt="" src="/api/settings/music/netease/avatar?id='+encodeURIComponent(s.id)+'">':'<span class="ms-av ms-av0">☁</span>';
 return '<div class="ms-ne">'+av+'<b>'+esc(st.nickname||"已登录")+'</b>'+(st.vip?'<span class="ms-vip">VIP</span>':'')+(st.offline?'<span class="ms-muted">（暂时连不上网易云，显示的是上次的资料）</span>':'')+'<button data-ms="logout" data-id="'+esc(s.id)+'">登出</button></div>';
}
function subWhere(s){
 var v=s.values||{};
 if(s.type==="netease")return v.mode==="proxy"?' · 自建兼容服务'+(v.url?' '+esc(v.url):''):' · 内置直连';
 return v.url?' · '+esc(v.url):'';
}
function row(s){
 var r=res[s.id];
 return '<div class="ms-row'+(s.active?' on':'')+'" data-id="'+esc(s.id)+'"><div class="ms-ic" aria-hidden="true">'+(TYPE_ICON[s.type]||"♪")+'</div>'+
  '<div class="ms-main"><div class="ms-name"><b>'+esc(s.name)+'</b>'+(s.active?'<span class="ms-cur">当前</span>':'')+'</div>'+
  '<div class="ms-sub">'+esc(s.type_label)+subWhere(s)+' · '+stateText(s)+'</div>'+
  (s.type==="netease"&&s.configured?neBox(s):'')+
  (r?'<div class="ak-res '+(r.ok?'ok':'bad')+'">'+(r.ok?'✓ ':'✗ ')+esc(r.msg)+'</div>':'')+'</div>'+
  '<div class="ms-acts">'+(!s.active&&s.configured?'<button data-ms="use" data-id="'+esc(s.id)+'">设为当前</button>':'')+
  (s.configured?'<button data-ms="test" data-id="'+esc(s.id)+'">测试连接</button>':'')+
  '<button data-ms="edit" data-id="'+esc(s.id)+'">编辑</button><button class="ms-del" data-ms="del" data-id="'+esc(s.id)+'" aria-label="删除 '+esc(s.name)+'">删除</button></div></div>';
}
function render(){
 var body=S.sources.length?S.sources.map(row).join(""):'<div class="meta ms-empty">还没有音乐源。支持 Subsonic 兼容服务器（Navidrome / Airsonic / Gonic / Ampache）、Jellyfin / Emby，以及网易云音乐（扫码登录自己的账号）。</div>';
 $("nd-card").innerHTML='<div class="widget-h"><h2>音乐源</h2><button class="btn" data-ms="add">+ 添加音乐源</button></div><div class="widget-b"><div class="ms-list">'+body+'</div>'+
  '<div class="ak-meta">用于：全局音乐播放器（歌单、搜索、歌词、封面）· 同一时间只用一个源，曲库里也能切换 · 密码、API Key、登录凭据只存在服务器（权限 600），不回传浏览器 · 网易云走的是非官方协议（默认内置直连，也可接自建兼容服务），可能随时失效，风险自负</div></div>';
}
function load(){return fetch("/api/settings/music",{credentials:"same-origin",headers:{"X-WB":"1"}}).then(function(r){return r.json()}).then(function(r){if(r.ok){S=r;render()}})}
function test(id){res[id]={ok:true,msg:"测试中…"};render();return post("/api/settings/music/test",{id:id}).then(function(t){res[id]={ok:!!t.ok,msg:t.msg||"连不上"};return load()})}
/* ---- 弹窗 ---- */
function modal(){
 var m=$("msModal");if(m)return m;
 m=document.createElement("div");m.className="cd-modal ms-modal";m.id="msModal";m.setAttribute("role","dialog");m.setAttribute("aria-modal","true");
 m.innerHTML='<div class="cd-modal-box wb-solid wb-glass ak-card ms-box"></div>';document.body.appendChild(m);
 m.addEventListener("click",function(e){if(e.target===m)close()});
 return m;
}
function open(html,from){var m=modal();m.firstElementChild.innerHTML=html;showIf(m);lastFrom=from||null;if(window.WBPop){WBPop.open(m,m.firstElementChild,from)}else{m.classList.add("open")}
 var f=m.querySelector("input:not([type=checkbox]),select");if(f)try{f.focus()}catch(e){}}
function close(){stopQr();var m=$("msModal");if(!m||!m.classList.contains("open"))return;if(window.WBPop){WBPop.close(m,m.firstElementChild,lastFrom)}else{m.classList.remove("open")}}
function showAttr(f){var k=f.show_if?Object.keys(f.show_if)[0]:"";return k?' data-show-key="'+esc(k)+'" data-show-val="'+esc(f.show_if[k])+'"':''}
/* 字段的 show_if：{其他字段: 值}，那个下拉框选中该值时才显示（如网易云「自建兼容服务」才要地址）；隐藏的字段照样提交，切回来还在 */
function showIf(root){
 var els=root.querySelectorAll("[data-show-key]");
 for(var i=0;i<els.length;i++){var sel=$("ms-f-"+els[i].getAttribute("data-show-key"));els[i].style.display=(sel&&sel.value===els[i].getAttribute("data-show-val"))?"":"none"}
}
function field(f,s){
 var v=s&&s.values?s.values[f.key]:"",has=s&&s.secrets&&s.secrets[f.key],id="ms-f-"+f.key;
 if(f.kind==="bool")return '<label class="ms-chk"'+showAttr(f)+'><input type="checkbox" id="'+id+'"'+(v?' checked':'')+'> '+esc(f.label)+(f.key==="direct"?'<small>浏览器直接从上游拉音频，不经工作台中转；失败自动退回中转</small>':'')+'</label>';
 var input;
 if(f.kind==="select"){input='<select id="'+id+'">'+(f.options||[]).map(function(o){return '<option value="'+esc(o[0])+'"'+(o[0]===(v||"")?' selected':'')+'>'+esc(o[1])+'</option>'}).join("")+'</select>'}
 else if(f.kind==="password"){input='<span class="ms-pw"><input id="'+id+'" type="password" autocomplete="new-password" spellcheck="false" placeholder="'+esc(has?"已保存，留空沿用原值":(f.placeholder||""))+'"><button type="button" data-ms="eye" data-for="'+id+'" aria-pressed="false">显示</button></span>'}
 else{input='<input id="'+id+'" type="'+(f.kind==="url"?"url":"text")+'" autocomplete="off" spellcheck="false" placeholder="'+esc(f.placeholder||"")+'" value="'+esc(v==null?"":v)+'">'}
 return '<label class="ms-field"'+showAttr(f)+'><span>'+esc(f.label)+(f.required?' <i>*</i>':'')+'</span>'+input+'</label>';
}
function formHtml(t,s){
 var fields=t.fields.map(function(f){return field(f,s)}).join("");
 var note=t.type==="netease"?'<div class="ms-note">网易云没有公开 API，这里走的是<b>非官方</b>协议，可能随时失效，风险自负。默认「内置直连」：工作台自己请求网易云官方接口，不用另外部署；也可以改接你自建的 NeteaseCloudMusicApi 兼容服务。服务器在海外时，多数歌曲要填 realIP（一个中国大陆 IP）才放得了。保存后在列表里扫码登录。</div>':
  (t.type==="subsonic"?'<div class="ms-note">认证二选一：填<b>用户名和密码</b>（功能最全）；或者在 Navidrome 0.65+ 里生成 <b>API Key</b>，只填 Key、不填账号密码（可随时撤销，不用把密码交给工作台）。两套都填时用账号密码，Key 不用。只用 Key 时没有「按添加时间排序」和「最近播放」（Navidrome 原生接口只认用户名密码）。不想再存密码：把用户名清空保存。</div>':'')+
  (s&&s.legacy?'<div class="ms-note">这是升级前的 Navidrome 配置（navidrome.json），要求 https 根地址。</div>':'');
 return '<h3>'+(s?'编辑音乐源':'添加音乐源')+'</h3><div class="sub">'+esc(t.desc||t.label)+'</div>'+
  '<form class="ms-form" data-type="'+esc(t.type)+'" data-id="'+esc(s?s.id:"")+'">'+
  (s?'':'<label class="ms-field"><span>类型</span><select id="ms-type">'+S.types.map(function(x){return '<option value="'+esc(x.type)+'"'+(x.type===t.type?' selected':'')+'>'+esc(x.label)+'</option>'}).join("")+'</select></label>')+
  '<label class="ms-field"><span>名称</span><input id="ms-name" type="text" maxlength="40" autocomplete="off" value="'+esc(s?s.name:"")+'" placeholder="'+esc(t.label)+'"></label>'+fields+note+
  '<div class="ak-res" id="ms-form-res"></div><div class="ak-row ms-foot"><button type="submit" class="btn">保存并测试</button><button type="button" data-ms="close">取消</button></div></form>';
}
function openForm(type,s,from){var t=typeOf(type);if(t)open(formHtml(t,s),from)}
function save(form){
 var t=typeOf(form.getAttribute("data-type")),vals={},b=form.querySelector("button[type=submit]");
 t.fields.forEach(function(f){var el=$("ms-f-"+f.key);if(el)vals[f.key]=f.kind==="bool"?el.checked:el.value});
 b.disabled=true;var r=$("ms-form-res");r.className="ak-res";r.textContent="保存中…";
 post("/api/settings/music/save",{id:form.getAttribute("data-id")||undefined,type:t.type,name:$("ms-name").value,values:vals}).then(function(x){
  if(!x.ok){r.className="ak-res bad";r.textContent="✗ "+(x.msg||"保存失败");b.disabled=false;return}
  close();load().then(function(){var s=srcOf(x.id);if(s&&s.configured&&!(s.type==="netease"&&!(s.status||{}).logged_in))test(x.id)});
 });
}
/* ---- 网易云扫码 ---- */
function stopQr(){if(qrTimer){clearTimeout(qrTimer);qrTimer=null}qrSid=""}
function qrHtml(img,url){
 return '<h3>网易云扫码登录</h3><div class="sub">用网易云音乐 App 扫一扫，在手机上确认登录。登录凭据只存在工作台服务器。</div>'+
  '<div class="ms-qr">'+(img?'<img id="ms-qr-img" alt="登录二维码" src="'+esc(img)+'">':'<div class="ms-qr-url">'+esc(url||"")+'</div>')+'</div>'+
  '<div class="ms-qr-st" id="ms-qr-st" role="status">等待扫码…</div><div class="ak-row ms-foot"><button type="button" data-ms="qr-again" hidden>刷新二维码</button><button type="button" data-ms="close">关闭</button></div>';
}
function qrPoll(sid){
 qrTimer=setTimeout(function(){if(qrSid!==sid)return;post("/api/settings/music/netease/check",{id:sid}).then(function(r){
  if(qrSid!==sid)return;var st=$("ms-qr-st");if(!st)return;
  if(!r.ok){st.textContent="✗ "+(r.msg||"出错了");qrPoll(sid);return}
  if(r.state==="waiting"){st.textContent="等待扫码…";qrPoll(sid)}
  else if(r.state==="scanned"){st.textContent="已扫码"+(r.nickname?"（"+r.nickname+"）":"")+"，请在手机上确认";qrPoll(sid)}
  else if(r.state==="expired"){st.textContent="二维码过期了";var a=document.querySelector("[data-ms=qr-again]");if(a)a.hidden=false;qrSid=""}
  else if(r.state==="ok"){st.className="ms-qr-st ok";st.textContent="✓ 登录成功："+(r.nickname||"")+(r.vip?"（VIP）":"");qrSid="";setTimeout(function(){close();load()},900)}
 })},2000);
}
function qrStart(sid,from){
 stopQr();qrLast=sid;post("/api/settings/music/netease/qr",{id:sid}).then(function(r){
  if(!r.ok){alert(r.msg||"拿不到二维码");return}
  var m=$("msModal");if(m&&m.classList.contains("open")&&m.querySelector(".ms-qr")){m.firstElementChild.innerHTML=qrHtml(r.img,r.url)}else{open(qrHtml(r.img,r.url),from)}
  qrSid=sid;qrPoll(sid);
 });
}
document.addEventListener("click",function(e){
 var b=e.target.closest&&e.target.closest("[data-ms]");if(!b)return;var act=b.getAttribute("data-ms"),id=b.getAttribute("data-id")||"",s=srcOf(id);
 if(act==="add"){openForm(S.types[0]&&S.types[0].type,null,b)}
 else if(act==="edit"&&s){openForm(s.type,s,b)}
 else if(act==="close"){close()}
 else if(act==="test"){test(id)}
 else if(act==="use"){b.disabled=true;post("/api/settings/music/activate",{id:id}).then(function(r){if(!r.ok)alert(r.msg||"切换失败");load().then(function(){if(r.ok)test(id)})})}
 else if(act==="del"&&s){if(!confirm("删除音乐源「"+s.name+"」？"+(s.type==="netease"?"网易云登录凭据也会一起删掉。":"")+(s.legacy?"（会删除 navidrome.json）":"")))return;post("/api/settings/music/delete",{id:id}).then(function(r){if(!r.ok)alert(r.msg||"删除失败");delete res[id];load()})}
 else if(act==="qr"){qrStart(id,b)}
 else if(act==="qr-again"){b.hidden=true;if(qrLast)qrStart(qrLast,null)}
 else if(act==="logout"&&s){if(!confirm("登出网易云账号？"))return;post("/api/settings/music/netease/logout",{id:id}).then(function(){load()})}
 else if(act==="eye"){var inp=$(b.getAttribute("data-for"));if(!inp)return;var show=inp.type==="password";inp.type=show?"text":"password";b.textContent=show?"隐藏":"显示";b.setAttribute("aria-pressed",show?"true":"false")}
});
document.addEventListener("change",function(e){if(e.target&&e.target.id==="ms-type"){var t=typeOf(e.target.value);if(t){var m=$("msModal");m.firstElementChild.innerHTML=formHtml(t,null);showIf(m);var n=$("ms-name");if(n)n.focus()}}
 else if(e.target&&e.target.closest&&e.target.closest(".ms-form")){showIf(e.target.closest(".ms-form"))}});
document.addEventListener("submit",function(e){var f=e.target;if(f&&f.classList&&f.classList.contains("ms-form")){e.preventDefault();save(f)}});
document.addEventListener("keydown",function(e){if(e.key==="Escape"&&$("msModal")&&$("msModal").classList.contains("open"))close()});
load();
})();
"""


# 插件管理页（/?mode=plugins）：列出 plugins/ 下的插件，用户自己点启用/停用；出错的只标它自己
PLUGINS_JS = r"""
(function(){
var $=function(id){return document.getElementById(id)};
var esc=WBC.esc;   // 公共库 static/wb-common.js
function post(u,b){return WBC.post(u,b,{soft:1,net:"网络断了，稍后再试"})}
function get(u){return fetch(u,{credentials:"same-origin",cache:"no-store"}).then(function(r){return r.json()})}
function postFile(u,file){return fetch(u,{method:"POST",headers:{"Content-Type":"application/zip","X-WB":"1"},body:file,credentials:"same-origin"}).then(function(r){return r.json().catch(function(){return {ok:false,msg:"服务器返回 "+r.status}})}).catch(function(){return {ok:false,msg:"网络断了，稍后再试"}})}
var list=[],drafts=[],trash=[],open={},outs={},draftOut={},busy={};
var ONLY=($("pl-list")&&$("pl-list").getAttribute("data-only"))||"";
// 结果自动排版：数组→表格/列表，其余键→两列；看不懂的原样给 JSON
function cell(v){if(v==null)return'';if(typeof v==="object")return esc(JSON.stringify(v));if(typeof v==="boolean")return v?'是':'否';return esc(v)}
function show(r){
 if(r==null)return'';if(typeof r!=="object")return'<div class="pl-res">'+esc(r)+'</div>';
 var h='',kv=[];
 if(r.ok===false)h+='<div class="pl-res bad">✗ '+esc(r.msg||'没成功')+'</div>';else if(typeof r.msg==="string"&&r.msg)h+='<div class="pl-res ok">✓ '+esc(r.msg)+'</div>';
 Object.keys(r).forEach(function(k){if(k==="ok"||k==="msg")return;var v=r[k];
  if(Array.isArray(v)){
   if(!v.length){h+='<div class="pl-res meta">（'+esc(k)+'：空）</div>';return}
   var objs=v.every(function(x){return x&&typeof x==="object"&&!Array.isArray(x)});
   if(objs){var cols=[];v.slice(0,300).forEach(function(x){Object.keys(x).forEach(function(c){if(cols.indexOf(c)<0&&cols.length<10)cols.push(c)})});
    h+='<div class="pl-tw"><table class="pl-tb"><thead><tr><th>#</th>'+cols.map(function(c){return'<th>'+esc(c)+'</th>'}).join('')+'</tr></thead><tbody>'+
     v.slice(0,300).map(function(x,i){return'<tr><td>'+(i+1)+'</td>'+cols.map(function(c){return'<td>'+cell(x[c])+'</td>'}).join('')+'</tr>'}).join('')+'</tbody></table></div>'+(v.length>300?'<div class="meta">只显示前 300 条，共 '+v.length+' 条</div>':'')}
   else h+='<ol class="pl-ol">'+v.slice(0,300).map(function(x){return'<li>'+cell(x)+'</li>'}).join('')+'</ol>';
  }else kv.push([k,v])});
 if(kv.length)h+='<table class="pl-tb pl-kv">'+kv.map(function(x){return'<tr><th>'+esc(x[0])+'</th><td>'+cell(x[1])+'</td></tr>'}).join('')+'</table>';
 return h+'<details class="pl-raw"><summary>原始结果</summary><pre class="pl-out">'+esc(JSON.stringify(r,null,1).slice(0,6000))+'</pre></details>'}
// 启用/停用后把本页的侧栏和手机底栏换成新的（只换导航，不整页刷新）
function refreshNav(){try{if(window.wbNavPinsReload)window.wbNavPinsReload()}catch(e){}try{var T=document,url=location.href;
 fetch(url,{credentials:"same-origin",cache:"no-store"}).then(function(r){return r.text()}).then(function(t){
  var d=new DOMParser().parseFromString(t,"text/html");
  var nv=T.querySelector("aside.nav"),nn=d.querySelector("aside.nav");
  if(nv&&nn){var ft=nv.querySelector(".nav-foot");Array.prototype.slice.call(nv.children).forEach(function(c){if(c!==ft)c.remove()});
   Array.prototype.forEach.call(nn.children,function(c){if(!c.classList.contains("nav-foot"))nv.insertBefore(T.importNode(c,true),ft)})}
  var bb=T.querySelector("nav.bottombar"),bn=d.querySelector("nav.bottombar");
  if(bb&&bn){var mt=T.getElementById("moreTab");bb.className=bn.className;bb.setAttribute("data-n",bn.getAttribute("data-n")||"");Array.prototype.slice.call(bb.children).forEach(function(c){if(c!==mt)c.remove()});
   Array.prototype.forEach.call(bn.children,function(c){if(c.id!=="moreTab")bb.insertBefore(T.importNode(c,true),mt)})}
 }).catch(function(){})}catch(e){}}
var TYPES={string:"文字",number:"数字",integer:"整数",boolean:"是/否",array:"数组 JSON",object:"对象 JSON"};
function tyOf(sp){var t=sp&&sp.type;if(Object.prototype.toString.call(t)==="[object Array]")t=t[0];return t||"string"}
function capTags(c){return (c.mode==='write'?'<span class="tag w">会改数据</span>':'')+(c.risk==='high'?'<span class="tag h">高风险</span>':'')+(c.rule_action?'<span class="tag">可当联动动作</span>':'')+(c.agent===false?'<span class="tag">不给 Agent</span>':'')}
function tm(t){if(!t)return"";var d=new Date(t*1000);return d.toLocaleString()}
function card(p){
 var cls=p.status==="on"?"on":(p.status==="off"?"off":(p.status==="restart"?"off":"bad"));
 var on=p.status==="on";
 var btn=p.status==="restart"?'':on?'<button data-pl="disable" data-id="'+p.id+'">停用</button>'
   :'<button class="btn" data-pl="enable" data-id="'+p.id+'"'+(p.problems.length?' disabled title="先修好下面的问题"':'')+'>启用</button>';
 // 每个插件都能删（启用中的会先停用再删，见点击处理）；随仓库发布的包删了只是不再加载和显示，回收站可恢复
 if(!p.builtin||p.removable)btn='<button class="pl-del" data-pl="uninstall" data-id="'+esc(p.id)+'" title="'+(on?'会先停用，再删除；回收站里可以恢复':'删除；回收站里可以恢复')+'">删除</button>'+btn;
 var miss=(p.settings||[]).filter(function(s){return s&&s.type==="secret"&&!s.has}).length;
 var h='<div class="widget wb-glass ak-card pl-card" id="pl-'+p.id+'"><div class="widget-h"><h2>'+esc(p.name)+(p.ext?'<span class="px-badge" title="扩展包：完整权限的整包功能，装在状态目录 packs_ext/">扩展包</span>':'')+'</h2><span class="pl-st '+cls+'">● '+esc(p.status_text)+'</span>'+(miss?'<span class="pl-miss" title="在下面「设置」里填">缺 '+miss+' 个密钥</span>':'')+btn+'</div><div class="widget-b">';
 // 导航开关（手机底栏 / PC 侧栏）：由 static/nav-pins.js 填进来，和启用/停用放在一起（2026-11-28）
 h+='<div class="np-slot" data-nav-for="'+(p.builtin?'pack:':'plugin:')+esc(p.id)+'"></div>';
 h+='<p class="pl-desc">'+esc(p.desc)+'</p><div class="pl-meta">'+esc(p.id)+' · 版本 '+esc(p.version||'—')+' · '+esc(p.kind)+'插件'+(p.schedule?' · 定时 <code>'+esc(p.schedule)+'</code>':'')+(p.last_run?' · 上次运行 '+esc(tm(p.last_run)):'')+'</div>';
 if(p.problems.length)h+='<ul class="pl-prob">'+p.problems.map(function(x){return '<li>'+esc(x)+'</li>'}).join('')+'</ul>';
 else if(p.last_error&&p.status!=="on")h+='<div class="pl-prob" style="padding-left:10px">'+esc(p.last_error)+'</div>';
 else if(p.last_error)h+='<div class="pl-note">最近一次出错：'+esc(p.last_error)+'</div>';
 if(p.stale)h+='<div class="pl-note">插件文件已更新，点「停用」再「启用」才生效</div>';
 if(p.restart)h+='<div class="px-restart" role="status">新版本已放好（'+esc(p.restart)+'），重启服务后生效；重启前继续用现在的版本。</div>';
 if(p.ext&&p.bundle)h+='<div class="pl-meta">来自扩展包 '+esc(p.bundle.title||p.bundle.name||'')+(p.bundle.version?' '+esc(p.bundle.version):'')+'</div>';
 if(p.builtin)h+='<div class="pl-meta" style="margin-top:6px">'+(p.provides&&p.provides.length?'提供：'+esc(p.provides.join('、'))+'。':'')+'启用/停用立即生效，不用重启。'+(p.settings&&p.settings.length?'数据源地址和密钥在下面「设置」里改。':'')+'</div>';
 var caps=p.capabilities||[];
 if(caps.length||(on&&p.schedule)){
  h+='<div class="pl-sec"><b>能力</b>';
  caps.forEach(function(c){
   var k=p.id+'/'+c.short,keys=Object.keys(c.schema||{});
   if(ONLY&&on&&open[k]==null)open[k]=true;
   h+='<div class="pl-act"><code>'+esc(c.name)+'</code><span>'+esc(c.desc)+'</span>'+capTags(c)+'<span class="sp"></span>'+
    (on&&!ONLY?'<button data-pl="try" data-id="'+p.id+'" data-a="'+esc(c.short)+'">'+(open[k]?'收起':'试一下')+'</button>':'');
   if(on&&open[k]){h+='<div class="pl-form">'+keys.map(function(n){var sp=c.schema[n]||{};return '<input data-pp="'+esc(n)+'" data-pt="'+esc(tyOf(sp))+'" placeholder="'+esc(n)+'（'+(TYPES[tyOf(sp)]||'')+(sp.required?'，必填':'')+'）"'+(sp.desc?' title="'+esc(sp.desc)+'"':'')+'>'}).join('')+'<button class="btn" data-pl="exec" data-id="'+p.id+'" data-a="'+esc(c.short)+'"'+(busy[k]?' disabled':'')+'>'+(busy[k]?'执行中…':'执行')+'</button></div>';
    if(outs[k]!=null)h+='<div class="pl-outw">'+show(outs[k])+'</div>'}
   h+='</div>'});
  if(on&&p.schedule)h+='<div class="pl-act"><span>定时任务</span><span class="sp"></span><button data-pl="run" data-id="'+p.id+'">现在跑一次</button></div>';
  if(caps.some(function(c){return c.mode==='write'}))h+='<div class="pl-help">会改数据的能力：别的插件不能直接调（要改发事件，交给联动规则或 Agent）；Agent 调撤销不了的、标了「高风险」的，每次都会弹窗先问你。</div>';
  h+='</div>'}
 if((p.events&&p.events.length)||p.calendar){
  h+='<div class="pl-sec"><b>事件与日程</b>';
  (p.events||[]).forEach(function(ev){h+='<div class="pl-act"><code>'+esc(ev.name)+'</code><span>'+esc(ev.desc)+'</span><span class="sp"></span><a href="/?mode=plugins&view=_rules">去配联动 →</a></div>'});
  if(p.calendar)h+='<div class="pl-act"><code>'+esc(p.calendar.name)+'</code><span>日程来源「'+esc(p.calendar.label)+'」，启用后出现在首页日历</span></div>';
  h+='</div>'}
 if(p.settings.length){
  h+='<div class="pl-sec pl-set"><b>设置</b>';
  p.settings.forEach(function(s){var sec=s.type==='secret';
   h+='<label>'+esc(s.label)+(sec?' <span class="'+(s.has?'ak-ok':'ak-no')+'">● '+(s.has?'已填':'未填')+'</span>':'')+'<input data-ps="'+esc(s.name)+'" type="'+(sec?'password':(s.type==='number'?'number':'text'))+'"'+(s.type==='number'?' step="any"':'')+' autocomplete="new-password" spellcheck="false" value="'+(sec?'':esc(s.value))+'" placeholder="'+esc(sec?(s.has?(s.masked||'已存')+'（留空不改）':'粘贴'+s.label):(s.default?'默认 '+s.default:''))+'"'+(s.env?' disabled title="由环境变量提供，页面修改不生效"':'')+'>'+
    (sec&&s.has&&s.test?'<button data-pl="ktest" data-id="'+p.id+'" data-k="'+esc(s.key_id)+'">测试连接</button>':'')+'</label>';
   if(s.help||s.env)h+='<div class="pl-help">'+esc(s.help||'')+(s.env?' · <b>当前由环境变量提供，页面修改不生效</b>':'')+'</div>'});
  h+='<div class="ak-row"><button class="btn" data-pl="save" data-id="'+p.id+'">保存设置</button><span class="ak-res" id="pls-'+p.id+'"></span></div></div>'}
 if(!p.builtin&&p.versions&&p.versions.length){
  h+='<details class="pl-sec pl-ver"><summary>旧版本（'+p.versions.length+'）</summary>'+p.versions.map(function(v){return '<div class="pl-act"><code>'+esc(v.name)+'</code><span>'+esc(v.version?'版本 '+v.version:'')+'</span><span class="sp"></span><button data-pl="rollback" data-id="'+p.id+'" data-v="'+esc(v.name)+'">退回这一版</button></div>'}).join('')+'<div class="pl-help">退回前会把当前版本也存一份，退错了还能再换回来。数据不受影响。</div></details>'}
 if(p.log.length)h+='<details class="pl-sec pl-log"><summary>日志（最近 '+p.log.length+' 条）</summary><pre>'+esc(p.log.join("\n"))+'</pre></details>';
 return h+'</div></div>'}
var DRS={proposed:"wait",approved:"wait",ready:"on",enabled:"on",cancelled:"off"};
function dcard(t){
	var b='';
	if(t.status==="proposed")b='<button data-pl="draft" data-op="cancel" data-t="'+t.id+'">不用</button><button class="btn" data-pl="draft" data-op="approve" data-t="'+t.id+'">做</button>';
	else if(t.status==="approved")b='<button data-pl="draft" data-op="cancel" data-t="'+t.id+'">取消</button>';
	else if(t.status==="ready")b='<button data-pl="draft" data-op="cancel" data-t="'+t.id+'">不要了</button><button class="btn" data-pl="draft" data-op="enable" data-t="'+t.id+'">启用</button>';
	var via=t.source==="ui_upload"?"你通过 ZIP 上传":t.source==="agent_upload"?"Agent 通过 API 上传":"由 "+t.agent+" 提出";
	var h='<div class="widget wb-glass ak-card pl-card pl-dr"><div class="widget-h"><h2>'+esc(t.title)+'</h2><span class="pl-st '+(DRS[t.status]||"off")+'">● '+esc(t.status_text)+'</span>'+b+'</div><div class="widget-b">';
	h+='<p class="pl-desc">'+esc(t.desc)+'</p><div class="pl-meta">'+esc(t.plugin)+(t.version?' · 版本 '+esc(t.version):'')+(t.upgrade?' · 升级草稿':' · 新插件')+' · '+esc(via)+' · '+esc(tm(t.created))+(t.archive_files?' · '+t.archive_files+' 个文件':'')+'</div>';
	if(t.summary)h+='<div class="pl-note">'+esc(t.summary)+'</div>';
	if(t.tests&&t.tests.length){var x=t.tests[t.tests.length-1];h+='<div class="pl-meta" style="margin-top:6px">最近自测：'+esc(x.what||'')+' '+(x.ok?'✓ 通过':'✗ '+esc(x.error||'失败'))+' · 共 '+t.tests.length+' 次</div>'}
	if(t.page&&t.preview)h+='<div class="pl-act"><span>这个插件带页面</span><span class="sp"></span><button data-pl="preview" data-u="'+esc(t.preview)+'" data-t="'+t.id+'" data-n="'+esc(t.title)+'">预览页面</button></div>';
	if(t.files&&t.files.length)h+='<div class="pl-files">草稿文件：'+t.files.map(function(f){return '<code>'+esc(f.path)+'</code>'}).join('')+'</div>';
	if(t.warnings&&t.warnings.length)h+='<div class="pl-note">静态检查提示：'+t.warnings.map(esc).join('；')+'</div>';
	if(t.problems&&t.problems.length)h+='<ul class="pl-prob">'+t.problems.map(function(x){return '<li>'+esc(x)+'</li>'}).join('')+'</ul>';
	if(t.status==="approved"&&t.source==="ui_upload"){
	 h+='<div class="pl-sec"><b>草稿校验与试跑</b><div class="pl-help">预览和试跑只使用草稿数据；Python 代码在工作台服务端执行，不是操作系统安全沙箱。通过后仍需单独点击「启用」。</div>';
	if(t.test_required){
	  (t.capabilities||[]).forEach(function(c){h+='<div class="pl-act"><code>'+esc(c.name)+'</code><span>'+esc(c.desc||'')+'</span>'+capTags(c)+'<span class="sp"></span><button data-pl="draft-test" data-t="'+t.id+'" data-a="'+esc(c.name)+'">试跑此能力</button></div>'});
	  if(t.calendar)h+='<div class="pl-act"><code>calendar.source.'+esc(t.plugin)+'</code><span>日程来源</span><span class="sp"></span><button data-pl="draft-test" data-t="'+t.id+'" data-a="calendar.source.'+esc(t.plugin)+'">试跑日程</button></div>';
	  if(t.schedule)h+='<div class="pl-act"><span>定时入口</span><span class="sp"></span><button data-pl="draft-test" data-t="'+t.id+'" data-run="1">试跑 run()</button></div>';
	  h+='<div class="pl-meta">'+(t.tested_ok&&!t.dirty?'最近一次试跑通过。':'需至少一次成功试跑；文件改动后要重新试跑。')+'</div>';
	 }else{h+='<div class="pl-meta">没有需执行的 Python 动作；静态校验通过后可以直接进入 ready。</div>';
	  if(t.capabilities&&t.capabilities.length)h+='<div class="pl-act"><b>声明能力：</b>'+t.capabilities.map(function(c){return '<code>'+esc(c.name)+'</code> '+esc(c.desc||'')+' '+capTags(c)}).join('；')+'</div>';
	 }
	if(t.schedule)h+='<div class="pl-meta">定时声明：<code>'+esc(t.schedule)+'</code></div>';
	if(t.events&&t.events.length)h+='<div class="pl-meta">声明事件：'+t.events.map(function(ev){return '<code>'+esc(ev.name)+'</code>'}).join(' ')+'（试跑时不真发，收在结果的 emitted 里）</div>';
	 if(!t.test_required||(t.tested_ok&&!t.dirty))h+='<div class="pl-act"><span>ready 不会启用插件</span><span class="sp"></span><button class="btn" data-pl="draft" data-op="ready" data-t="'+t.id+'">标记为 ready（仍未启用）</button></div>';
	 if(draftOut[t.id]!=null)h+='<div class="pl-outw">'+show(draftOut[t.id])+'</div>';
	 h+='</div>';
	}
	if(t.status==="proposed")h+='<div class="pl-meta" style="margin-top:6px">点「做」后它才能在草稿区写代码、自测；做好了这里会出现「启用」，不点不会上线。</div>';
	return h+'</div></div>'}
function trashHtml(){if(!trash.length)return'';
 return'<details class="widget wb-glass ak-card pl-card pl-trash"><summary class="widget-h"><h2>回收站（'+trash.length+'）</h2></summary><div class="widget-b">'+trash.map(function(t){
  if(t.ext)return'<div class="pl-act"><code>'+esc(t.label||t.id)+'</code><span>'+esc((t.kind_text?t.kind_text+' · ':'')+(t.version?'版本 '+t.version+' · ':''))+esc(tm(t.at))+' · 数据留在原处</span><span class="sp"></span><button data-pl="restore" data-n="'+WBC.escAttr(t.name)+'">'+(t.kind==="uninstall"?'恢复':'回退到这一版')+'</button> <button class="pl-del" data-pl="purge" data-n="'+WBC.escAttr(t.name)+'">彻底删除</button></div>';
  return'<div class="pl-act"><code>'+esc(t.label||t.id)+'</code><span>'+esc(t.version?'版本 '+t.version+' · ':'')+'删于 '+esc(tm(t.at))+(t.with_data?' · 数据也在回收站':' · 数据留在原处')+'</span><span class="sp"></span><button data-pl="restore" data-n="'+esc(t.name)+'">恢复</button> <button class="pl-del" data-pl="purge" data-n="'+esc(t.name)+'">彻底删除</button></div>'}).join('')+
  '<div class="pl-help">恢复后是停用状态，点「启用」才运行。回收站最多留 20 项，再多会清掉最旧的。扩展包的旧版 / 卸载的代码也在这里，回退或恢复已经加载过的扩展包要重启服务后生效。</div></div></details>'}
function render(){
 var box=$("pl-list");if(!box)return;
 if(ONLY){var one=find(ONLY);box.innerHTML=one?card(one):'<div class="widget wb-glass empty" style="padding:28px;text-align:center"><div class="meta">没有这个插件，可能已经删掉了。<a href="/?mode=plugins">看全部插件 →</a></div></div>';return}
	var mine=list;
	var dh=drafts.length?'<h3 class="pl-h">插件草稿 <small>Agent 草稿获批后由 Agent 试跑；本地上传的草稿可在此预览、试跑，再由你显式启用</small></h3>'+drafts.map(dcard).join(''):'';
	if(mine.length){var h=dh;h+='<h3 class="pl-h">我的插件</h3>'+(mine.length?mine.map(card).join(''):'<div class="meta" style="margin-bottom:14px">还没有。请用上方的 ZIP 上传入口。</div>');box.innerHTML=h+trashHtml();return}
	box.innerHTML=dh+(list.length?list.map(card).join(''):'<div class="widget wb-glass empty" style="padding:28px;text-align:center"><div class="meta">还没有插件。请用上方的 ZIP 上传入口。</div></div>');if(!ONLY)box.insertAdjacentHTML('beforeend',trashHtml())}
var render0=render;render=function(){render0();try{if(window.wbNavPinsFill)window.wbNavPinsFill()}catch(e){}};
function load(){get("/api/plugin-admin/list").then(function(r){if(r.ok){list=r.plugins;drafts=r.drafts||[];trash=r.trash||[];render()}else{$("pl-list").innerHTML='<div class="meta">读不到插件列表：'+esc(r.msg||'')+'</div>'}},function(){$("pl-list").innerHTML='<div class="meta">读不到插件列表，稍后点刷新再试</div>'})}
function find(id){for(var i=0;i<list.length;i++)if(list[i].id===id)return list[i]}
document.addEventListener("wb-packs-ext-changed",function(){load();refreshNav()});   // 装了扩展包（static/packs-ext.js）：重读列表、换导航
document.addEventListener("click",function(e){
	var b=e.target.closest&&e.target.closest("[data-pl]");if(!b)return;e.preventDefault();
	var act=b.getAttribute("data-pl"),id=b.getAttribute("data-id"),an=b.getAttribute("data-a"),k=id+'/'+an;
	if(act==="upload"){
	 var input=$("pl-upload-file"),status=$("pl-upload-status"),file=input&&input.files&&input.files[0];
	 if(!file){if(status)status.textContent="请先选择 ZIP 插件包。";return}
	 if(!/\.zip$/i.test(file.name)){if(status)status.textContent="请选择 .zip 文件。";return}
	 if(file.size>8*1024*1024){if(status)status.textContent="ZIP 文件不能超过 8MB。";return}
	 b.disabled=true;if(status)status.textContent="正在上传并校验…";
	 postFile("/api/plugin-admin/upload",file).then(function(r){b.disabled=false;
	  if(r.ok){input.value="";if(status)status.textContent="已放入草稿（尚未启用），正在刷新…";load()}
	  else if(status)status.textContent=(r.msg||"上传失败")+(r.problems&&r.problems.length?"："+r.problems.join("；"):"")});return}
	if(act==="reload"){b.disabled=true;get("/api/plugin-admin/list").then(function(r){b.disabled=false;if(r.ok){list=r.plugins;drafts=r.drafts||[];trash=r.trash||[];render()}},function(){b.disabled=false});return}
 if(act==="enable"||act==="disable"){
  var p=find(id);if(act==="disable"&&!confirm("停用「"+(p?p.name:id)+"」？"+(p&&p.builtin?"它的页面、首页卡片和接口会立即隐藏，":"")+"它的数据会保留，以后再启用还在。"))return;
  b.disabled=true;b.textContent=act==="enable"?"启用中…":"停用中…";
  post("/api/plugin-admin/"+act,{id:id}).then(function(r){if(r.plugins)list=r.plugins;render();if(r.ok)refreshNav();if(!r.ok)alert((act==="enable"?"没能启用：":"没能停用：")+(r.msg||"未知原因"))});return}
 if(act==="uninstall"){var p3=find(id),nm=p3?p3.name:id,wasOn=!!(p3&&p3.status==="on");
  if(!confirm("删除插件「"+nm+"」？"+(wasOn?"\n它正在启用，会先停用再删除。":"")+(p3&&p3.ext?"\n这是扩展包：代码放进回收站，数据（设置、密钥、记录）留在原处；回收站里点「恢复」能装回来。":p3&&p3.builtin?"\n它的页面、首页卡片和侧栏入口都会去掉，数据留着；回收站里随时能恢复（恢复后是停用状态）。":"\n代码会放进回收站，随时能恢复（恢复后是停用状态）。")))return;
  var wd=p3&&p3.builtin?false:confirm("要不要把「"+nm+"」的数据（记录、设置、日志）也一起放进回收站？\n\n点「确定」= 一起放进回收站\n点「取消」= 数据留在原处，以后重装还在");
  b.disabled=true;b.textContent=wasOn?"停用中…":"删除中…";
  var un=function(){b.textContent="删除中…";return post("/api/plugin-admin/uninstall",{id:id,with_data:wd}).then(function(r){if(r.plugins)list=r.plugins;if(r.trash)trash=r.trash;render();refreshNav();
   if(!r.ok)alert("没删掉："+(r.msg||"")+(wasOn?"\n（它已经停用了，需要的话再点「启用」）":""))})};
  (wasOn?post("/api/plugin-admin/disable",{id:id}).then(function(r){if(r.plugins)list=r.plugins;if(!r.ok){render();alert("没能停用，所以没删："+(r.msg||"未知原因"));return}return un()}):un());return}
 if(act==="purge"){if(!confirm("彻底删除「"+b.getAttribute("data-n")+"」？删掉就不能恢复了。"))return;b.disabled=true;post("/api/plugin-admin/purge",{name:b.getAttribute("data-n")}).then(function(r){if(r.plugins)list=r.plugins;if(r.trash)trash=r.trash;render();if(!r.ok)alert("没删掉："+(r.msg||""))});return}
 if(act==="restore"){var rn=b.getAttribute("data-n");if(/^ext:/.test(rn)&&!confirm("把回收站里这份扩展包代码放回去？\n现在的版本会先放进回收站（还能再换回来）。扩展包是完整权限的代码。"))return;b.disabled=true;b.textContent="恢复中…";post("/api/plugin-admin/restore",{name:rn}).then(function(r){if(r.plugins)list=r.plugins;if(r.trash)trash=r.trash;render();if(r.ok)refreshNav();if(r.ok&&r.msg)alert(r.msg);if(!r.ok)alert("没恢复："+(r.msg||""))});return}
 if(act==="preview"){openPrev(b.getAttribute("data-u"),b.getAttribute("data-t"),b.getAttribute("data-n"));return}
 if(act==="rollback"){var vn=b.getAttribute("data-v");if(!confirm("把这个插件退回到 "+vn+" 那一版？"))return;
  b.disabled=true;b.textContent="退回中…";post("/api/plugin-admin/rollback",{id:id,version:vn}).then(function(r){if(r.plugins)list=r.plugins;render();refreshNav();if(!r.ok)alert(r.msg||"没退回")});return}
	if(act==="draft"){var op=b.getAttribute("data-op"),tid=b.getAttribute("data-t");
	 if(op==="cancel"&&!confirm("确定不要这个草稿？草稿文件会留着。"))return;
	 if(op==="enable"&&!confirm("启用后它会作为正式插件运行（旧版本会自动备份）。确定启用？"))return;
	 b.disabled=true;post("/api/plugin-admin/draft",{op:op,task:tid}).then(function(r){if(r.plugins)list=r.plugins;if(r.drafts)drafts=r.drafts;render();if(r.ok&&op==="enable")refreshNav();if(!r.ok)alert(r.msg||"没成功")});return}
	if(act==="draft-test"){
	 var tid=b.getAttribute("data-t"),task=null;for(var ti=0;ti<drafts.length;ti++)if(drafts[ti].id===tid)task=drafts[ti];if(!task){alert("草稿任务已不存在，请刷新列表");return}
	 var run=b.getAttribute("data-run")==="1",decl=null,isCal=/^calendar\.source\./.test(an||"");for(var ai=0;ai<(task.capabilities||[]).length;ai++)if(task.capabilities[ai].name===an)decl=task.capabilities[ai];
	 if(!run&&!decl&&!isCal){alert("找不到这个草稿能力");return}
	 if(run&&!confirm("将执行上传包的 run() 试跑；仅隔离草稿数据。Python 在服务端运行，并非系统安全沙箱。继续？"))return;
	 if(decl&&decl.risk==="high"&&!confirm("该草稿能力标记为高风险。试跑只使用草稿数据，但代码仍在服务端执行。继续？"))return;
	 if(decl&&decl.mode==="write"&&decl.risk!=="high"&&!confirm("该能力会写入隔离的草稿数据，不会改正式插件数据。继续试跑？"))return;
	 var req={task:tid};if(run)req.run=true;else{req.capability=an;var rawp=prompt("输入试跑参数 JSON 对象", isCal?'{"from":"'+WBC.ymd()+'","to":"'+WBC.ymd(new Date(Date.now()+7*864e5))+'"}':"{}");if(rawp===null)return;try{req.args=JSON.parse(rawp);if(!req.args||typeof req.args!=="object"||Array.isArray(req.args))throw new Error()}catch(_){alert("参数必须是 JSON 对象，例如 {}。请重新试跑。 ");return}}
	 b.disabled=true;b.textContent="试跑中…";post("/api/plugin-admin/draft-exec",req).then(function(r){draftOut[tid]=r;load()});return}
	if(act==="try"){open[k]=!open[k];render();return}
 if(act==="exec"){
  var p2=find(id),a=null;(p2.capabilities||[]).forEach(function(x){if(x.short===an)a=x});if(!a)return;
  if(a.risk==="high"&&!confirm("「"+(a.desc||an)+"」是高风险能力，确定执行？"))return;
  else if(a.mode==="write"&&a.risk!=="high"&&!confirm("这个能力会改数据，确定执行？"))return;
  var params={},bad="";var row=b.parentNode;Array.prototype.forEach.call(row.querySelectorAll("[data-pp]"),function(i){if(i.value==="")return;var t=i.getAttribute("data-pt"),v=i.value;
   if(t==="array"||t==="object"){try{v=JSON.parse(v)}catch(_){bad=i.getAttribute("data-pp")}}params[i.getAttribute("data-pp")]=v});
  if(bad){alert(bad+" 要填 JSON");return}
  busy[k]=true;render();
  post("/api/plugins/"+id+"/"+an,{args:params,confirm:a.risk==="high"}).then(function(r){busy[k]=false;outs[k]=r;if(!r.ok)load();else render()});return}
 if(act==="ktest"){var kr=$("pls-"+id);if(kr){kr.className="ak-res";kr.textContent="测试中…"}post("/api/settings/test",{id:b.getAttribute("data-k")}).then(function(t){var x=$("pls-"+id);if(x){x.className="ak-res "+(t.ok?"ok":"bad");x.textContent=(t.ok?"✓ ":"✗ ")+(t.msg||"")}});return}
 if(act==="run"){b.disabled=true;b.textContent="运行中…";post("/api/plugin-admin/run",{id:id}).then(function(r){if(r.plugins)list=r.plugins;render();if(!r.ok)alert("没跑成：" + (r.msg||""))});return}
 if(act==="save"){
  var c=$("pl-"+id),vals={};Array.prototype.forEach.call(c.querySelectorAll("[data-ps]"),function(i){if(!i.disabled)vals[i.getAttribute("data-ps")]=i.value});
  var newKey=null;Object.keys(vals).forEach(function(n){if(n.indexOf("key:")===0&&vals[n])newKey=n.slice(4)});
  b.disabled=true;post("/api/plugin-admin/settings",{id:id,values:vals}).then(function(r){if(r.plugins)list=r.plugins;render();var s=$("pls-"+id);if(s){s.className="ak-res "+(r.ok?"ok":"bad");s.textContent=r.ok?"✓ 已保存"+(newKey?"，测试中…":"，数据正在按新设置刷新"):"✗ "+(r.msg||"保存失败")}
   if(r.ok&&newKey)post("/api/settings/test",{id:newKey}).then(function(t){var x=$("pls-"+id);if(x){x.className="ak-res "+(t.ok?"ok":"bad");x.textContent=(t.ok?"✓ 已保存，":"✗ 已保存，但")+(t.msg||"")+(t.ok?"，数据正在刷新":"")}})});return}
});
// 页面插件：草稿在沙箱 iframe 里预览（WB.call 经 postMessage 转到草稿试跑），启用后的同源页面按内容自动调高
var prev=null;
function openPrev(u,tid,name){closePrev();
 var w=document.createElement("div");w.className="pl-pv";w.innerHTML='<div class="pl-pvb"><div class="pl-pvh"><b>预览：'+esc(name||"")+'</b><span class="meta">草稿数据，和正式数据分开；消息不会真发</span><button data-pv="x">关闭</button></div><iframe sandbox="allow-scripts allow-forms allow-modals" referrerpolicy="no-referrer"></iframe></div>';
 document.body.appendChild(w);var f=w.querySelector("iframe");f.src=u;prev={w:w,f:f,tid:tid};
 w.addEventListener("click",function(e){if(e.target===w||e.target.getAttribute("data-pv")==="x")closePrev()})}
function closePrev(){if(prev){prev.w.remove();prev=null}}
document.addEventListener("keydown",function(e){if(e.key==="Escape")closePrev()});
window.addEventListener("message",function(e){var d=e.data;if(!d||typeof d!=="object")return;
 var pf=$("plFrame"),fromPage=!!(pf&&e.source===pf.contentWindow),fromPrev=!!(prev&&e.source===prev.f.contentWindow);
 if(d.type==="wb-height"&&fromPage){pf.style.height=Math.max(240,Math.min(4000,+d.h||0))+"px";return}
 if(d.type==="wb-call"&&fromPrev&&typeof d.capability==="string"&&/^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,3}$/.test(d.capability)){var src=e.source,seq=d.seq,tid=prev.tid;
  /* 预览里的 WB.call：preview=true，服务端只许本插件草稿的只读能力 */
  post("/api/plugin-admin/draft-exec",{task:tid,capability:d.capability,args:(d.args&&typeof d.args==="object")?d.args:{},preview:true}).then(function(r){
   try{src.postMessage({type:"wb-result",seq:seq,ok:!!(r&&r.ok),status:r&&r.ok?200:403,result:r&&r.result,error:r&&(r.error||(r.problems||[]).join("；")||r.msg)},"*")}catch(_){}})}
});
load();
})();
"""


# 首页插件卡片（views_home.plugin_cards）：按 data-plh 调插件的只读操作，按类型画；页面不可见时不刷新，出错逐次退避。
PLH_JS = r"""(function(){
function esc(s){return WBC.esc(s)}
function txt(v){if(v==null)return"";if(typeof v==="object")return JSON.stringify(v);if(typeof v==="boolean")return v?"是":"否";return String(v)}
function firstArr(r){var ks=["items","data","rows","list"];for(var i=0;i<ks.length;i++)if(Array.isArray(r[ks[i]]))return r[ks[i]];for(var k in r)if(Array.isArray(r[k]))return r[k];return null}
var TK=["title","name","标题","名称","text","label"],SK=["desc","sub","time","时间","date","摘要","value"];
function pick(o,ks){for(var i=0;i<ks.length;i++)if(o[ks[i]]!=null&&o[ks[i]]!=="")return o[ks[i]];return null}
function safeUrl(u){u=String(u||"");return /^https?:\/\//i.test(u)?u:""}
/* 标准卡片数据（docs/PLUGIN_DEV.md §18，2026-11-30）：url 只认同源地址（/ 开头、不是 //），在工作台里打开 */
function same(u){u=typeof u==="string"?u:"";return u.length<=500&&u.charAt(0)==="/"&&u.charAt(1)!=="/"&&!/[\\\s\x00-\x1f]/.test(u)?u:""}
function cut(v,n){v=txt(v).replace(/\s+/g," ");return v.length>n?v.slice(0,n-1)+"…":v}
function foot(r){var h="";(Array.isArray(r.actions)?r.actions:[]).slice(0,2).forEach(function(a){if(a&&same(a.url)&&a.text){h+='<a class="hc-act" href="'+esc(same(a.url))+'">'+esc(cut(a.text,8))+'</a>'}});
 if(r.note){h+='<span class="hc-note">'+esc(cut(r.note,60))+'</span>'}return h?'<div class="hc-foot">'+h+'</div>':""}
function draw(t,r){
 if(!r||typeof r!=="object")return'<div class="meta">没有数据</div>';
 return draw0(t,r)+foot(r)}
function emp(r,d){return'<div class="meta">'+esc(r&&r.empty?cut(r.empty,40):d)+'</div>'}
function draw0(t,r){
 if(t==="metric"){var v=r.value,l=r.label||"",u=r.unit||"";
  if(v==null){for(var k in r){if(k!=="ok"&&k!=="msg"&&(typeof r[k]==="number"||(typeof r[k]==="string"&&r[k].length<24))){v=r[k];l=l||k;break}}}
  if(v==null)return emp(r,"没有数据");
  var mh='<div class="plh-m">'+esc(txt(v))+(u?'<small>'+esc(u)+'</small>':'')+'</div>'+(l||r.delta!=null?'<div class="plh-ml">'+esc(l)+(r.delta!=null?' · '+esc(txt(r.delta)):'')+'</div>':'');
  return same(r.url)?'<a class="hc-metric" href="'+esc(same(r.url))+'">'+mh+'</a>':mh}
 if(t==="text"){var x=r.text!=null?r.text:(r.msg||"");return x?'<div class="plh-x">'+esc(txt(x)).slice(0,2000)+'</div>':emp(r,"没有内容")}
 var a=firstArr(r);
 if(!a)return'<div class="plh-x">'+esc(txt(r.msg||"")||"没有数据")+'</div>';
 if(!a.length)return emp(r,"空");
 if(t==="table"){var cols=[];a.slice(0,8).forEach(function(o){if(o&&typeof o==="object")Object.keys(o).forEach(function(c){if(cols.indexOf(c)<0&&cols.length<5)cols.push(c)})});
  if(!cols.length)t="list";else return'<div class="plh-tw"><table class="plh-t"><thead><tr>'+cols.map(function(c){return'<th>'+esc(c)+'</th>'}).join("")+'</tr></thead><tbody>'+a.slice(0,8).map(function(o){return'<tr>'+cols.map(function(c){return'<td title="'+esc(txt(o&&o[c]))+'">'+esc(txt(o&&o[c]))+'</td>'}).join("")+'</tr>'}).join("")+'</tbody></table></div>'+(a.length>8?'<div class="meta">共 '+a.length+' 条</div>':'')}
 return'<ul class="plh-l">'+a.slice(0,6).map(function(o){if(!o||typeof o!=="object")return'<li>'+esc(txt(o))+'</li>';
  var ti=pick(o,TK),su=pick(o,SK),in_=same(o.url),ln=in_?"":safeUrl(o.link||o.url||o["链接"]),bd=(o.mark&&typeof o.mark==="object"&&o.mark.text!=null&&txt(o.mark.text).trim()?'<span class="hc-mk" style="background:'+(/^#[0-9a-fA-F]{6}$/.test(o.mark.color||"")?o.mark.color:"#64748b")+'"'+(o.mark.title?' title="'+esc(cut(o.mark.title,20))+'"':'')+'>'+esc(cut(o.mark.text,2))+'</span>':"")+(o.badge!=null?'<span class="hc-b">'+esc(cut(o.badge,8))+'</span>':"");if(ti==null){ti=txt(o)}
  /* url 是同源地址：工作台里打开（标准做法）；旧插件的 http(s) 外链 link 照旧新标签打开（兼容，新插件别用） */
  return'<li>'+(in_?'<a href="'+esc(in_)+'"><span class="hc-row"><span class="hc-t">'+esc(cut(ti,60))+'</span>'+bd+'</span>':(ln?'<a href="'+esc(ln)+'" target="_blank" rel="noopener">'+esc(txt(ti))+'</a>'+bd:esc(txt(ti))+bd))+(su!=null&&su!==ti?'<small>'+esc(txt(su)).slice(0,120)+'</small>':'')+(in_?'</a>':'')+'</li>'}).join("")+'</ul>'+(a.length>6&&!r.note?'<div class="meta">共 '+a.length+' 条</div>':'')}
function hm(){return WBC.hm()}
function setup(el){
 var c;try{c=JSON.parse(el.getAttribute("data-plh"))}catch(e){return}
 var b=el.querySelector(".plh-b"),f=el.querySelector(".plh-f"),wait=0,timer=null,busy=false,okOnce=false;
 function sched(sec){clearTimeout(timer);timer=setTimeout(load,sec*1000)}
 function load(){
  if(!document.body.contains(el))return;
  if(document.hidden){sched(5);return}
  if(busy)return;busy=true;
  var ctl=window.AbortController?new AbortController():null,to=setTimeout(function(){if(ctl)ctl.abort()},25000);
  fetch("/api/plugins/"+encodeURIComponent(c.p)+"/"+encodeURIComponent(c.a),{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-WB":"1"},body:JSON.stringify({args:c.q||{}}),signal:ctl?ctl.signal:undefined})
  .then(function(r){return r.json().catch(function(){return{ok:false,msg:"服务器返回 "+r.status}})})
  .then(function(r){
   if(r&&r.ok!==false){b.className="plh-b";b.innerHTML=draw(c.t,r);okOnce=true;wait=0;f.className="plh-f";f.textContent=(r.stale?"⚠ "+(r.msg||"数据可能过期")+" · ":"")+(r.updated?"数据 "+r.updated:"更新于 "+hm());sched(c.e||300)}
   else throw new Error(r&&r.msg||"没取到")})
  .catch(function(e){wait=Math.min((wait||30)*2,1800);if(!okOnce){b.className="plh-b meta";b.textContent="暂时取不到"}
   f.className="plh-f bad";f.textContent="✗ "+(e&&e.name==="AbortError"?"超时":(e&&e.message||"出错"))+" · "+Math.round(wait/60)+" 分钟后重试";sched(wait)})
  .then(function(){clearTimeout(to);busy=false})}
 document.addEventListener("visibilitychange",function(){if(!document.hidden&&!busy&&okOnce===false)load()});
 /* 实时更新（2026-12-02）：这个插件的数据被改了（它的写能力、定时任务、插件启停）马上重取；重取时内容不清空、不闪 */
 if(window.WBC&&WBC.onData)WBC.onData(["plugin:"+c.p,"plugin"],function(){if(!busy)load()});
 load()}
Array.prototype.forEach.call(document.querySelectorAll("[data-plh]"),setup);
})();"""


# 首页懒加载（2026-11-29，用户：「主要是移动端慢点……懒加载一些外部数据，先让首页加载快点」）。
# 带 data-lz 的占位进入视口（提前 300px）才取，同一轮进入的合成一个请求 GET /api/home/cards?ids=a,b；
# 一张失败 / 超时（10 秒）只在那一张里显示「暂不可用 · 重试」。outer 模式整个替换占位，inner 模式只换内容（天气卡外壳要留着拖动排序）。
HOME_LAZY_CSS = ('<style id="lzCss">.lz-sk{display:flex;flex-direction:column;gap:10px;padding:4px 0}'
                 '.lz-sk i{display:block;height:14px;border-radius:7px;background:var(--line,#e5e7eb);opacity:.7;animation:lzP 1.2s ease-in-out infinite}'
                 '.lz-sk i:nth-child(2n){width:72%}.lz-sk i:nth-child(3n){width:86%}'
                 '.lz-ph .lz-msg,.lz-sk+.lz-msg{display:block;margin-top:8px;font-size:12px}'
                 '.lz-main{min-height:280px;padding:16px}.lz-kpi{min-height:84px;display:block;padding:12px 0}'
                 '.lz-err{font-size:13px;padding:6px 0}.lz-err a{color:var(--brand,#0f766e);cursor:pointer}'
                 '@keyframes lzP{50%{opacity:.35}}@media (prefers-reduced-motion:reduce){.lz-sk i{animation:none}}</style>')
HOME_LAZY_JS = r"""<script>(function(){
var Q=[],T=null,busy={},TIMEOUT=10000;
function list(){return document.querySelectorAll("[data-lz]");}
function idOf(el){return el.getAttribute("data-lz");}
function find(id){var a=list();for(var i=0;i<a.length;i++){if(idOf(a[i])===id)return a[i];}return null;}
function relayout(){try{window.dispatchEvent(new Event("resize"));}catch(e){}}
function runScripts(nodes){for(var i=0;i<nodes.length;i++){var o=nodes[i],n=document.createElement("script");if(o.src){n.src=o.src;}else{n.text=o.text||o.textContent||"";}o.parentNode.replaceChild(n,o);}}
function put(el,html){
  var box=document.createElement("div");box.innerHTML=html;var sc=box.querySelectorAll("script");
  if(el.getAttribute("data-lz-mode")==="inner"){el.innerHTML="";while(box.firstChild)el.appendChild(box.firstChild);el.removeAttribute("data-lz");el.removeAttribute("data-lz-mode");}
  else{var p=el.parentNode;while(box.firstChild)p.insertBefore(box.firstChild,el);p.removeChild(el);}
  runScripts(sc);relayout();
  try{document.dispatchEvent(new CustomEvent("wb-home-card",{detail:{id:idOf(el)}}));}catch(e){}
}
function fail(el,id,msg){
  if(!el)return;el.setAttribute("data-lz-state","err");
  el.innerHTML='<div class="lz-err meta">暂不可用'+(msg?'（'+WBC.esc(msg)+'）':'')+' · <a href="#" class="lz-retry" role="button">重试</a></div>';
  var a=el.querySelector(".lz-retry");a.addEventListener("click",function(e){e.preventDefault();el.removeAttribute("data-lz-state");el.innerHTML='<span class="meta">加载中…</span>';want(id);});
  relayout();
}
function flush(){
  T=null;var ids=Q;Q=[];if(!ids.length)return;
  for(var i=0;i<ids.length;i++)busy[ids[i]]=1;
  var done=false,timer=setTimeout(function(){if(done)return;done=true;over(null);},TIMEOUT);
  function over(d){
    for(var i=0;i<ids.length;i++){var id=ids[i],el=find(id),c=d&&d.cards&&d.cards[id];delete busy[id];
      if(!el)continue;if(c&&c.ok){try{put(el,c.html||"");}catch(e){fail(el,id);}}else{fail(el,id,c&&c.msg);}}
  }
  fetch("/api/home/cards?ids="+encodeURIComponent(ids.join(",")),{credentials:"same-origin",headers:{"X-WB":"1"}})
    .then(function(r){if(!r.ok)throw new Error(r.status);return r.json();})
    .then(function(d){if(done)return;done=true;clearTimeout(timer);over(d);})
    ["catch"](function(){if(done)return;done=true;clearTimeout(timer);over(null);});
}
function want(id){if(busy[id]||Q.indexOf(id)>=0)return;Q.push(id);if(!T)T=setTimeout(flush,30);}
function start(){
  var a=list();if(!a.length)return;
  if(!("IntersectionObserver" in window)){for(var i=0;i<a.length;i++)want(idOf(a[i]));return;}
  var io=new IntersectionObserver(function(es){for(var i=0;i<es.length;i++){if(es[i].isIntersecting){io.unobserve(es[i].target);want(idOf(es[i].target));}}},{rootMargin:"300px 0px"});
  for(var j=0;j<a.length;j++)io.observe(a[j]);
}
/* 等首屏画出来再取：rAF 之后再让出一拍 */
function go(){if(window.requestAnimationFrame){requestAnimationFrame(function(){setTimeout(start,0);});}else{setTimeout(start,0);}}
if(document.readyState==="loading"){document.addEventListener("DOMContentLoaded",go);}else{go();}
})();</script>"""
