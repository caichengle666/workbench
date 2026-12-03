"""音乐源的出站请求：SSRF 防护 + 跳转校验（2026-11-29）。

规则（Policy）：
- 只允许 http/https，URL 里不能带账号密码。
- 「信任主机」（host + 端口完全一致）不论解析到哪都直接放行，只有两种来源：
  1) 管理员在设置里填的音源地址（家里内网的 Navidrome、docker 网络里的 NeteaseCloudMusicApi 都常见）——管理员自己的选择；
  2) 代码里写死的官方接口域名（网易云内置模式的 netease.HOSTS：music.163.com / interface.music.163.com，https 443），
     不来自任何配置或上游响应，用户改不了；不查公网 IP 是因为不少家庭网络的代理用 fake-ip DNS（198.18.0.0/15）。
- 其他主机（上游返回的播放地址、CDN 跳转）必须同时满足：域名在该源的白名单后缀里（如网易云 `.music.126.net`），
  且解析出的每个 IP 都是公网地址（不是回环/内网/链路本地/保留/组播）。IP 字面量也按这个查。
- 跳转每一跳都按上面重新检查；跳到别的主机时去掉认证头（Authorization、X-Emby-Token、Cookie…），不把凭据带给 CDN。
- 已知局限：解析和连接之间有时间差（DNS rebinding 理论上可绕过），对白名单 CDN 域名可接受；文档里写明。

测试接缝：测试会 `patch(urllib.request.urlopen, ...)` 冒充上游（test_player_backend 等老测试），
这时 open() 也走被替换的 urlopen（跳转校验只对真实网络有意义）；没被替换时一律走带校验的 opener。
"""
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request

_STD_URLOPEN = urllib.request.urlopen
AUTH_HEADERS = ("authorization", "x-emby-token", "x-emby-authorization", "x-mediabrowser-token", "cookie",
                "x-nd-authorization", "x-real-ip", "x-forwarded-for")


class Blocked(urllib.error.URLError):
    """目标地址不允许访问（SSRF 防护）。reason 是给日志看的短文字，不含查询串。"""


def ip_public(ip):
    try:
        addr = ipaddress.ip_address(str(ip).split("%", 1)[0])
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return bool(addr.is_global) and not addr.is_multicast


def _resolve(host, port):
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return []
    return list({i[4][0] for i in infos})


def split_host(url):
    """-> (scheme, host 小写, 端口)；不合法返回 None。"""
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        return None
    return p.scheme, p.hostname.lower().rstrip("."), port or (443 if p.scheme == "https" else 80)


class Policy(object):
    def __init__(self, trusted=(), suffixes=()):
        self.trusted = set()
        for base in trusted:
            hp = split_host(base) if base else None
            if hp:
                self.trusted.add((hp[1], hp[2]))
        self.suffixes = tuple(s.lower() for s in suffixes)

    def is_trusted(self, url):
        hp = split_host(url)
        return bool(hp) and (hp[1], hp[2]) in self.trusted

    def check(self, url):
        hp = split_host(url)
        if not hp:
            raise Blocked("bad url")
        _, host, port = hp
        if (host, port) in self.trusted:
            return
        if not any(host == s.lstrip(".") or host.endswith(s if s.startswith(".") else "." + s) for s in self.suffixes):
            raise Blocked("host not allowed: %s" % host)
        try:
            ipaddress.ip_address(host.strip("[]"))
            ips = [host.strip("[]")]
        except ValueError:
            ips = _resolve(host, port)
        if not ips or not all(ip_public(ip) for ip in ips):
            raise Blocked("non-public address: %s" % host)


class _Redirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def __init__(self, policy):
        self.policy = policy

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        self.policy.check(newurl)
        new = urllib.request.HTTPRedirectHandler.redirect_request(self, req, fp, code, msg, headers, newurl)
        if new is not None and split_host(newurl)[1:] != (split_host(req.full_url) or (0, 0, 0))[1:]:
            for k in list(new.headers):
                if k.lower() in AUTH_HEADERS:
                    del new.headers[k]
            for k in list(new.unredirected_hdrs):
                if k.lower() in AUTH_HEADERS:
                    del new.unredirected_hdrs[k]
        return new


def open(req, timeout, policy):   # noqa: A001  模块内函数名，调用写 net.open(...)
    """按 policy 校验后发请求；返回 urlopen 风格的响应（with 语句可用）。被拒抛 Blocked。"""
    if isinstance(req, str):
        req = urllib.request.Request(req)
    policy.check(req.full_url)
    if urllib.request.urlopen is not _STD_URLOPEN:     # 测试替身
        return urllib.request.urlopen(req, timeout=timeout)
    opener = urllib.request.build_opener(_Redirect(policy))
    return opener.open(req, timeout=timeout)


def read_json(resp, limit=3 * 1024 * 1024):
    import json
    raw = resp.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("too large")
    return json.loads(raw.decode("utf-8"))
