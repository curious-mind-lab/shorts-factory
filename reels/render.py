#!/usr/bin/env python3
"""Daily Quran reel: AlQuran Cloud text + recitation -> ASS captions -> ffmpeg -> Gemini metadata.

Hard rule: every Arabic character on screen and in the description comes from AlQuran Cloud,
verbatim. Gemini only writes the title / one framing line / tags, and its output is checked so it
cannot introduce or paraphrase Quranic text. If the API fails, the run fails. There is no fallback
text.
"""
import json, os, pathlib, random, re, subprocess, sys, time, unicodedata, urllib.parse, urllib.request, urllib.error

from PIL import ImageFont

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

LEAD = 0.8            # silence before the first ayah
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


def surah_plan(state, force_surah=None):
    """Return (surah_number, first_ayah, last_ayah) for today."""
    if force_surah:
        return int(force_surah), 1, None          # None -> decide by duration
    idx = state.get("order_index", 0) % len(ORDER)
    return ORDER[idx], int(state.get("ayah_cursor", 1)), None


def advance(state, surah, last_ayah, total_ayahs):
    state["published"] = (state.get("published") or [])[-400:] + [
        {"surah": surah, "last_ayah": last_ayah, "on": time.strftime("%Y-%m-%d")}]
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
TARGET_W = 900         # aim: verse line at 83% of the 1080 px frame
MIN_W = 648            # never below 60%
VERSE_H = 900


def _ink_width(png):
    from PIL import Image
    im = Image.open(png).convert("L")
    box = im.point(lambda v: 255 if v > 40 else 0).getbbox()
    return (box[2] - box[0]) if box else 0


def probe_scale(text):
    """PIL measures Amiri without Arabic shaping, so its widths are not the widths libass draws.
    Render this exact text once at size 100 on black, measure the ink, and return the factor that
    converts a PIL width into a rendered width."""
    ass = WORK / "probe.ass"
    ass.write_text("\n".join([
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,"
        "Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,"
        "MarginL,MarginR,MarginV,Encoding",
        "Style: P,Amiri,100,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
        f"Dialogue: 0,0:00:00.00,0:00:02.00,P,,0,0,0,,{text}"]), encoding="utf-8")
    png = WORK / "probe.png"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=1080x1920", "-frames:v", "1", "-vf",
                    f"subtitles={ass}:fontsdir={FONTS}", str(png)], check=True)
    act = _ink_width(png)
    pil = ImageFont.truetype(str(FONT_FILE), 100).getlength(text) or 1.0
    return act / pil


def fit_verse(text):
    """Fewest lines first, then the largest size that still fits, measured against rendered ink.

    A short ayah stays on one line and grows until it is near TARGET_W; only when a single line
    cannot reach the target does it wrap, at a size that keeps the block inside the frame.
    Returns (size, [lines], measured_ink_width_px)."""
    k = probe_scale(text)
    cands = []
    for size in range(460, 66, -2):
        f = ImageFont.truetype(str(FONT_FILE), size)
        words = text.split()
        lines, cur, ok = [], "", True
        for w in words:
            trial = (cur + " " + w).strip()
            if f.getlength(trial) * k <= TARGET_W:
                cur = trial
                continue
            if cur:
                lines.append(cur)
            cur = w
            if f.getlength(w) * k > TARGET_W:
                ok = False
                break
        if not ok:
            continue
        if cur:
            lines.append(cur)
        if len(lines) > 3 or len(lines) * size * 1.34 > VERSE_H:
            continue
        cands.append((size, lines, int(max(f.getlength(l) * k for l in lines))))
    if not cands:
        return 66, [text], 0
    fewest = min(len(c[1]) for c in cands)
    return max((c for c in cands if len(c[1]) == fewest), key=lambda c: c[0])


def build_ass(ar, picked, offsets, total, path):
    surah_ar = ar["name"]
    first = picked[0][0]["numberInSurah"]; last = picked[-1][0]["numberInSurah"]
    rng = ar_digits(first) if first == last else f"{ar_digits(first)}–{ar_digits(last)}"
    head = f"{surah_ar}  ·  {rng}"
    lines = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
             "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
             "[V4+ Styles]",
             "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
             "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
             "Alignment,MarginL,MarginR,MarginV,Encoding",
             "Style: Head,Amiri,112,&H00F2E6C2,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,6,4,8,60,60,150,1",
             "Style: Ayah,Amiri,146,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,8,5,5,64,64,0,1",
             "Style: Foot,Amiri,78,&H00EAEAEA,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,5,3,2,60,60,110,1", "",
             "[Events]",
             "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]
    lines.append(f"Dialogue: 1,{ts(0)},{ts(total)},Head,,0,0,0,,{head}")
    lines.append(f"Dialogue: 1,{ts(0)},{ts(total)},Foot,,0,0,0,,"
                 f"تلاوة: مشاري راشد العفاسي")
    sizes, widths = [], []
    for (a, _p, d), off in zip(picked, offsets):
        size, wrapped, width = fit_verse(a["_display"])
        sizes.append(size)
        widths.append(width)
        print(f"[fit] ayah {a['numberInSurah']}: size {size}, {len(wrapped)} line(s), "
              f"ink {width}px = {100 * width / 1080:.0f}% of frame width")
        style = "Ayah" if size == 146 else f"Ayah{size}"
        body = "\\N".join(wrapped)
        lines.append(f"Dialogue: 0,{ts(max(0.0, off - 0.30))},{ts(off + d + 0.15)},{style},,0,0,0,,"
                     f"{{\\fad(220,220)}}{body}")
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


def shade_png(path):
    """A soft dark ellipse over the verse area, so text stays readable over any footage."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=1080x1920", "-frames:v", "1", "-vf",
                    "format=rgba,geq=r=0:g=0:b=0:"
                    "a='150*exp(-((X-540)*(X-540)/(2*620*620)+(Y-960)*(Y-960)/(2*460*460)))'",
                    str(path)], check=True)
    return path


def render(bg, total, ass, audio, out):
    """Loop the background, slow pan, darken, shade the verse area, burn captions, mux audio."""
    base = ("scale=-2:2400,crop=1080:1920:x='(iw-1080)*t/{T:.2f}':y='(ih-1920)/2',"
            "eq=contrast=1.06:saturation=0.95:brightness=-0.06,"
            "drawbox=x=0:y=0:w=1080:h=1920:color=black@0.22:t=fill,"
            "fps=30,format=yuv420p").format(T=max(total, 1.0))
    shade = shade_png(WORK / "shade.png")
    fc = (f"[0:v]{base}[b];[b][1:v]overlay=0:0:format=auto[s];"
          f"[s]subtitles={ass}:fontsdir={FONTS}[v]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(bg),
                    "-loop", "1", "-i", str(shade), "-i", str(audio), "-t", f"{total:.2f}",
                    "-filter_complex", fc, "-map", "[v]", "-map", "2:a",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart",
                    str(out)], check=True)
    return out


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


def gemini_meta(ar, picked, first, last):
    key = gemini_keys()
    if not key:
        print("[meta] GEMINI_API_KEY missing; template metadata", file=sys.stderr)
        return fallback_meta(ar, first, last)
    ayah_texts = [a["text"] for a, _p, _d in picked]
    prompt = META_PROMPT.format(surah_ar=ar["name"], number=ar["number"], first=first, last=last,
                                ayahs="\n".join(ayah_texts))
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
    number, first, last = surah_plan(state, force)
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
    total = LEAD + sum(d + GAP for _a, _p, d in picked) + TAIL
    print(f"[plan] ayahs {first}-{last} of {ar['englishName']}, {total:.1f}s")

    offsets, t = [], LEAD
    for _a, _p, d in picked:
        offsets.append(t)
        t += d + GAP

    bg, bg_src = background(total, OUT / "bg.mp4")
    ass = WORK / "captions.ass"
    build_ass(ar, picked, offsets, total, ass)
    audio = assemble_audio(picked, offsets, total, WORK / "audio.m4a")
    video = OUT / "video.mp4"
    render(bg, total, ass, audio, video)
    vd = duration(video)
    if not (SEG_MIN - 2 <= vd <= SEG_MAX + 6):
        raise RuntimeError(f"rendered {vd:.1f}s, outside {SEG_MIN}-{SEG_MAX}s")
    print(f"[render] {vd:.1f}s {video.stat().st_size / 1e6:.1f} MB")

    meta = gemini_meta(ar, picked, first, last)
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
    nxt = advance(state, number, last, ar["numberOfAyahs"])
    (OUT / "state_next.json").write_text(json.dumps(nxt, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    print(json.dumps({k: out_meta[k] for k in ("title", "surah_name_ar", "ayah_first",
                                               "ayah_last", "duration", "metadata_source")},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
