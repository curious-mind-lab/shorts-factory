#!/usr/bin/env python3
"""Upload out/video.mp4 + out/meta.json to YouTube as PRIVATE.

Privacy is hard-coded to private: Elsayed publishes every upload himself. Nothing here can make a
video public. If the OAuth secrets are missing the step fails loudly rather than skipping, so a run
never ends with a reel that nobody notices was never uploaded.
"""
import json, os, pathlib, sys, urllib.error, urllib.parse, urllib.request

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
