# 示例扩展包 ext-demo

演示「扩展包」怎么写、怎么打包（完整说明见 `docs/PLUGIN_DEV.md` §21）。装上后多一个侧栏页面「示例扩展」和一张首页卡片。

```
docs/examples/ext-demo/
├── bundle.json            打包模板（名字、版本、包含哪些包和共享文件）
├── build.py               打包脚本（只用标准库）
├── ext_demo_common.py     共享模块（bundle.json 的 shared）
└── ext_demo/              一个包：manifest.json + pack.py（register(r)，和 packs/ 里的内置包一样）
```

打包并安装：

```sh
python3 docs/examples/ext-demo/build.py                # -> docs/examples/ext-demo/dist/ext-demo-1.0.0.zip
python3 docs/examples/ext-demo/build.py --version 1.0.1
python3 docs/examples/ext-demo/build.py --install state/packs_ext   # 不打 zip，直接装进扩展包目录
```

然后在「插件」页点「安装扩展包」，选这个 zip →「上传并检查」→ 勾「我知道这是完整权限的代码」→「安装」。第一次装不用重启；再装一个代码变了的新版本要重启服务后生效。

写自己的扩展包：把这个目录复制一份，改 `bundle.json` 的 `name` / `title` / `packs` / `shared`，把 `ext_demo/` 换成你的包（目录名 = manifest 的 `id`，不能和内置包重名）。扩展包是完整权限的代码，只装你信得过的。
