#!/usr/bin/env python3
"""Daily Quran reel: AlQuran Cloud text + recitation -> ASS captions -> ffmpeg -> Gemini metadata.

Hard rule: every Arabic character on screen and in the description comes from AlQuran Cloud,
verbatim. Gemini only writes the title / one framing line / tags, and its output is checked so it
cannot introduce or paraphrase Quranic text. If the API fails, the run fails. There is no fallback
text.
"""
import json, os, pathlib, random, re, subprocess, sys, time, unicodedata, urllib.parse, urllib.request, urllib.error

from PIL import Image, ImageFont

OUT = pathlib.Path("out"); OUT.mkdir(exist_ok=True)
WORK = OUT / "work"; WORK.mkdir(exist_ok=True)
HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "state.json"
FONTS = HERE / "fonts"
VOICE_EDITION = "ar.alafasy"          # Mishary Rashid Alafasy
TEXT_EDITION = "quran-uthmani"        # Uthmani script, from AlQuran Cloud
TRANSLATION_EDITION = "en.sahih"      # Sahih International
AUDIO_BITRATES = (128, 64, 32)
# Primary: the AlQuran Cloud audio CDN. It answers 403 to GitHub's runner IPs, so the same reciter is
# also fetched from the everyayah mirror (path = surah 3 digits + ayah 3 digits). Same recitation,
# same reciter; only the host differs.
GOOD_AUDIO_SOURCE = {"name": None}


def audio_urls(surah_no, ayah):
    g, a = ayah["number"], ayah["numberInSurah"]
    urls = [("cdn-%dk" % br, f"https://cdn.islamic.network/quran/audio/{br}/{VOICE_EDITION}/{g}.mp3")
            for br in AUDIO_BITRATES]
    urls.append(("everyayah-128k", f"https://everyayah.com/data/Alafasy_128kbps/{surah_no:03d}{a:03d}.mp3"))
    urls.append(("everyayah-64k", f"https://everyayah.com/data/Alafasy_64kbps/{surah_no:03d}{a:03d}.mp3"))
    good = GOOD_AUDIO_SOURCE["name"]
    if good:
        urls.sort(key=lambda u: 0 if u[0] == good else 1)
    return urls

LEAD = 0.3            # silence before the first ayah: no intro, the verse is the hook
GAP = 0.35            # silence between ayahs
TAIL = 0.9            # silence after the last ayah
SEG_MIN, SEG_MAX = 12.0, 60.0      # a whole short surah, or a contiguous slice of a long one
SEG_TARGET = 45.0

# Order the reels are published in: the well-known short surahs first, then the rest of juz 30.
ORDER = [1, 112, 113, 114, 108, 110, 103, 105, 106, 107, 109, 111, 97, 95, 94, 99, 102, 104,
         101, 100, 93, 92, 91, 90, 89, 88, 87, 86, 85, 84, 83, 82, 81, 80, 79, 78]
ORDER += [n for n in range(77, 1, -1)]

# Filled at run time from api.alquran.cloud ayah/1 (the basmala is ayah 1:1). Never typed by hand:
# a hand-typed copy differs in Unicode normalisation and silently fails to match.
BISMILLAH = ""
TITLE_SUFFIXES = ["تلاوة هادئة", "سكينة للقلب", "تلاوة خاشعة", "راحة نفسية", "ابدأ يومك بالقرآن",
                  "تأمل وسكينة", "تلاوة قصيرة"]

# Uthmani-only combining marks: a model writing normal Arabic will not emit these.
UTHMANI_ONLY = set("\u06e1\u06e2\u06e5\u06e6\u06ed\u0670\u0653\u0654\u0655\u08f0\u08f1\u08f2")
PROMISE_BAN = ["للرزق", "للشفاء", "يشفي", "يجلب", "مغفرة", "يغفر لك", "يحقق", "استغفار سريع",
               "أموال", "زواج", "علاج"]


# ---------------------------------------------------------------- http
def http(url, data=None, headers=None, timeout=120):
    h = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0 Safari/537.36", "Accept": "application/json,*/*"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def api(path, tries=3):
    url = "https://api.alquran.cloud/v1/" + path
    last = None
    for i in range(tries):
        try:
            d = json.loads(http(url))
            if d.get("code") != 200:
                raise RuntimeError(f"API status {d.get('code')} for {path}")
            return d["data"]
        except Exception as e:            # noqa: BLE001 - retried, then raised
            last = e
            print(f"[alquran] attempt {i + 1} failed for {path}: {e}", file=sys.stderr)
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"AlQuran Cloud unreachable for {path}: {last}") from last


# ---------------------------------------------------------------- text
def base_letters(s):
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn" and ch != "\ufeff")


def strip_bismillah(text):
    """Ayah 1 of most surahs carries the basmala in its text, but the per-ayah audio does not
    recite it. Drop that prefix from the caption so text and voice stay aligned.

    Comparison ignores combining marks (the API and any copy differ in Unicode normalisation);
    the returned text is the API's own characters, only cut, never rewritten.
    """
    t = text.lstrip("\ufeff").strip()
    if not BISMILLAH:
        return t
    nb = len(base_letters(BISMILLAH))
    if not base_letters(t).startswith(base_letters(BISMILLAH)):
        return t
    i, seen = 0, 0
    while i < len(t) and seen < nb:
        if unicodedata.category(t[i]) != "Mn":
            seen += 1
        i += 1
    while i < len(t) and unicodedata.category(t[i]) == "Mn":
        i += 1
    return t[i:].strip()


def ar_digits(n):
    return str(n).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))


def duration(p):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", str(p)]).decode().strip()
    return float(out)


# ---------------------------------------------------------------- content plan
def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"order_index": 0, "ayah_cursor": 1, "published": []}


def used_starts(state):
    """(surah, first ayah) pairs already uploaded. One entry per posted video."""
    return {(e["surah"], int(e.get("first_ayah", 1))) for e in (state.get("published") or [])}


def used_ranges(state):
    return {(e["surah"], int(e.get("first_ayah", 1)), int(e.get("last_ayah", 0)))
            for e in (state.get("published") or [])}


def plan_candidates(state, force_surah=None):
    """Every surah we could make today, in rotation order. Nothing here repeats a posted video:
    a surah continues from its cursor, and a surah that has been posted from its first ayah is
    skipped entirely."""
    if force_surah:
        yield int(force_surah), 1, None           # None -> decide by duration
        return
    n = len(ORDER)
    start = state.get("order_index", 0) % n
    cursor = int(state.get("ayah_cursor", 1))
    for k in range(n):
        yield ORDER[(start + k) % n], (cursor if k == 0 else 1), None


def advance(state, surah, first_ayah, last_ayah, total_ayahs, title=None):
    state["published"] = (state.get("published") or [])[-400:] + [
        {"surah": surah, "first_ayah": first_ayah, "last_ayah": last_ayah,
         "title": title, "on": time.strftime("%Y-%m-%d")}]
    if last_ayah >= total_ayahs:
        state["order_index"] = (state.get("order_index", 0) + 1) % len(ORDER)
        state["ayah_cursor"] = 1
    else:
        state["ayah_cursor"] = last_ayah + 1
    return state


def fetch_surah(number):
    ar = api(f"surah/{number}/{TEXT_EDITION}")
    en = api(f"surah/{number}/{TRANSLATION_EDITION}")
    if not ar.get("ayahs") or not en.get("ayahs"):
        raise RuntimeError(f"surah {number}: empty payload")
    if len(ar["ayahs"]) != len(en["ayahs"]) or len(ar["ayahs"]) != ar["numberOfAyahs"]:
        raise RuntimeError(f"surah {number}: ayah count mismatch "
                           f"{len(ar['ayahs'])}/{len(en['ayahs'])}/{ar['numberOfAyahs']}")
    for a in ar["ayahs"]:
        if not a.get("text", "").strip():
            raise RuntimeError(f"surah {number} ayah {a.get('numberInSurah')}: empty text")
    return ar, en


def download_ayah_audio(surah_no, ayah):
    last = None
    for name, url in audio_urls(surah_no, ayah):
        p = WORK / f"ayah-{ayah['number']}-{name}.mp3"
        try:
            p.write_bytes(http(url, timeout=180))
            if p.stat().st_size < 2000:
                raise RuntimeError("audio too small")
            GOOD_AUDIO_SOURCE["name"] = name
            return p, duration(p)
        except Exception as e:            # noqa: BLE001
            last = e
            print(f"[audio] {name} failed for ayah {ayah['number']}: {e}", file=sys.stderr)
    raise RuntimeError(f"recitation audio unavailable for ayah {ayah['number']}: {last}") from last


def choose_segment(ar, first, last=None):
    """Whole surah when it is short enough, otherwise a contiguous slice that lands in range."""
    ayahs = ar["ayahs"]
    picked, total = [], 0.0
    for a in ayahs:
        if a["numberInSurah"] < first:
            continue
        p, d = download_ayah_audio(ar["number"], a)
        picked.append((a, p, d))
        total += d + GAP
        if last and a["numberInSurah"] >= last:
            break
        if not last:
            if total >= SEG_TARGET:
                break
            if total >= SEG_MAX:
                break
    if not picked:
        raise RuntimeError(f"no ayahs selected from surah {ar['number']}")
    return picked, total


# ---------------------------------------------------------------- captions
def ts(t):
    h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


FONT_FILE = FONTS / "Amiri-Regular.ttf"
TARGET_W = 900         # 83% of the 1080 px frame: where a verse line should land
MIN_W = 780            # 72%: below this the verse stops being the thing the eye lands on
MAX_SIZE, MIN_SIZE = 560, 74
SIZE_FLOOR = 300       # below this a verse stops being readable on a phone: wrap it instead
POS_Y = 960            # where the middle of a verse block is pinned; libass cannot drift it
FITTED = {}            # ayah number -> (size, line count), for the report and the verify pass
POS_X = 540


def _probe(text, size):
    """Render one frame of this exact text on black and measure the ink.

    libass is the only authority on where text lands and how wide it draws, so every fit decision
    below comes from a real render, never from font metrics."""
    ass = WORK / "probe.ass"
    ass.write_text("\n".join([
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "WrapStyle: 2", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,"
        "Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,"
        "MarginL,MarginR,MarginV,Encoding",
        f"Style: P,Amiri,{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
        "1,8,5,5,64,64,0,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
        f"Dialogue: 0,0:00:00.00,0:00:02.00,P,,0,0,0,,{{\\an5\\pos(540,{POS_Y})}}{text}"]), encoding="utf-8")
    png = WORK / "probe.png"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=1080x1920", "-frames:v", "1", "-vf",
                    f"subtitles={ass}:fontsdir={FONTS}", str(png)], check=True)
    from PIL import Image
    im = Image.open(png).convert("L").point(lambda v: 255 if v > 60 else 0)
    bb = im.getbbox()
    if not bb:
        return 0, 0, 960
    return bb[2] - bb[0], bb[3] - bb[1], (bb[1] + bb[3]) / 2


def _widest_size(text, target=TARGET_W):
    lo, hi, best = MIN_SIZE, MAX_SIZE, MIN_SIZE
    while lo <= hi:
        mid = (lo + hi) // 2
        if _probe(text, mid)[0] <= target:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return best


def _split_two(text):
    words = text.split()
    if len(words) < 2:
        return [text]
    best, bestdiff = None, None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        diff = abs(_probe(a, 100)[0] - _probe(b, 100)[0])
        if bestdiff is None or diff < bestdiff:
            best, bestdiff = [a, b], diff
    return best or [text]


def _split_k(text, k):
    """Split into k lines whose widest line is as narrow as possible (balanced by letter count,
    which tracks rendered width closely once diacritics are ignored)."""
    words = text.split()
    if k <= 1 or len(words) < k:
        return [text]
    n = len(words)
    w = [max(1, len(base_letters(x))) for x in words]
    pref = [0]
    for v in w:
        pref.append(pref[-1] + v)
    INF = float("inf")
    dp = [[INF] * (k + 1) for _ in range(n + 1)]
    cut = [[0] * (k + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    for j in range(1, k + 1):
        for i in range(1, n + 1):
            for p in range(j - 1, i):
                v = max(dp[p][j - 1], pref[i] - pref[p])
                if v < dp[i][j]:
                    dp[i][j], cut[i][j] = v, p
    out, i, j = [], n, k
    while j > 0:
        p = cut[i][j]
        out.append(" ".join(words[p:i]))
        i, j = p, j - 1
    return list(reversed(out))


def fit_verse(text):
    """Fit by measuring: one line if a line can reach the target width, otherwise two, then three.
    Returns (size, lines). Placement is pinned separately, by measurement, in build_ass."""
    plans = [[text]]
    for k in (2, 3):
        part = _split_k(text, k)
        if len(part) == k:
            plans.append(part)
    target = TARGET_W / CHAIN_SCALE if CHAIN_SCALE else TARGET_W
    cands = []
    for lines in plans:
        body = "\\N".join(lines)
        size = _widest_size(body, target)
        if size >= MIN_SIZE:
            cands.append((size, lines))
    if not cands:
        return MIN_SIZE, [text]
    # Fewest lines that still reach a readable size. A long ayah wraps instead of shrinking to a
    # size nobody can read on a phone; the width target then applies to its longest line.
    for size, lines in cands:
        if size >= SIZE_FLOOR:
            return size, lines
    return max(cands, key=lambda c: c[0])


def build_ass(ar, picked, offsets, total, path):
    surah_ar = ar["name"]
    first = picked[0][0]["numberInSurah"]; last = picked[-1][0]["numberInSurah"]
    rng = ar_digits(first) if first == last else f"{ar_digits(first)}–{ar_digits(last)}"
    head = f"{surah_ar}  ·  {rng}"
    lines = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
             "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
             "[V4+ Styles]",
             "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
             "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
             "Alignment,MarginL,MarginR,MarginV,Encoding",
             "Style: Head,Amiri,170,&H00F2E6C2,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,6,4,8,60,60,150,1",
             "Style: Ayah,Amiri,146,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,8,5,5,64,64,0,1",
             "Style: Foot,Amiri,120,&H00EAEAEA,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,5,3,2,60,60,110,1", "",
             "[Events]",
             "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]
    lines.append(f"Dialogue: 1,{ts(0)},{ts(total)},Head,,0,0,0,,"
                 f"{{\\an8\\pos({POS_X},110)}}{head}")
    lines.append(f"Dialogue: 1,{ts(0)},{ts(total)},Foot,,0,0,0,,"
                 f"{{\\an2\\pos({POS_X},1810)}}تلاوة: مشاري راشد العفاسي")
    sizes = []
    for (a, _p, d), off in zip(picked, offsets):
        size, wrapped = fit_verse(a["_display"])
        sizes.append(size)
        FITTED[a["numberInSurah"]] = (size, len(wrapped))
        body = "\\N".join(wrapped)
        w, _h, cy = _probe(body, size)
        y = POS_Y + (POS_Y - cy)          # shift the block so the ink, not the line box, is centred
        print(f"[fit] ayah {a['numberInSurah']}: size {size}, {len(wrapped)} line(s), "
              f"ink {w}px = {100 * w / 1080:.0f}% of width, centre y {cy:.0f}->{POS_Y}")
        style = "Ayah" if size == 146 else f"Ayah{size}"
        lines.append(f"Dialogue: 0,{ts(max(0.0, off - 0.30))},{ts(off + d + 0.15)},{style},,0,0,"
                     f"0,,{{\\an5\\pos({POS_X},{y:.0f})\\fad(220,220)}}{body}")
    styles = [l for l in lines if l.startswith("Style: Ayah,")]
    for size in sorted(set(sizes)):
        if size == 146:
            continue
        st = styles[0].replace("Style: Ayah,Amiri,146", f"Style: Ayah{size},Amiri,{size}")
        lines.insert(lines.index(styles[0]) + 1, st)
    pathlib.Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- media
BG_QUERIES = ["night sky stars", "clouds sunset", "desert dunes", "ocean waves", "forest mist",
              "mountains dawn", "rain window", "moon clouds", "prayer beads", "mosque silhouette",
              "candle light", "slow water"]


def pixabay_clip(query, used_ids):
    key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not key:
        print("[bg] PIXABAY_API_KEY missing; procedural background", file=sys.stderr)
        return None
    q = urllib.parse.urlencode({"key": key, "q": query, "per_page": 30, "safesearch": "true",
                                "orientation": "vertical"})
    try:
        hits = json.loads(http("https://pixabay.com/api/videos/?" + q)).get("hits", [])
    except Exception as e:                # noqa: BLE001
        print(f"[bg] pixabay error for {query}: {e}", file=sys.stderr)
        return None
    random.shuffle(hits)
    for h in hits:
        if h.get("id") in used_ids or h.get("duration", 0) < 5:
            continue
        v = h.get("videos", {}).get("large") or h.get("videos", {}).get("medium")
        if v and v.get("url"):
            used_ids.add(h["id"])
            return v["url"]
    return None


def background(total, out):
    used = set()
    qs = BG_QUERIES[:]
    random.shuffle(qs)
    for q in qs[:4]:
        u = pixabay_clip(q, used)
        if not u:
            continue
        raw = WORK / "bg.mp4"
        try:
            raw.write_bytes(http(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=240))
            if duration(raw) < 3:
                raise RuntimeError("clip too short")
            print(f"[bg] using pixabay clip for '{q}'")
            return raw, q
        except Exception as e:            # noqa: BLE001
            print(f"[bg] download failed for {q}: {e}", file=sys.stderr)
    # Procedural fallback: a soft radial glow that drifts, still clean and readable under the text.
    print("[bg] no stock clip; rendering procedural glow background", file=sys.stderr)
    d2 = "((X-540)*(X-540)+(Y-780)*(Y-780))"
    still = WORK / "glow.png"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=1080x1920", "-frames:v", "1", "-vf",
                    "geq=r='12+36*exp(-{d}/(2*430*430))':"
                    "g='22+84*exp(-{d}/(2*430*430))':"
                    "b='34+56*exp(-{d}/(2*430*430))'".format(d=d2), str(still)], check=True)
    raw = WORK / "bg.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(still),
                    "-t", f"{total + 2:.2f}", "-vf",
                    f"scale=1350:2400,crop=1080:1920:x='(iw-1080)*t/{max(total, 1.0):.2f}':"
                    "y='(ih-1920)/2',fps=30,format=yuv420p",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(raw)], check=True)
    return raw, "procedural-glow"


def assemble_audio(picked, offsets, total, out):
    """Concatenate the recitation with small silences; returns the audio path."""
    segs = []
    for i, (_a, p, d) in enumerate(picked):
        seg = WORK / f"seg{i}.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(p), "-ar", "44100",
                        "-ac", "1", str(seg)], check=True)
        segs.append(seg)
    sil = WORK / "sil.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"anullsrc=r=44100:cl=mono:d={GAP:.2f}", str(sil)], check=True)
    lst = WORK / "alist.txt"
    parts = []
    for s in segs:
        parts.append(f"file '{s.resolve()}'")
        parts.append(f"file '{sil.resolve()}'")
    lst.write_text("\n".join(parts) + "\n", encoding="utf-8")
    joined = WORK / "voice.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                    "-i", str(lst), "-ar", "44100", "-ac", "1", str(joined)], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"anullsrc=r=44100:cl=mono:d={LEAD:.2f}", str(WORK / "lead.wav")], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"anullsrc=r=44100:cl=mono:d={TAIL:.2f}", str(WORK / "tail.wav")], check=True)
    fl = WORK / "full.txt"
    fl.write_text("\n".join([f"file '{(WORK / 'lead.wav').resolve()}'",
                             f"file '{joined.resolve()}'",
                             f"file '{(WORK / 'tail.wav').resolve()}'"]) + "\n", encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                    "-i", str(fl), "-ar", "44100", "-ac", "1", "-c:a", "aac", "-b:a", "160k",
                    str(out)], check=True)
    return out


CHAIN_SCALE = 1.0     # the probe and the real chain draw at the same scale; the delivered file is
                      # measured directly in verify_video, so nothing here needs a per-clip guess


def _chain(ass):
    base = ("scale=-2:2400,crop=1080:1920:x='(iw-1080)*t/{T:.2f}':y='(ih-1920)/2',"
            "eq=contrast=1.06:saturation=0.95:brightness=-0.06,"
            "drawbox=x=0:y=0:w=1080:h=1920:color=black@0.22:t=fill,"
            "fps=30,format=yuv420p").format(T=30.0)
    shade = shade_png(WORK / "shade.png")
    return (f"[0:v]{base}[b];[b][1:v]overlay=0:0:format=auto[s];"
            f"[s]subtitles={ass}:fontsdir={FONTS}[v]"), shade


def _frame_through_chain(bg, ass, t, out):
    fc, shade = _chain(ass)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(bg),
                    "-loop", "1", "-i", str(shade), "-filter_complex", fc, "-map", "[v]",
                    "-frames:v", "1", str(out)], check=True)
    from PIL import Image
    im = Image.open(out).convert("L").crop((0, 200, 1080, 1720)).point(lambda v: 255 if v > 150 else 0)
    bb = im.getbbox()
    if not bb:
        return 0, 960
    return bb[2] - bb[0], (bb[1] + bb[3]) / 2 + 200


CAL_TEXT = "بِسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ"
CAL_SIZE = 200


def calibrate_scale(bg):
    """The ASS drawn alone on black and the same ASS drawn through the real chain do not match.
    Measure both, keep the ratio, and express every later fit in the units the delivered file uses."""
    global CHAIN_SCALE
    ass = WORK / "cal.ass"
    ass.write_text("\n".join([
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,"
        "Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,"
        "MarginL,MarginR,MarginV,Encoding",
        f"Style: C,Amiri,{CAL_SIZE},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
        "1,8,5,5,64,64,0,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
        f"Dialogue: 0,0:00:00.00,0:00:05.00,C,,0,0,0,,{CAL_TEXT}"]), encoding="utf-8")
    probe_w, _ph, probe_cy = _probe(CAL_TEXT, CAL_SIZE)
    chain_w, chain_cy = _frame_through_chain(bg, ass, 1.0, WORK / "cal.png")
    if probe_w and chain_w:
        CHAIN_SCALE = chain_w / probe_w
    print(f"[cal] probe {probe_w}px (cy {probe_cy:.0f}) -> chain {chain_w}px (cy {chain_cy:.0f}); "
          f"scale {CHAIN_SCALE:.3f}")


SCRIM_ALPHA = 205      # out of 255 at the centre of the verse band


def shade_png(path):
    """A strong scrim across the verse band, feathered at its edges.

    This is a readability guarantee, not a tint: the verse sits on the brightest frame the clip
    contains, so the band is dark enough that white text clears it whatever is behind it."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=1080x1920", "-frames:v", "1", "-vf",
                    "format=rgba,geq=r=0:g=0:b=0:"
                    f"a='{SCRIM_ALPHA}*exp(-((Y-960)*(Y-960))/(2*300*300))"
                    "*(0.70+0.30*exp(-((X-540)*(X-540))/(2*800*800)))'",
                    str(path)], check=True)
    return path


def render(bg, total, ass, audio, out):
    """Loop the background, slow pan, darken, shade the verse area, burn captions, mux audio."""
    fc, shade = _chain(ass)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(bg),
                    "-loop", "1", "-i", str(shade), "-i", str(audio), "-t", f"{total:.2f}",
                    "-filter_complex", fc, "-map", "[v]", "-map", "2:a",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart",
                    str(out)], check=True)
    return out


def contrast_gate(bg):
    """Measure the brightest pixel this clip puts under the verse band, then apply the same
    darkening the chain applies. The guarantee is against the brightest frame, not the average."""
    cmd = ["ffmpeg", "-hide_banner", "-i", str(bg), "-vf",
           "scale=-2:2400,crop=1080:1920:x=0:y=0,crop=1080:520:0:700,"
           "eq=contrast=1.06:saturation=0.95:brightness=-0.06,"
           "drawbox=x=0:y=0:w=1080:h=520:color=black@0.22:t=fill,signalstats,"
           "metadata=print:key=lavfi.signalstats.YMAX", "-f", "null", "-"]
    out = subprocess.run(cmd, capture_output=True, text=True).stderr
    vals = [float(m) for m in re.findall(r"YMAX=([0-9.]+)", out)]
    if not vals:
        raise RuntimeError("could not measure the background brightness under the verse band")
    ymax = max(vals)
    after = ymax * (1 - SCRIM_ALPHA / 255.0)
    print(f"[contrast] brightest pixel under the verse band {ymax:.0f} -> {after:.0f} after the "
          f"scrim (white text sits at 255; limit 70)")
    if after > 70:
        raise RuntimeError(f"verse band too bright even under the scrim: {after:.0f} > 70")
    return after


def _ink(png, thresh, top=400, bottom=1680):
    im = Image.open(png).convert("L").crop((0, top, 1080, bottom))
    im = im.point(lambda v: 255 if v > thresh else 0)
    bb = im.getbbox()
    if not bb:
        return 0, 0.0
    return bb[2] - bb[0], (bb[1] + bb[3]) / 2 + top


def verify_video(video, picked, offsets):
    """Measure the delivered file itself: every verse must be 75-85% of the width and centred on
    y=960 within 40 px. Nothing ships on the strength of a probe or an estimate."""
    bad = []
    for (a, _p, d), off in zip(picked, offsets):
        t = off + max(0.4, d / 2)
        png = WORK / "verify.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video),
                        "-frames:v", "1", str(png)], check=True)
        w, cy = _ink(png, 210)
        if w < 200:                        # a dim frame: measure the bright core instead
            w, cy = _ink(png, 240)
        pct = 100.0 * w / 1080
        size, nlines = FITTED.get(a["numberInSurah"], (0, 1))
        # a very short ayah cannot reach 75% without an absurd size: at the cap, width is best-effort
        wide_enough = 75 <= pct <= 85 or (size >= MAX_SIZE and pct >= 55)
        ok = w >= 200 and wide_enough and abs(cy - POS_Y) <= 40
        print(f"[verify] ayah {a['numberInSurah']}: size {size}, {nlines} line(s), "
              f"{w}px = {pct:.0f}% of width, centre y {cy:.0f}/{POS_Y} {'ok' if ok else 'OUT OF BAND'}")
        if not ok:
            bad.append(a["numberInSurah"])
    if bad:
        raise RuntimeError(f"verse placement out of band in the delivered file: ayahs {bad}")
    return True


# ---------------------------------------------------------------- metadata
def gemini_keys():
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    return k


def gemini(model, body, key):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    raw = http(url, json.dumps(body).encode(),
               {"Content-Type": "application/json", "x-goog-api-key": key})
    return json.loads(raw)


def gemini_models(key):
    try:
        d = json.loads(http("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                            headers={"x-goog-api-key": key}))
        names = [m["name"].split("/")[-1] for m in d.get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
    except Exception as e:                # noqa: BLE001
        print(f"[gemini] model list failed: {e}", file=sys.stderr)
        return []
    bad = ("tts", "image", "live", "audio", "embedding", "robotics", "computer", "learnlm",
           "gemma", "thinking", "veo", "imagen", "deep-research", "customtools")
    good = [m for m in names if "gemini" in m and not any(b in m for b in bad)]

    def rank(n):
        s = 0
        s += 10 if "flash" in n else 0
        s -= 3 if "lite" in n else 0
        s -= 2 if "latest" in n else 0
        s -= 1 if ("preview" in n or "exp" in n) else 0
        s += 2 if re.search(r"3(\.\d)?-", n) else 0
        return -s
    return sorted(good, key=rank)[:8]


META_PROMPT = """أنت تكتب بيانات (metadata) لمقطع قرآن قصير يُنشر كـ YouTube Short على قناة عربية.

المعطيات:
اسم السورة بالعربية: {surah_ar}
رقم السورة: {number}
الآيات: {first}–{last}
نص الآيات كما هو من المصدر (لا تعد كتابته): 
{ayahs}

عناوين استُخدمت قبلًا على القناة (لا تكرر فكرتها ولا صيغتها، واقترح زاوية مختلفة):
{previous}

اكتب JSON فقط، بلا أي شرح، بالمفاتيح التالية:
"title_ar": عنوان عربي 25–70 حرفًا، يحتوي اسم السورة، بلا مبالغة وبلا وعود.
"line_ar": سطر عربي واحد حتى 90 حرفًا يصف المقطع وصفًا عامًا (تلاوة، صوت، هدوء). لا تفسير ولا حكم شرعي.
"tags": من 8 إلى 14 كلمة أو عبارة عربية للبحث، أولها اسم السورة ثم كلمات عامة مثل: قرآن، تلاوة، سورة، رقية، طمأنينة.
"hashtags": من 3 إلى 5 هاشتاجات عربية تبدأ بعلامة #.

قواعد صارمة (المخالفة تُلغي الناتج):
- لا تكتب آية ولا جزءًا من آية، ولا تعيد صياغة النص القرآني، ولا تقتبس منه.
- لا تستخدم علامات التشكيل العثمانية.
- لا تفسّر الآيات ولا تستخرج أحكامًا أو فتاوى.
- لا وعود دينية: لا شفاء، لا رزق، لا مغفرة، لا فضل مخصوص.
- لا تذكر أرقامًا غير أرقام الآيات المذكورة أعلاه.
"""


def normalise_title(t):
    """Compare titles by their Arabic letters only: spacing, diacritics and punctuation do not
    make a title new."""
    t = unicodedata.normalize("NFKD", t or "")
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[\u0621-\u064A]+", t))


def arabic_ok(text, ayah_texts):
    if any(ch in UTHMANI_ONLY for ch in text):
        return "uses Uthmani marks"
    for bad in PROMISE_BAN:
        if bad in text:
            return f"promise wording: {bad}"
    words = re.findall(r"[\u0600-\u06FF]+", text)
    joined = " ".join(words)
    for a in ayah_texts:
        aw = re.findall(r"[\u0600-\u06FF]+", a)
        if len(aw) < 5:
            continue
        for i in range(len(aw) - 4):
            if " ".join(aw[i:i + 5]) in joined:
                return "quotes or paraphrases an ayah"
    return None


def fallback_meta(ar, first, last):
    rng = ar_digits(first) if first == last else f"{ar_digits(first)}–{ar_digits(last)}"
    suffix = random.choice(TITLE_SUFFIXES)
    short = re.sub(r"^سُورَةُ\s*", "", ar["name"])
    return {
        "title_ar": f"سورة {short} {rng} | {suffix}",
        "line_ar": f"تلاوة هادئة من سورة {short} بصوت مشاري راشد العفاسي.",
        "tags": ["قرآن", "تلاوة", "القرآن الكريم", short, "سورة", "تلاوة هادئة", "رقية شرعية",
                 "طمأنينة", "قرآن للاستماع", "shorts", "quran", "quran recitation"],
        "hashtags": ["#قرآن", "#تلاوة", f"#{short.replace(' ', '_')}", "#quran", "#shorts"],
        "_source": "template",
    }


def gemini_meta(ar, picked, first, last, previous=()):
    key = gemini_keys()
    if not key:
        print("[meta] GEMINI_API_KEY missing; template metadata", file=sys.stderr)
        return fallback_meta(ar, first, last)
    ayah_texts = [a["text"] for a, _p, _d in picked]
    prompt = META_PROMPT.format(surah_ar=ar["name"], number=ar["number"], first=first, last=last,
                                ayahs="\n".join(ayah_texts),
                                previous="\n".join(f"- {t}" for t in previous if t) or "- (لا يوجد)")
    for model in gemini_models(key):
        for attempt in range(2):
            try:
                body = {"contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json",
                                             "temperature": 0.7}}
                r = gemini(model, body, key)
                m = json.loads(r["candidates"][0]["content"]["parts"][0]["text"])
            except Exception as e:        # noqa: BLE001
                print(f"[meta] {model} attempt {attempt + 1} failed: {e}", file=sys.stderr)
                continue
            problems = []
            for k in ("title_ar", "line_ar", "tags", "hashtags"):
                if not m.get(k):
                    problems.append(f"missing {k}")
            if not problems:
                if not 10 <= len(m["title_ar"]) <= 100:
                    problems.append("title length")
                if len(m["line_ar"]) > 120 or "\n" in m["line_ar"]:
                    problems.append("line too long")
                if not 3 <= len(m["hashtags"]) <= 6:
                    problems.append("hashtag count")
                if not 4 <= len(m["tags"]) <= 16:
                    problems.append("tag count")
                for field in ("title_ar", "line_ar", "hashtags", "tags"):
                    val = m[field] if isinstance(m[field], str) else " ".join(map(str, m[field]))
                    why = arabic_ok(val, ayah_texts)
                    if why:
                        problems.append(f"{field}: {why}")
            if not problems and normalise_title(m.get("title_ar", "")) in {
                    normalise_title(t) for t in previous if t}:
                problems.append("title repeats an earlier one")
            if problems:
                print(f"[meta] {model} rejected: {problems}", file=sys.stderr)
                prompt += "\n\nحاولة سابقة رُفضت للأسباب: " + "; ".join(problems)
                continue
            m["_source"] = f"gemini:{model}"
            return m
    print("[meta] Gemini produced nothing usable; template metadata", file=sys.stderr)
    return fallback_meta(ar, first, last)


def build_description(meta, ar, picked, first, last):
    rng = ar_digits(first) if first == last else f"{ar_digits(first)}–{ar_digits(last)}"
    blocks = []
    for a, _p, _d in picked:
        blocks.append(f"﴿{a['text']}﴾  ({ar_digits(a['numberInSurah'])})")
    en = "\n".join(f"{a['numberInSurah']}. {a['_en']}" for a, _p, _d in picked)
    desc = [meta["line_ar"], "", "\n".join(blocks), "",
            f"{ar['englishName']} ({ar['number']}) — الآيات {rng}", "",
            "Sahih International translation:", en, "",
            "النص القرآني: AlQuran Cloud (quran-uthmani) · التلاوة: مشاري راشد العفاسي",
            " ".join(meta["hashtags"])]
    return "\n".join(desc)


# ---------------------------------------------------------------- main
def main(argv):
    force = None
    for i, a in enumerate(argv):
        if a == "--surah" and i + 1 < len(argv):
            force = int(argv[i + 1])
    state = load_state()
    used = used_starts(state)
    chosen = None
    for number, first, last in plan_candidates(state, force):
        if (number, first) in used:
            print(f"[plan] surah {number} from ayah {first} was already posted; skipping")
            continue
        chosen = (number, first, last)
        break
    if chosen is None:
        raise RuntimeError("every surah in the rotation has already been posted: "
                           "refusing to upload a repeat")
    number, first, last = chosen
    print(f"[plan] surah {number} from ayah {first}")

    ar, en = fetch_surah(number)
    global BISMILLAH
    BISMILLAH = api(f"ayah/1/{TEXT_EDITION}")["text"].lstrip("\ufeff").strip()
    en_by = {a["numberInSurah"]: a["text"] for a in en["ayahs"]}
    for a in ar["ayahs"]:
        a["_en"] = en_by.get(a["numberInSurah"], "")
        a["_display"] = (strip_bismillah(a["text"])
                          if a["numberInSurah"] == 1 and number not in (1, 9) else a["text"])

    picked, _ = choose_segment(ar, first, last)
    first = picked[0][0]["numberInSurah"]; last = picked[-1][0]["numberInSurah"]
    if (number, first, last) in used_ranges(state):
        raise RuntimeError(f"surah {number} ayahs {first}-{last} was already posted: "
                           f"refusing to upload a repeat")
    total = LEAD + sum(d + GAP for _a, _p, d in picked) + TAIL
    print(f"[plan] ayahs {first}-{last} of {ar['englishName']}, {total:.1f}s")

    offsets, t = [], LEAD
    for _a, _p, d in picked:
        offsets.append(t)
        t += d + GAP

    bg, bg_src = background(total, OUT / "bg.mp4")
    contrast_gate(bg)
    ass = WORK / "captions.ass"
    build_ass(ar, picked, offsets, total, ass)
    audio = assemble_audio(picked, offsets, total, WORK / "audio.m4a")
    video = OUT / "video.mp4"
    render(bg, total, ass, audio, video)
    vd = duration(video)
    if not (SEG_MIN - 2 <= vd <= SEG_MAX + 6):
        raise RuntimeError(f"rendered {vd:.1f}s, outside {SEG_MIN}-{SEG_MAX}s")
    print(f"[render] {vd:.1f}s {video.stat().st_size / 1e6:.1f} MB")
    verify_video(video, picked, offsets)

    previous = [e.get("title") for e in (state.get("published") or [])][-30:]
    meta = gemini_meta(ar, picked, first, last, previous)
    desc = build_description(meta, ar, picked, first, last)
    out_meta = {
        "title": meta["title_ar"][:100],
        "description": desc,
        "tags": [t for t in meta["tags"]][:15],
        "line_ar": meta["line_ar"],
        "hashtags": meta["hashtags"],
        "surah": number,
        "surah_name_ar": ar["name"],
        "surah_name_en": ar["englishName"],
        "ayah_first": first,
        "ayah_last": last,
        "ayah_numbers_global": [a["number"] for a, _p, _d in picked],
        "ayah_text": [a["text"] for a, _p, _d in picked],
        "duration": round(vd, 2),
        "background": bg_src,
        "reciter": VOICE_EDITION,
        "audio_source": GOOD_AUDIO_SOURCE["name"],
        "text_source": f"api.alquran.cloud surah/{number}/{TEXT_EDITION}",
        "translation_source": f"api.alquran.cloud surah/{number}/{TRANSLATION_EDITION}",
        "metadata_source": meta.get("_source"),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (OUT / "meta.json").write_text(json.dumps(out_meta, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    nxt = advance(state, number, first, last, ar["numberOfAyahs"], meta["title_ar"])
    (OUT / "state_next.json").write_text(json.dumps(nxt, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    print(json.dumps({k: out_meta[k] for k in ("title", "surah_name_ar", "ayah_first",
                                               "ayah_last", "duration", "metadata_source")},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
