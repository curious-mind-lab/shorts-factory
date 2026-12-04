import os, sys, json, re, time, base64, wave, subprocess, random, urllib.request, urllib.parse, urllib.error, datetime, pathlib

SELFTEST = os.environ.get("SELFTEST") == "1"  # offline render test: canned script, local clips, no API keys
GKEY = "" if SELFTEST else os.environ["GEMINI_API_KEY"]
PKEY = "" if SELFTEST else os.environ["PIXABAY_API_KEY"]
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
ALL = [] if SELFTEST else list_models()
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

# ---- production spec (settled 2026-12-04) ----
WORDS_MIN, WORDS_MAX = 93, 104
DUR_MIN, DUR_MAX = 35.0, 41.0
HOOK_SECONDS = 2.0

RULES = """You write a 35-41 second YouTube Short for the channel "The Curious Mind" (psychology and human behavior, English).
Pick ONE real, well-documented case, experiment or phenomenon (published study, famous case report, documented event). It must be verifiable.

TOPIC RULES
- Never pick a topic already covered. Already covered (titles and topics): {used}
- Do not pick disputed, debunked or retracted work (avoid Rosenhan, Stanford prison, Milgram-style contested claims).
- If you cannot think of a fresh topic, choose one of these unused ideas: {fallback}

FACT RULES (strict)
- Every factual claim must trace to a NAMED source: a paper (authors, journal, year), a NASA/WHO/NIH page, a university or hospital page, or a Guinness record. Give the source name and a URL if you know it with certainty, otherwise leave url empty.
- If you cannot name a source for a claim, DO NOT include the claim. Do not soften it with "reportedly" or "some say". Drop it.
- No absolutes (instantly, always, everyone, proves) unless the source says exactly that. Never invent numbers, names or quotes.

SCRIPT RULES
1. HOOK: "hook_text" is burned into frame 1 and must appear within the first 2 seconds. It names one specific person or thing plus one concrete, impossible-sounding fact, max 11 words, uppercase not required. No intro, no title card, no "Did you know", no "Imagine", no date opener.
2. The narration's first sentence delivers that same moment aloud, in different words.
3. Narration is {wmin}-{wmax} words in total, short spoken sentences (6-10 words), no emojis, no hashtags, no stage directions.
4. Consequence sentences, not adjectives: every sentence states what happened because of, or despite, the previous one (but / therefore logic). Concrete numbers, objects, results. Avoid words like amazing, shocking, incredible, fascinating.
5. A twist around the middle. The last sentence is the reveal (the payoff of the hook), a finished sentence ending with a period. No "what do you think", no "subscribe".

Return JSON with these keys:
"topic": short topic label,
"title": YouTube title, max 60 chars, no clickbait lies,
"hook_text": the burned-in hook,
"narration": full narration text,
"fact_block": list of objects {{"id": 1, "claim": "...", "source": "named source with year", "url": "", "sentence_index": <0-based index of the narration sentence that states it>}} covering EVERY factual claim in the narration,
"shot_plan": list of 8-10 objects {{"sentence_range": [first_idx, last_idx], "visual": "what the viewer sees, concrete", "query": "1-3 word stock-footage search", "alt_query": "another 1-3 word query"}} that together cover all narration sentences in order, first shot starting at sentence 0 and showing the hook subject,
"caption": ONE line (max 90 chars) for the description, a different angle from the hook, must not repeat any 4 consecutive words of hook_text,
"hashtags": exactly 3 hashtags, most specific to this topic first, then broader (e.g. "#RubberHandIllusion", "#psychology", "#shorts")."""

STOP = set("the a an of and in on to for study experiment effect case illusion test how why what".split())
def norm_tokens(t):
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in STOP and len(w) > 2}

def fetch_covered():
    """Everything already made: used_topics.json, release titles (drafts included when a token is set), YouTube feed if CHANNEL_ID is set."""
    covered = list(json.loads(STATE.read_text())) if STATE.exists() else []
    repo = os.environ.get("GITHUB_REPOSITORY", "curious-mind-lab/shorts-factory")
    hdr = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GH_TOKEN"): hdr["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    try:
        for r in json.loads(http(f"https://api.github.com/repos/{repo}/releases?per_page=100", headers=hdr)):
            covered.append(r.get("name") or "")
    except Exception as e:
        print("release titles unavailable:", e, file=sys.stderr)
    cid = os.environ.get("YT_CHANNEL_ID")
    if cid:
        try:
            feed = http("https://www.youtube.com/feeds/videos.xml?channel_id=" + cid).decode()
            covered += re.findall(r"<media:title>(.*?)</media:title>", feed)
        except Exception as e:
            print("youtube feed unavailable:", e, file=sys.stderr)
    return [c for c in dict.fromkeys(covered) if c]

def is_duplicate(topic, title, covered):
    tt = norm_tokens(topic) | norm_tokens(title)
    for c in covered:
        ct = norm_tokens(c)
        if not ct or not tt: continue
        inter = len(tt & ct)
        if inter >= 2 and inter / min(len(tt), len(ct)) >= 0.5: return c
        if norm_tokens(topic) and norm_tokens(topic) <= ct: return c
    return None

def unused_fallbacks(covered):
    p = pathlib.Path("topics_fallback.json")
    items = json.loads(p.read_text()) if p.exists() else []
    return [t for t in items if not is_duplicate(t, t, covered)]

def sentences(text):
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x.strip()]
def count_words(t): return len(re.findall(r"[A-Za-z0-9'’-]+", t))

def drop_unsourced(s):
    """Remove narration sentences whose claim has no named source (drop, never soften)."""
    sents = sentences(s["narration"])
    bad = set()
    seen = set()
    for f in s.get("fact_block", []):
        i = f.get("sentence_index")
        if isinstance(i, int): seen.add(i)
        if not str(f.get("source", "")).strip() or len(str(f.get("source", "")).strip()) < 6:
            if isinstance(i, int): bad.add(i)
    if bad:
        print("dropping unsourced sentences:", sorted(bad))
        keep = [x for i, x in enumerate(sents) if i not in bad]
        s["narration"] = " ".join(keep)
        s["fact_block"] = [f for f in s["fact_block"] if f.get("sentence_index") not in bad]
        s["_dropped"] = len(bad)
    return s

def validate_script(s, covered):
    errs = []
    for k in ("topic", "title", "hook_text", "narration", "fact_block", "shot_plan", "caption", "hashtags"):
        if not s.get(k): return [f"missing {k}"]
    s = drop_unsourced(s)
    sents = sentences(s["narration"])
    w = count_words(s["narration"]); s["words"] = w
    if not WORDS_MIN <= w <= WORDS_MAX: errs.append(f"{w} words, need {WORDS_MIN}-{WORDS_MAX}")
    if not re.search(r'[.!?]["\']?$', s["narration"].strip()): errs.append("narration does not end on a full sentence")
    if re.match(r"(?i)\s*(did you know|imagine|have you ever|in \d{4})", s["narration"]): errs.append("banned opener")
    if re.match(r"(?i)\s*(did you know|imagine|have you ever|in \d{4})", s["hook_text"]): errs.append("banned hook opener")
    hw = count_words(s["hook_text"])
    if not 4 <= hw <= 12: errs.append(f"hook is {hw} words")
    if not re.search(r"\d", s["hook_text"]) and len(s["hook_text"].split()) < 5: errs.append("hook lacks a concrete fact")
    if len(s["hashtags"]) != 3 or not all(re.fullmatch(r"#\w+", h) for h in s["hashtags"]): errs.append("need exactly 3 hashtags")
    if len(s["caption"]) > 90 or "\n" in s["caption"]: errs.append("caption not one short line")
    hwords = re.findall(r"[a-z0-9]+", s["hook_text"].lower()); cap = " ".join(re.findall(r"[a-z0-9]+", s["caption"].lower()))
    for i in range(len(hwords) - 3):
        if " ".join(hwords[i:i + 4]) in cap: errs.append("caption repeats the hook"); break
    for f in s["fact_block"]:
        if not str(f.get("source", "")).strip(): errs.append("claim without source")
    dup = is_duplicate(s["topic"], s["title"], covered)
    if dup: errs.append(f"duplicate of existing: {dup}")
    # shot plan must cover all sentences in order
    exp = 0
    for sh in s["shot_plan"]:
        try: a, b = sh["sentence_range"]
        except Exception: errs.append("bad shot range"); break
        if a != exp or b < a: errs.append("shot plan does not cover sentences contiguously"); break
        exp = b + 1
    else:
        if exp != len(sents): errs.append(f"shot plan covers {exp} of {len(sents)} sentences")
    return errs

def pick_script(covered):
    fb = unused_fallbacks(covered)
    last_errs = []
    for attempt in range(10):
        prompt = RULES.format(used="; ".join(covered[-80:]) or "none", fallback="; ".join(fb[:15]) or "none", wmin=WORDS_MIN, wmax=WORDS_MAX)
        if last_errs: prompt += "\n\nYour previous attempt failed these checks, fix them: " + "; ".join(last_errs)
        s = gen_text(prompt)
        errs = validate_script(s, covered)
        print(f"attempt {attempt}: {s.get('topic')} ({s.get('words')} words) errors={errs}")
        if errs: last_errs = errs; continue
        ver = gen_text(
            "You are a strict fact checker. Below is narration for a short video with its claim/source list. Judge each claim: is it accurate AND is the named source real and does it actually say this? "
            "Return JSON {\"ok\": true/false, \"problems\": [strings], \"unsupported_sentence_indexes\": [ints]}. ok=false if a core claim is wrong, debunked, invented, disputed/failed replication, uses unsupported absolutes (instantly, always, everyone, proves), or a source looks made up. Minor rounding is acceptable.\n\nNARRATION:\n" + s["narration"] + "\nCLAIMS:\n" + json.dumps(s["fact_block"], ensure_ascii=False))
        print("fact check:", ver)
        if ver.get("ok") is True: return s
        last_errs = ["fact check failed: " + "; ".join(map(str, ver.get("problems", [])))[:300]]
    raise RuntimeError("no acceptable script after 10 attempts")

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

def fit_audio(wav, lo=DUR_MIN - 0.4, hi=DUR_MAX - 0.4):
    """Trim leading/trailing silence so narration starts at t=0, then nudge tempo (max +-8%) to land in 35-41 s."""
    t = pathlib.Path(wav); tmp = t.with_name("voice_trim.wav")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(t), "-af",
                    "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.1,areverse",
                    "-ar", "24000", "-ac", "1", str(tmp)], check=True)
    d = duration(tmp)
    target = min(max(d, lo + 0.3), hi - 0.3)
    if abs(target - d) > 0.05:
        f = d / target
        if not 0.92 <= f <= 1.08: raise RuntimeError(f"narration {d:.1f}s cannot be fitted to {DUR_MIN}-{DUR_MAX}s")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp), "-af", f"atempo={f:.4f}", str(t)], check=True)
    else:
        tmp.replace(t)
    return duration(t)

def ts_ass(t):
    h = int(t // 3600); m = int(t % 3600 // 60); sec = t % 60
    return f"{h}:{m:02d}:{sec:05.2f}"

def sentence_times(sents, total):
    """Start/end of each sentence, proportional to its words, over the narration length."""
    wc = [max(1, count_words(x)) for x in sents]; tot = sum(wc); t = 0.0; out = []
    for w in wc:
        d = (total) * w / tot; out.append((t, t + d)); t += d
    return out

def make_ass(script, total, path):
    sents = sentences(script["narration"]); times = sentence_times(sents, total)
    lines = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "",
             "[V4+ Styles]", "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
             "Style: Default,DejaVu Sans,86,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,5,60,60,0,1",
             "Style: Hook,DejaVu Sans,78,&H0000D7FF,&H000000FF,&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,7,3,8,60,60,260,1", "",
             "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]
    # hook is on frame 1 (t=0.00) and stays through the first 2 seconds; narration captions start below it, centred
    hook = " ".join(script["hook_text"].upper().split())
    hw = hook.split(); mid = (len(hw) + 1) // 2
    hook_txt = " ".join(hw[:mid]) + "\\N" + " ".join(hw[mid:]) if len(hw) > 5 else hook
    lines.append(f"Dialogue: 1,{ts_ass(0)},{ts_ass(HOOK_SECONDS + 0.2)},Hook,,0,0,0,,{hook_txt}")
    for sent, (t0, t1) in zip(sents, times):
        words = sent.split(); chunks, cur = [], []
        for w in words:
            cur.append(w)
            if len(cur) >= 3 or re.search(r"[.!?,]$", w): chunks.append(cur); cur = []
        if cur: chunks.append(cur)
        wt = [sum(len(w) + 2 for w in c) for c in chunks]; tw = sum(wt); t = t0
        for c, x in zip(chunks, wt):
            d = (t1 - t0) * x / tw
            lines.append(f"Dialogue: 0,{ts_ass(t)},{ts_ass(t + d)},Default,,0,0,0,,{' '.join(c).upper()}")
            t += d
    pathlib.Path(path).write_text("\n".join(lines), encoding="utf-8")

def local_clip(i, seconds, out):
    """SELFTEST only: synthetic moving footage so the render path can be tested without Pixabay."""
    cols = ["0x1f3a5f", "0x5f1f3a", "0x3a5f1f", "0x5f4b1f", "0x1f5f5a", "0x4b1f5f"]
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"gradients=s=1080x1920:c0={cols[i % 6]}:c1=0x101010:speed=0.05:d={seconds + 1}", "-t", str(seconds + 1),
                    "-an", "-c:v", "libx264", "-preset", "veryfast", str(out)], check=True)

def build(script, wav, outfile):
    total = duration(wav) + 0.4
    sents = sentences(script["narration"]); times = sentence_times(sents, duration(wav))
    work = OUT / "work"; work.mkdir(exist_ok=True)
    used_ids = set(); segs = []
    fallback_q = ["abstract light", "night city", "clouds", "ocean waves"]
    plan = script["shot_plan"]
    for i, sh in enumerate(plan):
        a, b = sh["sentence_range"]
        start = times[a][0] if i else 0.0
        end = times[min(b, len(times) - 1)][1] if i < len(plan) - 1 else total
        per = max(1.5, end - start)
        src = work / f"src{i}.mp4"; seg = work / f"seg{i}.mp4"
        if SELFTEST:
            local_clip(i, per, src)
        else:
            u = find_clip(sh["query"], used_ids) or find_clip(sh.get("alt_query") or "", used_ids) or find_clip(random.choice(fallback_q), used_ids)
            if not u: print("no clip for", sh["query"], file=sys.stderr); continue
            try: src.write_bytes(http(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=180))
            except Exception as e: print("download failed", sh["query"], e, file=sys.stderr); continue
        vf = ("scale=-2:2100,crop=1080:1920,eq=contrast=1.08:saturation=0.9:brightness=-0.05,"
              "vignette=PI/5,fps=30,format=yuv420p")
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(src), "-t", f"{per:.3f}", "-an",
                            "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", str(seg)])
        if r.returncode == 0: segs.append(seg)
    if len(segs) < 5: raise RuntimeError(f"only {len(segs)} clips")
    lst = work / "list.txt"; lst.write_text("".join(f"file '{s.resolve()}'\n" for s in segs))
    cat = work / "cat.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(cat)], check=True)
    ass = work / "cap.ass"; make_ass(script, duration(wav), ass)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(cat), "-i", str(wav),
                    "-vf", f"subtitles={ass}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(outfile)], check=True)

SELFTEST_SCRIPT = {
 "topic": "Rubber Hand Illusion selftest", "title": "Selftest render", "hook_text": "A fake rubber hand fooled 100 brains in minutes",
 "narration": "Strangers watched a rubber hand get stabbed, and flinched. Their own hand lay hidden under a table. Researchers stroked both hands in sync for a few minutes. The brain merged the two signals, therefore it claimed the rubber hand as its own. Volunteers then reported the fake hand felt like theirs. When a knife struck it, their skin sweat response jumped. Botvinick and Cohen published this in Nature in 1998. Later scans showed the premotor cortex lighting up during the illusion. The body, it turns out, is a belief your brain keeps updating. Change the evidence, and you change who owns the hand.",
 "fact_block": [{"id": 1, "claim": "rubber hand illusion", "source": "Botvinick & Cohen, Nature, 1998", "url": "", "sentence_index": 6}],
 "shot_plan": [{"sentence_range": [0, 1], "visual": "rubber hand on table", "query": "hand table", "alt_query": "hands"}, {"sentence_range": [2, 3], "visual": "brush stroking", "query": "paintbrush", "alt_query": "brush"},
               {"sentence_range": [4, 5], "visual": "needle", "query": "needle", "alt_query": "knife"}, {"sentence_range": [6, 7], "visual": "brain scan", "query": "brain scan", "alt_query": "mri"},
               {"sentence_range": [8, 9], "visual": "silhouette", "query": "silhouette", "alt_query": "man shadow"}],
 "caption": "Your sense of owning a body part is a trick of timing.", "hashtags": ["#RubberHandIllusion", "#psychology", "#shorts"]}

def main():
    covered = fetch_covered()
    print("already covered:", covered)
    wav = OUT / "voice.wav"
    video = OUT / "video.mp4"
    s = None
    for attempt in range(3):
        cand = dict(SELFTEST_SCRIPT) if SELFTEST else pick_script(covered)
        cand["words"] = count_words(cand["narration"])
        tts(cand["narration"], wav)
        try:
            fit_audio(wav); s = cand; break
        except RuntimeError as e:
            print("audio length rejected:", e, file=sys.stderr); covered.append(cand["topic"])
    if s is None: raise RuntimeError("could not produce narration inside 35-41 s")
    build(s, wav, video)
    vd = duration(video)
    if not DUR_MIN <= vd <= DUR_MAX: raise RuntimeError(f"final video {vd:.1f}s outside {DUR_MIN}-{DUR_MAX}s")
    srcs = []
    for f in s["fact_block"]:
        line = f["source"] + (" - " + f["url"] if f.get("url") else "")
        if line not in srcs: srcs.append(line)
    tags = " ".join(s["hashtags"])
    desc = (s["caption"] + "\n\nSources:\n- " + "\n- ".join(srcs) +
            "\n\nStock footage: Pixabay. Narration is AI-generated.\n" + tags)
    meta = {"title": s["title"], "description": desc, "caption": s["caption"], "hook_text": s["hook_text"], "hashtags": s["hashtags"],
            "tags": [h.lstrip("#") for h in s["hashtags"]], "topic": s["topic"], "duration": vd, "words": s["words"],
            "narration": s["narration"], "fact_block": s["fact_block"], "shot_plan": s["shot_plan"], "sources": srcs}
    (OUT / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    if not SELFTEST:
        used = json.loads(STATE.read_text()) if STATE.exists() else []
        used.append(s["topic"]); STATE.write_text(json.dumps(used, indent=1))
    print(json.dumps(meta, indent=1)[:2500])

if __name__ == "__main__":
    main()
