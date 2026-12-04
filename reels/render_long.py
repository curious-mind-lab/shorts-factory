#!/usr/bin/env python3
"""Long-form Quran video: landscape, whole surah, same sources as the daily reels.

Same rule as the reels: every Arabic character on screen and in the description comes from
AlQuran Cloud, verbatim. Nothing here touches the short pipeline; it imports its helpers.

The long rotation keeps its own ledger (long_state.json) so a long video of a surah that already
ran as a short is an intended exception, recorded separately, and a long video can never repeat
another long video.
"""
import json, os, pathlib, re, subprocess, sys, time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import render as short          # noqa: E402  reuse http/api/audio/assemble helpers unchanged

W, H = 1920, 1080
POS_X, POS_Y = 960, 540
TARGET_W, MIN_W = 1500, 1200       # 78% / 63% of the 1920 px frame
MAX_SIZE, MIN_SIZE, SIZE_FLOOR = 420, 110, 170
OUT = pathlib.Path("out_long"); OUT.mkdir(exist_ok=True)
WORK = OUT / "work"; WORK.mkdir(exist_ok=True)
STATE = HERE / "long_state.json"
LONG_MIN, LONG_MAX = 480.0, 720.0   # 8-12 minutes
LEAD, GAP, TAIL = 1.2, 0.45, 1.4
SCRIM_ALPHA = 205


def ar_digits(n):
    return short.ar_digits(n)


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"order_index": 0, "videos": []}


def used_ranges(state):
    return {(int(v["surah"]), int(v["first_ayah"]), int(v["last_ayah"]))
            for v in (state.get("videos") or [])}


def done_surahs(state):
    """A surah is finished for long form once one of its videos reached its last ayah."""
    out = set()
    for v in (state.get("videos") or []):
        if v.get("last_ayah") and int(v["last_ayah"]) >= int(v.get("total_ayahs") or 10 ** 6):
            out.add(int(v["surah"]))
    return out


def plan_candidates(state, force=None):
    if force:
        yield int(force)
        return
    order = list(range(1, 115))
    start = int(state.get("order_index", 0)) % len(order)
    for k in range(len(order)):
        yield order[(start + k) % len(order)]


# ---------------------------------------------------------------- measurement
def _probe(text, size):
    """Where libass actually draws this text on a 1920x1080 canvas."""
    ass = WORK / "probe.ass"
    ass.write_text("\n".join([
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080",
        "WrapStyle: 2", "", "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,"
        "Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,"
        "MarginL,MarginR,MarginV,Encoding",
        f"Style: P,Amiri,{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
        "1,6,4,5,48,48,0,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
        f"Dialogue: 0,0:00:00.00,0:00:02.00,P,,0,0,0,,{{\\an5\\pos({POS_X},{POS_Y})}}{text}"],
    ), encoding="utf-8")
    png = WORK / "probe.png"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=1920x1080", "-frames:v", "1", "-vf",
                    f"subtitles={ass}:fontsdir={short.FONTS}", str(png)], check=True)
    from PIL import Image
    im = Image.open(png).convert("L").point(lambda v: 255 if v > 60 else 0)
    bb = im.getbbox()
    if not bb:
        return 0, 0, POS_Y
    return bb[2] - bb[0], bb[3] - bb[1], (bb[1] + bb[3]) / 2


PROBE_CACHE = WORK / "probe_cache.json"
_CACHE = json.loads(PROBE_CACHE.read_text(encoding="utf-8")) if PROBE_CACHE.exists() else {}


def _probe_cached(text, size):
    key = f"{size}|{text}"
    if key not in _CACHE:
        _CACHE[key] = _probe(text, size)
        PROBE_CACHE.write_text(json.dumps(_CACHE, ensure_ascii=False), encoding="utf-8")
    return _CACHE[key]


def _widest_size(text, target=TARGET_W):
    """libass is linear in fontsize, so measure once at 100 and scale, then confirm with a probe.
    Every number still comes from a real render, never from font metrics."""
    w100 = _probe_cached(text, 100)[0]
    if not w100:
        return MIN_SIZE
    size = max(MIN_SIZE, min(MAX_SIZE, int(target * 100 / w100)))
    for _ in range(3):
        w = _probe_cached(text, size)[0]
        if abs(w - target) <= 25 or size in (MIN_SIZE, MAX_SIZE):
            break
        size = max(MIN_SIZE, min(MAX_SIZE, int(size * target / max(1, w))))
    return size


BODY_SIZE = 320        # one typographic size for every ayah: the long form reads as one calm page
LINE_MAX = 1560        # 81% of the frame: no line may run wider than this
MAX_LINES = 4


def fit_verse(text):
    """Wrap to the smallest number of lines that fits LINE_MAX at BODY_SIZE; shrink only if even
    MAX_LINES cannot hold it. Consistency first: every ayah is set at the same size."""
    for k in (1, 2, 3, MAX_LINES):
        lines = [text] if k == 1 else short._split_k(text, k)
        if len(lines) < k:
            continue
        w = _probe_cached("\\N".join(lines), BODY_SIZE)[0]
        if w <= LINE_MAX:
            return BODY_SIZE, lines
    lines = short._split_k(text, MAX_LINES) or [text]
    w = _probe_cached("\\N".join(lines), BODY_SIZE)[0]
    size = max(120, int(BODY_SIZE * LINE_MAX / max(1, w)))
    return size, lines


FITTED = {}


def build_ass(ar, picked, offsets, total, path):
    first = picked[0][0]["numberInSurah"]; last = picked[-1][0]["numberInSurah"]
    rng = ar_digits(first) if first == last else f"{ar_digits(first)}\u2013{ar_digits(last)}"
    head = f"{ar['name']}  \u00b7  {rng}"
    lines = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080",
             "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
             "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
             "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
             "Alignment,MarginL,MarginR,MarginV,Encoding",
             "Style: Head,Amiri,104,&H00F2E6C2,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,5,3,8,48,48,60,1",
             "Style: Ayah,Amiri,132,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,6,4,5,48,48,0,1",
             "Style: Num,Amiri,56,&H00F2E6C2,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,4,2,9,48,48,0,1",
             "Style: Foot,Amiri,64,&H00EAEAEA,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
             "1,4,2,2,48,48,44,1", "",
             "[Events]",
             "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]
    lines.append(f"Dialogue: 1,{short.ts(0)},{short.ts(total)},Head,,0,0,0,,"
                 f"{{\\an8\\pos({POS_X},54)}}{head}")
    lines.append(f"Dialogue: 1,{short.ts(0)},{short.ts(total)},Foot,,0,0,0,,"
                 f"{{\\an2\\pos({POS_X},1022)}}تلاوة: مشاري راشد العفاسي")
    sizes = []
    for (a, _p, d), off in zip(picked, offsets):
        size, wrapped = fit_verse(a["_display"])
        sizes.append(size)
        FITTED[a["numberInSurah"]] = (size, len(wrapped))
        body = "\\N".join(wrapped)
        w, _h, cy = _probe_cached(body, size)
        y = POS_Y + (POS_Y - cy)
        print(f"[fit] ayah {a['numberInSurah']}: size {size}, {len(wrapped)} line(s), "
              f"ink {w}px = {100 * w / W:.0f}% of width, centre y {cy:.0f}->{POS_Y}")
        lines.append(f"Dialogue: 1,{short.ts(max(0.0, off - 0.30))},{short.ts(off + d + 0.20)},"
                     f"Num,,0,0,0,,{{\\an9\\pos(1848,58)}}الآية {ar_digits(a['numberInSurah'])}")
        style = "Ayah" if size == 132 else f"Ayah{size}"
        lines.append(f"Dialogue: 0,{short.ts(max(0.0, off - 0.30))},{short.ts(off + d + 0.20)},"
                     f"{style},,0,0,0,,{{\\an5\\pos({POS_X},{y:.0f})\\fad(260,260)}}{body}")
    base = [l for l in lines if l.startswith("Style: Ayah,")][0]
    for size in sorted(set(sizes)):
        if size == 132:
            continue
        lines.insert(lines.index(base) + 1,
                     base.replace("Style: Ayah,Amiri,132", f"Style: Ayah{size},Amiri,{size}"))
    pathlib.Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def shade_png(path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=1920x1080", "-frames:v", "1", "-vf",
                    "format=rgba,geq=r=0:g=0:b=0:"
                    f"a='{SCRIM_ALPHA}*exp(-((Y-540)*(Y-540))/(2*240*240))"
                    "*(0.70+0.30*exp(-((X-960)*(X-960))/(2*1400*1400)))'",
                    str(path)], check=True)
    return path


def _chain(ass):
    base = ("scale=-2:1080,crop=1920:1080:x='(iw-1920)*t/60':y=0,"
            "eq=contrast=1.06:saturation=0.95:brightness=-0.06,"
            "drawbox=x=0:y=0:w=1920:h=1080:color=black@0.22:t=fill,"
            "fps=30,format=yuv420p")
    shade = shade_png(WORK / "shade.png")
    return (f"[0:v]{base}[b];[b][1:v]overlay=0:0:format=auto[s];"
            f"[s]subtitles={ass}:fontsdir={short.FONTS}[v]"), shade


def contrast_gate(bg):
    cmd = ["ffmpeg", "-hide_banner", "-i", str(bg), "-vf",
           "scale=-2:1080,crop=1920:1080:x=0:y=0,crop=1920:420:0:330,"
           "eq=contrast=1.06:saturation=0.95:brightness=-0.06,"
           "drawbox=x=0:y=0:w=1920:h=420:color=black@0.22:t=fill,signalstats,"
           "metadata=print:key=lavfi.signalstats.YMAX", "-f", "null", "-"]
    out = subprocess.run(cmd, capture_output=True, text=True).stderr
    vals = [float(m) for m in __import__("re").findall(r"YMAX=([0-9.]+)", out)]
    if not vals:
        raise RuntimeError("could not measure the background brightness under the verse band")
    after = max(vals) * (1 - SCRIM_ALPHA / 255.0)
    print(f"[contrast] brightest pixel under the verse band {max(vals):.0f} -> {after:.0f} "
          f"after the scrim (limit 70)")
    if after > 70:
        raise RuntimeError(f"verse band too bright even under the scrim: {after:.0f} > 70")
    return after


def render(bg, total, ass, audio, out):
    fc, shade = _chain(ass)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(bg),
                    "-loop", "1", "-i", str(shade), "-i", str(audio), "-t", f"{total:.2f}",
                    "-filter_complex", fc, "-map", "[v]", "-map", "2:a",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart",
                    str(out)], check=True)
    return out


def _ink(png, thresh):
    from PIL import Image
    im = Image.open(png).convert("L").crop((0, 260, W, 900)).point(lambda v: 255 if v > thresh else 0)
    bb = im.getbbox()
    if not bb:
        return 0, 0.0
    return bb[2] - bb[0], (bb[1] + bb[3]) / 2 + 260


def verify_video(video, picked, offsets):
    """Measure the delivered file itself: the block must be centred on y=540 within 45 px, its ink
    must be a real block (not a dim frame) and no line may run wider than 85% of the frame."""
    bad = []
    for (a, _p, d), off in zip(picked, offsets):
        t = off + max(0.4, d / 2)
        png = WORK / "verify.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video),
                        "-frames:v", "1", str(png)], check=True)
        w, cy = _ink(png, 210)
        if w < 300:
            w, cy = _ink(png, 240)
        size, nlines = FITTED.get(a["numberInSurah"], (0, 1))
        pct = 100.0 * w / W
        ok = 300 <= w <= 0.85 * W and abs(cy - POS_Y) <= 45
        print(f"[verify] ayah {a['numberInSurah']}: size {size}, {nlines} line(s), "
              f"{w}px = {pct:.0f}% of width, centre y {cy:.0f}/{POS_Y} {'ok' if ok else 'OUT OF BAND'}")
        if not ok:
            bad.append(a["numberInSurah"])
    if bad:
        raise RuntimeError(f"verse placement out of band in the delivered file: ayahs {bad}")
    return True


def build_description(meta, ar, picked, first, last):
    """Long-form marker is deliberately NOT the shorts marker: the shorts uploader scans channel
    descriptions for '(n) — الآيات x–y' and would otherwise treat a whole-surah long video as a
    posted short and block that surah's reels forever."""
    rng = ar_digits(first) if first == last else f"{ar_digits(first)}\u2013{ar_digits(last)}"
    blocks = [f"\ufd3f{a['_display']}\ufd3e  ({ar_digits(a['numberInSurah'])})" for a, _p, _d in picked]
    en = "\n".join(f"{a['numberInSurah']}. {a['_en']}" for a, _p, _d in picked)
    name_ar = re.sub(r"^\S*\u064f\u0648\u0631\u064e\u0629\u064f\s*", "", ar["name"]).strip()
    return "\n".join([
        meta["line_ar"], "", "\n".join(blocks), "",
        f"سورة {name_ar} \u2014 من الآية {rng}", "",
        "Sahih International translation:", en, "",
        "النص القرآني: AlQuran Cloud (quran-uthmani) · التلاوة: مشاري راشد العفاسي",
        " ".join(meta["hashtags"])])


def main(argv):
    force, bg_file, any_len, fit_only, cap = None, None, False, False, None
    for i, a in enumerate(argv):
        if a == "--surah" and i + 1 < len(argv):
            force = int(argv[i + 1])
        if a == "--bg" and i + 1 < len(argv):
            bg_file = argv[i + 1]
        if a == "--any-length":
            any_len = True
        if a == "--fit-only":
            fit_only = True
        if a == "--seconds" and i + 1 < len(argv):
            cap = float(argv[i + 1])
    state = load_state()
    done = done_surahs(state)
    used = used_ranges(state)
    chosen = None
    for number in plan_candidates(state, force):
        if number in done:
            print(f"[plan] surah {number} already has a long video; skipping")
            continue
        chosen = number
        break
    if chosen is None:
        raise RuntimeError("every surah already has a long video: refusing to repeat")
    print(f"[plan] surah {chosen}")

    ar, en = short.fetch_surah(chosen)
    short.BISMILLAH = short.api(f"ayah/1/{short.TEXT_EDITION}")["text"].lstrip("\ufeff").strip()
    en_by = {a["numberInSurah"]: a["text"] for a in en["ayahs"]}
    for a in ar["ayahs"]:
        a["_en"] = en_by.get(a["numberInSurah"], "")
        a["_display"] = (short.strip_bismillah(a["text"])
                         if a["numberInSurah"] == 1 and chosen not in (1, 9) else a["text"])

    first = 1
    for v in (state.get("videos") or []):
        if int(v["surah"]) == chosen:
            first = int(v["last_ayah"]) + 1
    picked, total = [], 0.0
    for a in ar["ayahs"]:
        if a["numberInSurah"] < first:
            continue
        p, d = short.download_ayah_audio(ar["number"], a)
        picked.append((a, p, d)); total += d + GAP
        if total >= LONG_MAX:
            break
        if cap and total >= cap:
            break
        if total >= LONG_MIN and not any_len:
            break
    if not picked:
        raise RuntimeError(f"nothing left in surah {chosen}")
    first = picked[0][0]["numberInSurah"]; last = picked[-1][0]["numberInSurah"]
    if (chosen, first, last) in used:
        raise RuntimeError(f"surah {chosen} ayahs {first}-{last} already has a long video")
    total += LEAD + TAIL
    print(f"[plan] ayahs {first}-{last} of {ar['englishName']}, {total / 60:.1f} min")
    if not any_len and not cap and not (LONG_MIN - 20 <= total <= LONG_MAX + 20):
        raise RuntimeError(f"{total:.0f}s is outside the {LONG_MIN:.0f}-{LONG_MAX:.0f}s band")

    offsets, t = [], LEAD
    for _a, _p, d in picked:
        offsets.append(t); t += d + GAP

    if bg_file:
        bg, bg_src = pathlib.Path(bg_file), f"file:{bg_file}"
    else:
        bg, bg_src = short.background(total, OUT / "bg.mp4")
    contrast_gate(bg)
    ass = WORK / "captions.ass"
    build_ass(ar, picked, offsets, total, ass)
    if fit_only:
        print("[fit] layout done, stopping before the encode")
        return
    audio = short.assemble_audio(picked, offsets, total, WORK / "audio.m4a")
    video = OUT / "video_long.mp4"
    render(bg, total, ass, audio, video)
    vd = short.duration(video)
    print(f"[render] {vd:.1f}s {video.stat().st_size / 1e6:.1f} MB")
    verify_video(video, picked, offsets)

    meta = short.gemini_meta(ar, picked, first, last)
    out_meta = {
        "title": meta["title_ar"][:100],
        "description": build_description(meta, ar, picked, first, last),
        "tags": list(meta["tags"])[:15],
        "line_ar": meta["line_ar"], "hashtags": meta["hashtags"],
        "surah": chosen, "surah_name_ar": ar["name"], "surah_name_en": ar["englishName"],
        "ayah_first": first, "ayah_last": last, "total_ayahs": ar["numberOfAyahs"],
        "ayah_numbers_global": [a["number"] for a, _p, _d in picked],
        "duration": round(vd, 2), "background": bg_src,
        "reciter": short.VOICE_EDITION, "audio_source": short.GOOD_AUDIO_SOURCE["name"],
        "text_source": f"api.alquran.cloud surah/{chosen}/{short.TEXT_EDITION}",
        "translation_source": f"api.alquran.cloud surah/{chosen}/{short.TRANSLATION_EDITION}",
        "metadata_source": meta.get("_source"),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (OUT / "meta_long.json").write_text(json.dumps(out_meta, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    nxt = {"order_index": (int(state.get("order_index", 0)) + 1) % 114 if last >= ar["numberOfAyahs"]
           else int(state.get("order_index", 0)),
           "videos": (state.get("videos") or []) + [{
               "surah": chosen, "first_ayah": first, "last_ayah": last,
               "total_ayahs": ar["numberOfAyahs"], "video_id": None,
               "privacy": "private", "on": time.strftime("%Y-%m-%d")}]}
    (OUT / "long_state_next.json").write_text(json.dumps(nxt, ensure_ascii=False, indent=2),
                                              encoding="utf-8")
    print(json.dumps({k: out_meta[k] for k in ("title", "surah_name_ar", "ayah_first", "ayah_last",
                                               "duration", "metadata_source")},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
