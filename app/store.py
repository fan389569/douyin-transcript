import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from .notes import markdown


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, root):
        self.root = Path(root)
        for name in ("media", "notes", "incoming"):
            (self.root / name).mkdir(exist_ok=True, parents=True)
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL, author TEXT DEFAULT '',
                    published TEXT DEFAULT '', state TEXT NOT NULL, message TEXT DEFAULT '',
                    upload TEXT DEFAULT '', audio TEXT DEFAULT '', segments TEXT DEFAULT '[]',
                    origin TEXT DEFAULT '', revision INTEGER DEFAULT 0, merged TEXT DEFAULT '',
                    created TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS aliases (url TEXT PRIMARY KEY, id TEXT NOT NULL);
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.root / "archive.db", timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, url, title="", author=""):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT id FROM aliases WHERE url=?", (url,)).fetchone()
            if old:
                return {"id": old["id"], "new": False}
            key = uuid.uuid4().hex
            title = title or "抖音作品 " + url.rstrip("/").split("/")[-1]
            db.execute("INSERT INTO items(id,url,title,author,state) VALUES(?,?,?,?,'queued')",
                       (key,url,title,author))
            db.execute("INSERT INTO aliases VALUES (?,?)", (url,key))
            return {"id": key, "new": True}

    def canonical(self, key, url):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            hit = db.execute("SELECT id FROM aliases WHERE url=?", (url,)).fetchone()
            if hit and hit["id"] != key:
                db.execute("UPDATE aliases SET id=? WHERE id=?", (hit["id"], key))
                db.execute("UPDATE items SET state='merged',merged=? WHERE id=?", (hit["id"],key))
                return False
            db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?)", (url,key))
            db.execute("UPDATE items SET url=? WHERE id=?", (url,key))
            return True

    def item(self, key, db=None):
        if db is None:
            with self.db() as conn:
                return self.item(key, conn)
        row = db.execute("SELECT * FROM items WHERE id=?", (key,)).fetchone()
        if not row:
            raise KeyError(key)
        if row["merged"]:
            return self.item(row["merged"], db)
        item = dict(row)
        item["segments"] = json.loads(item["segments"])
        return item

    def listing(self, q):
        with self.db() as db:
            rows = db.execute("""SELECT id,url,title,author,state,message,revision,created,
                  audio!='' AS has_audio, segments!='[]' AS has_text
                FROM items WHERE merged='' AND (instr(lower(title),lower(?)) OR
                instr(lower(author),lower(?)) OR instr(lower(segments),lower(?)))
                ORDER BY created DESC,rowid DESC""", (q,q,q))
            return [dict(row) for row in rows]

    def claim(self):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM items WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
            if not row:
                return None
            db.execute("UPDATE items SET state='processing' WHERE id=?", (row["id"],))
            return self.item(row["id"], db)

    def mirror(self, item):
        directory = self.root / "notes" / item["id"]
        directory.mkdir(exist_ok=True)
        for raw, name in ((True,"original.md"), (False,"transcript.md")):
            tmp = directory / (name + ".tmp")
            tmp.write_text(markdown(item, raw), encoding="utf-8")
            tmp.replace(directory / name)

    def recover(self):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE items SET state='queued' WHERE state='processing'")
            for row in db.execute("SELECT id FROM items WHERE segments!='[]' AND merged=''"):
                self.mirror(self.item(row["id"], db))

    def save(self, key, revision, title, author, rows, origin):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            item = self.item(key, db)
            if item["revision"] != revision:
                raise Conflict("其他页面已更新原稿，请重新打开后核对。")
            if item["state"] in ("queued", "processing"):
                raise Conflict("媒体正在准备，请稍后再导入原稿。")
            db.execute("""UPDATE items SET segments=?,title=?,author=?,origin=?,revision=revision+1,
                       state='ready',message='' WHERE id=?""", (json.dumps(rows, ensure_ascii=False),
                       title.strip() or item["title"], author.strip(), origin, item["id"]))
            item = self.item(item["id"], db)
            self.mirror(item)
            return item
