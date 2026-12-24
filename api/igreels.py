from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import json
import logging
import os
import random
import re
import tempfile
import yt_dlp

LOG = logging.getLogger("soundflow-igreels")

# Instagram hashtag pages: Indian / Bangla / Kerala song reels
TAGS = [
    "banglasong", "banglagaan", "bengalisong", "banglareels", "banglastatus", "bdsong",
    "bangladeshisong", "bollywoodsong", "hindisong", "hindisongs", "bollywoodreels",
    "punjabisong", "keralareels", "malayalamsong", "keralasong", "tamilsong", "songreels",
    "songstatus", "romanticsong", "lovesong", "indiansong", "arijitsingh",
]
BAD = re.compile(r"comedy|funny|prank|news|vlog|meme|recipe|tutorial|কমেডি", re.I)
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,20}$")


def json_response(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store, max-age=0")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def cookie_file():
    sid = os.environ.get("IG_SESSIONID", "").strip()
    if not sid:
        return None
    f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
    f.write("# Netscape HTTP Cookie File\n")
    f.write(".instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\t%s\n" % sid)
    f.close()
    return f.name


def base_opts(cf):
    o = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 8}
    if cf:
        o["cookiefile"] = cf
    return o


def list_tag(tag, cf):
    opts = base_opts(cf)
    opts.update({"extract_flat": "in_playlist", "playlistend": 30})
    out = []
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info("https://www.instagram.com/explore/tags/%s/" % tag, download=False)
    for e in (info or {}).get("entries") or []:
        if not isinstance(e, dict):
            continue
        url = str(e.get("url") or e.get("webpage_url") or "")
        m = re.search(r"instagram\.com/(?:[^/]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", url)
        code = m.group(1) if m else str(e.get("id") or "")
        if CODE_RE.match(code):
            out.append(code)
    return out


def media(code, cf):
    opts = base_opts(cf)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info("https://www.instagram.com/reel/%s/" % code, download=False)
    fm = [f for f in (info.get("formats") or []) if f.get("url") and f.get("vcodec") not in (None, "none") and f.get("ext") == "mp4"]
    if not fm:
        fm = [f for f in (info.get("formats") or []) if f.get("url")]
    if not fm:
        return None
    # best format that has audio when possible, otherwise the best video
    withaudio = [f for f in fm if f.get("acodec") not in (None, "none")]
    pick = sorted(withaudio or fm, key=lambda f: (f.get("height") or 0))[-1]
    title = str(info.get("title") or info.get("description") or "").strip().split("\n")[0][:140]
    return {
        "id": code,
        "url": pick["url"],
        "title": title,
        "author": str(info.get("uploader") or info.get("channel") or "Instagram"),
        "thumb": info.get("thumbnail") or "",
        "duration": int(info.get("duration") or 0),
        "audio": bool(withaudio),
    }


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.end_headers()

    def do_GET(self):
        params = parse_qs(urlparse(self.path).query)
        cf = cookie_file()
        if not cf:
            json_response(self, 200, {"error": "IG_SESSIONID is not set"})
            return
        try:
            code = (params.get("id") or [""])[0].strip()
            if code:
                if not CODE_RE.match(code):
                    json_response(self, 400, {"error": "bad id"})
                    return
                m = media(code, cf)
                json_response(self, 200, m or {"error": "no media"})
                return
            try:
                seed = int((params.get("n") or ["0"])[0])
            except ValueError:
                seed = 0
            rnd = random.Random(seed)
            codes, errs = [], []
            for tag in rnd.sample(TAGS, 3):
                try:
                    codes += list_tag(tag, cf)
                except Exception as e:
                    LOG.warning("tag %s failed", tag, exc_info=True)
                    errs.append(str(e)[:160])
            seen, items = set(), []
            for c in codes:
                if c not in seen:
                    seen.add(c)
                    items.append(c)
            rnd.shuffle(items)
            json_response(self, 200, {"ids": items[:40], "errors": errs[:3]})
        finally:
            try:
                os.unlink(cf)
            except OSError:
                pass
