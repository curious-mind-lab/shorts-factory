#!/usr/bin/env python3
"""Flip one uploaded reel from private to public, on the bound channel only.

Runs from the publish-reel workflow with an explicit video id. It never uploads, never touches
another video, and it reads the video back after the change so the run fails unless YouTube
reports it public."""
import json, os, pathlib, sys, time, urllib.parse, urllib.request

API = "https://www.googleapis.com/youtube/v3"


def need(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit(f"::error::missing {name}")
    return v


def token():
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


def get(tok, path):
    req = urllib.request.Request(API + path, headers={"Authorization": "Bearer " + tok})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def main():
    vid = need("VIDEO_ID")
    want = need("YT_CHANNEL_ID")
    tok = token()

    ch = get(tok, "/channels?part=id,snippet&mine=true").get("items", [])
    if not ch:
        sys.exit("::error::token is bound to no channel")
    if ch[0]["id"] != want:
        sys.exit(f"::error::token is bound to {ch[0]['id']}, expected {want}; refusing to publish")

    items = get(tok, f"/videos?part=snippet,status&id={vid}").get("items", [])
    if not items:
        sys.exit(f"::error::video {vid} not readable by this token")
    v = items[0]
    if v["snippet"]["channelId"] != want:
        sys.exit(f"::error::video belongs to {v['snippet']['channelId']}, not {want}")
    print(f"[publish] {vid} | {v['snippet']['title']} | before: {v['status']['privacyStatus']}")
    if v["status"]["privacyStatus"] == "public":
        print("[publish] already public")
        return

    st = v["status"]
    body = json.dumps({"id": vid, "status": {
        "privacyStatus": "public",
        "license": st.get("license", "youtube"),
        "embeddable": st.get("embeddable", True),
        "publicStatsViewable": st.get("publicStatsViewable", True),
        "selfDeclaredMadeForKids": st.get("selfDeclaredMadeForKids", False),
    }}).encode()
    req = urllib.request.Request(f"{API}/videos?part=status", data=body, method="PUT",
                                 headers={"Authorization": "Bearer " + tok,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        print("[publish] api said:", r.read().decode()[:400])

    after = "private"
    for _ in range(6):                 # the read-back can lag the write by a moment
        after = get(tok, f"/videos?part=status&id={vid}")["items"][0]["status"]["privacyStatus"]
        if after == "public":
            break
        time.sleep(3)
    print(f"[publish] after: {after}")
    if after != "public":
        sys.exit(f"::error::YouTube reports {after}, not public")
    print(f"[publish] https://youtu.be/{vid} is public on {want}")


if __name__ == "__main__":
    main()
