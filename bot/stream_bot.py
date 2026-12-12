#!/usr/bin/env python3
"""Ridge Scout stream bot: reads the ND VEX YouTube live stream overlay (QUAL number,
teams, alliance scores, clock) every few seconds with OCR and saves it to Supabase row
stream:<event>. Public broadcast data only. Runs in GitHub Actions."""
import json, os, re, subprocess, sys, time, urllib.request, datetime
from PIL import Image, ImageOps

VIDEO = os.environ.get("VIDEO", "https://www.youtube.com/watch?v=RV2-J4NPHww")
EVENT = os.environ.get("EVENT", "frosty-gears-2026")
MINUTES = float(os.environ.get("MINUTES", "330"))
SB_URL = "https://mtcfiumybawwwcioawyv.supabase.co"
SB_KEY = os.environ.get("SB_KEY", "")
EVERY = float(os.environ.get("EVERY", "6"))
TEAM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

def log(*a): print(datetime.datetime.utcnow().strftime("%H:%M:%S"), *a, flush=True)

def hls_url():
    out = subprocess.run(["yt-dlp", "-g", "-f", "best[height<=720]/best", VIDEO], capture_output=True, text=True, timeout=90)
    u = out.stdout.strip().splitlines()
    if not u: raise RuntimeError("yt-dlp: " + out.stderr[-400:])
    return u[0]

def grab(url, path="/tmp/f.jpg"):
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-live_start_index", "-1", "-i", url,
                        "-frames:v", "1", "-vf", "scale=1280:720", path], capture_output=True, text=True, timeout=40)
    if r.returncode or not os.path.exists(path): raise RuntimeError("ffmpeg: " + r.stderr[-300:])
    return path

def ocr(im, box, wl, psm=7):
    c = im.crop(box); c = c.resize((c.width * 3, c.height * 3)); c = ImageOps.invert(c)
    c.save("/tmp/c.png")
    return subprocess.run(["tesseract", "/tmp/c.png", "-", "--psm", str(psm), "-c", "tessedit_char_whitelist=" + wl],
                          capture_output=True, text=True).stdout.strip()

def read(path):
    im = Image.open(path).convert("L")
    q = re.search(r"QUAL\s*(\d+)", ocr(im, (0, 0, 200, 40), "QUAL0123456789 "))
    if not q: return None
    def team(b):
        t = ocr(im, b, TEAM); return t if re.fullmatch(r"\d{2,5}[A-Z]", t) else ""
    def num(b):
        t = ocr(im, b, "0123456789"); return int(t) if re.fullmatch(r"\d{1,3}", t) else None
    clk = ocr(im, (1110, 635, 1270, 695), "0123456789:")
    ph = ocr(im, (1110, 695, 1270, 715), "ABCDEFGHIJKLMNOPQRSTUVWXYZ ")
    return {"q": "Q" + q.group(1),
            "red": [x for x in (team((1100, 245, 1250, 280)), team((1100, 290, 1250, 325))) if x],
            "blue": [x for x in (team((1100, 455, 1250, 490)), team((1100, 497, 1250, 532))) if x],
            "rs": num((1185, 340, 1280, 405)), "bs": num((1185, 545, 1280, 615)),
            "clock": clk if re.fullmatch(r"\d:\d\d", clk) else "",
            "phase": "auton" if "AUTO" in ph else ("driver" if "DRIVER" in ph else "")}

def secs(c):
    m = re.fullmatch(r"(\d):(\d\d)", c or ""); return int(m.group(1)) * 60 + int(m.group(2)) if m else None

TOKEN = {"t": None, "exp": 0}
def token():
    if TOKEN["t"] and time.time() < TOKEN["exp"] - 120: return TOKEN["t"]
    req = urllib.request.Request(SB_URL + "/auth/v1/signup", data=b"{}", method="POST",
                                 headers={"apikey": SB_KEY, "Content-Type": "application/json"})
    d = json.load(urllib.request.urlopen(req, timeout=20))
    TOKEN["t"] = d["access_token"]; TOKEN["exp"] = time.time() + int(d.get("expires_in", 3600))
    return TOKEN["t"]

def push(data):
    body = json.dumps({"team": "stream:" + EVENT, "data": data,
                       "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}).encode()
    req = urllib.request.Request(SB_URL + "/rest/v1/scout?on_conflict=team", data=body, method="POST", headers={
        "apikey": SB_KEY, "Authorization": "Bearer " + token(), "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal"})
    urllib.request.urlopen(req, timeout=20).read()

def main():
    end = time.time() + MINUTES * 60
    results, now, url, url_at, fails, last_push = {}, None, None, 0, 0, 0
    while time.time() < end:
        t0 = time.time()
        try:
            if not url or time.time() - url_at > 1800: url, url_at = hls_url(), time.time(); log("hls ok")
            s = read(grab(url))
            fails = 0
        except Exception as e:
            fails += 1; log("err", str(e)[:200]); url = None if fails % 3 == 0 else url
            if fails > 40: log("too many failures, stopping"); break
            time.sleep(15); continue
        if s:
            r = results.setdefault(s["q"], {"red": [], "blue": [], "rs": None, "bs": None, "final": False})
            if len(s["red"]) == 2: r["red"] = s["red"]
            if len(s["blue"]) == 2: r["blue"] = s["blue"]
            sc = secs(s["clock"])
            if s["phase"] == "driver" and s["rs"] is not None and s["bs"] is not None and not r["final"]:
                r["rs"], r["bs"], r["clock"] = s["rs"], s["bs"], s["clock"]
                if sc == 0: r["final"] = True
            # a later qual on screen closes earlier ones that reached the last 20 s
            n = int(s["q"][1:])
            for k, v in results.items():
                if int(k[1:]) < n and not v["final"] and v["rs"] is not None and (secs(v.get("clock")) or 99) <= 20:
                    v["final"] = True; v["approx"] = True
            now = dict(s, at=datetime.datetime.now(datetime.timezone.utc).isoformat())
            log(s["q"], s["phase"], s["clock"], s["rs"], s["bs"], s["red"], s["blue"])
        if time.time() - last_push > 10 and now:
            try:
                push({"updated": datetime.datetime.now(datetime.timezone.utc).isoformat(), "now": now, "results": results})
                last_push = time.time()
            except Exception as e:
                log("push err", str(e)[:200])
        time.sleep(max(0, EVERY - (time.time() - t0)))

if __name__ == "__main__":
    main()
