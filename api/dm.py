from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
import json
import random
import urllib.request
from concurrent.futures import ThreadPoolExecutor

QUERIES = [
    "bangla song", "bangla gaan", "bangla sad song", "bangla romantic song", "bangladeshi song",
    "hindi song", "bollywood song", "hindi romantic song", "hindi sad song", "arijit singh song",
    "punjabi song", "song status", "lofi song", "bengali song status", "bollywood status",
]
FIELDS = "id,title,duration,owner.screenname,thumbnail_480_url,aspect_ratio,allow_embed"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


def one(q):
    url = ("https://api.dailymotion.com/videos?search=%s&limit=40&shorter_than=2&no_live=1&fields=%s"
           % (quote(q), FIELDS))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read().decode("utf-8", "replace")).get("list") or []
    except Exception:
        return []


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        params = parse_qs(urlparse(self.path).query)
        try:
            seed = int((params.get("n") or ["0"])[0])
        except ValueError:
            seed = 0
        rnd = random.Random(seed)
        qs = rnd.sample(QUERIES, 3)
        with ThreadPoolExecutor(max_workers=3) as ex:
            lists = list(ex.map(one, qs))
        seen, items = set(), []
        for lst in lists:
            for v in lst:
                vid = str(v.get("id") or "")
                dur = int(v.get("duration") or 0)
                if not vid or vid in seen or dur < 5 or dur > 95 or v.get("allow_embed") is False:
                    continue
                seen.add(vid)
                items.append({
                    "videoId": "dm_" + vid, "dm": 1,
                    "title": str(v.get("title") or "").strip(),
                    "author": str(v.get("owner.screenname") or "Dailymotion"),
                    "lengthSeconds": dur,
                    "thumb": v.get("thumbnail_480_url") or "",
                    "vertical": bool((v.get("aspect_ratio") or 2) < 1),
                })
        rnd.shuffle(items)
        items.sort(key=lambda x: not x["vertical"])
        body = json.dumps({"items": items[:40]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
