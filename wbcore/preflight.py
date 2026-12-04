#!/usr/bin/env python3
"""Read-only migration and strict compatibility preflight for workbench deployments."""
import argparse
import ast
import json
import os
import re
import sys

_GENERIC_ACTION = "首次启动预计使用通用默认配置；不会迁移遗留实例。"
_LEGACY_ACTION = "首次启动预计按遗留实例样板迁移；预检本身不会写入配置。"
_CONFIGURED_ACTION = "已存在 JSON 对象；启动时仍会校验已知字段，无效时会报错并保留原文件。"
_MALFORMED_ACTION = "workbench.json 已存在但格式无效；启动将明确报错并保留原文件，不会静默使用通用默认配置。"
_PLUGIN_ID = re.compile(r"[a-z][a-z0-9_]{1,31}\Z")
_SETTING_TYPES = {"text", "number", "secret"}
# This release explicitly retires the shipped small-to-do sample. Runtime data stays under data/.
RETIRED_PLUGIN_IDS = ("example",)
RETIREMENT_NOTE = (
    "本次明确退役 plugins/example 小待办示例代码；不会删除 data/plugins/example/ 中的插件数据。"
)


def _root_path(root):
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if root is None else os.path.abspath(os.fspath(root))


def _state_root(root, environ):
    return os.path.abspath(os.fspath(environ.get("WB_STATE_DIR") or root))


def _ext_root(root, environ):
    """扩展包目录（2026-12-04）：WB_PACKS_EXT > <状态根>/packs_ext。"""
    ext = (environ or {}).get("WB_PACKS_EXT", "")
    return os.path.abspath(ext) if str(ext).strip() else os.path.join(_state_root(root, environ or {}), "packs_ext")


def _load_seed(root, environ=None):
    paths = [os.path.join(root, "packs", "legacy_instance.json")]
    if environ is not None:   # 2026-12-04：样板也可以随扩展包装在 packs_ext/ 里
        paths.append(os.path.join(_ext_root(root, environ), "legacy_instance.json"))
    for path in paths:
        try:
            with open(path, encoding="utf-8") as stream:
                value = json.load(stream)
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(value, dict) and isinstance(value.get("instance"), dict):
            return value
    return None


def _declared_list(seed, key):
    values = seed.get(key, []) if isinstance(seed, dict) else []
    return [str(value) for value in values] if isinstance(values, list) else []


def inspect(root=None, environ=None):
    """Return the original first-start migration diagnosis without writing anything."""
    root = _root_path(root)
    env = os.environ if environ is None else environ
    state_root = _state_root(root, env)
    workbench = os.path.join(state_root, "workbench.json")
    result = {"status": "missing", "root": root, "workbench": "missing",
              "signals": {"marks": [], "env": []}, "action": _GENERIC_ACTION}
    if os.path.exists(workbench):
        result["workbench"] = "present"
        try:
            with open(workbench, encoding="utf-8") as stream:
                valid = isinstance(json.load(stream), dict)
        except (OSError, ValueError, TypeError):
            valid = False
        result["status"] = "configured" if valid else "malformed"
        result["action"] = _CONFIGURED_ACTION if valid else _MALFORMED_ACTION
        return result
    seed = _load_seed(root, env)
    marks = _declared_list(seed, "marks")
    env_names = _declared_list(seed, "env")
    found_marks = [name for name in marks if os.path.exists(os.path.join(state_root, *name.split("/")))]
    found_env = [name for name in env_names if str(env.get(name, "")).strip()]
    result["signals"] = {"marks": found_marks, "env": found_env}
    if found_marks or found_env:
        result["status"] = "legacy"
        result["action"] = _LEGACY_ACTION
    else:
        result["status"] = "generic"
    return result


preflight = inspect


def _clean_rows(raw, key):
    rows = raw.get(key)
    if not isinstance(rows, list):
        return None
    if key == "disks":
        return [r for r in rows[:20] if isinstance(r, list) and len(r) >= 2
                and all(isinstance(x, str) for x in r[:2]) and r[0].strip() and r[1].startswith("/")]
    n = 3 if key == "quick_links" else 2
    return [r for r in rows[:50] if isinstance(r, list) and len(r) >= n
            and all(isinstance(x, str) for x in r[:n]) and r[1].startswith(("http://", "https://"))]


def _instance_errors(raw):
    """Mirror config._instance_shape_errors without importing startup modules or writing files."""
    if not isinstance(raw, dict):
        return ["根节点必须是 JSON 对象"]
    errors = []
    for key in ("title", "short_name"):
        if key in raw and (not isinstance(raw[key], str) or not raw[key].strip() or len(raw[key]) > 40):
            errors.append("%s 必须是 1–40 字的非空文字" % key)
    if "owner" in raw and not isinstance(raw["owner"], str):
        errors.append("owner 必须是文字")
    if "packs" in raw and (not isinstance(raw["packs"], list) or len(raw["packs"]) > 50
                            or any(not isinstance(x, str) for x in raw["packs"])):
        errors.append("packs 必须是最多 50 项的文字列表")
    for key in ("quick_links", "services", "disks"):
        if key not in raw:
            continue
        rows = raw[key]
        limit = 20 if key == "disks" else 50
        accepted = _clean_rows(raw, key)
        if not isinstance(rows, list) or len(rows) > limit:
            errors.append("%s 必须是最多 %d 项的列表" % (key, limit))
        elif len(accepted) != len(rows):
            errors.append("%s 含有格式错误的条目" % key)
    if "brief_hour" in raw and (isinstance(raw["brief_hour"], bool) or not isinstance(raw["brief_hour"], int)
                                or not 0 <= raw["brief_hour"] <= 23):
        errors.append("brief_hour 必须是 0–23 的整数")
    if "notify_agent" in raw and (not isinstance(raw["notify_agent"], str)
                                  or not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", raw["notify_agent"])):
        errors.append("notify_agent 格式不正确")
    if "city" in raw:
        city = raw["city"]
        ok = isinstance(city, dict) and isinstance(city.get("name"), str)
        if ok:
            try:
                lat, lon = float(city["lat"]), float(city["lon"])
                ok = -90 <= lat <= 90 and -180 <= lon <= 180
            except (KeyError, TypeError, ValueError, OverflowError):
                ok = False
        if not ok:
            errors.append("city 必须包含有效的 name、lat、lon")
    return errors


def _cron_shape(value):
    if not isinstance(value, str) or len(value.split()) != 5:
        return False
    ranges = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
    for field, (low, high) in zip(value.split(), ranges):
        for part in field.split(","):
            base, sep, step = part.partition("/")
            if sep and (not step.isdigit() or int(step) <= 0):
                return False
            if base == "*":
                continue
            if "-" in base:
                ends = base.split("-")
                if len(ends) != 2 or not all(x.isdigit() for x in ends):
                    return False
                a, b = map(int, ends)
                if not low <= a <= b <= high:
                    return False
            elif not base.isdigit() or not low <= int(base) <= high:
                return False
    return True


def _manifest_errors(manifest, dirname):
    """Read-only structural equivalent of pluginhost.validate_manifest."""
    if not isinstance(manifest, dict):
        return ["manifest.json 不是 JSON 对象"]
    errors = []
    pid = manifest.get("id")
    if not isinstance(pid, str) or not _PLUGIN_ID.fullmatch(pid):
        errors.append("id 格式无效")
    elif pid != dirname:
        errors.append("id 与目录名不一致")
    for key in ("name", "desc", "version"):
        value = manifest.get(key)
        maxlen = 200 if key == "desc" else 40
        if not isinstance(value, str) or not value.strip() or len(value) > maxlen:
            errors.append("%s 缺失、类型错误或过长" % key)
    if manifest.get("api_version") != 2:
        errors.append("api_version 不是 2")
    if "schedule" in manifest and manifest["schedule"] is not None and not _cron_shape(manifest["schedule"]):
        errors.append("schedule 不是有效的五段 cron")
    if "actions" in manifest:
        errors.append("旧的 actions 写法已删除，请改成 provides（能力名 <插件 id>.<动作>、mode read/write、schema），见 docs/PLUGIN_DEV.md §2")
    provides = manifest.get("provides", [])
    if not isinstance(provides, list) or len(provides) > 30:
        errors.append("provides 必须是最多 30 项的列表")
        provides = []
    names = set()
    for i, cap in enumerate(provides):
        if not isinstance(cap, dict):
            errors.append("provides[%d] 不是对象" % i)
            continue
        name = cap.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,3}", name) \
                or not name.startswith(str(pid) + "."):
            errors.append("provides[%d].name 必须是「<插件 id>.<动作>」" % i)
            continue
        if name in names:
            errors.append("能力 %s 重复" % name)
        names.add(name)
        if cap.get("mode") not in ("read", "write"):
            errors.append("能力 %s.mode 必须是 read / write" % name)
        if cap.get("risk", "normal") not in ("normal", "high"):
            errors.append("能力 %s.risk 无效" % name)
        if cap.get("ask") is not None and (cap.get("ask") not in ("send", "delete", "restore", "spend")
                                            or cap.get("mode") != "write"):
            errors.append("能力 %s.ask 只能是 send / delete / restore / spend，且只给 mode=write" % name)
        if not isinstance(cap.get("schema", {}), dict):
            errors.append("能力 %s.schema 必须是对象" % name)
    emits = manifest.get("emits", [])
    if not isinstance(emits, list) or any(not isinstance(e, dict) or not isinstance(e.get("name"), str)
                                          or not e["name"].startswith(str(pid) + ".") for e in emits):
        errors.append("emits 必须是事件列表，事件名以「<插件 id>.」开头")
    if manifest.get("calendar") is not None and not isinstance(manifest.get("calendar"), dict):
        errors.append("calendar 必须是对象")
    settings = manifest.get("settings", [])
    if not isinstance(settings, list) or len(settings) > 20:
        errors.append("settings 必须是最多 20 项的列表")
        settings = []
    setting_names = set()
    for i, setting in enumerate(settings):
        if not isinstance(setting, dict) or not isinstance(setting.get("name"), str) \
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", setting.get("name", "")):
            errors.append("settings[%d].name 格式无效" % i)
            continue
        name = setting["name"]
        if name in setting_names:
            errors.append("setting %s 重复" % name)
        setting_names.add(name)
        if setting.get("type", "text") not in _SETTING_TYPES:
            errors.append("setting %s.type 无效" % name)
    if not isinstance(manifest.get("cards", []), list):
        errors.append("cards 必须是列表")
    menu = manifest.get("menu")
    if menu is not None and menu is not False:
        if not isinstance(menu, dict):
            errors.append("menu 必须是对象或 false")
        else:
            title = menu.get("title")
            order = menu.get("order")
            if title is not None and (not isinstance(title, str) or not title.strip() or len(title) > 12):
                errors.append("menu.title 格式无效")
            if order is not None and (isinstance(order, bool) or not isinstance(order, (int, float))):
                errors.append("menu.order 必须是数字")
    return errors


def _pack_ids(root, base=None):
    result = set()
    base = base or os.path.join(root, "packs")
    try:
        names = os.listdir(base)
    except OSError:
        return result
    for name in names:
        path = os.path.join(base, name)
        if _PLUGIN_ID.fullmatch(name) and os.path.isdir(path) and os.path.isfile(os.path.join(path, "pack.py")):
            result.add(name)
    return result


_EXT_HINT = ("（如果它是扩展包里的包：换到不含这个包的镜像之前，先把扩展包装进状态目录的 packs_ext/，"
             "见 docs/DEVELOP.md「扩展包」→「从内置包迁到扩展包」）")


def _ext_uninstalled(state_root):
    try:
        with open(os.path.join(state_root, "data", "plugins_state.json"), encoding="utf-8") as stream:
            value = json.load(stream).get("packs_ext_uninstalled")
    except (OSError, ValueError, TypeError, AttributeError):
        return set()
    return set(k for k in value if isinstance(k, str)) if isinstance(value, dict) else set()


def _read_plugins_state(root, blockers):
    path = os.path.join(root, "data", "plugins_state.json")
    if not os.path.exists(path):
        return set(), set(), False
    try:
        with open(path, encoding="utf-8") as stream:
            state = json.load(stream)
    except (OSError, ValueError, TypeError):
        blockers.append("data/plugins_state.json 无法解析；为避免启动时静默忽略或改写状态，已阻止部署")
        return set(), set(), True
    if not isinstance(state, dict):
        blockers.append("data/plugins_state.json 根节点不是对象")
        return set(), set(), True
    enabled = state.get("enabled", {})
    pack_overrides = state.get("packs", {})
    if not isinstance(enabled, dict):
        blockers.append("data/plugins_state.json 的 enabled 必须是对象")
        enabled = {}
    if not isinstance(pack_overrides, dict):
        blockers.append("data/plugins_state.json 的 packs 必须是对象")
        pack_overrides = {}
    return set(enabled), set(pack_overrides), True


def inspect_compatibility(root=None, environ=None):
    """Strict, read-only release gate. It never imports app modules or changes instance data."""
    root = _root_path(root)
    env = os.environ if environ is None else environ
    state_root = _state_root(root, env)
    first_start = inspect(root, env)
    blockers = []
    cfg_path = os.path.join(state_root, "workbench.json")
    cfg_status = "missing"
    config = None
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as stream:
                config = json.load(stream)
            errors = _instance_errors(config)
            if errors:
                cfg_status = "invalid"
                blockers.extend("workbench.json: " + message for message in errors)
            else:
                cfg_status = "valid"
        except (OSError, ValueError, TypeError):
            cfg_status = "invalid"
            blockers.append("workbench.json 无法解析为 JSON 对象；部署已阻止，原文件不会被改动")

    builtin_ids = _pack_ids(root)
    ext_ids = _pack_ids(root, _ext_root(root, env))   # 2026-12-04：装在 packs_ext/ 的扩展包也算「有这个包」
    pack_ids = builtin_ids | ext_ids
    ext_gone = _ext_uninstalled(state_root)          # 用户在插件页卸载了的扩展包：不当成缺包
    if config is not None and isinstance(config, dict):
        configured_packs = config.get("packs", [])
        if isinstance(configured_packs, list) and all(isinstance(pid, str) for pid in configured_packs):
            for pid in sorted(set(configured_packs) - pack_ids - ext_gone):
                blockers.append("workbench.json 启用了当前发行版不存在的内置包：%s%s" % (pid, _EXT_HINT))

    plugin_root = os.path.join(state_root, "plugins")
    plugin_blockers = []
    compatible = []
    retired = list(RETIRED_PLUGIN_IDS)
    dirs = set()
    if os.path.lexists(plugin_root) and not os.path.isdir(plugin_root):
        plugin_blockers.append("plugins 路径存在但不是目录")
    elif os.path.isdir(plugin_root):
        try:
            names = sorted(os.listdir(plugin_root))
        except OSError:
            names = []
            plugin_blockers.append("plugins 目录无法读取")
        for dirname in names:
            if dirname.startswith((".", "_")):
                continue
            path = os.path.join(plugin_root, dirname)
            if not os.path.isdir(path) and not os.path.islink(path):
                continue
            dirs.add(dirname)
            if os.path.islink(path):
                plugin_blockers.append("plugins/%s 是符号链接，严格预检不跟随检查" % dirname)
                continue
            if not _PLUGIN_ID.fullmatch(dirname):
                plugin_blockers.append("plugins/%s 目录名不符合当前插件 ID 规则" % dirname)
                continue
            if dirname in pack_ids:
                plugin_blockers.append("plugins/%s 与内置插件包重名，运行时会被忽略" % dirname)
                continue
            if dirname in RETIRED_PLUGIN_IDS:
                continue
            manifest_path = os.path.join(path, "manifest.json")
            if not os.path.isfile(manifest_path):
                plugin_blockers.append("plugins/%s 缺少 manifest.json" % dirname)
                continue
            try:
                if os.path.getsize(manifest_path) > 64 * 1024:
                    plugin_blockers.append("plugins/%s/manifest.json 超过 64KB" % dirname)
                    continue
                with open(manifest_path, encoding="utf-8") as stream:
                    manifest = json.load(stream)
            except (OSError, ValueError, TypeError):
                plugin_blockers.append("plugins/%s/manifest.json 无法解析" % dirname)
                continue
            errors = _manifest_errors(manifest, dirname)
            code_path = os.path.join(path, "plugin.py")
            has_code = os.path.isfile(code_path)
            entries, code_bad = set(), False
            if has_code:   # 2026-11-25 起 plugin.py 在独立子进程里执行；这里只做语法和入口检查，不执行代码
                try:
                    with open(code_path, encoding="utf-8") as stream:
                        tree = ast.parse(stream.read())
                    entries = {n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("handle", "run")}
                except SyntaxError as exc:
                    code_bad = True
                    plugin_blockers.append("plugins/%s/plugin.py 第 %s 行语法错误" % (dirname, exc.lineno))
                except (OSError, ValueError):
                    code_bad = True
                    plugin_blockers.append("plugins/%s/plugin.py 无法读取" % dirname)
            m = manifest if isinstance(manifest, dict) else {}
            wants_handle = bool(m.get("provides") or m.get("calendar") is not None)
            if (wants_handle or m.get("schedule")) and not has_code:
                code_bad = True
                plugin_blockers.append("plugins/%s 声明 provides/calendar/schedule 但无可运行代码" % dirname)
            elif has_code and not code_bad:
                if wants_handle and "handle" not in entries:
                    code_bad = True
                    plugin_blockers.append("plugins/%s 声明 provides/calendar 但 plugin.py 没有 handle()" % dirname)
                if m.get("schedule") and "run" not in entries:
                    code_bad = True
                    plugin_blockers.append("plugins/%s 写了 schedule 但 plugin.py 没有 run()" % dirname)
            plugin_blockers.extend("plugins/%s: %s" % (dirname, error) for error in errors)
            if not code_bad and not errors:
                compatible.append(dirname)

    enabled_ids, pack_override_ids, state_exists = _read_plugins_state(state_root, blockers)
    for pid in sorted(enabled_ids):
        if pid in RETIRED_PLUGIN_IDS or pid in pack_ids:
            continue
        if pid not in dirs:
            plugin_blockers.append("data/plugins_state.json 启用了缺失的自定义插件：%s" % pid)
    for pid in sorted(pack_override_ids - pack_ids - ext_gone):
        blockers.append("data/plugins_state.json 含当前发行版不存在的内置包状态：%s%s" % (pid, _EXT_HINT))
    blockers.extend(plugin_blockers)
    retired_active = sorted(enabled_ids.intersection(RETIRED_PLUGIN_IDS))
    return {
        "ok": not blockers,
        "status": "compatible" if not blockers else "blocked",
        "root": root,
        "config": {"status": cfg_status, "errors": [x for x in blockers if x.startswith("workbench.json:")]},
        "plugins": {"compatible": sorted(compatible), "retired": retired,
                    "retired_active": retired_active, "blockers": plugin_blockers},
        "retirement_note": RETIREMENT_NOTE,
        "first_start": {"status": first_start["status"], "action": first_start["action"]},
        "blockers": blockers,
        "runtime_state_present": state_exists,
    }


def _text_report(result, strict=False):
    if not strict:
        labels = {"configured": "configured（已配置）", "malformed": "malformed（配置损坏）",
                  "legacy": "legacy（检测到遗留实例）", "generic": "generic（通用新实例）"}
        lines = ["workbench 首启只读预检", "状态: " + labels.get(result["status"], result["status"])]
        if result["status"] == "legacy":
            if result["signals"]["marks"]:
                lines.append("遗留文件标记: " + ", ".join(result["signals"]["marks"]))
            if result["signals"]["env"]:
                lines.append("遗留环境变量信号（仅名称）: " + ", ".join(result["signals"]["env"]))
        elif result["status"] == "malformed":
            lines.append("workbench.json 已存在，但不是有效 JSON 对象。")
        elif result["status"] == "configured":
            lines.append("workbench.json 已存在且为有效 JSON 对象。")
        lines.append("预测动作: " + result["action"])
        lines.append("本预检只读，不会迁移、写入或修改任何文件。")
        return "\n".join(lines)
    lines = ["workbench 严格兼容预检（只读）",
             "结果: " + ("通过" if result["ok"] else "阻止部署"),
             "workbench.json: " + result["config"]["status"],
             "自定义插件：兼容 %d 个；本次明确退役 %s" %
             (len(result["plugins"]["compatible"]), ", ".join(result["plugins"]["retired"]))]
    if result["plugins"]["retired_active"]:
        lines.append("已启用的退役插件记录: " + ", ".join(result["plugins"]["retired_active"]) + "（将不再加载，数据目录保留）")
    lines.append(result["retirement_note"])
    if result["first_start"]["status"] in ("legacy", "generic"):
        lines.append("首次启动预测: " + result["first_start"]["action"])
    if result["blockers"]:
        lines.append("阻塞项:")
        lines.extend("- " + item for item in result["blockers"])
    lines.append("预检不会修改 workbench.json、插件代码或 data/ 下的数据。")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读检查 workbench 首次迁移和发布兼容性")
    parser.add_argument("--root", default=None, help="仓库根目录（默认当前脚本所属仓库）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出稳定 JSON")
    parser.add_argument("--strict", action="store_true", help="严格发布门禁；发现配置或插件不兼容时返回失败")
    args = parser.parse_args(argv)
    result = inspect_compatibility(args.root) if args.strict else inspect(args.root)
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    else:
        print(_text_report(result, strict=args.strict))
    return 1 if args.strict and not result["ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
