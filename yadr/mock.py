"""MockApp: the App interface driven by the fixture disc. No drive, no ffmpeg, no mpv."""
import copy
import json
import os
import time

from .app import ApiError, Job, check_export, check_play, find_item

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "tests", "fixtures", "beauty_beast_disc2.json")
JOB_SECONDS = 20    # wall-clock length of a fake export
SCAN_SECONDS = 1.2  # how long a rescan shows "scanning"


def all_items(d):
    movie = d["movie"]
    items = [movie["main"], *movie["versions"]] if movie else []
    for e in d["extras"]:
        items += [e, *e.get("parts", [])]
    return items + d["other"]


def movie_disc(d):
    """Wrap the fixture as a movie disc: a 102 min main title (75) and a widescreen version (76)."""
    base = find_item(d, 3)  # borrow audio, subs and the usual fields from a real item
    main = {**copy.deepcopy(base), "type": "item", "title": 75, "defaultName": d["title"],
            "duration": 6120.0, "chapters": 28, "chapterTimes": [], "aspect": "4:3", "interactive": False,
            "exportable": True, "aliases": [], "extents": [[100000, 1900000]], "sizeBytes": 7500000000}
    main.pop("parts", None)
    main["scenes"] = []
    version = {**copy.deepcopy(main), "title": 76, "defaultName": f"{d['title']} (Widescreen)",
               "aspect": "16:9", "versionLabel": "Widescreen"}
    version.pop("scenes")
    d["movie"], d["kind"] = {"main": main, "versions": [version]}, "movie"


class MockApp:
    """Same public interface as app.App, driven by the fixture disc and fake jobs."""

    def __init__(self, variant="1"):
        with open(FIXTURE) as f:
            self.disc = json.load(f)
        if variant == "movie":
            movie_disc(self.disc)
        for it in all_items(self.disc):  # the fixture has chapterTimes; synthetic items get even spacing
            if not it.get("chapterTimes"):
                it["chapterTimes"] = [round(i * it["duration"] / it["chapters"], 2) for i in range(it["chapters"])]
        self.gone = False
        self.scan_until = 0.0
        self.names = {}
        self.jobs = []
        self.playing = None

    def _scanning(self):
        return time.time() < self.scan_until

    def _ready(self):
        if self.gone or self._scanning():
            raise ApiError("The disc isn't ready")

    def _tick(self):
        """Advance the fake queue to now (lazily, from state() and export()). One job runs at a time."""
        now = time.time()
        for j in self.jobs:
            if j["status"] == "queued" and not any(x["status"] == "running" for x in self.jobs):
                j["status"], j["t0"] = "running", now
            if j["status"] != "running":
                continue
            frac = (now - j["t0"]) / JOB_SECONDS
            if j["name"] == "fail" and frac >= 0.3:
                j.update(status="failed", progress=0.3, speed=None, eta=None, error="Mock failure at 30 %")
            elif frac >= 1:
                j.update(status="done", progress=1.0, speed=None, eta=0)
            else:
                j.update(progress=frac, speed=f"{j['media'] / JOB_SECONDS:.1f}x", eta=(1 - frac) * JOB_SECONDS)

    def state(self):
        self._tick()
        status = "nodisc" if self.gone else "scanning" if self._scanning() else "ready"
        d = self.disc if status == "ready" else None
        return {
            "drives": [{"device": "/dev/sr0", "label": "" if self.gone else self.disc["label"],
                        "hasDisc": not self.gone}],
            "scan": {"status": status, "error": None, "disc": d},
            "names": dict(self.names) if d else {},
            "thumbs": [],
            "chapterThumbs": {},
            "jobs": [{k: j[k] for k in Job.FIELDS} for j in self.jobs],
            "playing": self.playing,
        }

    def rescan(self):
        self.gone = False
        self.scan_until = time.time() + SCAN_SECONDS

    def eject(self):
        self.gone = True

    def chapter_thumbs(self, title):
        if not find_item(self.disc, title):
            raise ApiError("No such title")

    def play(self, title, audio=None, sub=None, chapter=None):
        self._ready()
        check_play(self.disc, title, audio, sub, chapter)
        self.playing = {"title": title}

    def export(self, title, quality, audio, subs, folder, filename, chapters=None):
        self._ready()
        item, duration, folder, name = check_export(self.disc, title, quality, audio, subs, folder, filename,
                                                    chapters)
        job = {"id": str(len(self.jobs) + 1), "title": item["title"], "name": name, "quality": quality,
               "path": os.path.join(folder, name + ".mkv"), "status": "queued", "progress": 0.0,
               "speed": None, "eta": None, "error": None, "chapters": chapters, "t0": None, "media": duration}
        self.jobs.append(job)
        self._tick()
        return {k: job[k] for k in Job.FIELDS}

    def rename(self, title, name):
        if not isinstance(title, int):
            raise ApiError("bad title")
        name = str(name or "").strip()
        if name:
            self.names[str(title)] = name[:200]
        else:
            self.names.pop(str(title), None)
        return dict(self.names)

    def cancel_job(self, jid):
        job = next((j for j in self.jobs if j["id"] == jid), None)
        if not job:
            raise ApiError("No such job")
        if job["status"] in ("queued", "running"):
            job["status"] = "cancelled"

    def reveal_job(self, jid):
        if not any(j["id"] == jid for j in self.jobs):
            raise ApiError("No such job")

    def thumb_path(self, disc_id, title, chapter=None):
        return None

    def shutdown(self):
        pass
