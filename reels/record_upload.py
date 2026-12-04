#!/usr/bin/env python3
"""Fold today's upload into the rotation ledger, with the video id.

Runs only after a successful upload, so a day that fails is retried rather than skipped."""
import json, pathlib, time

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "state.json"


def load(p):
    return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))


def main():
    state = load(STATE) if STATE.exists() else {"order_index": 0, "ayah_cursor": 1, "published": []}
    nxt = load("out/state_next.json")
    yt = load("out/youtube.json")
    meta = load("out/meta.json")

    entry = {"surah": int(meta["surah"]), "first_ayah": int(meta["ayah_first"]),
             "last_ayah": int(meta["ayah_last"]), "video_id": yt["video_id"],
             "privacy": yt.get("privacy", "private"), "on": time.strftime("%Y-%m-%d")}
    published = state.get("published") or []
    same = [e for e in published
            if int(e["surah"]) == entry["surah"]
            and int(e.get("first_ayah", 1)) == entry["first_ayah"]
            and int(e.get("last_ayah", 0)) == entry["last_ayah"]]
    if same:
        same[0].update(entry)
        print(f"[ledger] updated existing entry {entry['surah']} {entry['first_ayah']}-{entry['last_ayah']}")
    else:
        published.append(entry)
        print(f"[ledger] recorded {entry['surah']} {entry['first_ayah']}-{entry['last_ayah']} "
              f"{entry['video_id']}")

    state["published"] = published[-400:]
    state["order_index"] = nxt["order_index"]
    state["ayah_cursor"] = nxt["ayah_cursor"]
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[ledger] {len(state['published'])} posted video(s); next: order_index "
          f"{state['order_index']} cursor {state['ayah_cursor']}")


if __name__ == "__main__":
    main()
