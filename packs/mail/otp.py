"""验证码识别（2026-12-05，邮件推送用）：纯函数，不联网、不记日志。

extract(subject, text, html=None) -> 验证码字符串 或 None

规则（宁漏不错：拿不准就 None）：
- 先看主题，再看正文前 BODY_SCAN 字（正文是空的就用 HTML 转纯文本）。
- 候选：4–8 位数字；「123 456」「123-456」这种分两段写的 6–8 位数字（合起来）；5–8 位「大写字母 + 数字」的串
  （至少一个数字，如 Steam 令牌 F7K2B）。纯字母不算。
- 附近要有关键词：强关键词（验证码、校验码、动态码、动态密码、确认码、安全码、激活码、认证码、登录码、一次性密码、
  verification、passcode、OTP、one-time、security code、login code、Steam Guard…）在前面 KW_BEFORE 字或后面 KW_AFTER 字内；
  弱关键词（单独的 code / PIN / confirmation）只认纯数字。zip / error / promo / coupon / tracking 等修饰的 code 不算关键词。
- 排除：年份（1900–2099 的 4 位数）、日期 / 时间（紧挨着 - / : . 和数字，或后面跟 年月日号时点分秒）、金额（前面 ¥ $ € £、
  RMB / USD / CNY / 金额 / 消费 / 支出，后面 元 / 块 / % / 积分…，或逗号千分位、小数）、电话（前面「电话 / 手机 / 客服 / 热线 /
  拨打 / 致电 / tel / phone / call」，或紧挨着 * 的打码号码、「尾号 / 末四位 / ending in」）、订单号之类（前面「订单 / 单号 /
  编号 / 流水 / 交易 / 运单 / 快递 / 发票 / 账单 / 会员 / 账号 / order / invoice / tracking / ref / ticket / ID / No. / #」）、
  网址和邮箱地址里的数字（先整体抹掉）、优惠码 / 邀请码（附近有「优惠 / 折扣 / 券 / 邀请 / promo / coupon / discount / off /
  invite / referral / gift」）。
- 选离关键词最近的（关键词在前面的优先、纯数字优先）；最好的两个分数一样但码不同 = 拿不准，None。
"""
import re

BODY_SCAN = 2000
KW_BEFORE = 60     # 强关键词在码前面多远之内（字符）；弱关键词 KW_BEFORE_WEAK
KW_BEFORE_WEAK = 40
RIVAL_GAP = 10     # 第二近的另一个码分数差不到这么多 = 拿不准
KW_AFTER = 30      # 关键词在码后面多远之内

_STRONG = [
    r"验证码", r"驗證碼", r"校验码", r"校驗碼", r"动态码", r"動態碼", r"动态密码", r"動態密碼", r"动态验证码",
    r"确认码", r"確認碼", r"安全码", r"安全碼", r"激活码", r"激活碼", r"认证码", r"認證碼", r"登录码", r"登錄碼",
    r"登入码", r"一次性密码", r"一次性密碼", r"短信码", r"授权验证码",
    r"verification\s+code", r"verification", r"verify\s+code", r"verifying\s+code", r"passcode", r"pass\s+code",
    r"\botp\b", r"one[\s-]*time\s+(?:pass(?:word|code)?|code|pin)", r"security\s+code", r"login\s+code",
    r"log[\s-]*in\s+code", r"sign[\s-]*in\s+code", r"sign[\s-]*up\s+code", r"authentication\s+code",
    r"auth\s+code", r"access\s+code", r"activation\s+code", r"2fa\s+code",
    r"two[\s-]*factor", r"steam\s+guard", r"launch\s+code", r"device\s+code", r"single[\s-]*use\s+code",
    r"temporary\s+code", r"code\s+de\s+v[ée]rification", r"c[óo]digo\s+de\s+verificaci[óo]n",
    r"確認コード", r"認証コード", r"인증\s*번호",
]
_WEAK = [r"\bcode\b", r"\bpin\b", r"\bconfirmation\b", r"码是", r"碼是", r"码为", r"碼為", r"代码"]
STRONG_RE = re.compile("|".join(_STRONG), re.I)
WEAK_RE = re.compile("|".join(_WEAK), re.I)
# 「xx code」里修饰词是这些的不算关键词
CODE_QUAL_RE = re.compile(r"(zip|postal|post|area|country|error|status|tracking|source|qr|product|sku|discount|promo|"
                          r"promotion(?:al)?|coupon|referral|invite|invitation|gift|voucher|reference|booking|offer|"
                          r"redemption|redeem|bar|response|exit|dress|morse|zip\s*\+\s*4|swift|bank|sort|routing|"
                          r"iban|tax|postcode|airport|class|course|item|style|color|colour|shipping|order)\s*\Z", re.I)
PROMO_RE = re.compile(r"优惠|折扣|打折|券|红包|邀请|推荐码|兑换|礼品卡|积分兑|满\d+减|promo|coupon|discount|\d+%\s*off|"
                      r"[$¥￥]\s?\d+\s*off|invite|referral|voucher|gift\s*card|redeem", re.I)
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'）)】]+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
CAND_RE = re.compile(r"(?<![A-Za-z0-9])(?:(\d{3,4})[ \-](\d{3,4})|([A-Za-z0-9]{4,8}))(?![A-Za-z0-9])")
SENT_END = re.compile(r"[。！？!?；;]|\.\s")
# 码前面紧挨着（约 14 字内）出现就排除
PREFIX_BAD = re.compile(
    r"(订单|訂單|单号|單號|编号|編號|流水|交易|运单|運單|快递|快遞|发票|發票|账单|帳單|会员|會員|账号|帳號|账户|帳戶|卡号|卡號|"
    r"尾号|尾號|末四位|后四位|後四位|末尾|电话|電話|手机|手機|客服|热线|熱線|拨打|撥打|致电|致電|联系|聯繫|工号|"
    r"金额|金額|消费|消費|支出|收入|余额|餘額|人民币|人民幣|价格|價格|合计|合計|总计|總計|房间|房間|座位|航班|车次|車次|"
    r"版本|型号|型號|邮编|郵編|地址|门牌|楼|樓|室|"
    r"(?<![A-Za-z])(?:order|invoice|tracking|ticket|case|ref(?:erence)?|account|acct|member|customer|id|no\.?|number|nr\.?|"
    r"tel|phone|mobile|call|fax|ending\s+(?:in|with)|ends\s+in|card|amount|total|balance|price|usd|rmb|cny|eur|gbp|"
    r"hkd|jpy|version|ver\.?|model|room|flight|seat|zip|postal|suite|apt|unit|floor|street|st\.|ave))"
    r"[\s:：#＃.\-]*\Z", re.I)
SUFFIX_BAD = re.compile(r"^\s*(年|月|日|号|號|时|時|点|點|分|秒|元|块|塊|角|美元|美金|欧元|港币|日元|英镑|%|％|积分|積分|"
                        r"分钟|分鐘|小时|小時|天|周|週|次|个|個|人|件|条|條|位数|位數字|位|岁|歲|楼|樓|室|号楼|"
                        r"kb|mb|gb|tb|px|ms|usd|rmb|cny|eur|gbp|hkd|jpy|dollars?|yuan|pts|points|minutes?|mins?|"
                        r"hours?|hrs?|days?|seconds?|secs?|years?|times|items?|people|users?|st\b|nd\b|rd\b|th\b)", re.I)
CURRENCY_BEFORE = re.compile(r"[¥￥$€£₩]\s*\Z|(?:rmb|usd|cny|eur|hkd|us\$)\s*\Z", re.I)
ALNUM_BLACK = {"UTF8", "UTF16", "SHA1", "SHA256", "SHA512", "MD5", "H264", "H265", "MP3", "MP4", "IPV4", "IPV6", "COVID19",
               "ISO8601", "WIN10", "WIN11", "IOS17", "IOS18", "IOS26", "PM25", "PM2", "4K", "1080P", "720P", "5G", "4G", "B2B",
               "B2C", "O2O", "P2P", "G20", "G7", "A4", "A3", "X64", "X86", "ARM64", "WIFI6", "USB3", "HTTP2", "TLS13",
               "RFC5322", "OAUTH2", "WEB3", "GPT4", "GPT5", "M365", "O365", "S3", "EC2", "2FA", "MFA2"}


def _clean(s):
    s = str(s or "")
    s = s.replace("\u00a0", " ").replace("\u3000", " ").replace("\u200b", "")
    s = URL_RE.sub(lambda m: " " * len(m.group(0)), s)   # 网址、邮箱地址里的数字不算（保持长度，位置不变）
    s = re.sub(r"[\t\r\f\v]", " ", s)
    return s


def _kw_spans(s):
    """[(start, end, strong)]"""
    out = [(m.start(), m.end(), True) for m in STRONG_RE.finditer(s)]
    for m in WEAK_RE.finditer(s):
        if any(a <= m.start() < b for a, b, _ in out):
            continue   # 已经是强关键词的一部分（如 verification code 里的 code）
        if m.group(0).lower() == "code" and CODE_QUAL_RE.search(s[max(0, m.start() - 24):m.start()]):
            continue   # zip code / error code / promo code …
        out.append((m.start(), m.end(), False))
    return out


def _bad_context(s, a, b, tok):
    before, after = s[max(0, a - 16):a], s[b:b + 12]
    if re.search(r"\d[\-/:.,]\s?\Z", before) or re.match(r"^\s?[\-/:.,]\d", after):
        return True                       # 日期、时间、小数、千分位、电话分段
    if re.search(r"[*＊•]\Z", before) or re.match(r"^[*＊•]", after):
        return True                       # 打码的手机号、卡号
    if re.search(r"[#＃№]\s*\Z", before):
        return True
    if CURRENCY_BEFORE.search(before):
        return True
    if PREFIX_BAD.search(before):
        return True
    if SUFFIX_BAD.match(after):
        return True
    if tok.isdigit() and len(tok) == 4 and 1900 <= int(tok) <= 2099:
        return True                       # 年份
    if re.match(r"^\s*(年|/|-)\s*\d", after) or re.search(r"\d\s*(年|/)\s*\Z", before):
        return True
    return False


def _cands(s):
    out = []
    for m in CAND_RE.finditer(s):
        if m.group(3):
            tok = m.group(3)
            if tok.isdigit():
                kind = "num"
            else:
                if not re.search(r"\d", tok) or len(tok) < 5 or tok != tok.upper() or tok.upper() in ALNUM_BLACK:
                    continue
                if not re.search(r"[A-Z]", tok):
                    continue
                kind = "alnum"
        else:
            tok = m.group(1) + m.group(2)
            if not 6 <= len(tok) <= 8:
                continue
            kind = "num"
        if _bad_context(s, m.start(), m.end(), tok):
            continue
        out.append((m.start(), m.end(), tok, kind))
    return out


def _between_breaks(s, a, b):
    return bool(SENT_END.search(s[a:b]))


def _scan(s):
    s = _clean(s)
    if not s.strip():
        return None
    kws = _kw_spans(s)
    if not kws:
        return None
    best = []
    for a, b, tok, kind in _cands(s):
        # 附近的优惠 / 邀请字样：广告里的优惠码，不当验证码
        if PROMO_RE.search(s[max(0, a - 40):b + 30]):
            continue
        score = None
        for ka, kb, strong in kws:
            if kind == "alnum" and not strong:
                continue
            if ka <= a < kb or ka < b <= kb:
                continue                  # 码在关键词里面（不会发生，保险）
            if kb <= a:                   # 关键词在前
                d = a - kb
                if d > (KW_BEFORE if strong else KW_BEFORE_WEAK) or _between_breaks(s, kb, a):
                    continue
                sc = d
            else:                         # 关键词在后
                d = ka - b
                if d > KW_AFTER or _between_breaks(s, b, ka):
                    continue
                sc = d + 8
            if not strong:
                sc += 6
            if score is None or sc < score:
                score = sc
        if score is None:
            continue
        if kind == "alnum":
            score += 10
        if len(tok) != 6:
            score += 2
        best.append((score, a, tok))
    if not best:
        return None
    best.sort()
    top = best[0]
    if any(t != top[2] and sc - top[0] < RIVAL_GAP for sc, _, t in best[1:]):
        return None                       # 两个不同的码差不多近：拿不准
    return top[2]


def extract(subject, text, html=None):
    """主题 + 正文前段里的验证码；没有 / 拿不准返回 None。"""
    try:
        code = _scan(str(subject or "")[:500])
        if code:
            return code
        body = str(text or "")
        if not body.strip() and html:
            from packs.mail import mime
            body = mime.html_to_text(str(html)[:200000], BODY_SCAN * 2)
        return _scan(body[:BODY_SCAN])
    except Exception:
        return None
