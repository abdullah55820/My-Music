from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import json
import logging
import random
import re
from concurrent.futures import ThreadPoolExecutor
import yt_dlp

LOG = logging.getLogger("soundflow-shorts")

# YouTube hashtag pages, "Shorts" tab: real YouTube Shorts only (not normal videos)
# Bangladeshi / Bangla songs and Indian songs (Hindi, Punjabi, Bangla, ...) are mixed equally
TAGS_BD = [
    "banglasong", "banglagaan", "bengalisong", "bangladeshisong", "bdsong", "banglanewsong",
    "banglasadsong", "banglalovesong", "banglastatus", "bengalistatus", "arfinrumey",
    "imranmahmud", "minarrahman", "habibwahid", "tahsan", "jisanrahmani", "bangladeshisongs",
]
TAGS_IN = [
    "hindisong", "bollywoodsong", "punjabisong", "arijitsingh", "romanticsong", "sadsong",
    "lofisong", "songstatus", "hindistatus", "atifaslam", "jubinnautiyal", "shreyaghoshal",
    "arrahman", "kksongs", "tamilsong", "southsong", "bhojpurisong", "indiansong",
]
BAD = re.compile(
    r"comedy|funny|prank|news|vlog|dialogue|shayari|speech|waz|natok|movie scene|gaming|"
    r"free ?fire|pubg|recipe|tutorial|how to|reaction|challenge|roast|meme|podcast|interview|কমেডি",
    re.I,
)
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def json_response(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store, max-age=0")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def fetch_tag(tag):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "playlistend": 40,
        "socket_timeout": 8,
        "extractor_args": {"youtubetab": {"skip": ["authcheck"]}},
    }
    out = []
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info("https://www.youtube.com/hashtag/%s/shorts" % tag, download=False)
        for e in (info or {}).get("entries") or []:
            if not isinstance(e, dict):
                continue
            vid = str(e.get("id") or "").strip()
            if not ID_RE.match(vid):
                continue
            title = str(e.get("title") or "").strip()
            author = str(e.get("channel") or e.get("uploader") or "YouTube").strip()
            if not title or BAD.search(title + " " + author):
                continue
            out.append({
                "videoId": vid, "title": title, "author": author,
                "lengthSeconds": int(e.get("duration") or 0), "short": 1,
            })
    except Exception:
        LOG.warning("Shorts tag failed: %s", tag, exc_info=True)
    return out


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.end_headers()

    def do_GET(self):
        params = parse_qs(urlparse(self.path).query)
        try:
            seed = int((params.get("n") or ["0"])[0])
        except ValueError:
            seed = 0
        rnd = random.Random(seed)
        tags = rnd.sample(TAGS_BD, 2) + rnd.sample(TAGS_IN, 2)
        with ThreadPoolExecutor(max_workers=4) as ex:
            lists = list(ex.map(fetch_tag, tags))
        seen, items = set(), []
        for lst in lists:
            for v in lst:
                if v["videoId"] not in seen:
                    seen.add(v["videoId"])
                    items.append(v)
        rnd.shuffle(items)
        json_response(self, 200, {"items": items[:48]})
