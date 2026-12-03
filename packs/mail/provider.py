"""邮箱服务商识别（2026-12-02）：账号属于哪一家（Gmail / QQ / 腾讯企业邮 / 网易 / Outlook / cloud-mail / 其他）。

只在后端判断，结果作为账号的公开字段 provider 给页面（前端不自己猜）。规则按顺序：
  1. 账号设置里手动选了分组（账号字段 provider_set，值是下面 PROVIDERS 的 id）→ 用它
  2. Google 登录（auth == "oauth"）或收信服务器 imap.gmail.com → gmail
  3. cloud-mail 账号（kind == "cloudmail"）或服务器地址里有 cloud-mail → cloudmail
  4. 服务器 exmail.qq.com（含子域）→ qq_ex（腾讯企业邮）；imap.qq.com → qq
  5. 服务器在 163.com / 126.com 下 → netease
  6. 服务器里有 outlook / office365 → outlook
  7. 服务器认不出时看预设（gmail / qq / 163 / 126 / exmail）
  8. 其余 → other
旧账号没有 provider_set = 自动。每种服务商有中文显示名、筛选 chip 上的短名、一个字的徽标和品牌色
（页面用纯 CSS 画字母徽标，不用外链图片；颜色都配白字，对比度 ≥ 4.5:1）。
"""
import re

# 顺序 = 筛选 chip 和「全部」时账号分组的顺序
PROVIDERS = (
    {"id": "gmail", "label": "Gmail", "short": "Gmail", "mark": "G", "color": "#d93025",
     "domains": ("gmail.com", "googlemail.com")},
    {"id": "qq", "label": "QQ 邮箱", "short": "QQ", "mark": "Q", "color": "#0a6fb3",
     "domains": ("qq.com", "foxmail.com", "vip.qq.com")},
    {"id": "qq_ex", "label": "腾讯企业邮", "short": "企业邮", "mark": "企", "color": "#3a49c9", "domains": ()},
    {"id": "netease", "label": "网易邮箱", "short": "网易", "mark": "网", "color": "#a3122a",
     "domains": ("163.com", "126.com", "yeah.net", "188.com", "vip.163.com", "vip.126.com")},
    {"id": "outlook", "label": "Outlook", "short": "Outlook", "mark": "O", "color": "#0b5cad",
     "domains": ("outlook.com", "hotmail.com", "live.com", "msn.com", "outlook.cn")},
    {"id": "cloudmail", "label": "cloud-mail（自建）", "short": "cloud-mail", "mark": "云", "color": "#6d28d9", "domains": ()},
    {"id": "other", "label": "其他邮箱", "short": "其他", "mark": "@", "color": "#556173", "domains": ()},
)
BY_ID = {p["id"]: p for p in PROVIDERS}
ORDER = {p["id"]: i for i, p in enumerate(PROVIDERS)}
_PRESET = {"gmail": "gmail", "qq": "qq", "exmail": "qq_ex", "163": "netease", "126": "netease", "cloudmail": "cloudmail"}


def _under(host, dom):
    return host == dom or host.endswith("." + dom)


def detect(a):
    """自动识别（不看手动分组）。a 是存盘的账号 dict。"""
    a = a if isinstance(a, dict) else {}
    host = str(a.get("host") or "").strip().lower().rstrip(".")
    base = str(a.get("base") or "").strip().lower()
    if a.get("auth") == "oauth" or _under(host, "gmail.com") or _under(host, "googlemail.com"):
        return "gmail"
    if a.get("kind") == "cloudmail" or "cloud-mail" in host or "cloud-mail" in base:
        return "cloudmail"
    if _under(host, "exmail.qq.com"):
        return "qq_ex"
    if _under(host, "qq.com"):
        return "qq"
    if _under(host, "163.com") or _under(host, "126.com"):
        return "netease"
    if "outlook" in host or "office365" in host:
        return "outlook"
    return _PRESET.get(str(a.get("preset") or ""), "other")


def of(a):
    """生效的服务商：手动分组优先，没有 / 不认识就自动识别。"""
    ps = (a or {}).get("provider_set") if isinstance(a, dict) else ""
    return ps if isinstance(ps, str) and ps in BY_ID else detect(a)


def clean_set(v):
    """账号表单的「分组」：""（自动）或某个服务商 id；不认识 raise ValueError。"""
    if v is None or v == "" or v == "auto":
        return ""
    if isinstance(v, str) and v in BY_ID:
        return v
    raise ValueError("不认识的邮箱分组")


def short_name(name, pid):
    """显示名去掉跟服务商一致的域名后缀（demo2021@gmail.com → demo2021），其他原样。"""
    name = str(name or "")
    m = re.fullmatch(r"(.+?)@([A-Za-z0-9.-]+)", name)
    if m and m.group(2).lower() in (BY_ID.get(pid) or {}).get("domains", ()):
        return m.group(1)
    return name


def public(a):
    """账号对外多出的服务商字段（只增）。"""
    pid = of(a)
    p = BY_ID[pid]
    return {"provider": pid, "provider_auto": detect(a), "provider_set": a.get("provider_set") if a.get("provider_set") in BY_ID else "",
            "provider_label": p["label"], "provider_short": p["short"], "provider_mark": p["mark"],
            "provider_color": p["color"], "name_short": short_name(a.get("name"), pid)}


def catalog():
    """给页面的服务商表（顺序即显示顺序）。"""
    return [{"id": p["id"], "label": p["label"], "short": p["short"], "mark": p["mark"], "color": p["color"]} for p in PROVIDERS]
