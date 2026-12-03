import json
import re


def seconds(value):
    m = re.fullmatch(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{3})", value)
    if not m or int(m[3]) >= 60 or (m[1] and int(m[2]) >= 60):
        raise ValueError("字幕时间格式有误。")
    return int(m[1] or 0)*3600 + int(m[2])*60 + int(m[3]) + int(m[4])/1000


def parse_text(value):
    value = value.replace("\r\n", "\n").strip("\ufeff \n\r\t")
    rows = []
    if "-->" in value or value.startswith("WEBVTT"):
        for block in re.split(r"\n\s*\n", value):
            lines = block.splitlines()
            if not lines or lines[0].startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
                continue
            if len(lines) > 1 and "-->" not in lines[0]:
                lines = lines[1:]
            match = re.fullmatch(r"(\S+)\s+-->\s+(\S+)(?:\s+.*)?", lines[0])
            if not match or len(lines) < 2:
                raise ValueError("字幕块缺少时间戳或正文。")
            start, end = map(seconds, match.groups())
            if end <= start or (rows and start < rows[-1]["start"]):
                raise ValueError("字幕时间顺序有误。")
            rows.append({"start": start, "end": end, "raw": "\n".join(lines[1:]).strip()})
    else:
        rows = [{"start": None, "end": None, "raw": s.strip()} for s in value.splitlines() if s.strip()]
    if not rows or len(rows) > 12000:
        raise ValueError("原稿需包含 1 至 12000 段。")
    return [row | {"text": row["raw"], "flag": False} for row in rows]


def markdown(item, raw=False):
    fields = {k: item[k] for k in ("title", "author", "published", "id", "origin")}
    fields.update(source=item["url"], version="原稿" if raw else "校对稿")
    lines = ["---", *(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k,v in fields.items()),
             "---", "", "# " + item["title"], ""]
    for row in item["segments"]:
        prefix = ""
        if row["start"] is not None:
            s = int(row["start"])
            prefix = f"[{s//60:02}:{s%60:02}] "
        flag = "【待核对】" if row["flag"] and not raw else ""
        lines.extend([prefix + flag + row["raw" if raw else "text"], ""])
    return "\n".join(lines)
