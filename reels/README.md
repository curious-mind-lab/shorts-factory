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
