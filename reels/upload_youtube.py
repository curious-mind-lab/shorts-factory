#!/usr/bin/env python3
"""Upload out/video.mp4 + out/meta.json to YouTube as PRIVATE.

Privacy is hard-coded to private: Elsayed publishes every upload himself. Nothing here can make a
video public. If the OAuth secrets are missing the step fails loudly rather than skipping, so a run
never ends with a reel that nobody notices was never uploaded.
"""
import json, os, pathlib, re, sys, urllib.error, urllib.parse, urllib.request

OUT = pathlib.Path("out")
PRIVACY = "private"


def need(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit(f"::error::missing secret {name} - YouTube upload cannot run. "
                 f"Add it in Settings > Secrets and variables > Actions.")
    return v


def access_token():
    body = urllib.parse.urlencode({
        "client_id": need("YT_CLIENT_ID"),
        "client_secret": need("YT_CLIENT_SECRET"),
        "refresh_token": need("YT_REFRESH_TOKEN"),
        "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["access_token"]


def start_upload(token, meta, size):
    body = json.dumps({
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta.get("tags", [])[:15],
            "categoryId": "22",
            "defaultLanguage": "ar",
            "defaultAudioLanguage": "ar",
        },
        "status": {"privacyStatus": PRIVACY, "selfDeclaredMadeForKids": False},
    }).encode()
    req = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        data=body,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.headers["Location"]


def send_bytes(url, path, token):
    data = path.read_bytes()
    req = urllib.request.Request(url, data=data, method="PUT",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "video/mp4",
                                          "Content-Length": str(len(data))})
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.loads(r.read())


def expected_channel():
    """The reel channel. An account can hold several channels, so the OAuth token decides where an
    upload lands - never trust that: refuse to upload unless the token is bound to this channel."""
    v = os.environ.get("YT_CHANNEL_ID", "").strip()
    if not v:
        sys.exit("::error::YT_CHANNEL_ID is not set - refusing to upload without knowing which "
                 "channel the token must be bound to.")
    return v


def token_channel(token):
    req = urllib.request.Request(
        "https://www.googleapis.com/youtube/v3/channels?part=id,snippet&mine=true",
        headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=60) as r:
        items = json.loads(r.read()).get("items", [])
    if not items:
        return None, None
    return items[0]["id"], items[0].get("snippet", {}).get("title")


def check(token, vid):
    req = urllib.request.Request(
        f"https://www.googleapis.com/youtube/v3/videos?part=snippet,status&id={vid}",
        headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read())
    if not d.get("items"):
        raise RuntimeError("uploaded video not readable back from the API")
    item = d["items"][0]
    return item["snippet"]["title"], item["status"]["privacyStatus"]


def video_channel(token, vid):
    req = urllib.request.Request(
        f"https://www.googleapis.com/youtube/v3/videos?part=snippet&id={vid}",
        headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=60) as r:
        items = json.loads(r.read()).get("items", [])
    return (items[0]["snippet"].get("channelId") if items else None), None


STATE = pathlib.Path(__file__).resolve().parent / "state.json"
AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def ar_digits(n):
    return str(n).translate(AR_DIGITS)


def posted_before(meta):
    """Two independent checks that this exact verse range has never been posted.

    1. the repo ledger, which is the record of every video this pipeline uploaded;
    2. the channel itself, read back from YouTube, in case a ledger commit was ever lost.
    The second is what makes the guarantee survive a bad merge or a dropped push."""
    surah = int(meta["surah"])
    first, last = int(meta["ayah_first"]), int(meta["ayah_last"])

    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    for e in st.get("published", []):
        if int(e["surah"]) != surah:
            continue
        a, b = int(e.get("first_ayah", 1)), int(e.get("last_ayah", 0))
        if not (last < a or first > b):        # any overlap is a repeat, not just an exact match
            return (f"the ledger already has surah {surah} ayahs {a}-{b} "
                    f"({e.get('video_id')}), which overlaps {first}-{last}")
    return None


RANGE_RE = re.compile(r"\((\d+)\)\s*\u2014\s*\u0627\u0644\u0622\u064a\u0627\u062a\s*([\u0660-\u0669]+)"
                      r"(?:\s*\u2013\s*([\u0660-\u0669]+))?")
UN_AR = str.maketrans("\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669", "0123456789")


def posted_ranges(description):
    """(surah, first, last) for every range marker in a video description we wrote."""
    out = []
    for su, a, b in RANGE_RE.findall(description or ""):
        first = int(a.translate(UN_AR))
        last = int(b.translate(UN_AR)) if b else first
        out.append((int(su), first, last))
    return out


def duplicate_on_channel(tok, meta):
    """Look for the same surah+range marker in the channel's own recent uploads."""
    surah = int(meta["surah"])
    first, last = int(meta["ayah_first"]), int(meta["ayah_last"])
    rng = ar_digits(first) if first == last else f"{ar_digits(first)}\u2013{ar_digits(last)}"
    marker = f"({surah}) \u2014 \u0627\u0644\u0622\u064a\u0627\u062a {rng}"

    ch = get(tok, "/channels?part=contentDetails&mine=true").get("items", [])
    if not ch:
        return None
    pl = ch[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = get(tok, f"/playlistItems?part=contentDetails&playlistId={pl}&maxResults=50")
    ids = [i["contentDetails"]["videoId"] for i in items.get("items", [])]
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        for v in get(tok, f"/videos?part=snippet&id={','.join(chunk)}").get("items", []):
            desc = v["snippet"].get("description") or ""
            if marker in desc:
                return f"https://youtu.be/{v['id']} already carries {marker}"
            for su, a, b in posted_ranges(desc):
                if su == surah and not (last < a or first > b):
                    return (f"https://youtu.be/{v['id']} already has surah {su} ayahs {a}-{b}, "
                            f"which overlaps {first}-{last}")
    return None


def get(tok, path):
    req = urllib.request.Request("https://www.googleapis.com/youtube/v3" + path,
                                 headers={"Authorization": "Bearer " + tok})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def main():
    video = OUT / "video.mp4"
    meta = json.loads((OUT / "meta.json").read_text(encoding="utf-8"))
    if not video.exists():
        sys.exit("::error::out/video.mp4 missing")
    token = access_token()
    want = expected_channel()
    got, title = token_channel(token)
    if not got:
        sys.exit("::error::the OAuth token is not bound to any YouTube channel")
    print(f"[yt] token is bound to {got} ({title})")
    if want and got != want:
        sys.exit(f"::error::token is bound to {got} but the reel channel is {want}. "
                 f"Refusing to upload: the reel would land on the wrong channel.")
    dupe = posted_before(meta) or duplicate_on_channel(token, meta)
    if dupe:
        sys.exit(f"::error::refusing to upload a repeat: {dupe}")
    print(f"[yt] surah {meta['surah']} ayahs {meta['ayah_first']}-{meta['ayah_last']} "
          f"is new: no ledger entry, nothing on the channel")
    url = start_upload(token, meta, video.stat().st_size)
    print(f"[yt] uploading {video.stat().st_size / 1e6:.1f} MB as {PRIVACY}")
    try:
        res = send_bytes(url, video, token)
    except urllib.error.HTTPError as e:
        sys.exit(f"::error::upload failed: HTTP {e.code} {e.read().decode()[:400]}")
    vid = res.get("id")
    if not vid:
        sys.exit(f"::error::upload returned no video id: {json.dumps(res)[:400]}")
    title, privacy = check(token, vid)
    got2, _ = video_channel(token, vid)
    if want and got2 != want:
        sys.exit(f"::error::uploaded video {vid} landed on channel {got2}, expected {want}")
    if privacy != PRIVACY:
        sys.exit(f"::error::privacy is {privacy}, expected {PRIVACY}")
    print(f"[yt] https://youtu.be/{vid} | {privacy} | {title}")
    (OUT / "youtube.json").write_text(json.dumps(
        {"video_id": vid, "url": f"https://youtu.be/{vid}", "privacy": privacy, "title": title},
        ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
