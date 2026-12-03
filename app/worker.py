import json
import logging
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import source

LIMIT = 200 * 1024**2
FORMATS = "mov,mp3,wav,aac,flac,ogg,matroska,webm,amr,aiff"


def convert(path, target):
    flags = ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS]
    probe = subprocess.run(["ffprobe","-v","error",*flags,"-show_entries",
            "stream=codec_type:format=duration","-of","json",str(path)],
            capture_output=True, timeout=30)
    if probe.returncode:
        raise ValueError("请选择可读取的 MP4、MOV 或音频文件。")
    info = json.loads(probe.stdout)
    if not any(s.get("codec_type") == "audio" for s in info.get("streams", [])):
        raise ValueError("文件没有音轨。")
    if not 0 < float(info.get("format", {}).get("duration") or 0) <= 7200:
        raise ValueError("文件需有完整时长信息，最长 2 小时。")
    result = subprocess.run(["ffmpeg","-nostdin","-v","error","-y",*flags,"-i",str(path),
        "-map","0:a:0","-vn","-ac","1","-ar","16000","-c:a","aac","-b:a","48k",
        "-t","7200","-f","ipod",str(target)], capture_output=True, timeout=360)
    if result.returncode or not target.exists() or not target.stat().st_size:
        raise ValueError("音轨转换失败。")


def process(store, item):
    key = item["id"]
    uploaded = store.root / "incoming" / item["upload"] if item["upload"] else None
    try:
        with tempfile.TemporaryDirectory(dir=store.root) as temp:
            media = uploaded
            if not media:
                url, page = source.inspect_page(item["url"])
                if "/user/" in url:
                    raise ValueError("此链接指向主页，请从博主主页入口导入。")
                if not store.canonical(key, url):
                    return
                card = page.cards.get(url, {})
                title = card.get("title") or page.meta.get("og:title", "")
                date = ""
                if str(card.get("published")).isdigit():
                    date = datetime.fromtimestamp(int(card["published"]), tz=timezone.utc).date().isoformat()
                with store.db() as db:
                    db.execute("""UPDATE items SET title=coalesce(nullif(?,''),title),
                        author=coalesce(nullif(?,''),author),published=? WHERE id=?""",
                        (title[:500], card.get("author","")[:180], date,key))
                urls = card.get("media", []) + page.media + [page.meta.get("og:video", "")]
                media = Path(temp) / "source"
                for link in list(dict.fromkeys(u for u in urls if source.allowed(u, source.MEDIA)))[:3]:
                    try:
                        with media.open("wb") as stream:
                            source.fetch(link, source.MEDIA, LIMIT, stream)
                        break
                    except (ValueError, OSError):
                        continue
                else:
                    raise ValueError("公开页面没有提供可读取的媒体，可以补传文件。")
            converted = Path(temp) / "audio.m4a"
            convert(media, converted)
            name = key + ".m4a"
            converted.replace(store.root / "media" / name)
            with store.db() as db:
                db.execute("UPDATE items SET audio=?,state='awaiting_asr',message='',upload='' WHERE id=?",
                           (name,key))
    except Exception as exc:
        logging.getLogger(__name__).info("Media task %s: %s", key, type(exc).__name__)
        message = str(exc) if isinstance(exc, ValueError) else "媒体暂时无法读取，可补传文件或重试。"
        with store.db() as db:
            db.execute("UPDATE items SET state='needs_media',message=?,upload='' WHERE id=?", (message,key))
    finally:
        if uploaded:
            uploaded.unlink(missing_ok=True)


class Worker(threading.Thread):
    def __init__(self, store):
        super().__init__(daemon=True)
        self.store = store
        self.stop = threading.Event()
        self.wake = threading.Event()

    def run(self):
        while not self.stop.is_set():
            item = self.store.claim()
            if item:
                process(self.store, item)
            else:
                self.wake.wait(1)
                self.wake.clear()
