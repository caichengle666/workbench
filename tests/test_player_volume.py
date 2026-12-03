import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 播放器音量条（2026-12-03 用户反馈「播放器调节声音的条，可能被什么挡住了，无法用鼠标调节」）：
# 桌面上用真实鼠标点击、拖动音量条，断言 audio.volume 跟着变；播放器按住歌名拖离原位后也要照样能调（原 APlayer 用 offsetTop 量不到 transform 位移）。
from tests.test_player_color_control import _start_fixture, _empty_api, sync_playwright  # noqa: F401  先设好临时状态目录
import unittest


ELEMENT_AT = """(pt) => { var e = document.elementFromPoint(pt[0], pt[1]);
    var w = document.querySelector('#wbpAplayer .aplayer-volume-bar-wrap');
    return {inside: !!(e && w && w.contains(e)), tag: e ? (e.tagName + '.' + e.className) : null}; }"""


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PlayerVolumeMouseTest(unittest.TestCase):
    def test_volume_bar_click_and_drag_change_audio_volume(self):
        server, thread = _start_fixture()
        playwright = sync_playwright().start()
        browser = None
        try:
            browser = playwright.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.route("**/api/player/**", _empty_api)
            page.goto("http://127.0.0.1:%d/" % server.server_port, wait_until="load")
            page.wait_for_function("window.__wbpPlayer && document.querySelector('#wbpAplayer .aplayer-volume-wrap')")
            page.evaluate("""() => { var ap = window.__wbpPlayer;
                ap.list.add([{name: '测试', artist: '测试', url: '', cover: '', lrc: '[00:00.00]测试'}]); return 0; }""")
            page.wait_for_timeout(300)

            def volume():
                return page.evaluate("window.__wbpPlayer.audio.volume")

            def check(label):
                btn = page.locator("#wbpAplayer .aplayer-volume-wrap button").bounding_box()
                page.mouse.move(btn["x"] + btn["width"] / 2, btn["y"] + btn["height"] / 2)
                page.wait_for_timeout(350)   # 悬停后音量条有 .2s 展开过渡
                bar = page.locator("#wbpAplayer .aplayer-volume-bar").bounding_box()
                self.assertGreater(bar["height"], 20, label + "：悬停后音量条应展开")
                cx = bar["x"] + bar["width"] / 2

                def at(frac):
                    return bar["y"] + bar["height"] * frac

                for frac in (0.2, 0.5, 0.8):
                    hit = page.evaluate(ELEMENT_AT, [cx, at(frac)])
                    self.assertTrue(hit["inside"], "%s：音量条被 %s 挡住" % (label, hit["tag"]))
                # 点击：条上 25% 处 ≈ 0.75
                page.mouse.click(cx, at(0.25))
                page.wait_for_timeout(100)
                self.assertAlmostEqual(volume(), 0.75, delta=0.08, msg=label + "：点击音量条后 audio.volume 应约为 0.75")
                # 拖动：从 25% 拖到 85%（中途按真实鼠标一步步移动）≈ 0.15
                page.mouse.move(cx, at(0.25))
                page.mouse.down()
                for frac in (0.4, 0.55, 0.7, 0.85):
                    page.mouse.move(cx, at(frac))
                    page.wait_for_timeout(20)
                mid = volume()
                page.mouse.up()
                page.wait_for_timeout(100)
                self.assertLess(mid, 0.4, label + "：拖动过程中音量就应跟着变")
                self.assertAlmostEqual(volume(), 0.15, delta=0.08, msg=label + "：拖动音量条后 audio.volume 应约为 0.15")
                self.assertFalse(page.evaluate("document.querySelector('#wbpAplayer .aplayer-volume-bar-wrap').classList.contains('aplayer-volume-bar-wrap-active')"),
                                 label + "：松开鼠标后音量条不应卡在展开状态")

            # 进度条同因（offsetLeft 量不到 transform）：假定时长 200 秒，记录 seek 的目标
            page.evaluate("""() => { var ap = window.__wbpPlayer; window.__seeks = [];
                try { Object.defineProperty(ap, 'duration', {get: function(){ return 200; }, configurable: true}); } catch (e) {}
                var s = ap.seek; ap.seek = function(t){ window.__seeks.push(t); try { return s.call(ap, t); } catch (e) {} }; return 0; }""")

            def check_progress(label):
                bar = page.locator("#wbpAplayer .aplayer-bar-wrap").bounding_box()
                self.assertGreater(bar["width"], 40, label + "：进度条应可见")
                cy = bar["y"] + bar["height"] / 2

                def at(frac):
                    return bar["x"] + bar["width"] * frac
                page.evaluate("window.__seeks = []")
                page.mouse.click(at(0.5), cy)
                page.wait_for_timeout(100)
                seeks = page.evaluate("window.__seeks")
                self.assertTrue(seeks, label + "：点击进度条应跳转")
                self.assertAlmostEqual(seeks[-1], 100, delta=12, msg=label + "：点进度条中间应跳到约 100 秒，实际 %r" % seeks)
                page.evaluate("window.__seeks = []")
                page.mouse.move(at(0.2), cy)
                page.mouse.down()
                for frac in (0.3, 0.4, 0.5, 0.6, 0.7):
                    page.mouse.move(at(frac), cy)
                    page.wait_for_timeout(20)
                played = page.evaluate("parseFloat(document.querySelector('#wbpAplayer .aplayer-played').style.width)")
                page.mouse.up()
                page.wait_for_timeout(100)
                self.assertAlmostEqual(played, 70, delta=8, msg=label + "：拖动中进度应跟手，实际 %r%%" % played)
                seeks = page.evaluate("window.__seeks")
                self.assertTrue(seeks and abs(seeks[-1] - 140) < 14, label + "：拖到 70%% 松开应跳到约 140 秒，实际 %r" % seeks)

            check("原位")
            check_progress("原位")
            # 按住歌名区域把播放器拖到屏幕中上部，再调音量
            handle = page.locator("#wbpAplayer .aplayer-music").bounding_box()
            sx, sy = handle["x"] + 20, handle["y"] + handle["height"] / 2
            page.mouse.move(sx, sy)
            page.mouse.down()
            for i in range(1, 11):
                page.mouse.move(sx + 40 * i, sy - 30 * i)
                page.wait_for_timeout(15)
            page.mouse.up()
            page.wait_for_timeout(500)
            dy = page.evaluate("getComputedStyle(document.getElementById('wbpAplayer')).getPropertyValue('--wbp-dy')")
            self.assertTrue(dy.strip().startswith("-"), "播放器应已被拖到上方，实际 --wbp-dy=%r" % dy)
            check("拖离原位后")
            check_progress("拖离原位后")
            self.assertFalse(page_errors, page_errors)
        finally:
            if browser:
                browser.close()
            playwright.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
