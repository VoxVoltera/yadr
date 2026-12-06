# YADR (yet another DVD ripper): spec

A desktop app that reads a DVD, collapses its mess of titles into **the movie** (with version, audio and subtitle choices) and **extras**, and lets the user **play** (mpv) or **export** (ffmpeg → MKV) any of them.

Test disc: a commercial bonus disc (PAL, 4:3, 74 titles). Its IFO files and scan JSON live in the git-ignored `tests/fixtures/` (never commit or package them). The real disc may be in the drive at `/dev/sr0`, but the drive is flaky (USB). Never depend on it for unit tests.

## Stack (decided; do not change)

> **Superseded by section 5 (version 3, native GTK4 UI).** The stack, HTTP API, `--browser` mode and `yadr/ui/` web files described in sections 1–4 are replaced there. Everything else in sections 1–4 (disc parsing, backend behaviour, the design and motion) still holds unless section 5 changes it.

- Python 3 stdlib only, plus PyGObject (`gi`: Gtk 3.0 + WebKit2 4.1, already installed). No pip installs.
- The UI is HTML/CSS/JS in `yadr/ui/`, served by a local `http.server.ThreadingHTTPServer` on `127.0.0.1` with a random port. It's shown in a GTK window holding a WebKit2 WebView. `--browser` opens the system browser instead (for dev and testing).
- External tools: `ffmpeg`/`ffprobe` (has the `dvdvideo` demuxer; libdvdcss handles CSS), `mpv`, `udisksctl`, `lsblk`, `eject`, `xdg-open`, `zenity` (folder picker in `--browser` mode).
- Layout:
  ```
  yadr/__init__.py
  yadr/disc.py      IFO parsing + collapse (pure, no subprocess)
  yadr/app.py       server, drive watcher, thumbnail worker, jobs, window
  yadr/ui/index.html, yadr/ui/style.css, yadr/ui/app.js
  yadr/__main__.py  -> app.main()
  bin/yadr (executable launcher: python3 -m yadr "$@")
  tests/test_disc.py, tests/fixtures/...
  ```
  Run tests with `python3 -m unittest discover -s tests -v` from the repo root.

## 1. `yadr/disc.py`: parse + collapse

`scan(video_ts_dir: str, label: str) -> dict`. Reads `VIDEO_TS.IFO` and `VTS_xx_0.IFO` (fall back to the `.BUP` file if an IFO can't be read). Returns the Disc JSON below. It must also work on a directory that has only IFO files (the fixture).

### IFO facts (all big-endian; sector = 2048 bytes)
- VMG `VIDEO_TS.IFO`: `0xC4` u32 = sector of TT_SRPT. TT_SRPT: u16 title count, then 12-byte entries starting at +8: `[0]` u8 type, `[1]` u8 angles, `[2:4]` u16 chapters, `[6]` u8 VTS number, `[7]` u8 VTS title number (ttn), `[8:12]` u32 absolute start sector of that VTS.
- VTS `VTS_nn_0.IFO`: `0xC4` u32 = VTSTT_VOBS start sector (relative to the VTS start); `0xC8` u32 = sector of VTS_PTT_SRPT; `0xCC` u32 = sector of VTS_PGCIT.
  - `0x200` 2 bytes video attrs: byte0 bits 5-4 standard (0 NTSC, 1 PAL), bits 3-2 aspect (0 → "4:3", 3 → "16:9").
  - `0x202` u16 audio count; `0x204 + 8*i` 8-byte audio attrs: byte0 bits 7-5 coding (0 AC-3, 2 MPEG-1, 3 MPEG-2, 4 LPCM, 6 DTS); byte1 bits 2-0 = channels-1; bytes 2-3 = ISO 639-1 lang (two NULs or spaces = unlabeled); byte5 = code extension (2 "Audio description", 3 "Director's commentary", 4 "Commentary").
  - `0x254` u16 subpicture count; `0x256 + 6*i` 6-byte attrs: bytes 2-3 lang; byte5 extension (2 "Large", 3 "Children", 5/6/7 "Captions", 9 "Forced", 13/14/15 "Commentary").
  - VTS_PTT_SRPT: u16 title count; u32 end address at +4; u32 offsets (relative to the table) at +8 per title. Each title's PTT entries are 4 bytes (u16 PGCN, u16 PGN) running until the next title's offset (or end address + 1 for the last one).
  - VTS_PGCIT: u16 PGC count; 8-byte entries at +8, and the u32 at entry+4 is the PGC offset relative to PGCIT.
  - PGC: `+3` u8 cell count; `+4` 4-byte BCD playback time (hh mm ss ff; frame byte bits 7-6: 3 = 30 fps, else 25; low 6 bits BCD frames); `+0x0C` 8× u16 audio control (bit15 = available, bits 11-8 = stream number n); `+0x1C` 32× u32 subpicture control (bit31 = available; bits 28-24 = stream number for 4:3 video, bits 20-16 for 16:9 wide); `+0xE8` u16 offset to the cell playback table. Each cell is 24 bytes: `+4` BCD time, `+8` u32 first sector, `+0x14` u32 last sector (relative to VTSTT_VOBS).
- ffmpeg stream ids: audio AC-3 `0x80+n`, DTS `0x88+n`, LPCM `0xA0+n`, MPEG `0xC0+n`; subtitles `0x20+n`. Verified on the disc: title 5 → audio 0x80 eng, 0x81 spa; subs 0x20 eng, 0x21 spa.

### Per title
duration = sum of the playback times of the PGCs used by the title (the unique PGCNs in its PTT list). pgcCount = number of unique PGCs. cells = (absStart, absEnd, seconds) where abs = vtsStart + vtsttVobs + cellSector. sizeBytes = sum of (end-start+1) × 2048. Audio and subs = the streams marked available in the title's first PGC, using the VTS attrs.

### Collapse rules (in this order)
1. **Significant cells** = cells ≥ 3 s. (Disc authors pad titles with ~1 s black cells.)
2. **Interactive**: `pgcCount > 1`, or average bitrate < 1.0 Mbps (sizeBytes×8 / duration). These are games, still galleries and menus. They go to `other`, `exportable: false` (ffmpeg's dvdvideo demuxer can't linearize them). They're still playable in mpv.
3. **Blips**: titles < 15 s go to `other`.
4. **Duplicates**: titles with identical significant-cell sets → keep the lowest-numbered one and list the others in its `aliases`.
5. **Movie**: the longest remaining title, but only if ≥ 60 min. **Versions** = other remaining titles with duration ≥ 75 % of the movie's that share ≥ 50 % of its significant sectors, or that are in a different VTS with a different aspect and a duration within 10 %. `versionLabel`: aspect when the aspects differ ("Widescreen" for 16:9, "Full screen" for 4:3); otherwise the duration as "1 h 31 min". No title ≥ 60 min → `movie: null`, `kind: "bonus"`.
6. **Collections** (play-all titles): title A is a collection when ≥ 2 other remaining titles each have ≥ 90 % of their significant sectors covered by A's significant sectors. Each candidate must also be ≤ 60 % of A's duration (without that, near-equal titles 22-24 would cover each other). `parts` = those candidates that are not collections themselves, ordered by where their first significant cell appears in A. Collections are never parts: title 4 is a top-level collection, and its clips are parts of both 3 and 4. A title can be a part of several collections. Scene selections (titles whose significant sectors are ≥ 90 % covered by the movie, and that are not versions) are listed in `movie.main.scenes` and are not in extras.
7. **Extras** = remaining titles (collections with their parts nested; titles that are parts appear only nested), sorted by title number.

### Disc JSON
```json
{
  "id": "sha1 hex of VIDEO_TS.IFO bytes + label, first 16 chars",
  "label": "Some_Disc_Label",
  "title": "Some Disc Label",
  "standard": "PAL",
  "kind": "movie | bonus",
  "titleCount": 74,
  "capacitySectors": 2295104,
  "usedSectors": 0,
  "movie": {"main": "Item", "versions": ["Item with versionLabel"]},
  "extras": ["Item | Collection"],
  "other": ["Item"]
}
```
- `title`: label with `_` → space; if it's all caps, title-case it.
- `capacitySectors`: 2295104 (single layer), or 4171712 when usedSectors exceeds that. `usedSectors` = max absEnd over all titles + 1.
- **Item**: `{"type":"item","title":5,"defaultName":"Title 5","duration":88.68,"chapters":2,"sizeBytes":…,"aspect":"4:3","interactive":false,"exportable":true,"aliases":[],"extents":[[abs0,abs1],…],"audio":[{"id":"0x80","lang":"en","language":"English","codec":"AC-3","channels":2,"note":null}],"subs":[{"id":"0x20","lang":"en","language":"English","note":null}]}`. `extents` = merged significant-cell ranges (used for the disc map). Unlabeled lang → `lang: ""`, `language: "Unlabeled"`. Include a ~30-language ISO 639-1 → English name table plus a 639-1 → 639-2 helper (`iso3("en") == "eng"`) for mpv.
- **Collection**: an Item with `"type":"collection"` and `"parts":[Item…]`, `defaultName: "Play all"`.
- Movie main `defaultName` = disc title, and `scenes` = sorted title numbers of the scene selections (rule 5); versions = `"<disc title> (<versionLabel>)"`.

### Expected on the fixture (put these in tests)
- `kind == "bonus"`, `movie is None`, `titleCount == 74`, `standard == "PAL"`.
- Title 3 is a collection whose parts include titles 5–19 (in that order). Title 53 is a collection with parts 54–60. Title 62 is a collection with parts 63–70. Title 4 is a top-level collection with parts 5, 6, 7, 8, 9, 12, 15 (shared with 3).
- Titles 1, 2, 26–34, 35, 36 (multi-PGC) are in `other` with `exportable: false`.
- Title 5 audio ids `["0x80","0x81"]` with languages English/Spanish; subs `["0x20","0x21"]`.
- No title number appears in both `extras` (top level or nested) and `other`. Every title 1–74 appears somewhere (as a top-level extra, a part, an alias, or in other).
- Collection-detection unit test on synthetic data, plus a movie/versions test on synthetic data (build fake title dicts; structure `disc.py` so the collapse step is a pure function over parsed titles).
- Also write a scan-output JSON next to the IFO fixture for UI development.

## 2. `yadr/app.py`: backend

### HTTP API
JSON in, JSON out. Every `/api/*` request must carry header `X-YADR-Token: <token>` (random per launch, passed to the page as `?t=<token>`), or it gets 403. Static files from `yadr/ui/` don't need the token. Bind 127.0.0.1 only.
- `GET /api/state` → `{"drives":[{"device":"/dev/sr0","label":"…","hasDisc":true}], "scan":{"status":"nodrive|nodisc|scanning|ready|error","error":null,"disc":Disc|null}, "names":{"5":"Origins"}, "thumbs":[5,6,…], "jobs":[Job], "playing":null|{"title":5}}`. The UI polls this every 1 s.
- `POST /api/scan` → rescan now.
- `GET /api/thumb/<discId>/<title>.jpg` → image, or 404.
- `POST /api/play {"title":5,"audio":"0x81"|null,"sub":"0x20"|null}` → launches `mpv --dvd-device=<dev> dvd://<title-1>` (mpv numbers titles from 0; verified). Select tracks by the matching mpv track: verify on the real disc how mpv numbers DVD audio/sub tracks (run mpv with `--frames=1 --vo=null --ao=null` and read its track list), then pick `--aid`/`--sid` accordingly. `sub: null` → `--sid=no`. One mpv at a time: a new play kills the old one.
- `POST /api/export {"title":5,"quality":"original|h264|h265","audio":["0x80"],"subs":["0x20"],"dir":"/home/u/Videos","filename":"Origins"}` → queues a Job; returns it.
- `POST /api/jobs/<id>/cancel`, `POST /api/jobs/<id>/reveal` (xdg-open the folder).
- `POST /api/rename {"title":5,"name":"Origins"}` → persisted in `~/.local/share/yadr/names.json` keyed by disc id. An empty name clears it.
- `POST /api/choose-folder {"start":"…"}` → `{"dir": "…"|null}`. In window mode, use a `Gtk.FileChooserNative` (SELECT_FOLDER) run on the GTK main thread via `GLib.idle_add`, and wait with an Event. In browser mode, use `zenity --file-selection --directory`.
- `POST /api/eject` → `eject <device>`.

### Drive watcher (background thread, every 2 s)
`lsblk -J -o NAME,TYPE,LABEL,MOUNTPOINTS` → devices with `type == "rom"`. A disc is present when a label exists. When a disc appears (or the label changes): mount it if needed (`udisksctl mount -b`, then re-read the mountpoint), then `disc.scan(<mount>/VIDEO_TS, label)` → status `ready`. When the drive or disc disappears → `nodrive`/`nodisc`, and running jobs fail with a clear message. If the scan raises an error → `error` with the message. The drive is known to drop off USB, so this must never crash the thread.

### Thumbnails (background thread, serial: there's only one drive)
Cache in `~/.cache/yadr/<discId>/<title>.jpg`. Order: movie main, versions, extras in order, then collection parts. Skip interactive titles. Command:
`ffmpeg -nostdin -hide_banner -loglevel error -f dvdvideo -title N [-chapter_start C] -i <dev> -ss S -frames:v 1 -vf "scale=320:-2:out_range=pc,format=yuvj420p" -q:v 3 -y out.jpg`
(Without the `out_range/format` part the mjpeg encoder fails on some titles.) For the movie use `C = max(2, chapters//4)`, `S = 5`. Otherwise use no chapter_start and `S = min(4, duration/2)`; that lands on the title card for this disc's extras. Time out at 60 s per thumbnail. A failure is logged and skipped. Pause while an export job is running (shared drive lock).

### Export jobs (serial queue; shared drive lock)
Job: `{"id","title","name","quality","path","status":"queued|running|done|failed|cancelled","progress":0..1,"speed":"4.4x","eta":seconds|null,"error":null}`.
- Output: `<dir>/<sanitized filename>.mkv`. Strip `/` and control chars, max 200 chars, `mkdir -p` the dir. If the file exists, use `"<name> (2).mkv"` and so on. Write to `<final>.part` with `-f matroska`, rename on success, and delete the `.part` on failure or cancel.
- Base: `ffmpeg -nostdin -hide_banner -loglevel error -f dvdvideo -title N -i <dev> -map 0:v:0 [-map 0:i:<id> for each audio] [-map 0:i:<id> for each sub] -metadata title=<name> -disposition:a:0 default -progress pipe:1 -nostats -f matroska -y <part>`
- original: `-c copy`. h264: `-vf bwdif=deint=interlaced -c:v libx264 -crf 20 -preset medium -c:a copy -c:s copy`. h265: same with `-c:v libx265 -crf 22 -preset medium -x265-params log-level=error`.
- Progress = `out_time_us` / (duration × 1e6), clamped. Speed comes from `speed=`. ETA = remaining media seconds / speed.
- Cancel = terminate ffmpeg, wait, delete the part file.
- Non-exportable titles → 400.
- Verified: an original-quality export of title 5 (1:28) takes ~20 s and gives a valid MKV with eng audio + eng dvd_subtitle.

### Window / main
`python3 -m yadr [--browser] [--port N]`. Start the server thread, watcher and thumbnail worker. Window mode: `Gtk.Window` titled "YADR", 1180×780, min 900×600, holding a `WebKit2.WebView` that loads `http://127.0.0.1:<port>/?t=<token>`. Closing the window quits (stop mpv/ffmpeg children and delete .part files). Browser mode: print the URL and open it; Ctrl+C quits cleanly. If `gi` can't be imported, fall back to browser mode with a message.

## 3. UI (`yadr/ui/`): design spec

**Who and what for:** someone with a shelf of DVDs who wants a file or a quick watch without decoding VIDEO_TS. The UI's job is to answer *what is actually on this disc* and offer two verbs: **Play** and **Export**.

**The memorable thing: the disc map.** On the left, the disc itself is drawn as an SVG. Every title occupies real rings on it, by its sector extents. DVD data spirals out from the hub, so sector `s` sits at radius `R(s) = sqrt(Ri² + (Ro² − Ri²) · s / capacitySectors)`. Hovering or focusing a row lights its rings in laser red, and hovering a ring highlights its row (with a small tooltip naming it). Play-all collections visibly cover their parts. The movie fills most of a movie disc. The unwritten outer band looks lighter, as it does on a real disc. Everything else in the UI stays quiet.

### Tokens
- Color (light only):
  - `--polycarb: #E3E5E9` app background (the plastic case)
  - `--pressed: #F4F5F7` raised surfaces (sheet, rows on hover)
  - `--ink: #1A1E28` primary text
  - `--graphite: #5A6070` secondary text, hairlines at 25 % alpha
  - `--laser: #D3172A` 650 nm DVD-laser red. Used **only** for primary actions, progress, focus rings and disc-map highlight.
  - Disc data side (disc map only): a `conic-gradient` of `#A9D6DE`, `#C7B2E3`, `#EBD7A2`, `#B3DEC6`, back to `#A9D6DE`, masked to the data ring, with a faint radial sheen. Hub: translucent `rgba(255,255,255,.55)` ring with a hairline edge. Center hole: background color.
- Type: **Archivo SemiExpanded** (800) for the disc title and section headings, and **Archivo** (400/500/600) for everything else. Stack: `"Archivo SemiExpanded", "Archivo", "Fira Sans", sans-serif` (installed system fonts; use them by family name). Scale in px: 12.5 / 14 (body) / 17.5 / 22 / 34 (disc title). Body line-height 1.45, headings 1.1, and `letter-spacing: -0.01em` on the 34. Durations and sizes use `font-variant-numeric: tabular-nums` (not a monospace font). Sentence case everywhere. **No** all-caps labels, no eyebrows above headings, no "A · B · C" middle-dot strings, no "→" on buttons, no emoji.
- Shape: 3 px radius on thumbnails and inputs, 6 px on buttons and the sheet. No drop shadows except the export sheet (one soft shadow). Rows are separated by space and hairlines, **not** cards.

### Layout (window ≥ 900 px wide)
```
┌────────────────────────────────────────────────────────────────────────┐
│  ┌───────────────┐   Some Disc Label                          Eject    │
│  │               │   Bonus disc, PAL. 74 titles on the disc, 31 shown. │
│  │   DISC MAP    │                                                     │
│  │   ~340 px     │   [Movie block, or the bonus-disc note]             │
│  │   sticky      │                                                     │
│  └───────────────┘   Extras                                            │
│   Rings show where   ▾ Play all            15 parts   51:01   Play  Export │
│   each video sits    │  [thumb] Origins…             1:28     Play  Export │
│   on the disc.       │  [thumb] Title 6              2:15     Play  Export │
│                      [thumb] Title 20                2:51     Play  Export │
│                      ▸ Menus, games and galleries (22)                 │
├────────────────────────────────────────────────────────────────────────┤
│ Exporting "Origins"  ███████████░░░░░ 62 %  4.4× 0:12 left    Cancel   │
└────────────────────────────────────────────────────────────────────────┘
```
- Two columns: the disc column (fixed ~380 px, map sticky at top), and a content column (left-aligned, max-width ~760 px, scrolls). Below 900 px the map shrinks to 220 px and sits above the content.
- **Movie block** (when `movie` exists): a 240 px thumb (aspect-correct: 4:3 or 16:9), name (editable inline: click the name or press F2, Enter saves, Esc cancels), "1 h 31 min, 28 chapters, 6.1 GB". If there are versions, a segmented control lists them by versionLabel. Then an Audio select and a Subtitles select (Off + each sub; notes such as "Director's commentary" shown after the language), and the buttons **Play** (laser, filled) and **Export…** (outlined).
- **Bonus disc**: instead of the movie block, one plain sentence: "This disc has no feature film. Everything on it is listed under Extras."
- **Extras rows**: 112 px thumb, name (editable), duration, then quiet **Play** and **Export…** text buttons that are always visible (not hover-only). Collections are disclosure rows ("Play all", "15 parts") that expand to their nested parts, indented, with the first collection expanded by default. Parts shared by several collections are listed under each.
- **Other** (interactive/blip) is collapsed under "Menus, games and galleries (N)". Those rows show a typographic placeholder instead of a thumb, offer Play only, and say "Interactive. Play it, it can't be exported."
- **Thumbnail placeholder** (while loading): a pressed-tone box with the title number set small in graphite. When the image arrives it replaces the box without animation.
- **Export sheet**: slides in from the right (220 ms ease-out, as feedback to the click; instant with reduced motion). Fields: File name (prefilled with the item's name; the ".mkv" suffix shown as static text), then Quality as three radio rows with one-line explanations: "Original: exact copy of the DVD video. Fastest, largest (about X GB)." / "Smaller (H.264): re-encoded, plays everywhere. Slower." / "Smallest (H.265): re-encoded, about half the H.264 size. Slowest." Then Audio tracks (checkboxes, all on by default), Subtitles (checkboxes, all on by default), Folder (path text plus "Choose…"; default `~/Videos`). Primary button "Export", secondary "Cancel". Esc closes the sheet, and focus is trapped while it's open.
- **Job bar** (bottom, only when jobs exist): one line per job, newest first, max 3 visible. Running: name, a thin laser-red progress line, percent, speed, time left, Cancel. Done: "Exported \"Origins\"" + "Show in folder". Failed: "Export failed: <error>" + "Dismiss". Cancelled rows disappear.
- **Play feedback**: the button shows "Opening mpv" for ~1.5 s.
- **Empty and status states** (in the content column; the disc map shows a dashed empty disc outline):
  - nodrive: "No DVD drive found. Connect one and it'll show up here."
  - nodisc: "Insert a DVD."
  - scanning: "Reading the disc…" while the map's disc slowly rotates. This is the single ambient animation.
  - error: "Couldn't read the disc: <msg>" + "Try again" (POST /api/scan).
- **Load moment**: when a scan becomes `ready`, the rings draw outward from the hub once (stagger by radius, ~600 ms total). With `prefers-reduced-motion`, there's no rotation and no draw-in.
- Accessibility: visible `:focus-visible` ring (2 px laser, 2 px offset) on everything focusable, all controls reachable by keyboard, rows have accessible names, the disc map is `aria-hidden` (the list carries the same info), contrast ≥ 4.5:1 for text.
- JS: vanilla, no build, no external requests or CDNs. Read the token from `location.search` and send it as `X-YADR-Token`. Poll `/api/state` every 1 s, and re-render only what changed (don't rebuild the list while the user is typing a rename or has the sheet open). Without a token (opened as a file), or with `?mock=1`, load the fixture JSON as a ready disc, so the UI can be developed without the backend.

## 4. Version 2: richer UI (live disc, detail panel, batch controls, motion)

Requested by the user: "a bit fancier, with some animations and controls". Motion level: **lively but purposeful**. Things move when the user acts or when the drive is working, never ambiently otherwise. Everything in sections 1–3 still holds unless changed here. All new motion has a `prefers-reduced-motion` fallback (instant state change, no spin, laser dot static).

### 4.1 Data (disc.py)
- Every Item gains `"chapterTimes": [0.0, 65.0, …]`: the start second of each chapter (PTT entry) within the title, `len == chapters`. Compute it from the PTT list. Each entry (PGCN, PGN) → that PGC's program map (PGC `+0xE6` u16 offset; one byte per program = its entry cell number, 1-based) → sum the durations of all cells played before that program's entry cell, across the title's PGCs in PTT order. The fixture title 3's first chapter starts are `[0, 65.0, 153.2, 288.2, 449.32, 610.48, 847.6, 1148.6, …]` (verified with ffprobe). Test that, plus a synthetic test.

### 4.2 Backend (app.py)
- **Chapter thumbnails**: `POST /api/chapthumbs {"title":N}` queues thumbnails for all of that title's chapters, ahead of the normal thumbnail queue (priority). The file is `~/.cache/yadr/<discId>/<title>-c<n>.jpg`, made with `-chapter_start n -i <dev> -ss S -frames:v 1` where `S = min(3, chapter length / 2)`, scale 240 wide, using the same vf as the other thumbs. Skip chapters shorter than 2 s (padding). State gains `"chapterThumbs": {"<title>": [ready chapter numbers]}`. Served by `GET /api/thumb/<discId>/<title>-c<n>.jpg?t=`.
- **Chapter-range export**: the export body takes an optional `"chapters": [a, b]` (1-based, inclusive, validated `1 ≤ a ≤ b ≤ chapters`). Pass `-chapter_start a -chapter_end b` to the dvdvideo demuxer (verify the option names with `ffmpeg -h demuxer=dvdvideo`). Progress duration = `chapterTimes[b] - chapterTimes[a-1]` (or the title's end for the last chapter). The Job gains `"chapters": [a,b] | null`. The default filename suffix " (chapters a–b)" is added by the UI, not the backend.
- **Play from chapter**: the play body takes an optional `"chapter": n`. Pass mpv's chapter start option (verify the syntax on the real disc, e.g. `--start=#n` or `--chapter`).

### 4.3 Live disc (UI, the signature moment, extended)
- **Spin-up on Play**: pressing Play spins the disc up (ease-in to ~2 rev/s over 600 ms, then coast down over ~1.4 s to a stop) while the played item's rings flash laser once.
- **Reading during export**: while any job is `running`, the disc turns steadily (about 1 rev per 4 s, like a drive). The running job's title rings are tinted laser at low alpha, and the portion already read is drawn as solid laser over them. Map `progress` → a sector position across the title's extents in order → `R(s)`. A **laser dot** (a small bright `#D3172A` circle with a soft glow) sits at that radius on the disc's right-hand horizontal axis (fixed in screen space, like the drive's pickup head) while the disc turns beneath it. When the job finishes, the dot fades out, the disc coasts to a stop, and the rings settle back.
- **Hover**: a hovered item's rings get a single 250 ms ripple (stroke-width swells and settles) as well as the laser highlight.
- The selected item (detail panel open) keeps its rings pinned in laser.

### 4.4 Detail panel
- Clicking a row's thumbnail or a new "Details" text button (or pressing Enter on a focused row) opens a **detail panel** that slides in from the right over the content column (width ~560 px, full height, one soft shadow, background `--pressed`). Esc or the close button closes it. Focus moves into it and returns afterwards. It's not modal for the disc map: the map stays visible on the left, which is the point.
- Content, top to bottom:
  1. A large preview (the item thumb at panel width, aspect-correct).
  2. The name (editable as elsewhere), and a meta line: duration, chapters, size, aspect, standard.
  3. Buttons: **Play** (laser) and **Export…**.
  4. **Tracks**: a readable list. Audio: language, codec, channels as "Stereo"/"5.1"/"Mono", and the note. Subtitles: language and note. Interactive items say they can only be played.
  5. **Chapters**: a vertical list. Each row has a 96 px chapter thumb (placeholder until ready; opening the panel calls `POST /api/chapthumbs`), "Chapter n", start time, length, and a "Play from here" text button. Chapters under 2 s are hidden. Range selection: click a chapter to set the start, shift-click (or press Shift+Enter on) another to set the end, so the rows in between get a laser left rule and a tinted background. A bar appears above the list: "Chapters 3–7 selected, 12:40" + **Export chapters…** + "Clear". Export chapters opens the export sheet with the range prefilled.
- The export sheet gains a **Range** line when a range is set: "Chapters 3–7 (12:40)", with a "Whole video" option to drop it. The filename default gets " (chapters 3–7)".

### 4.5 Batch controls
- Every exportable row (movie main/versions, extras, collection parts, collection rows) gets a **checkbox** at its left edge. It's always keyboard-focusable and visually quiet until hovered or until anything is selected. A collection's checkbox selects or deselects all its parts and shows the indeterminate state when partly selected.
- A **toolbar** sits above the Extras list and sticks to the top of the content column while scrolling:
  - Left: search field ("Search names"), length filter chips "All", "Under 5 min", "5 to 20 min", "Over 20 min".
  - Right: sort select: "Disc order" (default), "Longest first", "Shortest first", "Name".
  - With a filter, search or non-default sort active, the list becomes **flat**: every exportable item once (parts deduplicated, collection rows included as "Play all" items), with no nesting. Back to "Disc order" + "All" + empty search → the nested view returns with its expand state intact.
  - Empty result: "Nothing matches. Clear filters" (a button).
- **Selection bar**: when ≥ 1 item is selected, a bar slides up above the job bar: "3 selected, 1 h 12 min" + **Export selected…** (laser) + "Select all" + "Clear". The Extras heading also gets an **Export all extras…** text button.
- **Batch export sheet** (same sheet component): the title is "Export 3 videos". Quality as before. **Audio languages** and **Subtitle languages** checkboxes are the union of the languages across the selected items (an "Unlabeled" entry when there are unlabeled tracks), all on by default. Folder as before. Below that, a compact list of the files to be created (each item's name + ".mkv"). Submitting posts one `/api/export` per item, in list order, with each item's own stream ids whose `lang` is in the chosen set. An item with no matching audio gets all its audio (never export silent video). Then the selection clears and a summary appears: "Queued 3 exports".
- Selection survives polling, filtering and sorting; items that vanish (disc ejected) are dropped from it.

### 4.6 Motion inventory (everything else)
- Collection expand/collapse animates height (the `grid-template-rows: 0fr → 1fr` technique, 220 ms ease-out) and the chevron rotates.
- The export sheet and detail panel slide and fade in (220 ms ease-out) and out (160 ms ease-in).
- The job bar and selection bar slide up from the bottom when they appear and down when they go. A new job row expands into place, and a finished job's progress line fills to 100 % and then turns into the "Exported" row with a quick check-mark draw (300 ms).
- Buttons get `transform: scale(.97)` on `:active` (80 ms). Checkboxes draw their tick on check (150 ms). Thumbnails fade in over 150 ms when the image loads.
- The flat/nested list switch cross-fades (150 ms). There are no staggered list entrances and no hover transitions on every row beyond the existing background tint.
- Keep it in CSS where possible. The JS drives only the disc rotation and laser (one `requestAnimationFrame` loop that runs only while something is spinning or coasting).

### 4.7 Mock mode
Mock mode must exercise everything above: synthetic `chapterTimes` for mock items that lack them, fake chapter thumbs (placeholders that become "ready" after a delay), a fake running job whose progress advances so the laser and reading animation can be seen, and batch export creating several fake jobs.

## 5. Version 3: native GTK4 UI (replaces WebKit)

Requested by the user: the web UI in a WebKit window used 300–500 MB of RAM. Rebuild it natively, keeping the look (now with a dark theme) and all the v2 features and motion. Decisions (from the user): **Python + GTK4 + libadwaita**, a theme setting (Follow system / Light / Dark), keep all motion, delete the HTML UI and browser mode.

### 5.1 Stack
- Python 3 stdlib plus PyGObject with `Gtk 4.0` and `Adw 1` (GTK 4.24 and libadwaita 1.10 are installed), and pycairo for the disc map. No pip installs, no WebKit, no HTTP server.
- Delete: `yadr/ui/` (HTML/CSS/JS), `ThreadingHTTPServer` and the request handler, the token, `--browser`/`--port`/`--no-open`, the zenity folder picker, and the GTK3/WebKit window.
- Layout:
  ```
  yadr/disc.py      unchanged
  yadr/app.py       backend: drive watcher, thumbnail worker, jobs, player, names, settings (no UI, no gi imports)
  yadr/mock.py      MockApp: same public interface as App, driven by the fixture (no drive, no ffmpeg, no mpv)
  yadr/gui/         the GTK4/libadwaita UI (split into modules as it makes sense, e.g. window.py, discmap.py, rows.py, panel.py, export.py, style.css)
  yadr/__main__.py  -> app.main()
  ```
- Target: resident memory under 120 MB after the mock disc has loaded (`python3 -m yadr --mock FIXTURE.json`, measured from `/proc/<pid>/status` VmRSS).

### 5.2 Backend interface (app.py)
The UI calls `App` methods directly instead of HTTP. Keep every validation rule from sections 2 and 4.2 (they now raise `ApiError(msg)`; the HTTP status code goes away).
- `state() -> dict`: same shape as the old `GET /api/state`. The UI polls it every 1 s on the GTK main thread with `GLib.timeout_add`, and must re-render only what changed.
- `rescan()`, `eject()`, `chapter_thumbs(title)`, `play(title, audio=None, sub=None, chapter=None)`, `export(title, quality, audio, subs, folder, filename, chapters=None) -> job dict`, `rename(title, name) -> names dict`, `cancel_job(id)`, `reveal_job(id)`, `thumb_path(disc_id, title, chapter=None) -> str | None` (the cached file if it exists), `shutdown()`.
- Calls that run a subprocess or can wait (eject, play, reveal) must not block the GTK main thread: the UI runs them in a worker thread and delivers the result or error back with `GLib.idle_add`. Errors are shown as an `Adw.Toast`.
- **Settings**: `~/.config/yadr/settings.json`, `{"theme": "system" | "light" | "dark"}` (default `system`), written atomically like `names.json`. Load/save helpers live in app.py.
- `main()`: `python3 -m yadr [--mock FIXTURE.json [--movie]]`. It creates `App` (or `MockApp`), starts the watcher and thumbnail threads (real App only), runs the `Adw.Application`, and calls `shutdown()` on exit (stop mpv/ffmpeg, delete `.part` files). SIGINT/SIGTERM quit cleanly through `GLib.unix_signal_add`. Application id: `io.github.voxvoltera.yadr`.
- The folder picker moves to the UI: `Gtk.FileDialog.select_folder`.

### 5.3 Mock mode (yadr/mock.py)
Replaces section 4.7. Dev only. `--mock FIXTURE.json` loads a scanned disc JSON (the git-ignored fixture) as a ready disc; adding `--movie` wraps it into a synthetic movie disc (a long main title plus one version) so the movie block can be checked. Synthetic `chapterTimes` (even spacing) for items that lack them. `play` only sets `playing`. `export` creates jobs whose progress advances over about 20 s, one running at a time (a job named `fail` fails at 30 %). `rename` is in memory. Chapter thumbs and thumbs don't exist (placeholders show). `rescan` goes to `scanning` for 1.2 s and back.

### 5.4 Theme and tokens
- `Adw.StyleManager` color scheme follows the setting: `DEFAULT` (follow system), `FORCE_LIGHT`, `FORCE_DARK`. The header bar has a menu button with a "Theme" radio section: "Follow system", "Light", "Dark". Changing it applies at once and is saved.
- One `Gtk.CssProvider` (`yadr/gui/style.css`) holds the tokens as `@define-color`, with a dark variant applied when `Adw.StyleManager.get_dark()` is true (load a second provider or swap a style class on the window; follow `notify::dark`).
- Light tokens: as in section 3. Dark tokens: `polycarb #16181D`, `pressed #20232A`, `ink #E7E9ED`, `graphite #9BA1AE`, hairlines graphite at 25 %. Laser accents in dark (focus rings, progress lines, map highlight, laser dot) use `#F0505C`; laser-filled buttons keep `#D3172A` with white text in both themes (contrast ≥ 4.5:1). The disc's data-side gradient keeps its hues in dark at full opacity (80 % looked washed out), and the unwritten outer band and hub stay lighter than the data side.
- Fonts, sizes, sentence case and the "no all-caps, no eyebrows, no middle-dot strings, no arrows, no emoji" rules from section 3 still hold (GTK CSS `font-family` / `font-weight` / `font-size`, `font-features: "tnum"` for durations and sizes).

### 5.5 Widgets (mapping from the web UI)
- Window: `Adw.ApplicationWindow` titled "YADR", 1180×780 default, min 900×600, with an `Adw.ToastOverlay`. Header: disc title (34 px, Archivo SemiExpanded 800) and subtitle line, Eject button, theme menu.
- Disc column: a `Gtk.DrawingArea` (about 340 px, stays put while the content scrolls) drawn with cairo, plus the caption. The conic gradient is drawn as thin wedges (cairo has no conic gradient) and cached to a surface per size and theme. All map animations from sections 3 and 4.3 (scanning rotation, ring draw-in on ready, spin-up on Play, steady turning plus read progress and laser dot during export, coast down, 250 ms hover ripple, pinned rings for the open item) run from one `add_tick_callback` that is removed when nothing moves. Hover on the map: `Gtk.EventControllerMotion` → radius → item, highlight its row, and show a tooltip naming it. Hover/focus on a row highlights its rings.
- Content column: `Gtk.ScrolledWindow`; the movie block, bonus-disc sentence, Extras list, collections, and "Menus, games and galleries (N)". Collections and the "other" section expand/collapse with `Gtk.Revealer` (slide down, 220 ms) and a rotating chevron. Build rows once per disc, then update thumbs, names, selection and job state in place.
- Thumbnails: `Gtk.Picture` of the cached jpg (`Gdk.Texture.new_from_filename`), aspect-correct, with the pressed-tone placeholder and small title number until it exists; fade in over 150 ms (`Gtk.Revealer` crossfade or CSS opacity transition).
- Inline rename: `Gtk.EditableLabel` (click or F2 to edit, Enter saves, Esc cancels) → `App.rename`.
- Detail panel: a `Gtk.Revealer` (slide left, 220 ms in) in a `Gtk.Overlay` over the content column, 560 px, with all of section 4.4 (preview, meta, Play/Export, tracks, chapters with thumbs, range selection by click and shift-click/Shift+Enter, range bar). Esc and the close button close it, and focus returns to the row.
- Export sheet: an `Adw.Dialog` (focus trap and Esc come with it) with every field of sections 3, 4.4 and 4.5: file name with static ".mkv", quality radio rows (`Gtk.CheckButton` groups), audio/subtitle checkboxes, folder entry plus "Choose…", Range line with "Whole video", batch mode ("Export N videos", language unions, file list, summary toast "Queued N exports").
- Toolbar fixed at the top of the content column, outside the scroller (it filters the movie items too, so it sits above the movie block) (search, length chips as `Gtk.ToggleButton`s in a group, sort dropdown), flat vs nested list, empty result with "Clear filters".
- Checkboxes (`Gtk.CheckButton`, collections show the inconsistent state), selection bar and job bar as `Gtk.Revealer`s sliding up from the bottom. Job rows: name, thin progress line (`Gtk.ProgressBar` styled laser), percent, speed, time left, Cancel; Done: "Exported \"…\"" + "Show in folder"; Failed: "Export failed: …" + "Dismiss". Newest first, max 3 visible.
- **Job list (replaces the bottom job bar, user request):** in the disc column, under the map caption, a list of every job except cancelled ones, newest first, separated by hairlines. Each entry has two lines: the title (job name), then a status line. Running: "Exporting, 62 %, 4.4×, 0:12 left" with the thin laser progress line under it. Queued: "Queued". Done: "Done". Failed: "Failed: <error>". A small right-aligned text button on the status line: Cancel (queued/running), Show in folder (done), Dismiss (failed; also on done, to clear it). The disc column scrolls if the list gets long; the map stays at the top. The selection bar stays at the bottom.
- Play feedback: the Play button reads "Opening mpv" for about 1.5 s.
- Status states (nodrive, nodisc, scanning, error + "Try again") as in section 3, with the dashed empty disc on the map.
- Motion: GTK widget transitions where they exist (revealers, CSS `transition`), and `prefers-reduced-motion` becomes the GTK setting `gtk-enable-animations`: when it's off, the disc doesn't spin or draw in and everything changes instantly.
- Accessibility: everything reachable by keyboard, visible focus rings in laser, rows have accessible labels, the disc map is hidden from assistive tech (`Gtk.AccessibleRole.PRESENTATION` or equivalent), text contrast ≥ 4.5:1 in both themes.
