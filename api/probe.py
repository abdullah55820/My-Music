from http.server import BaseHTTPRequestHandler
import json
import urllib.request
import yt_dlp

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


def flat(url, n=8):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
            "playlistend": n, "socket_timeout": 8}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    es = [e for e in (info or {}).get("entries") or [] if isinstance(e, dict)]
    return "%d items; first: %s" % (len(es), (es[0].get("url") or es[0].get("id")) if es else "-")


def http(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=9) as r:
        return "%s %s" % (r.status, r.read(140).decode("utf-8", "replace").replace("\n", " "))


TESTS = {
    "tiktok_tag": lambda: flat("https://www.tiktok.com/tag/banglasong"),
    "tiktok_tag2": lambda: flat("https://www.tiktok.com/tag/hindisong"),
    "tiktok_user": lambda: flat("https://www.tiktok.com/@tseries.official"),
    "dailymotion_api": lambda: http("https://api.dailymotion.com/videos?search=bangla+song&limit=3&fields=id,title,duration"),
    "facebook_reel_tag": lambda: flat("https://www.facebook.com/hashtag/banglasong"),
    "likee": lambda: http("https://likee.video/"),
    "snap_spotlight": lambda: http("https://www.snapchat.com/spotlight"),
}


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        out = {}
        for k, f in TESTS.items():
            try:
                out[k] = f()
            except Exception as e:
                out[k] = "ERR " + str(e)[:140]
        body = json.dumps(out, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
