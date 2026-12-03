"""Exercise the phone-sized web UI against the real API and isolated storage."""
import os
import shutil
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright
from app.main import create_app
from app.source import Page

URL = "https://www.douyin.com/video/7662250832867677632"
CAPTION = "1\n00:00:00,120 --> 00:00:01,100\n第一段实习不一定要去大厂。"


class BrowserSmoke(unittest.TestCase):
    def test_import_edit_reload_and_export(self):
        with tempfile.TemporaryDirectory() as root, \
                patch.dict(os.environ, {"APP_PASSWORD":"", "REVIEW_KEY":""}), \
                patch("app.source.inspect_page",return_value=(URL,Page())), \
                socket.socket() as listener, sync_playwright() as playwright:
            listener.bind(("127.0.0.1",0))
            listener.listen()
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(create_app(root),log_level="warning"))
            thread = threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
            thread.start()
            browser = None
            try:
                browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome"),
                                                     args=["--no-sandbox"])
                page = browser.new_page(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
                page.set_default_timeout(10000)
                page.goto(f"http://127.0.0.1:{port}")
                page.get_by_label("分享文案或作品链接").fill("复制文案 "+URL)
                page.get_by_role("button", name="加入资料库").click()
                page.get_by_role("link",name="抖音作品 7662250832867677632").click()
                page.get_by_text("待补传",exact=True).wait_for()
                page.get_by_text("导入已有字幕或文字原稿",exact=True).click()
                page.get_by_label("标题",exact=True).fill("实习测试样稿")
                page.get_by_label("原文（TXT、SRT 或 WebVTT）").fill(CAPTION)
                page.get_by_role("button",name="保存原稿").click()
                edit = page.get_by_label("第 1 段校对稿")
                edit.fill("第一段实习，不一定要去大厂。")
                page.get_by_label("待核对",exact=True).check()
                expect(page.get_by_text("已自动保存",exact=True)).to_be_visible()
                page.reload()
                expect(edit).to_have_value("第一段实习，不一定要去大厂。")
                expect(page.get_by_label("待核对",exact=True)).to_be_checked()
                page.get_by_role("link",name="返回资料库").click()
                page.get_by_label("搜索资料库").fill("实习测试")
                page.get_by_label("选取 实习测试样稿").check()
                with page.expect_download() as result:
                    page.get_by_role("button",name="导出 Markdown").click()
                path = Path(root)/"export.md"
                result.value.save_as(path)
                self.assertIn("【待核对】第一段实习，不一定要去大厂。",path.read_text(encoding="utf-8"))
                self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"))
            finally:
                if browser:
                    browser.close()
                server.should_exit = True
                thread.join(5)
