"""示例扩展包（docs/examples/ext-demo/）：和 packs/ 里的内置包同一套 register(r)，装好后在主进程运行（完整权限）。

演示：侧栏入口 + 页面、首页卡片（标准卡片数据，不写 HTML）、只读接口、Agent 可读的能力、共享模块。
"""
from html import escape

from packs.ext_demo_common import load_items, has_data_file


def page_html(q):
    items = load_items()
    rows = "".join('<li><b>%s</b><span class="meta"> %s</span></li>' % (escape(x.get("title", "")), escape(x.get("sub", "")))
                   for x in items)
    hint = "" if has_data_file() else '<p class="meta">还没有数据文件，下面是示例数据；把 JSON 写进状态根的 ext_demo.json 就会显示你自己的。</p>'
    return ('<div class="card wb-glass" id="extDemo"><h3>示例扩展</h3>'
            '<p>这是一个用扩展包装上的页面。代码在状态目录的 packs_ext/ext_demo/，写法见 docs/PLUGIN_DEV.md §21。</p>'
            + hint + '<ul class="ext-demo-list">' + rows + '</ul></div>')


def home_card():
    items = load_items()
    return {"type": "list",
            "items": [{"title": x.get("title", ""), "sub": x.get("sub", ""), "url": "/?mode=ext_demo"} for x in items[:4]],
            "empty": "还没有内容", "note": ("共 %d 条" % len(items)) if len(items) > 4 else ""}


def _api_items(h, u, q):
    h.send_json({"ok": True, "items": load_items()})


def register(r):
    r.nav("ext_demo", "/?mode=ext_demo", "示例扩展", "示例", order=90, icon="plug")
    r.page("ext_demo", page_html, "示例扩展")
    r.home("card", key="items", title="示例扩展", data=home_card, url="/?mode=ext_demo", link="打开", icon="plug", order=90)
    r.get("/api/ext_demo/items", _api_items)
    r.capability("ext_demo.items", lambda a, c: {"ok": True, "items": load_items()}, label="示例扩展",
                 desc="示例扩展包的条目列表（只读）")
