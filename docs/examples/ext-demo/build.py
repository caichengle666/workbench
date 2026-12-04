#!/usr/bin/env python3
"""把这个目录打成扩展包 zip（仅标准库，Python 3.9+）。格式见 docs/PLUGIN_DEV.md §21。

写自己的扩展包时把整个目录（含本脚本）复制一份，改 bundle.json 即可，脚本不用改。

用法（在仓库根目录或任何地方都行）：
  python3 docs/examples/ext-demo/build.py                       # -> docs/examples/ext-demo/dist/<名>-<版本>.zip
  python3 docs/examples/ext-demo/build.py --version 1.0.1       # 指定版本号（默认用 bundle.json 里的）
  python3 docs/examples/ext-demo/build.py --out /tmp/x.zip      # 指定输出文件
  python3 docs/examples/ext-demo/build.py --install state/packs_ext
      # 不打 zip，直接装进扩展包目录（命令行部署用；容器部署装完记得 chown -R 10001:10001，然后重启工作台）。
      # 目录里同名的包和共享文件先挪到 <目录>/../packs_ext.bak-<时间>/，不直接覆盖。

zip 里：根目录 bundle.json（模板 + files 清单：每个文件的 path / size / sha256 + built_at + source），
其余文件就是装好后 packs_ext/ 里的样子：<包 id>/…、共享文件（bundle.json 的 shared）。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ALLOWED_EXT = (".py", ".json", ".js", ".css", ".html", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
               ".txt", ".md")
ZIP_TIME = (2020, 1, 1, 0, 0, 0)   # 固定时间戳：同样的代码打出同样的 zip


def load_template():
    with open(os.path.join(HERE, "bundle.json"), encoding="utf-8") as f:
        b = json.load(f)
    b.pop("_说明", None)
    return b


def collect(template):
    """-> [(相对路径, 绝对路径)]，按路径排好。只收白名单后缀，不收 __pycache__ / 隐藏文件。"""
    out = []
    for pid in template["packs"]:
        base = os.path.join(HERE, pid)
        if not os.path.isfile(os.path.join(base, "pack.py")):
            raise SystemExit("包 %s 没有 pack.py" % pid)
        for root, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not d.startswith("."))
            for n in sorted(files):
                if n.startswith(".") or n.endswith((".pyc", ".pyo")):
                    continue
                fp = os.path.join(root, n)
                rel = os.path.relpath(fp, HERE).replace(os.sep, "/")
                if os.path.islink(fp):
                    raise SystemExit("不打包符号链接：%s" % rel)
                if not rel.lower().endswith(ALLOWED_EXT):
                    raise SystemExit("扩展包不收这种文件：%s" % rel)
                out.append((rel, fp))
    for x in template.get("shared") or []:
        fp = os.path.join(HERE, x)
        if not os.path.isfile(fp):
            raise SystemExit("共享文件 %s 不在" % x)
        out.append((x, fp))
    return sorted(out)


def source_commit():
    try:
        r = subprocess.run(["git", "-C", HERE, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def build_bundle(version=None):
    t = load_template()
    if version:
        if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+_\-]{0,39}", version):
            raise SystemExit("版本号不合法：%s" % version)
        t["version"] = version
    files = collect(t)
    data = {}
    lst = []
    for rel, fp in files:
        with open(fp, "rb") as f:
            raw = f.read()
        data[rel] = raw
        lst.append({"path": rel, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    commit = source_commit()
    t.update(files=lst, built_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), source=("git:" + commit) if commit else "")
    return t, data


def write_zip(bundle, data, out):
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tmp = out + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        def add(name, raw):
            zi = zipfile.ZipInfo(name, ZIP_TIME)
            zi.external_attr = 0o100644 << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, raw)
        add("bundle.json", json.dumps(bundle, ensure_ascii=False, indent=1).encode("utf-8"))
        for rel in sorted(data):
            add(rel, data[rel])
    os.replace(tmp, out)
    return out


def install_dir(bundle, data, dest):
    """直接装进扩展包目录（和页面上「安装扩展包」放文件的方式一样，元数据写 _bundles/<名>.json）。"""
    dest = os.path.abspath(dest)
    os.makedirs(dest, exist_ok=True)
    bak = ""
    tops = sorted(set(rel.split("/")[0] for rel in data))
    for top in tops:
        cur = os.path.join(dest, top)
        if os.path.lexists(cur):
            if not bak:
                bak = os.path.join(os.path.dirname(dest), "packs_ext.bak-" + time.strftime("%Y%m%d-%H%M%S"))
                os.makedirs(bak)
            shutil.move(cur, os.path.join(bak, top))
    for rel, raw in data.items():
        fp = os.path.join(dest, *rel.split("/"))
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "wb") as f:
            f.write(raw)
        os.chmod(fp, 0o644)
    meta = dict(bundle, installed_at=int(time.time()), how="build.py --install")
    os.makedirs(os.path.join(dest, "_bundles"), exist_ok=True)
    with open(os.path.join(dest, "_bundles", bundle["name"] + ".json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return bak


def main(argv=None):
    ap = argparse.ArgumentParser(description="把这个目录打成扩展包 zip，或直接装进扩展包目录")
    ap.add_argument("--version", help="版本号（默认 bundle.json 里的）")
    ap.add_argument("--out", help="输出 zip 路径（默认 <本目录>/dist/<名>-<版本>.zip）")
    ap.add_argument("--install", metavar="DIR", help="不打 zip，直接装进这个扩展包目录（如 state/packs_ext）")
    a = ap.parse_args(argv)
    bundle, data = build_bundle(a.version)
    total = sum(len(x) for x in data.values())
    if a.install:
        bak = install_dir(bundle, data, a.install)
        print("已装进 %s：%s %s（%d 个文件，%d 字节）%s" % (
            os.path.abspath(a.install), bundle["name"], bundle["version"], len(data), total,
            "；原来的同名文件挪到了 " + bak if bak else ""))
        print("容器部署记得：chown -R 10001:10001 %s ，然后重启工作台" % os.path.abspath(a.install))
        return 0
    out = a.out or os.path.join(HERE, "dist", "%s-%s.zip" % (bundle["name"], bundle["version"]))
    write_zip(bundle, data, out)
    print("%s（%s %s，%d 个文件，解压后 %d 字节）" % (out, bundle["name"], bundle["version"], len(data), total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
