from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import json
import logging
import os
import random
import re
import tempfile
import urllib.request
import urllib.parse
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


UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")


def ig_get(url, referer):
    sid = os.environ.get("IG_SESSIONID", "").strip()
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "X-IG-App-ID": "936619743392459",
        "X-Requested-With": "XMLHttpRequest",
        "X-CSRFToken": "csrf",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
        "Cookie": "sessionid=%s; csrftoken=csrf" % sid,
    })
    with urllib.request.urlopen(req, timeout=9) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def walk(node, out):
    """Collect every media dict that has a code and playable video versions."""
    if isinstance(node, dict):
        if node.get("code") and node.get("video_versions"):
            out.append(node)
            return
        for v in node.values():
            walk(v, out)
    elif isinstance(node, list):
        for v in node:
            walk(v, out)


def item_from(m):
    vv = sorted(m.get("video_versions") or [], key=lambda v: (v.get("width") or 0) * (v.get("height") or 0))
    if not vv or not vv[-1].get("url"):
        return None
    cap = ((m.get("caption") or {}).get("text") or "").strip().split("\n")[0][:140]
    user = (m.get("user") or {}).get("username") or "Instagram"
    cands = ((m.get("image_versions2") or {}).get("candidates") or [])
    dur = int(m.get("video_duration") or 0)
    if dur > 120:
        return None
    if BAD.search(cap):
        return None
    return {
        "id": m["code"], "url": vv[-1]["url"], "title": cap, "author": user,
        "thumb": cands[0].get("url") if cands else "", "duration": dur, "audio": bool(m.get("has_audio", True)),
    }


def collect(data):
    found = []
    walk(data, found)
    items = []
    for m in found:
        it = item_from(m)
        if it:
            items.append(it)
    return items


def list_tag(tag, cf):
    q = urllib.parse.quote(tag)
    ref = "https://www.instagram.com/explore/tags/%s/" % tag
    urls = [
        ("web_info", "https://www.instagram.com/api/v1/tags/web_info/?tag_name=%s" % q),
        ("logged_out", "https://www.instagram.com/api/v1/tags/logged_out_web_info/?tag_name=%s" % q),
        ("serp", "https://www.instagram.com/api/v1/fbsearch/web/top_serp/?enable_metadata=true&query=%s&search_surface=web_top_search" % q),
        ("serp#", "https://www.instagram.com/api/v1/fbsearch/web/top_serp/?enable_metadata=true&query=%%23%s&search_surface=web_top_search" % q),
    ]
    errs = []
    for name, url in urls:
        try:
            items = collect(ig_get(url, ref))
            if items:
                return items
            errs.append("%s: empty" % name)
        except Exception as e:
            errs.append("%s: %s" % (name, str(e)[:60]))
    raise RuntimeError(tag + " -> " + "; ".join(errs))


def explore():
    return collect(ig_get("https://www.instagram.com/api/v1/discover/web/explore_grid/", "https://www.instagram.com/explore/"))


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
        if (params.get("diag") or [""])[0]:
            sid = os.environ.get("IG_SESSIONID", "").strip()
            out = {"has_sid": bool(sid)}
            tests = {
                "home": "https://www.instagram.com/",
                "me": "https://www.instagram.com/api/v1/accounts/current_user/?edit=true",
                "explore": "https://www.instagram.com/api/v1/discover/web/explore_grid/",
                "tag_page": "https://www.instagram.com/explore/tags/banglasong/",
            }
            for k, u in tests.items():
                try:
                    req = urllib.request.Request(u, headers={
                        "User-Agent": UA, "X-IG-App-ID": "936619743392459",
                        "Cookie": "sessionid=%s; csrftoken=csrf" % sid})
                    with urllib.request.urlopen(req, timeout=9) as r:
                        out[k] = "%s %s" % (r.status, r.read(120).decode("utf-8", "replace").replace("\n", " "))
                except Exception as e:
                    body = ""
                    try:
                        body = e.read(120).decode("utf-8", "replace").replace("\n", " ")
                    except Exception:
                        pass
                    out[k] = "ERR %s %s" % (str(e)[:60], body)
            json_response(self, 200, out)
            return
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
            got, errs = [], []
            for tag in rnd.sample(TAGS, 2):
                try:
                    got += list_tag(tag, cf)
                except Exception as e:
                    LOG.warning("tag %s failed", tag, exc_info=True)
                    errs.append("%s: %s" % (tag, str(e)[:120]))
            if len(got) < 6:
                try:
                    got += explore()
                except Exception as e:
                    errs.append("explore: %s" % str(e)[:80])
            seen, items = set(), []
            for it in got:
                if it["id"] not in seen:
                    seen.add(it["id"])
                    items.append(it)
            rnd.shuffle(items)
            json_response(self, 200, {"items": items[:40], "errors": errs[:4]})
        finally:
            try:
                os.unlink(cf)
            except OSError:
                pass
