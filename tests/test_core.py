import base64
import io
import json
import os
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from app import notes, review, source
from app.main import create_app
from app.store import Store
from app.worker import process

VIDEO = "https://www.douyin.com/video/7662250832867677632"
SHORT = "https://v.douyin.com/Example/"
PROFILE = "https://www.douyin.com/user/example_author"
SRT = "1\n00:00:00,120 --> 00:00:01,100\n第一段实习不一定要去大厂。\n\n2\n00:00:01,110 --> 00:00:02,050\n使用买巴提斯。"


def wav():
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setparams((1,2,16000,0,"NONE",""))
        w.writeframes(b"\0\0"*36000)
    return data.getvalue()


class Core(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ,{"APP_PASSWORD":"","REVIEW_URL":"","REVIEW_KEY":"","REVIEW_MODEL":""}))
        self.app = create_app(self.tmp,start_worker=False)
        self.c = self.enterContext(TestClient(self.app))
        self.store = self.app.state.store

    def add(self):
        return self.c.post("/api/import",json={"text":"复制 "+VIDEO}).json()[0]["id"]

    def test_ui_assets(self):
        self.assertIn("导入视频",self.c.get("/").text)
        self.assertEqual(self.c.get("/app.js").status_code,200)
        self.assertEqual(self.c.get("/api/status").json(),{"asr":False,"review":False})

    def test_batch_dedup(self):
        result = self.c.post("/api/import",json={"text":VIDEO+"?share=1 "+SHORT+" "+VIDEO})
        a,b = result.json()
        with ThreadPoolExecutor() as pool:
            hits = list(pool.map(lambda _: self.store.add(VIDEO),range(8)))
        self.assertTrue(all(not h["new"] for h in hits))
        self.assertFalse(self.store.canonical(b["id"],VIDEO))
        self.assertEqual(self.store.item(b["id"])["id"],a["id"])
        self.assertEqual(len(self.store.listing("")),1)

    def test_audio_to_export(self):
        key = self.add()
        base = "/api/items/"+key
        self.assertEqual(self.c.put(base+"/media",content=wav()).status_code,200)
        process(self.store,self.store.claim())
        self.assertEqual(self.store.item(key)["state"],"awaiting_asr")
        self.assertIn(b"ftyp",self.c.get(base+"/audio").content[:64])
        data = {"title":"第一段实习","author":"测试作者","revision":0,"text":SRT}
        self.assertEqual(self.c.post(base+"/transcript",json=data).status_code,200)
        correction = {"title":data["title"],"author":data["author"],"revision":1,"segments":[
            {"text":"第一段实习不一定要去大厂。"},{"text":"使用 MyBatis。","flag":True}]}
        self.assertEqual(self.c.put(base+"/correction",json=correction).status_code,200)
        self.assertEqual(self.c.put(base+"/correction",json=correction).status_code,409)
        self.assertEqual(self.c.post(base+"/transcript",json=data).status_code,409)
        self.assertEqual(self.c.post(base+"/suggest").status_code,409)
        self.assertEqual(self.c.get("/api/items?q=mybatis").json()[0]["id"],key)
        text = self.c.post("/api/export",json={"ids":[key]}).text
        original = self.c.post("/api/export",json={"ids":[key],"raw":True}).text
        self.assertIn("【待核对】使用 MyBatis。",text)
        self.assertIn("使用买巴提斯。",original)
        self.assertIn(VIDEO,text)
        path = Path(self.tmp)/"notes"/key/"transcript.md"
        self.assertEqual(path.read_text(encoding="utf-8"),text)
        path.unlink()
        after = Store(self.tmp)
        after.recover()
        self.assertEqual(after.item(key)["segments"][0]["start"],0.12)
        self.assertEqual(path.read_text(encoding="utf-8"),text)

    def test_invalid_media_and_recovery(self):
        key = self.add()
        self.c.put("/api/items/"+key+"/media",content=b"bad")
        process(self.store,self.store.claim())
        self.assertEqual(self.store.item(key)["state"],"needs_media")
        self.assertEqual(self.c.post("/api/items/"+key+"/retry").status_code,200)
        self.assertEqual(self.store.claim()["id"],key)
        self.assertIsNone(self.store.claim())
        self.store.recover()
        self.assertEqual(self.store.claim()["id"],key)

    def test_allowed_sources(self):
        for url in ("https://douyin.com.example.test/video/7662250832867677632",
                    "https://v.douyin.com:81/a/","https://v.douyin.com@other.test/a/"):
            self.assertIsNone(source.normalize(url))
        self.assertEqual(source.links("示例 "+VIDEO+"，复制。"),[VIDEO])
        self.assertEqual(self.c.post("/api/import",json={"text":PROFILE}).status_code,422)

    def test_profile(self):
        page = source.Page()
        data = {"aweme_id":"7662250832867677632","desc":"面试","author":{"nickname":"博主","sec_uid":"example_author"}}
        page.feed('<script id="RENDER_DATA">'+json.dumps(data)+'</script>')
        with patch("app.source.inspect_page",return_value=(PROFILE,page)):
            res = self.c.post("/api/profile",json={"text":PROFILE}).json()
        self.assertEqual(res,[{"url":VIDEO,"title":"面试","author":"博主","verified_author":True}])
        self.c.post("/api/import",json={"text":VIDEO,"works":res})
        self.assertEqual(self.store.listing("博主")[0]["title"],"面试")

    def test_public_media_pipeline(self):
        key = self.add()
        page = source.Page()
        page.feed('<meta property="og:video" content="https://v3.douyinvod.com/sample.mp4">')
        with patch("app.source.inspect_page",return_value=(VIDEO,page)), patch("app.source.fetch",
                   side_effect=lambda url,domains,limit,stream: stream.write(wav())):
            process(self.store,self.store.claim())
        self.assertEqual(self.store.item(key)["state"],"awaiting_asr")

    def test_empty_page(self):
        key = self.add()
        with patch("app.source.inspect_page",return_value=(VIDEO,source.Page())):
            process(self.store,self.store.claim())
        self.assertEqual(self.store.item(key)["state"],"needs_media")
        self.assertEqual(self.c.post("/api/export",json={"ids":[key]}).status_code,409)

    def test_formats(self):
        self.assertIsNone(notes.parse_text("一行\n下一行")[1]["start"])
        self.assertEqual(notes.parse_text("WEBVTT\n\n00:00.000 --> 00:01.000\n原话")[0]["end"],1)
        with self.assertRaises(ValueError):
            notes.parse_text("1\n00:00:02,000 --> 00:00:01,000\n坏字幕")

    def test_auth(self):
        with patch.dict(os.environ,{"APP_PASSWORD":"testpassword"}):
            self.assertEqual(self.c.get("/api/items").status_code,401)
            auth={"Authorization":"Basic "+base64.b64encode(b"fan:testpassword").decode()}
            self.assertEqual(self.c.get("/api/items",headers=auth).status_code,200)
            self.assertEqual(self.c.post("/api/import",json={"text":VIDEO},
                headers=auth|{"Origin":"https://other.test"}).status_code,403)

    def test_model_results_do_not_overwrite(self):
        rows = notes.parse_text("使用买巴提斯")
        response = {"choices":[{"message":{"content":json.dumps({"suggestions":[
            {"index":0,"text":"使用 MyBatis","reason":"专有名词"}]})}}]}
        with patch.dict(os.environ,{"REVIEW_MODEL":"test","REVIEW_URL":"https://example.test/chat","REVIEW_KEY":"example"}), \
             patch("app.review.urlopen",return_value=io.BytesIO(json.dumps(response).encode())):
            result = review.suggest(rows)
        self.assertEqual(result[0]["text"],"使用 MyBatis")
        self.assertEqual(rows[0]["raw"],"使用买巴提斯")
