import base64
import os
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import notes, review, source
from .store import Conflict, Store
from .worker import LIMIT, Worker


class Share(BaseModel):
    text: str = Field(min_length=1,max_length=100000)


class Card(BaseModel):
    url: str = Field(max_length=2048)
    title: str = Field(default="",max_length=500)
    author: str = Field(default="",max_length=180)


class Import(Share):
    works: list[Card] = Field(default_factory=list,max_length=100)


class Export(BaseModel):
    ids: list[str] = Field(min_length=1,max_length=500)
    raw: bool = False


class Metadata(BaseModel):
    revision: int
    title: str = Field(min_length=1,max_length=500)
    author: str = Field(default="",max_length=180)


class Transcript(Metadata):
    text: str = Field(min_length=1,max_length=500000)


class Edit(BaseModel):
    text: str = Field(min_length=1,max_length=500000)
    flag: bool = False


class Correction(Metadata):
    segments: list[Edit] = Field(min_length=1,max_length=12000)


def public(item):
    return {k:v for k,v in item.items() if k not in ("audio","upload","merged")} | {"has_audio":bool(item["audio"])}


def create_app(root=None, start_worker=True):
    @asynccontextmanager
    async def lifespan(app):
        db = Store(root or os.getenv("DATA_DIR","data"))
        db.recover()
        app.state.store = db
        worker = Worker(db)
        app.state.worker = worker
        if start_worker:
            worker.start()
        try:
            yield
        finally:
            worker.stop.set()
            worker.wake.set()
            if start_worker:
                worker.join(timeout=2)

    app = FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None)
    def store():
        return app.state.store

    @app.middleware("http")
    async def private(request, next_call):
        pwd = os.getenv("APP_PASSWORD","")
        if pwd:
            expected = b"Basic " + base64.b64encode(("fan:" + pwd).encode())
            if not secrets.compare_digest(expected,request.headers.get("authorization","").encode()):
                return PlainTextResponse("请登录私人资料库。",401,headers={"WWW-Authenticate":'Basic realm="Transcript"'})
        elif not request.client or request.client.host not in ("127.0.0.1","::1","testclient"):
            return PlainTextResponse("请先设置 APP_PASSWORD。",403)
        origin = request.headers.get("origin")
        if request.method not in ("GET","HEAD") and origin and urlsplit(origin).netloc != request.headers.get("host"):
            return PlainTextResponse("跨站写入已拒绝。",403)
        response = await next_call(request)
        response.headers.update({"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
            "Referrer-Policy":"no-referrer","Content-Security-Policy":
            "default-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
        return response

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail":"作品不存在。"},status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail":str(exc)},status_code=409)

    @app.get("/api/status")
    def status():
        return {"asr":False,"review":review.enabled()}

    @app.get("/api/items")
    def listing(q: str=""):
        return store().listing(q)

    @app.get("/api/items/{key}")
    def item(key: str):
        return public(store().item(key))

    @app.post("/api/import")
    def add(data: Import):
        links = source.links(data.text)
        if not 1 <= len(links) <= 100 or any("/user/" in url for url in links):
            raise HTTPException(422,"每次请粘贴 1 至 100 条作品链接。主页请使用博主主页入口。")
        cards = {c.url:c for c in data.works}
        rows = []
        for url in links:
            c = cards.get(url)
            rows.append(store().add(url,c.title if c else "",c.author if c else ""))
        app.state.worker.wake.set()
        return rows

    @app.post("/api/profile")
    def profile(data: Share):
        links = source.links(data.text)
        if len(links) != 1:
            raise HTTPException(422,"请粘贴一条博主主页链接。")
        try:
            url, page = source.inspect_page(links[0])
        except (ValueError, OSError):
            raise HTTPException(422,"公开主页暂时无法读取，可批量粘贴作品分享文案。")
        if "/user/" not in url:
            raise HTTPException(422,"该链接没有指向主页。")
        user = url.rsplit("/",1)[-1]
        return [{"url":c["url"], "title":c.get("title") or c["url"].split("/")[-1],
                 "author":c.get("author",""), "verified_author":c.get("author_id")==user}
                for c in page.cards.values() if not c.get("author_id") or c["author_id"]==user][:200]

    @app.post("/api/items/{key}/retry")
    def retry(key: str):
        with store().db() as db:
            item = store().item(key,db)
            result = db.execute("UPDATE items SET state='queued',message='' WHERE id=? AND state='needs_media'",
                                (item["id"],))
            if not result.rowcount:
                raise Conflict("此任务暂时无需重试。")
        app.state.worker.wake.set()
        return {"ok":True}

    @app.put("/api/items/{key}/media")
    async def upload(key: str, request: Request):
        item = store().item(key)
        if item["state"] not in ("queued","needs_media") or item["upload"]:
            raise Conflict("任务已更新，请刷新。")
        temp = tempfile.NamedTemporaryFile(dir=store().root/"incoming",delete=False)
        path = Path(temp.name)
        saved = False
        try:
            with temp as f:
                count = 0
                async for chunk in request.stream():
                    count += len(chunk)
                    if count > LIMIT:
                        raise HTTPException(413,"文件上限为 200 MB。")
                    f.write(chunk)
                if not count:
                    raise HTTPException(422,"文件为空。")
            with store().db() as db:
                cursor = db.execute("""UPDATE items SET state='queued',upload=?,message=''
                    WHERE id=? AND state IN ('needs_media','queued') AND upload='' AND segments='[]'""",
                    (path.name,item["id"]))
                if not cursor.rowcount:
                    raise Conflict("任务已更新，请刷新。")
            saved = True
        finally:
            if not saved:
                path.unlink(missing_ok=True)
        app.state.worker.wake.set()
        return {"ok":True}

    @app.get("/api/items/{key}/audio")
    def audio(key: str):
        item = store().item(key)
        path = store().root / "media" / item["audio"]
        if not item["audio"] or not path.is_file():
            raise HTTPException(404,"音轨尚未就绪。")
        return FileResponse(path,media_type="audio/mp4")

    @app.post("/api/items/{key}/transcript")
    def transcript(key: str, data: Transcript):
        item = store().item(key)
        if item["segments"]:
            raise Conflict("原稿已保存，可以在校对稿中修改。")
        try:
            rows = notes.parse_text(data.text)
        except ValueError as exc:
            raise HTTPException(422,str(exc))
        return public(store().save(key,data.revision,data.title,data.author,rows,"手动导入"))

    @app.put("/api/items/{key}/correction")
    def correction(key: str, data: Correction):
        item = store().item(key)
        if len(item["segments"]) != len(data.segments):
            raise HTTPException(422,"校对段落与原稿不一致。")
        rows = [row | {"text":edit.text,"flag":edit.flag} for row, edit in zip(item["segments"],data.segments)]
        return public(store().save(key,data.revision,data.title,data.author,rows,item["origin"]))

    @app.post("/api/items/{key}/suggest")
    def suggest(key: str):
        if not review.enabled():
            raise Conflict("AI 校对模型尚未连接。")
        item = store().item(key)
        if not item["segments"]:
            raise Conflict("请先导入原稿。")
        try:
            suggestions = review.suggest(item["segments"])
        except Exception:
            raise HTTPException(502,"暂时未取得可用建议，原稿已保留。")
        return {"revision":item["revision"],"suggestions":suggestions}

    @app.post("/api/export")
    def export(data: Export):
        blocks = []
        for key in dict.fromkeys(data.ids):
            item = store().item(key)
            if not item["segments"]:
                raise Conflict("所选作品中有尚未生成原稿的项目。")
            blocks.append(notes.markdown(item,data.raw))
        return PlainTextResponse("\n\n".join(blocks),media_type="text/markdown",
                headers={"Content-Disposition":'attachment; filename="transcripts.md"'})

    app.mount("/", StaticFiles(directory=Path(__file__).parent/"static",html=True),name="web")
    return app


app = create_app()
