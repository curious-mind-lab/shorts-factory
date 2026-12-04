# reels/ — daily Quran reel

One vertical 1080x1920 reel a day: Quran text and recitation from AlQuran Cloud, captions burned in
with ffmpeg, title/description/tags from Gemini, uploaded to YouTube as **private**.

## What runs

`.github/workflows/reels-daily.yml`, 8 PM Cairo time (two UTC crons + a Cairo-hour gate so it stays
8 PM across Egyptian DST). Manual run: Actions -> daily-quran-reel -> Run workflow, optionally with a
surah number.

| Step | File | Notes |
| --- | --- | --- |
| pick today's ayahs, fetch text + recitation, render, write `out/meta.json` | `render.py` | |
| upload `out/video.mp4` as private | `upload_youtube.py` | refuses anything but private |
| publish `video.mp4` + `meta.json` on the `reels-preview` branch | workflow | fetchable without login |
| advance the rotation | workflow | `reels/state.json`, only after a successful upload |

## Sources

- Text: `api.alquran.cloud` edition `quran-uthmani`.
- Recitation: `cdn.islamic.network/quran/audio` edition `ar.alafasy` (Mishary Rashid Alafasy).
- Translation (description only): edition `en.sahih`.
- Background video: Pixabay API, vertical, `PIXABAY_API_KEY`.

## The rule that is not negotiable

Every Arabic character on screen and in the description comes from AlQuran Cloud, verbatim. Gemini
only writes the title, one framing line and tags, and its output is rejected if it uses Uthmani
marks, promises (healing, provision, forgiveness), or re-quotes/paraphrases an ayah. If the API is
unreachable the run fails; there is no generated fallback text anywhere in this pipeline.

## Secrets

`GEMINI_API_KEY`, `PIXABAY_API_KEY` (already set for the shorts factory), plus `YT_CLIENT_ID`,
`YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN` for the upload.

## Local run

    GEMINI_API_KEY=... PIXABAY_API_KEY=... python3 reels/render.py --surah 112

Without the keys it still renders: template metadata and a procedural glow background.

## Channel rules (تلاوة وسكينة)

These are the user's standing rules for this channel. They are part of the pipeline, not advice.

**The look, the hook and the description template are a starting baseline, not a fixed law.** They
are reviewed weekly and changed flexibly from the analytics and the manager's Friday Weekly Action
Plan. An entry in that plan overrides any of the three, and when it does, update the matching rule
here in the same week so the pipeline and the record agree.

- **Identity is fixed.** Amiri, Uthmani text from AlQuran Cloud, white verse on the dark scrim,
  head line = surah name and ayah range, foot line = reciter, ayah number in the corner (long
  form only). Backgrounds come from the same pool every day. Nothing about this look changes
  from video to video.
- **No intro on a short.** `LEAD = 0.3`: the recitation starts almost immediately and the verse is
  the hook of the first three seconds.
- **Titles never repeat.** `normalise_title()` compares titles on Arabic letters only, the last 30
  titles are passed into the metadata prompt, and a model answer that repeats one is rejected and
  retried. The title is stored in `state.json` with each entry so the next run knows it.
- **Descriptions use one template.** Verse text with its numbers, then `سورة X — الآيات a–b` (long)
  or `English (n) — الآيات a–b` (short), the Sahih translation, and the source + reciter line:
  `النص القرآني: AlQuran Cloud (quran-uthmani) · التلاوة: مشاري راشد العفاسي`.
- **Review Queue before publishing.** Every video gets a row (Item ID `TS-SH-nn` for shorts) before
  it is reviewed. Drive gets `<ItemID>_720p.mp4` for review and `<ItemID>_1080p.mp4` as the master,
  in the channel's dated folder. A long video also needs a thumbnail image in the same folder.
  Status goes Pending Review → Approved → Published, and Published is set only after the live video
  is verified public. The GitHub run does the render and the private upload only; the Drive copy and
  the queue row are done by the daily 20:20 Cairo post-run wake, because the runner has no Google
  credential and the repo is public.
- **Read the manager's notes first.** Before each day's production, read the Urgent Manager Notes
  at the end of the `Channels & Summary` tab in the review sheet. Act on anything addressed to this
  channel, set the row to Seen when it is read and Done when it is executed, and answer in the
  Agent Reply column. Anything that must reach the manager — a finding, a blocker, a question —
  goes into that same section, short, with the channel name in front: the manager reads the sheet
  hourly. The daily run is automated and cannot read the sheet, so a note that must change a run
  has to arrive before 20:00 Cairo.
- **Drive uploads cap at 25 MiB (26,214,400 bytes).** Measured, not assumed: a 30 MB file is
  refused with "file exceeds 26214400 byte limit". The reels are 5-8 MB so they fit; a ten-minute
  long-form master will not, and neither will a 720p review copy at the reel's bitrate, so the long
  form needs a lighter review encode: 720p at CRF 28, and if that is still over 25 MiB, split into
  numbered parts (`TS-LG-01_720p_part1.mp4`, part 2, ...) linked from the same row. Decided with the
  user's agent on 2026-12-05.
- **Repeated feedback changes this file.** If the same note comes back twice in Needs Edit, fix the
  rule here before producing the next batch, not just the video it was about.
