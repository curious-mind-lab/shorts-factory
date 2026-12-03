import os, sys, json, re, time, base64, wave, subprocess, random, urllib.request, urllib.parse, urllib.error, datetime, pathlib

GKEY = os.environ["GEMINI_API_KEY"]
PKEY = os.environ["PIXABAY_API_KEY"]
OUT = pathlib.Path("out"); OUT.mkdir(exist_ok=True)
STATE = pathlib.Path("used_topics.json")
def http(url, data=None, headers=None, timeout=120):
    h = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "application/json,*/*"}; h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def gemini(model, body):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    for attempt in range(2):
        try:
            raw = http(url, json.dumps(body).encode(), {"Content-Type": "application/json", "x-goog-api-key": GKEY})
            return json.loads(raw)
        except urllib.error.HTTPError as e:
            msg = e.read().decode()[:300]
            print(f"[gemini {model}] HTTP {e.code}: {msg}", file=sys.stderr)
            if e.code in (429, 500, 503) and attempt < 1:
                time.sleep(5); continue
            raise
    raise RuntimeError("gemini failed")

def list_models():
    try:
        d = json.loads(http("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200", headers={"x-goog-api-key": GKEY}))
        return [m["name"].split("/")[-1] for m in d.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
    except Exception as e:
        print("list_models failed", e, file=sys.stderr); return []
ALL = list_models()
print("available models:", ALL)
def rank(n):
    n = n.lower(); score = 0
    if "flash" in n: score += 10
    if "lite" in n: score -= 3
    if "latest" in n: score -= 2
    if "preview" in n or "exp" in n: score -= 1
    if re.search(r"3(\.\d)?-", n): score += 2
    return -score
BAD = ("tts", "image", "live", "audio", "embedding", "robotics", "computer", "learnlm", "gemma", "thinking", "veo", "imagen", "deep-research", "customtools")
TEXT_MODELS = [m for m in [os.environ.get("TEXT_MODEL")] if m] + sorted([m for m in ALL if "gemini" in m and not any(b in m for b in BAD)], key=rank)[:14]
TTS_MODELS = [m for m in [os.environ.get("TTS_MODEL")] if m] + [m for m in ALL if "tts" in m][:4]
print("text models:", TEXT_MODELS, "tts models:", TTS_MODELS)
VOICE = os.environ.get("VOICE", "Charon")

def gen_text(prompt, json_mode=True):
    last = None
    for m in TEXT_MODELS:
        try:
            body = {"contents": [{"parts": [{"text": prompt}]}]}
            if json_mode:
                body["generationConfig"] = {"responseMimeType": "application/json", "temperature": 0.9}
            r = gemini(m, body)
            t = r["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(t) if json_mode else t
        except Exception as e:
            last = e; print(f"text model {m} failed: {e}", file=sys.stderr)
    raise last

RULES = """You write narration for a 30-35 second YouTube Short on the channel "Curious Mind" (psychology and human behavior, English).
Pick ONE real, well-documented case, experiment, or phenomenon from psychology, neuroscience-of-behavior, or social science. It must be real and verifiable (published study, famous case report, documented event). Never invent facts, numbers, names or quotes. If unsure of a detail, leave it out.
Do NOT pick any of these already used topics: {used}

ACCURACY RULES: choose well-replicated studies or well-documented case reports (not disputed, debunked or retracted ones; avoid Rosenhan, Stanford prison, Milgram-style contested claims). Never use absolutes like 'instantly', 'always', 'everyone', 'proves' unless the source states exactly that. Use hedged accurate wording ('most', 'about', 'in this study').

STRICT STYLE RULES:
1. Never open with "Did you know", "Imagine", "Have you ever wondered", or a date like "In 1929". Start in medias res at the most shocking moment of the story.
2. Re-hook around second 10-15 (about the middle of the text): a sudden twist that breaks expectation.
3. No "and then... and then" listing. Every sentence is a surprising consequence of, or obstacle against, the previous one (but / therefore logic).
4. No conventional ending ("Truly fascinating", "What do you think", "Subscribe"). The last sentence lands the final reveal, or flows back into the first sentence so the video loops seamlessly.
5. Every sentence must be complete and the narration must end with a finished sentence and a period. 75-85 words TOTAL. Short sentences of 6-10 words. Simple spoken language. No emojis, no hashtags, no stage directions.

Return JSON with keys:
"topic": short topic label (for dedupe),
"title": YouTube title, max 60 chars, curiosity-driven, no clickbait lies,
"narration": the full narration text,
"scenes": list of 9 short English stock-footage search queries (1-3 words, concrete and visual, e.g. "lonely man window", "brain scan", "crowd walking", "hands typing"), in the order of the story, one per narration sentence group, each literally depicting what is said at that moment (people, places, objects; never generic nature, landscapes or snow unless the story is about them),
"sources": list of 1-3 strings naming the real study / paper / book / institution with year,
"tags": list of 6 short tags."""

def pick_script(used):
    for attempt in range(8):
        s = gen_text(RULES.format(used="; ".join(used[-60:]) or "none"))
        words = len(re.findall(r"[A-Za-z0-9'’-]+", s["narration"]))
        print(f"attempt {attempt}: {s['topic']} ({words} words)")
        if not 70 <= words <= 90: continue
        if not re.search(r'[.!?]["\']?$', s["narration"].strip()): print("narration does not end on a full sentence, retry"); continue
        if re.match(r"(?i)\s*(did you know|imagine|have you ever|in \d{4})", s["narration"]): continue
        ver = gen_text(
            "You are a strict fact checker. Below is narration for a short video. List every factual claim and judge if it is accurate and well documented. "
            "Return JSON {\"ok\": true/false, \"problems\": [strings]}. ok=false ONLY if a core factual claim is clearly wrong, a debunked myth, or invented. Simplification for a 30-second video is acceptable; do not reject for nuance, rounding, or minor imprecision. Prefer ok=true when the main story is accurate and well documented. BUT set ok=false if the study is widely disputed or has failed replication, or if the narration uses unsupported absolutes such as instantly, always, everyone, proves.\n\nNARRATION:\n" + s["narration"] + "\nSOURCES: " + "; ".join(s["sources"]))
        print("fact check:", ver)
        if ver.get("ok") is True:
            s["words"] = words; return s
    raise RuntimeError("no acceptable script after 8 attempts")

def write_wav(pcm, path, rate=24000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)

def tts(text, path):
    prompt = "Read this in a calm, gripping documentary voice, natural pace, clear pauses between sentences:\n\n" + text
    for m in TTS_MODELS:
        try:
            body = {"contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseModalities": ["AUDIO"],
                    "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}}}}
            r = gemini(m, body)
            part = r["candidates"][0]["content"]["parts"][0]["inlineData"]
            write_wav(base64.b64decode(part["data"]), path)
            print("tts via", m); return
        except Exception as e:
            print(f"tts model {m} failed: {e}", file=sys.stderr)
    print("falling back to edge-tts", file=sys.stderr)
    mp3 = str(path) + ".mp3"
    subprocess.run([sys.executable, "-m", "edge_tts", "--voice", "en-US-ChristopherNeural", "--rate=+5%", "--text", text, "--write-media", mp3], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", mp3, "-ar", "24000", "-ac", "1", str(path)], check=True)

def duration(p):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)]).decode().strip())

def find_clip(q, used_ids):
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode({"key": PKEY, "q": q, "per_page": 20, "safesearch": "true"})
    try:
        hits = json.loads(http(url))["hits"]
    except Exception as e:
        print("pixabay error", q, e, file=sys.stderr); return None
    random.shuffle(hits)
    for h in hits:
        if h["id"] in used_ids or h.get("duration", 0) < 4: continue
        v = h["videos"].get("medium") or h["videos"].get("small")
        if v and v.get("url"):
            used_ids.add(h["id"]); return v["url"]
    return None

def make_ass(text, total, path):
    words = text.split()
    chunks, cur = [], []
    for w in words:
        cur.append(w)
        if len(cur) >= 3 or re.search(r"[.!?,]$", w):
            chunks.append(cur); cur = []
    if cur: chunks.append(cur)
    weights = [sum(len(w) + 2 for w in c) for c in chunks]; tot = sum(weights)
    def ts(t):
        h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
        return f"{h}:{m:02d}:{s:05.2f}"
    lines = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "",
             "[V4+ Styles]", "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
             "Style: Default,DejaVu Sans,86,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,5,60,60,0,1", "",
             "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]
    t = 0.15
    span = total - 0.4
    for c, wt in zip(chunks, weights):
        d = span * wt / tot
        lines.append(f"Dialogue: 0,{ts(t)},{ts(t + d)},Default,,0,0,0,,{' '.join(c).upper()}")
        t += d
    pathlib.Path(path).write_text("\n".join(lines), encoding="utf-8")

def build(script, wav, outfile):
    total = duration(wav) + 0.4
    n = len(script["scenes"])
    per = total / n
    work = OUT / "work"; work.mkdir(exist_ok=True)
    used_ids = set(); segs = []
    fallback_q = ["abstract light", "night city", "clouds", "ocean waves"]
    for i, q in enumerate(script["scenes"]):
        u = find_clip(q, used_ids) or find_clip(random.choice(fallback_q), used_ids)
        if not u: print("no clip for", q, file=sys.stderr); continue
        src = work / f"src{i}.mp4"; seg = work / f"seg{i}.mp4"
        try:
            src.write_bytes(http(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=180))
        except Exception as e:
            print("download failed", q, e, file=sys.stderr); continue
        vf = ("scale=-2:2100,crop=1080:1920,eq=contrast=1.08:saturation=0.9:brightness=-0.05,"
              "vignette=PI/5,fps=30,format=yuv420p")
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(src), "-t", f"{per:.3f}", "-an",
                            "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", str(seg)])
        if r.returncode == 0: segs.append(seg)
    if len(segs) < 4: raise RuntimeError(f"only {len(segs)} clips")
    lst = work / "list.txt"; lst.write_text("".join(f"file '{s.resolve()}'\n" for s in segs))
    cat = work / "cat.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(cat)], check=True)
    ass = work / "cap.ass"; make_ass(script["narration"], total, ass)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(cat), "-i", str(wav),
                    "-vf", f"subtitles={ass}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(outfile)], check=True)

def main():
    used = json.loads(STATE.read_text()) if STATE.exists() else []
    s = pick_script(used)
    wav = OUT / "voice.wav"
    tts(s["narration"], wav)
    video = OUT / "video.mp4"
    build(s, wav, video)
    desc = (s["narration"] + "\n\nSources: " + "; ".join(s["sources"]) +
            "\n\nStock footage: Pixabay. Narration is AI-generated.\n#psychology #shorts #facts")
    meta = {"title": s["title"], "description": desc, "tags": s["tags"] + ["psychology", "shorts"], "topic": s["topic"],
            "duration": duration(video), "words": s["words"], "narration": s["narration"], "sources": s["sources"]}
    (OUT / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    used.append(s["topic"]); STATE.write_text(json.dumps(used, indent=1))
    print(json.dumps(meta, indent=1)[:1500])

if __name__ == "__main__":
    main()
