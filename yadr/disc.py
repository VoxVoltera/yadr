"""DVD IFO parsing and title collapsing (pure: no subprocess calls)."""

import hashlib
import os
import struct

SECTOR = 2048
SINGLE_LAYER = 2295104
DUAL_LAYER = 4171712
MOVIE_MIN = 60 * 60       # seconds
BLIP_MAX = 15             # seconds
SIGNIFICANT_MIN = 3       # seconds; shorter cells are disc-author padding
INTERACTIVE_BPS = 1e6
STANDARDS = {0: "NTSC", 1: "PAL"}
ASPECTS = {0: "4:3", 3: "16:9"}
ASPECT_LABELS = {"16:9": "Widescreen", "4:3": "Full screen"}
AUDIO_CODINGS = {0: ("AC-3", 0x80), 2: ("MPEG-1", 0xC0), 3: ("MPEG-2", 0xC0), 4: ("LPCM", 0xA0), 6: ("DTS", 0x88)}
AUDIO_NOTES = {2: "Audio description", 3: "Director's commentary", 4: "Commentary"}
SUB_NOTES = {2: "Large", 3: "Children", 5: "Captions", 6: "Captions", 7: "Captions",
             9: "Forced", 13: "Commentary", 14: "Commentary", 15: "Commentary"}
# ISO 639-1: (English name, ISO 639-2)
LANGUAGES = {
    "en": ("English", "eng"), "es": ("Spanish", "spa"), "fr": ("French", "fra"), "de": ("German", "deu"),
    "it": ("Italian", "ita"), "pt": ("Portuguese", "por"), "nl": ("Dutch", "nld"), "sv": ("Swedish", "swe"),
    "no": ("Norwegian", "nor"), "da": ("Danish", "dan"), "fi": ("Finnish", "fin"), "pl": ("Polish", "pol"),
    "cs": ("Czech", "ces"), "hu": ("Hungarian", "hun"), "ru": ("Russian", "rus"), "ja": ("Japanese", "jpn"),
    "zh": ("Chinese", "zho"), "ko": ("Korean", "kor"), "ar": ("Arabic", "ara"), "he": ("Hebrew", "heb"),
    "tr": ("Turkish", "tur"), "el": ("Greek", "ell"), "hi": ("Hindi", "hin"), "th": ("Thai", "tha"),
    "id": ("Indonesian", "ind"), "ro": ("Romanian", "ron"), "uk": ("Ukrainian", "ukr"),
    "hr": ("Croatian", "hrv"), "ca": ("Catalan", "cat"), "ga": ("Irish", "gle"),
}


def iso3(code):
    """ISO 639-2 code for an ISO 639-1 code (for mpv); unknown codes are returned unchanged."""
    return LANGUAGES[code][1] if code in LANGUAGES else code


def _u16(b, o):
    return struct.unpack_from(">H", b, o)[0]


def _u32(b, o):
    return struct.unpack_from(">I", b, o)[0]


def _seconds(b, o):
    """Playback time stored as BCD hh mm ss ff."""
    def bcd(x):
        return (x >> 4) * 10 + (x & 15)
    h, m, s, f = b[o:o + 4]
    fps = 30 if f >> 6 == 3 else 25
    return bcd(h) * 3600 + bcd(m) * 60 + bcd(s) + bcd(f & 0x3F) / fps


def _lang(code):
    """ISO 639-1 code from two attribute bytes; '' when the disc leaves it unlabeled."""
    return code.decode("latin1").strip("\0 ").lower()


def _language(code):
    return LANGUAGES[code][0] if code in LANGUAGES else code or "Unlabeled"


def _read(video_ts, name):
    """Contents of NAME.IFO, or NAME.BUP if the IFO can't be read."""
    path = os.path.join(video_ts, name)
    try:
        with open(path + ".IFO", "rb") as f:
            return f.read()
    except OSError:
        with open(path + ".BUP", "rb") as f:
            return f.read()


def _parse_pgc(b, po):
    co = po + _u16(b, po + 0xE8)
    cells = [(_u32(b, co + 24 * c + 8), _u32(b, co + 24 * c + 0x14), _seconds(b, co + 24 * c + 4))
             for c in range(b[po + 3])]
    audio = [(c >> 8) & 0xF for c in (_u16(b, po + 0xC + 2 * k) for k in range(8)) if c & 0x8000]
    subs = [((c >> 24) & 0x1F, (c >> 16) & 0x1F)  # (4:3 stream, 16:9 stream)
            for c in (_u32(b, po + 0x1C + 4 * k) for k in range(32)) if c & 0x80000000]
    pm = po + _u16(b, po + 0xE6)
    progs = list(b[pm:pm + b[po + 2]])  # entry cell (1-based) of each program
    # Cells 2..n of an angle block (block mode 2/3) are the other angles: players show only angle 1.
    alt = {c for c in range(b[po + 3]) if b[co + 24 * c] >> 6 in (2, 3)}
    return {"time": _seconds(b, po + 4), "cells": cells, "alt": alt, "audio": audio, "subs": subs, "progs": progs}


def _parse_vts(b):
    """Streams, PGCs and PTT of one VTS_nn_0.IFO. Cell sectors stay relative to VTSTT_VOBS."""
    audio = []
    for i in range(_u16(b, 0x202)):
        a = b[0x204 + 8 * i:0x20C + 8 * i]
        audio.append({"coding": a[0] >> 5, "channels": (a[1] & 7) + 1, "lang": _lang(a[2:4]),
                      "note": AUDIO_NOTES.get(a[5])})
    subs = []
    for i in range(_u16(b, 0x254)):
        s = b[0x256 + 6 * i:0x25C + 6 * i]
        subs.append({"lang": _lang(s[2:4]), "note": SUB_NOTES.get(s[5])})
    pgcit = _u32(b, 0xCC) * SECTOR
    pgcs = [_parse_pgc(b, pgcit + _u32(b, pgcit + 8 + 8 * i + 4)) for i in range(_u16(b, pgcit))]
    ptt = _u32(b, 0xC8) * SECTOR
    starts = [_u32(b, ptt + 8 + 4 * i) for i in range(_u16(b, ptt))]
    ends = starts[1:] + [_u32(b, ptt + 4) + 1]
    return {
        "standard": STANDARDS.get((b[0x200] >> 4) & 3),
        "aspect": ASPECTS.get((b[0x200] >> 2) & 3),
        "vobs": _u32(b, 0xC4),
        "audio": audio,
        "subs": subs,
        "pgcs": pgcs,
        "ptt": [[(_u16(b, ptt + o), _u16(b, ptt + o + 2)) for o in range(s, e, 4)] for s, e in zip(starts, ends)],
    }


def _angle1(pgc, upto=None):
    """Cells of PGC (among its first `upto`) that play on angle 1."""
    alt = pgc.get("alt", ())
    return [c for i, c in enumerate(pgc["cells"][:upto]) if i not in alt]


def _chapter_times(entries, pgcs, order):
    """Start second of each PTT entry (PGCN, PGN), or None if a reference is bad.
    A PGC starts after the cells of the PGCs before it in `order`."""
    starts, before = {}, 0.0
    for p in order:
        starts[p] = before
        before += sum(sec for _, _, sec in _angle1(pgcs[p - 1]))
    times = []
    for p, g in entries:
        if p not in starts or not 0 < g <= len(pgcs[p - 1]["progs"]):
            return None
        cells = pgcs[p - 1]["cells"]
        entry = pgcs[p - 1]["progs"][g - 1]
        if not 0 < entry <= len(cells):
            return None
        times.append(starts[p] + sum(sec for _, _, sec in _angle1(pgcs[p - 1], entry - 1)))
    return times


def _title(number, chapters, vts_no, vts_start, ttn, vts):
    # A title pointing at no valid PGC keeps duration 0, so collapse() files it under other.
    entries = vts["ptt"][ttn - 1] if 0 < ttn <= len(vts["ptt"]) else []
    order = list(dict.fromkeys(p for p, _ in entries if 0 < p <= len(vts["pgcs"])))
    pgcs = [vts["pgcs"][p - 1] for p in order]
    base = vts_start + vts["vobs"]
    cells = list(dict.fromkeys((base + s, base + e, sec) for p in pgcs for s, e, sec in _angle1(p)))
    duration = sum(p["time"] for p in pgcs)
    chapter_times = _chapter_times(entries, vts["pgcs"], order)
    if chapter_times is None or len(chapter_times) != chapters:  # bad or missing refs: spread evenly
        chapter_times = [i * duration / chapters for i in range(chapters)]
    first = pgcs[0] if pgcs else {"audio": [], "subs": []}
    audio = []
    for num in sorted(set(first["audio"])):
        if num < len(vts["audio"]) and vts["audio"][num]["coding"] in AUDIO_CODINGS:
            a = vts["audio"][num]
            codec, base_id = AUDIO_CODINGS[a["coding"]]
            audio.append({"id": "0x%02x" % (base_id + num), "lang": a["lang"], "language": _language(a["lang"]),
                          "codec": codec, "channels": a["channels"], "note": a["note"]})
    pick = 1 if vts["aspect"] == "16:9" else 0
    subs = []
    for num in sorted({s[pick] for s in first["subs"]}):
        if num < len(vts["subs"]):
            s = vts["subs"][num]
            subs.append({"id": "0x%02x" % (0x20 + num), "lang": s["lang"], "language": _language(s["lang"]),
                         "note": s["note"]})
    return {
        "n": number, "vts": vts_no, "chapters": chapters, "aspect": vts["aspect"], "standard": vts["standard"],
        "duration": duration, "pgcCount": len(pgcs), "cells": cells, "chapterTimes": chapter_times,
        "sizeBytes": sum((e - s + 1) * SECTOR for s, e, _ in cells), "audio": audio, "subs": subs,
    }


def parse(video_ts, vmg=None):
    """One title dict per title in VIDEO_TS.IFO, each with the streams and cells of its VTS.
    vmg: the VIDEO_TS.IFO bytes, if the caller already read them."""
    if vmg is None:
        vmg = _read(video_ts, "VIDEO_TS")
    srpt = _u32(vmg, 0xC4) * SECTOR
    vts_cache = {}
    titles = []
    for i in range(_u16(vmg, srpt)):
        e = srpt + 8 + 12 * i
        vts_no = vmg[e + 6]
        if vts_no not in vts_cache:
            vts_cache[vts_no] = _parse_vts(_read(video_ts, "VTS_%02d_0" % vts_no))
        titles.append(_title(i + 1, _u16(vmg, e + 2), vts_no, _u32(vmg, e + 8), vmg[e + 7], vts_cache[vts_no]))
    return titles


def _merge(ranges):
    """Sorted, non-overlapping (start, end) tuples."""
    out = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [tuple(r) for r in out]


def _len(ranges):
    return sum(e - s + 1 for s, e in ranges)


def _overlap(a, b):
    """Sectors shared by two merged range lists."""
    i = j = total = 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if lo <= hi:
            total += hi - lo + 1
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _interactive(t):
    return t["pgcCount"] > 1 or t["duration"] <= 0 or t["sizeBytes"] * 8 / t["duration"] < INTERACTIVE_BPS


def _first_pos(a_cells, b_cells):
    """Index in a's play order of the first cell overlapping b's first significant cell."""
    s, e = next((s, e) for s, e, sec in b_cells if sec >= SIGNIFICANT_MIN)
    return next((i for i, (x, y, _) in enumerate(a_cells) if x <= e and s <= y), len(a_cells))


def _version_label(t, movie):
    if t["aspect"] != movie["aspect"] and t["aspect"] in ASPECT_LABELS:
        return ASPECT_LABELS[t["aspect"]]
    h, m = divmod(round(t["duration"] / 60), 60)
    return "%d h %d min" % (h, m) if h else "%d min" % m


def collapse(titles, label, disc_id):
    """Group parsed titles into the Disc dict. Takes plain title dicts, so tests can pass synthetic ones."""
    by_n = {t["n"]: t for t in titles}
    numbers = sorted(by_n)
    sig = {n: _merge((s, e) for s, e, sec in by_n[n]["cells"] if sec >= SIGNIFICANT_MIN) for n in numbers}
    interactive = {n: _interactive(by_n[n]) for n in numbers}
    other = [n for n in numbers if interactive[n] or by_n[n]["duration"] < BLIP_MAX]
    remaining = [n for n in numbers if n not in other]

    # Duplicates: same significant cells as a lower-numbered title.
    aliases, kept, owner = {}, [], {}
    for n in remaining:
        key = tuple(sig[n])
        if key and key in owner:
            aliases.setdefault(owner[key], []).append(n)
        else:
            if key:
                owner[key] = n
            kept.append(n)
    remaining = kept

    movie = max(remaining, key=lambda n: by_n[n]["duration"], default=None)
    if movie is not None and by_n[movie]["duration"] < MOVIE_MIN:
        movie = None
    versions, scenes = [], set()
    if movie is not None:
        m = by_n[movie]
        msig_len = _len(sig[movie])
        for n in remaining:
            if n == movie:
                continue
            t, shared = by_n[n], _overlap(sig[n], sig[movie])
            if ((t["duration"] >= 0.75 * m["duration"] and shared >= 0.5 * msig_len)
                    or (t["vts"] != m["vts"] and t["aspect"] != m["aspect"]
                        and abs(t["duration"] - m["duration"]) <= 0.1 * m["duration"])):
                versions.append(n)
            elif sig[n] and shared >= 0.9 * _len(sig[n]):
                scenes.add(n)
        remaining = [n for n in remaining if n != movie and n not in versions and n not in scenes]

    # Collections: a title whose significant cells cover >= 2 shorter titles, each at most 60 % of its length
    # (without the length limit, near-equal variants such as 22-24 would cover each other).
    # Collections are never parts: a collection's candidates that are collections are dropped.
    cands = {a: [b for b in remaining
                 if b != a and sig[b] and by_n[b]["duration"] <= 0.6 * by_n[a]["duration"]
                 and _overlap(sig[b], sig[a]) >= 0.9 * _len(sig[b])] for a in remaining}
    # A collection left with < 2 parts is demoted to a plain title, which then may be a part of another.
    collections = {a for a in remaining if len(cands[a]) >= 2}
    while True:
        raw = {a: [b for b in cands[a] if b not in collections] for a in collections}
        kept = {a for a in collections if len(raw[a]) >= 2}
        if kept == collections:
            break
        collections = kept
    parts = {a: sorted(raw[a], key=lambda b: _first_pos(by_n[a]["cells"], by_n[b]["cells"])) for a in collections}
    part_ids = {b for bs in parts.values() for b in bs}

    def item(n):
        t = by_n[n]
        return {"type": "item", "title": n, "defaultName": "Title %d" % n,
                "duration": round(t["duration"], 2), "chapters": t["chapters"], "sizeBytes": t["sizeBytes"],
                "aspect": t["aspect"], "interactive": interactive[n], "exportable": not interactive[n],
                "chapterTimes": [round(x, 2) for x in t["chapterTimes"]],
                "aliases": aliases.get(n, []), "extents": [list(r) for r in sig[n]],
                "audio": t["audio"], "subs": t["subs"]}

    def extra(n):
        if n not in parts:
            return item(n)
        return {**item(n), "type": "collection", "defaultName": "Play all", "parts": [item(p) for p in parts[n]]}

    name = label.replace("_", " ")
    if name.isupper():
        name = name.title()

    movie_block = None
    if movie is not None:
        main = item(movie)
        main["defaultName"] = name
        # Duplicates of a scene are accounted for by listing them with it.
        main["scenes"] = sorted(scenes | {a for s in scenes for a in aliases.get(s, [])})
        vers = []
        for n in versions:
            v = item(n)
            v["versionLabel"] = _version_label(by_n[n], by_n[movie])
            v["defaultName"] = "%s (%s)" % (name, v["versionLabel"])
            vers.append(v)
        movie_block = {"main": main, "versions": vers}

    used = max((e for t in titles for _, e, _ in t["cells"]), default=-1) + 1
    return {
        "id": disc_id,
        "label": label,
        "title": name,
        "standard": titles[0]["standard"] if titles else None,
        "kind": "movie" if movie_block is not None else "bonus",
        "titleCount": len(titles),
        "capacitySectors": SINGLE_LAYER if used <= SINGLE_LAYER else DUAL_LAYER,
        "usedSectors": used,
        "movie": movie_block,
        "extras": [extra(n) for n in remaining if n not in part_ids],
        "other": [item(n) for n in other],
    }


def scan(video_ts_dir, label):
    """Parse a VIDEO_TS folder (IFO or BUP files) and return the Disc dict."""
    vmg = _read(video_ts_dir, "VIDEO_TS")
    disc_id = hashlib.sha1(vmg + label.encode()).hexdigest()[:16]
    return collapse(parse(video_ts_dir, vmg), label, disc_id)
