import json
import os
import struct
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from yadr import disc  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "beauty_beast_disc2")
FIXTURE_JSON = os.path.join(ROOT, "tests", "fixtures", "beauty_beast_disc2.json")
LABEL = "Beauty_and_the_Beast"

ITEM_KEYS = {"type", "title", "defaultName", "duration", "chapters", "chapterTimes", "sizeBytes", "aspect",
             "interactive", "exportable", "aliases", "extents", "audio", "subs"}
DISC_KEYS = {"id", "label", "title", "standard", "kind", "titleCount", "capacitySectors", "usedSectors",
             "movie", "extras", "other"}
AUDIO_KEYS = {"id", "lang", "language", "codec", "channels", "note"}
SUB_KEYS = {"id", "lang", "language", "note"}


def walk(items):
    """Every item in a list of items, including collection parts, depth first."""
    for it in items:
        yield it
        yield from walk(it.get("parts", []))


def find(d, n):
    return next(it for it in walk(d["extras"]) if it["title"] == n)


def synthetic(n, duration, cells, vts=1, aspect="4:3"):
    """A plain title dict as parse() returns it. cells are (abs_start, abs_end, seconds)."""
    return {"n": n, "vts": vts, "chapters": 1, "aspect": aspect, "standard": "PAL",
            "duration": duration, "pgcCount": 1, "cells": cells, "chapterTimes": [0.0],
            "sizeBytes": sum((e - s + 1) * disc.SECTOR for s, e, _ in cells), "audio": [], "subs": []}


class FixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = disc.scan(FIXTURE, LABEL)
        cls.titles = {t["n"]: t for t in disc.parse(FIXTURE)}

    def test_disc_level(self):
        self.assertEqual(self.d["kind"], "bonus")
        self.assertIsNone(self.d["movie"])
        self.assertEqual(self.d["titleCount"], 74)
        self.assertEqual(self.d["standard"], "PAL")
        self.assertEqual(self.d["title"], "Beauty and the Beast")

    def test_collection_3_has_parts_5_to_19_in_order(self):
        parts = [p["title"] for p in find(self.d, 3)["parts"]]
        self.assertEqual([p for p in parts if 5 <= p <= 19], list(range(5, 20)))

    def test_title_3_chapter_times(self):
        starts = [0.0, 65.0, 153.2, 288.2, 449.32, 610.48, 847.6, 1148.6]
        got = find(self.d, 3)["chapterTimes"][:8]
        self.assertEqual(len(got), 8)
        for g, want in zip(got, starts):
            self.assertAlmostEqual(g, want, delta=0.01)

    def test_chapter_times_count_matches_chapters(self):
        for it in list(walk(self.d["extras"])) + self.d["other"]:
            self.assertEqual(len(it["chapterTimes"]), it["chapters"], it["title"])

    def test_title_4_is_a_top_level_collection_sharing_parts_with_3(self):
        top = {it["title"]: it for it in self.d["extras"]}
        self.assertEqual(top[4]["type"], "collection")
        parts4 = [p["title"] for p in top[4]["parts"]]
        self.assertEqual(parts4, [5, 6, 7, 8, 9, 12, 15])
        self.assertTrue(set(parts4) <= {p["title"] for p in top[3]["parts"]})

    def test_collections_are_never_parts(self):
        collections = {it["title"] for it in walk(self.d["extras"]) if it["type"] == "collection"}
        part_titles = {p["title"] for it in walk(self.d["extras"]) for p in it.get("parts", [])}
        self.assertFalse(collections & part_titles)

    def test_near_equal_titles_22_to_24_are_plain_items(self):
        self.assertEqual(find(self.d, 22)["type"], "item")
        self.assertEqual(find(self.d, 23)["type"], "item")
        self.assertEqual(find(self.d, 24)["type"], "item")

    def test_collection_53_parts(self):
        c = find(self.d, 53)
        self.assertEqual(c["type"], "collection")
        self.assertEqual([p["title"] for p in c["parts"]], list(range(54, 61)))

    def test_collection_62_parts(self):
        c = find(self.d, 62)
        self.assertEqual(c["type"], "collection")
        self.assertEqual([p["title"] for p in c["parts"]], list(range(63, 71)))

    def test_multi_pgc_titles_are_other_and_not_exportable(self):
        other = {o["title"]: o for o in self.d["other"]}
        for n in [1, 2, *range(26, 37)]:
            self.assertIn(n, other, n)
            self.assertFalse(other[n]["exportable"], n)
            self.assertTrue(other[n]["interactive"], n)

    def test_title_5_streams(self):
        t5 = find(self.d, 5)
        self.assertEqual([a["id"] for a in t5["audio"]], ["0x80", "0x81"])
        self.assertEqual([a["language"] for a in t5["audio"]], ["English", "Spanish"])
        self.assertEqual([s["id"] for s in t5["subs"]], ["0x20", "0x21"])
        self.assertEqual([s["language"] for s in t5["subs"]], ["English", "Spanish"])

    def test_every_title_is_accounted_for_once(self):
        top = [it["title"] for it in self.d["extras"]]
        parts = {p["title"] for it in walk(self.d["extras"]) for p in it.get("parts", [])}
        other = [o["title"] for o in self.d["other"]]
        aliases = {a for it in list(walk(self.d["extras"])) + self.d["other"] for a in it["aliases"]}
        self.assertEqual(set(top) | parts | set(other) | aliases, set(range(1, 75)))
        self.assertFalse(set(top) & set(other))
        self.assertFalse(parts & set(other))
        self.assertFalse(parts & set(top))

    def test_output_shape(self):
        self.assertEqual(set(self.d), DISC_KEYS)
        for it in list(walk(self.d["extras"])) + self.d["other"]:
            self.assertTrue(set(it) >= ITEM_KEYS, it["title"])
            self.assertIn(it["type"], ("item", "collection"))
            for a in it["audio"]:
                self.assertEqual(set(a), AUDIO_KEYS)
                self.assertRegex(a["id"], r"^0x[0-9a-f]{2}$")
            for s in it["subs"]:
                self.assertEqual(set(s), SUB_KEYS)
                self.assertRegex(s["id"], r"^0x[0-9a-f]{2}$")
        json.dumps(self.d)

    def test_fixture_json_matches_scan(self):
        with open(FIXTURE_JSON, encoding="utf-8") as f:
            self.assertEqual(json.load(f), self.d)


class LanguageTests(unittest.TestCase):
    def test_iso3(self):
        self.assertEqual(disc.iso3("en"), "eng")
        self.assertEqual(disc.iso3("es"), "spa")

    def test_language_names(self):
        self.assertEqual(disc._language("en"), "English")
        self.assertEqual(disc._language(""), "Unlabeled")


class CollapseTests(unittest.TestCase):
    def test_collection_detection(self):
        # Title 1 is a 20-minute play-all covering 2 and 3, which are both shorter.
        titles = [
            synthetic(1, 1200, [(0, 99999, 600), (100000, 199999, 600)]),
            synthetic(2, 600, [(0, 99999, 600)]),
            synthetic(3, 600, [(100000, 199999, 600)]),
            synthetic(4, 300, [(300000, 349999, 300)]),
        ]
        d = disc.collapse(titles, "Bonus_disc", "test")
        self.assertEqual(d["kind"], "bonus")
        self.assertEqual([it["title"] for it in d["extras"]], [1, 4])
        collection = d["extras"][0]
        self.assertEqual(collection["type"], "collection")
        self.assertEqual(collection["defaultName"], "Play all")
        self.assertEqual([p["title"] for p in collection["parts"]], [2, 3])
        self.assertEqual(d["other"], [])

    def test_movie_with_alternate_cut_and_aspect_version(self):
        titles = [
            synthetic(1, 5700, [(1000, 500999, 5700)]),                       # 95 min movie
            synthetic(2, 5400, [(1000, 470999, 5400)]),                       # 90 min alt cut, shares sectors
            synthetic(3, 5700, [(600000, 1099999, 5700)], vts=2, aspect="16:9"),  # widescreen, other VTS
        ]
        d = disc.collapse(titles, "Movie_disc", "test")
        self.assertEqual(d["kind"], "movie")
        self.assertEqual(d["movie"]["main"]["title"], 1)
        self.assertEqual(d["movie"]["main"]["defaultName"], "Movie disc")
        labels = {v["title"]: v["versionLabel"] for v in d["movie"]["versions"]}
        self.assertEqual(labels, {2: "1 h 30 min", 3: "Widescreen"})
        self.assertEqual(d["extras"], [])

    def test_scene_titles_are_listed_on_movie_not_in_extras(self):
        titles = [
            synthetic(1, 5700, [(1000, 500999, 5700)]),
            synthetic(2, 600, [(10000, 59999, 600)]),
            synthetic(3, 600, [(100000, 149999, 600)]),
            synthetic(4, 600, [(200000, 249999, 600)]),
        ]
        d = disc.collapse(titles, "Movie_disc", "test")
        self.assertEqual(d["movie"]["main"]["scenes"], [2, 3, 4])
        self.assertEqual(d["extras"], [])
        self.assertEqual(d["other"], [])

    def test_duplicate_of_a_scene_is_listed_with_the_scene(self):
        titles = [
            synthetic(1, 5700, [(1000, 500999, 5700)]),
            synthetic(2, 600, [(10000, 59999, 600)]),
            synthetic(3, 600, [(10000, 59999, 600)]),  # exact duplicate of 2
        ]
        d = disc.collapse(titles, "Movie_disc", "test")
        self.assertEqual(d["movie"]["main"]["scenes"], [2, 3])
        self.assertEqual(d["extras"], [])
        self.assertEqual(d["other"], [])

    def test_title_with_no_valid_pgc_goes_to_other(self):
        bad = [disc._title(1, 1, 1, 0, 1, dict(SYNTH_VTS, ptt=[[(9, 1)]])),   # PGCN past the PGC table
               disc._title(2, 1, 1, 0, 5, SYNTH_VTS),                    # ttn past the PTT list
               disc._title(3, 1, 1, 0, 1, dict(SYNTH_VTS, ptt=[]))]      # empty PTT
        for t in bad:
            self.assertEqual(t["duration"], 0)
            self.assertEqual(t["pgcCount"], 0)
        d = disc.collapse(bad + [synthetic(4, 300, [(300000, 349999, 300)])], "Bonus_disc", "test")
        self.assertEqual([o["title"] for o in d["other"]], [1, 2, 3])
        self.assertFalse(d["other"][0]["exportable"])
        self.assertEqual([it["title"] for it in d["extras"]], [4])

    def test_full_screen_label_for_4_3_version_of_widescreen_movie(self):
        titles = [
            synthetic(1, 5700, [(1000, 500999, 5700)], aspect="16:9"),
            synthetic(2, 5700, [(600000, 1099999, 5700)], vts=2, aspect="4:3"),
        ]
        d = disc.collapse(titles, "Movie_disc", "test")
        self.assertEqual(d["movie"]["versions"][0]["versionLabel"], "Full screen")

    def test_under_60_minutes_is_bonus_without_movie(self):
        titles = [synthetic(1, 3000, [(1000, 500999, 3000)])]
        d = disc.collapse(titles, "Short_disc", "test")
        self.assertEqual(d["kind"], "bonus")
        self.assertIsNone(d["movie"])
        self.assertEqual([it["title"] for it in d["extras"]], [1])


SYNTH_PGC = {"time": 100.0, "cells": [(0, 99999, 100)], "audio": [0, 1, 2, 3], "subs": [(0, 1)], "progs": [1]}
SYNTH_AUDIO = [{"coding": 0, "channels": 6, "lang": "en", "note": None},     # AC-3
               {"coding": 6, "channels": 6, "lang": "fr", "note": None},     # DTS
               {"coding": 4, "channels": 2, "lang": "", "note": None},       # LPCM, unlabeled
               {"coding": 3, "channels": 2, "lang": "de", "note": None}]     # MPEG-2
SYNTH_VTS = {"ptt": [[(1, 1)]], "pgcs": [SYNTH_PGC], "vobs": 0, "aspect": "4:3", "standard": "PAL",
             "audio": SYNTH_AUDIO, "subs": [{"lang": "en", "note": None}, {"lang": "es", "note": None}]}


class ParseTests(unittest.TestCase):
    def test_bcd_time_25_and_30_fps(self):
        self.assertAlmostEqual(disc._seconds(bytes([0x00, 0x01, 0x30, 0x25]), 0), 91.0)   # 25 fps, 25 frames
        self.assertAlmostEqual(disc._seconds(bytes([0x00, 0x01, 0x30, 0xC0 | 0x15]), 0), 90.5)  # 30 fps, 15 frames

    def test_stream_ids_per_codec(self):
        t = disc._title(1, 1, 1, 0, 1, SYNTH_VTS)
        self.assertEqual([a["id"] for a in t["audio"]], ["0x80", "0x89", "0xa2", "0xc3"])
        self.assertEqual([a["codec"] for a in t["audio"]], ["AC-3", "DTS", "LPCM", "MPEG-2"])

    def test_unlabeled_language(self):
        self.assertEqual(disc._lang(b"\0\0"), "")
        self.assertEqual(disc._lang(b"  "), "")
        t = disc._title(1, 1, 1, 0, 1, SYNTH_VTS)
        self.assertEqual((t["audio"][2]["lang"], t["audio"][2]["language"]), ("", "Unlabeled"))

    def test_subpicture_selection_by_aspect(self):
        # The PGC lists stream 0 for 4:3 and stream 1 for 16:9.
        self.assertEqual([s["id"] for s in disc._title(1, 1, 1, 0, 1, SYNTH_VTS)["subs"]], ["0x20"])
        wide = dict(SYNTH_VTS, aspect="16:9")
        subs = disc._title(1, 1, 1, 0, 1, wide)["subs"]
        self.assertEqual([(s["id"], s["language"]) for s in subs], [("0x21", "Spanish")])

    def test_chapter_times_across_two_pgcs(self):
        # PGC 1: three cells of 10, 20, 30 s. PGC 2 starts after it, at 60 s, with cells of 5 and 7 s.
        pgc1 = {"time": 60.0, "cells": [(0, 9, 10), (10, 19, 20), (20, 29, 30)], "audio": [], "subs": [],
                "progs": [1, 2, 3]}
        pgc2 = {"time": 12.0, "cells": [(30, 39, 5), (40, 49, 7)], "audio": [], "subs": [], "progs": [1, 2]}
        vts = dict(SYNTH_VTS, pgcs=[pgc1, pgc2], ptt=[[(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)]])
        self.assertEqual(disc._title(1, 5, 1, 0, 1, vts)["chapterTimes"], [0.0, 10.0, 30.0, 60.0, 65.0])

    def test_angle_block_counts_only_angle_1(self):
        # Cells 2-3 are angles 1 and 2 of the same 20 s scene (cell 3 is angle 2); chapter 2 starts at cell 4.
        pgc = {"time": 40.0, "cells": [(0, 9, 10), (10, 19, 20), (20, 29, 20), (30, 39, 10)], "alt": {2},
               "audio": [], "subs": [], "progs": [1, 4]}
        t = disc._title(1, 2, 1, 0, 1, dict(SYNTH_VTS, pgcs=[pgc], ptt=[[(1, 1), (1, 2)]]))
        self.assertEqual(t["chapterTimes"], [0.0, 30.0])
        self.assertEqual(t["sizeBytes"], 30 * disc.SECTOR)

    def test_bad_program_reference_falls_back_to_even_spacing(self):
        pgc = dict(SYNTH_PGC, progs=[1])
        vts = dict(SYNTH_VTS, pgcs=[pgc], ptt=[[(1, 1), (1, 9)]])  # PGN 9 has no program
        self.assertEqual(disc._title(1, 2, 1, 0, 1, vts)["chapterTimes"], [0.0, 50.0])

    def test_empty_ptt_with_chapters_gets_one_time_per_chapter(self):
        # No PGC is reachable, so the duration is 0 and every chapter starts at 0.
        self.assertEqual(disc._title(7, 3, 1, 0, 1, dict(SYNTH_VTS, ptt=[[]]))["chapterTimes"], [0.0, 0.0, 0.0])
        self.assertEqual(disc._title(8, 3, 1, 0, 5, SYNTH_VTS)["chapterTimes"], [0.0, 0.0, 0.0])

    def test_pgc_bytes_program_map(self):
        b = bytearray(0x200)
        b[2] = 2                                                  # two programs
        b[0xE6:0xE8] = struct.pack(">H", 0x120)                   # program map offset
        b[0x120:0x122] = bytes([1, 3])                            # entry cells
        self.assertEqual(disc._parse_pgc(bytes(b), 0)["progs"], [1, 3])

    def test_pgc_bytes_subpicture_and_audio_bits(self):
        b = bytearray(0x200)
        b[0xE8:0xEA] = struct.pack(">H", 0x100)                 # cell table offset
        b[0xC:0xE] = struct.pack(">H", 0x8000 | (2 << 8))       # audio stream 2 available
        b[0x1C:0x20] = struct.pack(">I", 0x80000000 | (1 << 16))  # subpicture: 4:3 = 0, 16:9 = 1
        pgc = disc._parse_pgc(bytes(b), 0)
        self.assertEqual(pgc["audio"], [2])
        self.assertEqual(pgc["subs"], [(0, 1)])


if __name__ == "__main__":
    unittest.main()
