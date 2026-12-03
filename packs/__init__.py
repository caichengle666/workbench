"""内置插件包（随仓库发布的可信代码）。每个子目录一个包：manifest.json + pack.py 的 register(r)。

由 wbcore/plugins/packs.py 在启动时加载；用户在侧栏「插件」页启用/停用。内核（wbcore/）不 import 这里的任何东西。
写法见 docs/PLUGIN_DEV.md「内置插件包」一节。
"""
