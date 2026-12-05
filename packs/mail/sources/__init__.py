"""邮箱来源适配器：每种来源一个文件，统一接口，统一邮件格式（packs/mail/sources/）。

统一接口（每个适配器一个类，继承 Source）：
  Source(cfg, secret)                   cfg = 账号配置（store.public_account 之前的完整字典），secret = 密码 / 授权码 / 应用专用密码
  .test_connection() -> {"ok": True, "info": "人话"}               连不上抛 SourceError
  .sync(state, ctx) -> SyncResult                                  增量拉取（见 SyncResult）
  .fetch_body(key) -> 统一邮件（body_state 为 full）                正文太大没在同步时拉的，打开时再取
  .fetch_attachment(key, idx) -> (文件名, mime, bytes)             附件按需下载（有大小上限）
  .mark_read(key)                                                  可选：supports_mark_read=True 的才有
  .trash(key, msgid) / .untrash(info)                              （2026-12-03）IMAP：移到服务器垃圾箱 / 移回，见 imap.py
  .delete(key, to_addr)                                            （2026-12-03）cloud-mail：永久删除（它没有可恢复的接口）
  .close()

统一邮件（dict，mime.parse_message / cloudmail 适配器都产出这个形状）：
  key        来源里的唯一键（IMAP：「UIDVALIDITY:UID」；cloud-mail：emailId）
  date       unix 秒          from_addr / from_name / to / cc / subject / msgid
  snippet    摘要（≤200 字纯文字）   text 纯文字正文   html 原始 HTML（显示前再清洗）
  unread     服务器上是否未读   has_att   有没有（非内联）附件   size 字节
  atts       [{"idx", "name", "mime", "size", "cid", "inline", "ref"?}]    inline {cid: (mime, bytes)} 小的内联图片
  body_state "full" 正文齐全 / "lazy" 只有信头（打开时 fetch_body） / "partial" 正文被截断

错误一律 SourceError(kind, msg)：kind 是 auth / network / timeout / protocol / config / unsupported / too_large /
reauth（Google 登录的令牌失效，要用户重新登录；同步不重试）、gone（要找的那封在服务器上已经不在了，2026-12-03 撤销删除用），
msg 是给用户看的人话，绝不含密码、令牌。
"""

ERROR_KINDS = ("auth", "network", "timeout", "protocol", "config", "unsupported", "too_large", "reauth", "gone")
ERROR_LABEL = {"auth": "认证失败", "network": "网络不通", "timeout": "连接超时", "protocol": "服务器返回异常",
               "config": "配置不完整", "unsupported": "不支持", "too_large": "太大", "reauth": "需要重新登录",
               "gone": "已经不在了"}


class SourceError(Exception):
    def __init__(self, kind, msg):
        Exception.__init__(self, msg)
        self.kind = kind if kind in ERROR_KINDS else "protocol"
        self.msg = str(msg or ERROR_LABEL.get(self.kind, "出错"))[:300]

    def __str__(self):
        return self.msg


class SyncResult(object):
    """一次增量同步的结果。

    messages  新邮件（统一格式）
    state     新的同步游标（下次原样传回 sync）
    unread    {key: bool} 已缓存邮件在服务器上的已读状态（拿不到就空）
    present   服务器上还在的 key 集合（None = 这个来源查不了删除，不删本地缓存）
    reset     True = 游标失效（如 UIDVALIDITY 变了）：先清掉这个账号的本地缓存再写 messages
    initial   True = 首次 / 重置后的回填（不发「新邮件」事件）
    """

    def __init__(self, messages=None, state=None, unread=None, present=None, reset=False, initial=False):
        self.messages = messages or []
        self.state = state or {}
        self.unread = unread or {}
        self.present = present
        self.reset = bool(reset)
        self.initial = bool(initial)


class SyncCtx(object):
    """同步时适配器能用的东西：known(min/全部已缓存 key)、days/max 首次回填范围、deadline 总时限、cancelled() 账号被删时提前停。
    quick（2026-12-05，只增）：后台定时同步（不是用户点的「立即同步」）= True，来源可以用短期缓存少发请求
    （cloud-mail 15 秒档：地址列表缓存 10 分钟、「全部邮件」没权限的结论 30 分钟内不再试）。"""

    def __init__(self, known_keys=(), days=30, max_msgs=500, deadline=None, cancelled=None, limits=None, quick=False):
        self.quick = bool(quick)
        self.known_keys = set(known_keys or ())
        self.days = days
        self.max_msgs = max_msgs
        self.deadline = deadline
        self._cancelled = cancelled
        self.limits = limits or {}

    def cancelled(self):
        try:
            return bool(self._cancelled and self._cancelled())
        except Exception:
            return False

    def late(self):
        import time
        return bool(self.deadline and time.time() > self.deadline)


class Source(object):
    kind = ""
    supports_mark_read = False

    def __init__(self, cfg, secret):
        self.cfg = cfg or {}
        self.secret = secret or ""

    def test_connection(self):
        raise SourceError("unsupported", "这个来源不支持测试连接")

    def sync(self, state, ctx):
        raise SourceError("unsupported", "这个来源不支持同步")

    def fetch_body(self, key):
        raise SourceError("unsupported", "这个来源取不了正文")

    def fetch_attachment(self, key, idx):
        raise SourceError("unsupported", "这个来源下载不了附件")

    def mark_read(self, key):
        raise SourceError("unsupported", "这个来源不支持在服务器上标记已读")

    def trash(self, key, msgid=""):
        """（2026-12-03）移到服务器垃圾箱（可撤销）。只有 IMAP 有；绝不降级成永久删除。"""
        raise SourceError("unsupported", "这个来源没有垃圾箱，不能移到垃圾箱")

    def untrash(self, info):
        raise SourceError("unsupported", "这个来源没有垃圾箱，撤销不了")

    def delete(self, key, to_addr=""):
        """（2026-12-03）永久删除。只有没有垃圾箱的来源（cloud-mail）有，调用方要先让用户确认。"""
        raise SourceError("unsupported", "这个来源不支持永久删除")

    def close(self):
        pass


def make(cfg, secret):
    """按账号的 kind 建适配器。"""
    kind = (cfg or {}).get("kind")
    if kind == "imap":
        from packs.mail.sources import imap
        return imap.ImapSource(cfg, secret)
    if kind == "cloudmail":
        from packs.mail.sources import cloudmail
        return cloudmail.CloudMailSource(cfg, secret)
    raise SourceError("config", "不认识的邮箱类型：%s" % str(kind)[:20])


KINDS = ("imap", "cloudmail")
