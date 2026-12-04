"""示例扩展包的共享模块：放在扩展包根目录、在 bundle.json 的 shared 里列出，包里用 `from packs.ext_demo_common import …`。

几个包共用的工具函数、常量放这里；只有一个包时也可以不要共享模块（这里是为了演示写法）。
"""
import json
import os

from wbcore.config import state_path

DATA_FILE = "ext_demo.json"   # 相对状态根；manifest.json 的 backup 里声明了它，进「插件」类备份

SAMPLE = [
    {"title": "样品 A 寄出", "sub": "张三 · 等对方确认收货"},
    {"title": "样品 B 报价", "sub": "李四 · 下周二前回复"},
    {"title": "整理本周记录", "sub": "例行"},
]


def load_items():
    """读 <状态根>/ext_demo.json（没有就用示例数据）。只读本地文件：首页卡片和页面都不联网。"""
    try:
        with open(state_path(DATA_FILE), encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list):
            return [x for x in items if isinstance(x, dict) and x.get("title")][:50]
    except (OSError, ValueError):
        pass
    return [dict(x) for x in SAMPLE]


def has_data_file():
    return os.path.isfile(state_path(DATA_FILE))
