import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 验证码识别（packs/mail/otp.py，2026-12-05）：纯函数，不起服务。
# 用法：python3 -m unittest -v tests.test_mail_otp
import unittest

from packs.mail.otp import extract

# (说明, 主题, 正文, 期望)
POSITIVE = [
    ("Google 主题 G-", "G-482913 is your Google verification code", "", "482913"),
    ("Google 正文", "Google 验证码", "您好！\n\n您的 Google 验证码为：\n\n739204\n\n请勿将此验证码透露给任何人。", "739204"),
    ("Google 英文正文", "Verify your email", "Google\nVerify your email\nGoogle received a request to use zhangsan@example.com as a "
     "recovery email for Google Account lisi@example.com.\nUse this code to finish setting up this recovery email:\n\n584021\n\n"
     "This code will expire in 24 hours.", "584021"),
    ("Apple ID", "Your Apple Account code", "Your Apple Account code is: 361075. Don't share it with anyone.", "361075"),
    ("Apple 中文", "验证你的 Apple 账户电子邮件地址", "验证码：\n\n504 913\n\n如果你没有提出此请求，请忽略。", "504913"),
    ("微软 安全码", "Microsoft account security code", "Please use the following security code for the Microsoft account "
     "zh***@gmail.com.\n\nSecurity code: 4829135\n\nIf you don't recognize the Microsoft account zh***@gmail.com, you can "
     "click here to remove your email address from that account.\n\nThanks,\nThe Microsoft account team", "4829135"),
    ("微软 中文", "Microsoft 帐户安全代码", "请将以下安全代码用于 Microsoft 帐户 zh***@gmail.com。\n\n安全代码: 7710\n\n", "7710"),
    ("GitHub 设备验证", "[GitHub] Please verify your device", "Hey zhangsan!\n\nA sign in attempt requires further verification "
     "because we did not recognize your device. To complete the sign in, enter the verification code on the unrecognized device.\n\n"
     "Device: Chrome on Windows\nVerification code: 902734\n\nIf you did not attempt to sign in to your account, your password may "
     "be compromised.", "902734"),
    ("GitHub launch code", "Your GitHub launch code", "Here is your GitHub launch code: 61842730\n\nThe code is valid for 15 minutes.", "61842730"),
    ("Steam Guard 字母数字", "Your Steam account: Access from new computer", "Dear zhangsan2021,\n\nHere is the Steam Guard code you "
     "need to login to account zhangsan2021:\n\nF7K2B\n\nThis email was generated because of a login attempt.", "F7K2B"),
    ("支付宝 校验码", "【支付宝】校验码", "【支付宝】校验码 583920，你正在登录支付宝账户，需进行身份校验，打死不要告诉别人哦！", "583920"),
    ("淘宝", "", "【淘宝】验证码 492017，您正在登录，若非本人操作，请勿泄露。", "492017"),
    ("腾讯 QQ", "QQ安全中心验证码", "您好，您正在进行邮箱验证操作，验证码为：620194，5分钟内有效。若非本人操作，请忽略。", "620194"),
    ("微信", "微信验证码", "你的微信验证码为：8826，请在 10 分钟内完成验证。", "8826"),
    ("银行 动态密码", "招商银行动态密码", "【招商银行】您尾号1234的信用卡正在进行网上支付，金额 ¥1,280.00，动态密码 739201，"
     "请勿告知他人。如有疑问请拨打 95555。", "739201"),
    ("Cloudflare", "Cloudflare login code", "Your Cloudflare login code is 284019. This code expires in 10 minutes.", "284019"),
    ("OpenAI 主题", "Your ChatGPT code is 418260", "Enter this temporary verification code to continue: 418260", "418260"),
    ("OpenAI 正文", "OpenAI - Verify your email", "Your OpenAI verification code is:\n\n730148\n\nIf you didn't request this, "
     "you can safely ignore this email.", "730148"),
    ("Slack 分段", "Slack confirmation code: 482-913", "", "482913"),
    ("一次性密码", "", "Your one-time passcode is 55021813. It expires in 5 minutes.", "55021813"),
    ("OTP", "OTP for login", "Use OTP 903114 to log in to your account. Do not share it.", "903114"),
    ("码在关键词前", "", "381920 is your Instagram code. Don't share it.", "381920"),
    ("繁体", "", "您的驗證碼是 402918，請於 10 分鐘內輸入。", "402918"),
    ("激活码", "", "感谢注册！您的激活码：A7K29X，请在页面中输入。", "A7K29X"),
    ("PIN", "", "Your PIN is 4821 for this session.", "4821"),
    ("Amazon OTP", "Amazon", "Your one-time password (OTP) is: 214365. Don't share it.", "214365"),
    ("Amazon 弱关键词", "Amazon security", "To verify your identity, please use the following code:\n\n482910\n\nAmazon takes "
     "your account security very seriously.", "482910"),
    ("Discord 空格分段", "", "Your Discord verification code is 783 021", "783021"),
    ("Binance", "[Binance] Verification Code: 482913. Valid for 30 minutes.", "", "482913"),
    ("Notion", "", "Your temporary Notion login code is: 482913", "482913"),
    ("HTML 正文", "Verify", None, "662091"),
]

NEGATIVE = [
    ("广告 优惠码", "双12大促：满300减50", "领取优惠券，结账时输入优惠码 SAVE50，有效期到 2026-12-12。验证码？不需要！", None),
    ("广告 promo", "Black Friday!", "Use promo code BF2026 at checkout for 20% off. Code expires 12/01.", None),
    ("广告 code + off", "Weekend sale", "Enter code 88888 for $10 off your next order.", None),
    ("订单号", "订单已发货", "您的订单 20261205123 已发货，运单号 784512369，预计 12月7日 送达。", None),
    ("订单号 英文", "Your order has shipped", "Order #48291375 has shipped. Tracking number: 9400111899223. Total: $123.45", None),
    ("账单", "12月信用卡账单", "尊敬的客户：您本期账单金额 ¥3,280.50，最低还款 ¥328.05，到期还款日 2026年12月20日。", None),
    ("账单 英文", "Your invoice", "Invoice INV-2026-1205 for $1,234.00 is due on 2026-12-20. Account number 12345678.", None),
    ("日期时间", "会议提醒", "会议时间 2026-12-05 14:30，会议号 8812 3345 901，请准时参加。", None),
    ("年份", "Happy 2026", "Wishing you a great 2026! Your code of conduct update.", None),
    ("电话", "客服通知", "如有疑问请致电客服 4008 123 456 或拨打 95588。验证码请勿泄露。", None),
    ("打码手机号", "安全提醒", "您的账号绑定手机 138****5678 已更换，验证码相关操作请到 App 完成。", None),
    ("网址里的数字", "Verify your email", "Click to verify: https://example.com/verify?code=482913&u=1203", None),
    ("没有关键词", "周报", "本周完成 4 个项目，营收 128000 元，客户 2391 家。", None),
    ("关键词但没有码", "Your verification code", "Your verification code will expire soon. Please request a new one.", None),
    ("zip code", "Address update", "Your zip code 94103 has been saved.", None),
    ("error code", "Build failed", "Build failed with error code 1073741819 at step 3.", None),
    ("邀请码", "邀请你加入", "你的好友邀请你加入，邀请码 HX2026，注册即送礼品卡。", None),
    ("金额后缀", "退款通知", "您的退款 5000 元已到账，验证码类问题请联系客服。", None),
    ("两个码一样近 = 拿不准", "", "验证码 123456 或 654321", None),
    ("型号", "新品", "全新 iPhone17 验证码功能介绍", None),
    ("百分比", "", "你的验证码使用率 9500% 提升", None),
    ("Google 安全提醒（没有码）", "Security alert", "A new sign-in on Windows\nWe noticed a new sign-in to your Google Account "
     "on a Windows device. December 5, 2026 at 10:23 AM. Check activity at https://myaccount.google.com/notifications", None),
    ("银行广告", "", "【某银行】验证码登录手机银行，立享8折优惠，详询 95588", None),
    ("话费账单", "", "您的手机话费账单：本月消费 128 元，套餐内流量 30GB，客服 10086，验证码请勿外泄", None),
    ("时间", "", "验证码将于 12:30 过期", None),
    ("订单验证", "Order verification", "Order verification for order 48291375 placed on 2026-12-05", None),
    ("空", "", "", None),
    ("None", None, None, None),
]


class OtpTest(unittest.TestCase):
    def test_positive_real_world_samples(self):
        for name, subj, text, want in POSITIVE:
            html = None
            if text is None:
                text, html = "", ("<html><body><table><tr><td><h1>Confirm your email</h1></td></tr><tr><td>"
                                  "Your verification code:</td></tr><tr><td style='font-size:32px'><b>662091</b></td></tr>"
                                  "<tr><td><a href='https://x.example/u/77881234'>unsubscribe</a></td></tr></table></body></html>")
            with self.subTest(name):
                self.assertEqual(extract(subj, text, html), want)

    def test_negative_ads_orders_bills(self):
        for name, subj, text, want in NEGATIVE:
            with self.subTest(name):
                self.assertIsNone(extract(subj, text), name)

    def test_subject_wins_over_body(self):
        self.assertEqual(extract("您的验证码 112233", "验证码 445566"), "112233")

    def test_only_scans_body_head(self):
        far = "正文内容。" * 500 + "验证码 774411"
        self.assertIsNone(extract("通知", far), "只看正文前 2000 字")
        self.assertEqual(extract("通知", "验证码 774411" + "。" * 3000), "774411")

    def test_letters_only_and_lowercase_rejected(self):
        self.assertIsNone(extract("", "Your verification code: ABCDEF"), "纯字母不算")
        self.assertIsNone(extract("", "Your verification code: abc123"), "小写字母数字混合拿不准")

    def test_length_bounds(self):
        self.assertIsNone(extract("", "验证码 123"))
        self.assertIsNone(extract("", "验证码 123456789"))
        self.assertEqual(extract("", "验证码 1234"), "1234")
        self.assertEqual(extract("", "验证码 12345678"), "12345678")

    def test_weak_code_keyword_requires_digits(self):
        self.assertIsNone(extract("Booking", "Your confirmation code is ABC123."), "订票确认号（弱关键词 + 字母数字）不推")
        self.assertEqual(extract("", "Your code is 991234."), "991234")

    def test_robust_to_junk(self):
        for v in (123, b"\xff", ["x"], {"a": 1}, "\x00" * 50, "验证码" * 2000):
            self.assertIsNone(extract(v, v))


if __name__ == "__main__":
    unittest.main()
