"""YADR backend: drive watcher, thumbnail worker, export jobs, player, names and settings. No UI."""
import argparse
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time

from . import disc

CACHE_DIR = os.path.expanduser("~/.cache/yadr")
NAMES_FILE = os.path.expanduser("~/.local/share/yadr/names.json")
SETTINGS_FILE = os.path.expanduser("~/.config/yadr/settings.json")
THEMES = ("system", "light", "dark")
DRIVE = threading.Lock()  # the one DVD drive: every ffmpeg read (thumbnail or export) holds it
CHILDREN = set()          # live ffmpeg/mpv processes, terminated on shutdown
QUALITY = ("original", "h264", "h265")


class ApiError(Exception):
    """A user-facing error. The message is shown as it is."""


def log(*a):
    print("yadr:", *a, file=sys.stderr, flush=True)


def lsblk_roms():
    out = subprocess.run(["lsblk", "-J", "-o", "NAME,TYPE,LABEL,MOUNTPOINTS"],
                         capture_output=True, text=True, timeout=10, check=True).stdout
    return [d for d in json.loads(out)["blockdevices"] if d.get("type") == "rom"]


def mounted(row):
    return [m for m in row.get("mountpoints") or [] if m]


def ifo_sig(mp):
    """Per-disc signature of a mounted disc: a swapped disc with the same label has a different IFO."""
    try:
        st = os.stat(os.path.join(mp, "VIDEO_TS", "VIDEO_TS.IFO"))
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def thumb_file(disc_id, title, chap=None):
    name = f"{title}.jpg" if chap is None else f"{title}-c{chap}.jpg"
    return os.path.join(CACHE_DIR, disc_id, name)


def thumbs_of(disc_id):
    try:
        names = os.listdir(os.path.join(CACHE_DIR, disc_id))
    except FileNotFoundError:
        return []
    return sorted(int(f[:-4]) for f in names if f.endswith(".jpg") and f[:-4].isdigit())


def chapter_thumbs_of(disc_id):
    out = {}
    try:
        names = os.listdir(os.path.join(CACHE_DIR, disc_id))
    except FileNotFoundError:
        return out
    for f in names:
        m = re.fullmatch(r"(\d+)-c(\d+)\.jpg", f)
        if m:
            out.setdefault(m[1], []).append(int(m[2]))
    return {t: sorted(v) for t, v in out.items()}


def chapter_span(item, n):
    """(start, end) seconds of 1-based chapter n, or None if chapterTimes doesn't cover it."""
    times = item["chapterTimes"]
    if not 1 <= n <= len(times):
        return None
    return times[n - 1], (times[n] if n < len(times) else item["duration"])


def ordered_items(d):
    """(item, is_movie_main) for every title with a thumbnail, in the spec's order, without duplicates."""
    out = []
    if d["movie"]:
        out += [(d["movie"]["main"], True)] + [(v, False) for v in d["movie"]["versions"]]
    out += [(e, False) for e in d["extras"]]
    out += [(p, False) for e in d["extras"] for p in e.get("parts", [])]
    result, seen = [], set()
    for item, main in out:
        if not item["interactive"] and item["title"] not in seen:
            seen.add(item["title"])
            result.append((item, main))
    return result


def find_item(d, title):
    for item in [i for i, _ in ordered_items(d)] + d["other"]:
        if item["title"] == title:
            return item
    return None


def check_play(d, title, audio, sub, chapter):
    """Validate a play request against disc d. Returns the title's item."""
    if not isinstance(title, int) or not 1 <= title <= 99:
        raise ApiError("bad title")
    item = find_item(d, title)
    if not item:
        raise ApiError("No such title")
    if (audio is not None and audio not in [a["id"] for a in item["audio"]]) or \
            (sub is not None and sub not in [s["id"] for s in item["subs"]]):
        raise ApiError("bad track selection")
    if chapter is not None and not (type(chapter) is int and 1 <= chapter <= item["chapters"]):
        raise ApiError("bad chapter")
    return item


def check_export(d, title, quality, audio, subs, folder, filename, chapters):
    """Validate an export request against disc d. Returns (item, duration, folder, name)."""
    item = find_item(d, title)
    if not item:
        raise ApiError("No such title")
    if not item["exportable"]:
        raise ApiError("This title can't be exported")
    if quality not in QUALITY:
        raise ApiError("bad quality")
    audio, subs = audio or [], subs or []
    if not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in (audio, subs)):
        raise ApiError("bad track selection")
    if not (set(audio) <= {a["id"] for a in item["audio"]} and set(subs) <= {s["id"] for s in item["subs"]}):
        raise ApiError("bad track selection")
    duration = item["duration"]
    if chapters is not None:
        ok = isinstance(chapters, list) and len(chapters) == 2 and all(type(c) is int for c in chapters) \
            and 1 <= chapters[0] <= chapters[1] <= item["chapters"]
        first = chapter_span(item, chapters[0]) if ok else None
        last = chapter_span(item, chapters[1]) if ok else None
        if not (first and last):  # bad range, or chapterTimes doesn't cover it
            raise ApiError("bad chapter range")
        duration = last[1] - first[0]
    folder = os.path.expanduser(str(folder or "~/Videos"))
    if not os.path.isabs(folder):
        raise ApiError("folder must be an absolute path")
    name = re.sub(r"[\x00-\x1f\x7f/]", "", str(filename or item["defaultName"])).strip()[:200]
    return item, duration, folder, name or f"Title {item['title']}"


def thumb_cmd(dev, item, main, out, chap=None):
    width, extra = 320, []
    if chap:
        lo, hi = chapter_span(item, chap)
        extra, start, width = ["-chapter_start", str(chap)], min(3, (hi - lo) / 2), 240
    elif main:
        extra, start = ["-chapter_start", str(max(2, item["chapters"] // 4))], 5
    else:
        start = min(4, item["duration"] / 2)
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "dvdvideo",
            "-title", str(item["title"]), *extra, "-i", dev, "-ss", str(start), "-frames:v", "1",
            "-vf", f"scale={width}:-2:out_range=pc,format=yuvj420p", "-q:v", "3", "-y", out]


def export_cmd(job, part):
    dev, title, quality, audio, subs, name, chapters = job.spec
    span = ["-chapter_start", str(chapters[0]), "-chapter_end", str(chapters[1])] if chapters else []
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "dvdvideo",
           "-title", str(title), *span, "-i", dev, "-map", "0:v:0"]
    for sid in audio + subs:
        cmd += ["-map", f"0:i:{sid}"]
    cmd += ["-metadata", f"title={name}", "-disposition:a:0", "default", "-progress", "pipe:1", "-nostats"]
    if quality == "original":
        cmd += ["-c", "copy"]
    elif quality == "h264":
        cmd += ["-vf", "bwdif=deint=interlaced", "-c:v", "libx264", "-crf", "20", "-preset", "medium",
                "-c:a", "copy", "-c:s", "copy"]
    else:
        cmd += ["-vf", "bwdif=deint=interlaced", "-c:v", "libx265", "-crf", "22", "-preset", "medium",
                "-x265-params", "log-level=error", "-c:a", "copy", "-c:s", "copy"]
    return cmd + ["-f", "matroska", "-y", part]


def mpv_track_args(item, audio, sub):
    """mpv numbers a DVD's tracks from 1 by position among the streams the title has (its 'logical N')."""
    a = ["--aid=%d" % ([x["id"] for x in item["audio"]].index(audio) + 1)] if audio else []
    s = ["--sid=%d" % ([x["id"] for x in item["subs"]].index(sub) + 1)] if sub else ["--sid=no"]
    return a + s


def run_child(cmd, timeout):
    """Run a helper to completion; raise RuntimeError with its last stderr line on failure."""
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err)
        CHILDREN.add(p)
        try:
            rc = p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            raise RuntimeError("timed out")
        finally:
            CHILDREN.discard(p)
        if rc:
            err.seek(0)
            tail = err.read().decode(errors="replace").strip().splitlines()
            raise RuntimeError(tail[-1] if tail else f"exit code {rc}")


class Job:
    FIELDS = ("id", "title", "name", "quality", "path", "status", "progress", "speed", "eta", "error", "chapters")

    def __init__(self, n, spec, path, duration):
        self.id = str(n)
        self.spec = spec  # (device, title, quality, audio ids, sub ids, name)
        self.title, self.name, self.quality, self.chapters = spec[1], spec[5], spec[2], spec[6]
        self.path, self.duration = path, duration
        self.status, self.progress, self.speed, self.eta, self.error = "queued", 0.0, None, None, None
        self.proc, self.media_s = None, 0.0

    def public(self):
        return {k: getattr(self, k) for k in self.FIELDS}


class Jobs:
    """Serial export queue. Each running job holds the drive lock for its whole ffmpeg run."""

    def __init__(self):
        self.lock = threading.Lock()
        self.all = []
        self.q = queue.Queue()
        threading.Thread(target=self._work, daemon=True).start()

    def add(self, spec, path, duration):
        with self.lock:
            job = Job(len(self.all) + 1, spec, path, duration)
            self.all.append(job)
        self.q.put(job)
        return job

    def get(self, jid):
        with self.lock:
            return next((j for j in self.all if j.id == jid), None)

    def public(self):
        with self.lock:
            return [j.public() for j in self.all]

    def paths_in_flight(self):
        with self.lock:
            return {j.path for j in self.all if j.status in ("queued", "running")}

    def active(self):
        with self.lock:
            return any(j.status in ("queued", "running") for j in self.all)

    def cancel(self, job):
        with self.lock:
            if job.status not in ("queued", "running"):
                return
            job.status = "cancelled"
            if job.proc:
                job.proc.terminate()

    def abort_all(self, msg):
        with self.lock:
            for j in self.all:
                if j.status in ("queued", "running"):
                    j.error = msg
                    if j.proc:
                        j.proc.terminate()

    def stop(self):
        self.abort_all("YADR quit")
        for j in self.all:
            if j.proc and j.proc.poll() is None:
                j.proc.kill()
                j.proc.wait()
        for j in self.all:
            if j.status != "done" and os.path.exists(j.path + ".part"):
                os.remove(j.path + ".part")

    def _work(self):
        while True:
            job = self.q.get()
            with DRIVE:
                self._run(job)

    def _run(self, job):
        part = job.path + ".part"
        with self.lock:
            if job.status != "queued":
                return
            if job.error:
                job.status = "failed"
                return
            job.status = "running"
        err = tempfile.TemporaryFile()
        try:
            with self.lock:
                if job.status != "running":  # cancelled after it was marked running
                    return
                job.proc = subprocess.Popen(export_cmd(job, part), stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=err, text=True)
                CHILDREN.add(job.proc)
            for line in job.proc.stdout:
                k, _, v = line.strip().partition("=")
                with self.lock:
                    self._progress(job, k, v)
            rc = job.proc.wait()
            err.seek(0)
            tail = err.read().decode(errors="replace").strip().splitlines()
            with self.lock:
                if job.status == "cancelled":
                    pass
                elif job.error or rc:
                    job.status = "failed"
                    job.error = job.error or (tail[-1] if tail else f"ffmpeg exited with code {rc}")
                else:
                    os.replace(part, job.path)
                    job.status, job.progress, job.eta = "done", 1.0, 0
        except Exception as e:  # keep the queue worker alive whatever goes wrong
            if job.proc and job.proc.poll() is None:  # e.g. the stdout read failed: don't orphan ffmpeg
                job.proc.kill()
                job.proc.wait()
            with self.lock:
                job.status, job.error = "failed", str(e)
        finally:
            CHILDREN.discard(job.proc)
            err.close()
            if job.status != "done" and os.path.exists(part):
                os.remove(part)

    @staticmethod
    def _progress(job, k, v):
        if k == "out_time_us":
            try:
                job.media_s = int(v) / 1e6
            except ValueError:
                return
            job.progress = min(1.0, job.media_s / job.duration) if job.duration else 0.0
        elif k == "speed":
            job.speed = v.strip()
            try:
                sp = float(v.rstrip("x"))
                job.eta = max(0, (job.duration - job.media_s) / sp) if sp > 0 else None
            except ValueError:
                job.eta = None


def write_json(path, obj):
    """Atomic write: a crash mid-write leaves the old file, not a truncated one."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            theme = json.load(f).get("theme")
    except (OSError, ValueError, AttributeError):
        theme = None
    return {"theme": theme if theme in THEMES else "system"}


def save_settings(settings):
    write_json(SETTINGS_FILE, settings)


class App:
    def __init__(self):
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.drive = None          # {"device", "label", "hasDisc"}
        self.status, self.error, self.disc = "scanning", None, None  # until the first drive poll says otherwise
        self.key = None            # (device, label) of the last scan attempt
        self.thumb_failed = set()
        self.chap_queue = []       # (title, chapter) waiting for thumbnails; served before the normal queue
        self.chap_run = 0          # chapter thumbs made since the last normal one
        self.names = self._load_names()
        self.jobs = Jobs()
        self.mpv, self.mpv_title = None, None

    # names -------------------------------------------------------------
    @staticmethod
    def _load_names():
        try:
            with open(NAMES_FILE) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    # drive watcher -----------------------------------------------------
    def _set_scan(self, status, d=None, error=None):
        with self.lock:
            self.status, self.disc, self.error = status, d, error

    def watch_drive(self):
        roms = lsblk_roms()
        if not roms:
            self.drive, self.key = None, None
            self._set_scan("nodrive")
            self.jobs.abort_all("The DVD drive was disconnected.")
            return
        r = roms[0]
        dev, label = "/dev/" + r["name"], r.get("label")
        self.drive = {"device": dev, "label": label or "", "hasDisc": bool(label)}
        if not label:
            self.key = None
            self._set_scan("nodisc")
            self.jobs.abort_all("The disc was removed.")
            return
        mps = mounted(r)
        key = (dev, label, ifo_sig(mps[0]) if mps else None)
        if key == self.key:
            return
        self.key = key  # set before mounting, so a failed mount or scan isn't retried every 2 s
        self.thumb_failed.clear()
        with self.lock:
            self.chap_queue.clear()
        self._set_scan("scanning")
        try:
            if not mps:
                p = subprocess.run(["udisksctl", "mount", "-b", dev], capture_output=True, text=True, timeout=60)
                if p.returncode:
                    raise RuntimeError("couldn't mount the disc: " + (p.stderr.strip() or p.stdout.strip()))
                mps = mounted(next(x for x in lsblk_roms() if x["name"] == r["name"]))
            if not mps:
                raise RuntimeError("the disc is not mounted")
            self.key = (dev, label, ifo_sig(mps[0]))
            self._set_scan("ready", disc.scan(os.path.join(mps[0], "VIDEO_TS"), label))
        except Exception as e:
            log("scan failed:", e)
            self._set_scan("error", None, str(e))

    def watch_loop(self):
        while True:
            try:
                self.watch_drive()
            except Exception as e:  # lsblk hiccup or USB drop: try again in 2 s
                log("drive watcher:", e)
            self.wake.wait(2)
            self.wake.clear()

    # thumbnails --------------------------------------------------------
    def thumb_loop(self):
        while True:
            try:
                busy = self.thumb_step()
            except Exception as e:
                log("thumbnail worker:", e)
                busy = False
            if not busy:
                time.sleep(1)

    def thumb_step(self):
        with self.lock:
            d = self.disc if self.status == "ready" else None
            dev = self.drive["device"] if self.drive else None
        if d is None or dev is None or self.jobs.active() or self.mpv_running():
            return False
        item, main, chap = self._next_thumb(d)
        if item is None:
            return False
        out = thumb_file(d["id"], item["title"], chap)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = out[:-4] + ".tmp.jpg"  # ffmpeg picks the muxer from the extension
        try:
            with DRIVE:
                run_child(thumb_cmd(dev, item, main, tmp, chap), timeout=60)
            os.replace(tmp, out)
        except Exception as e:
            log(f"thumbnail for title {item['title']}{'' if chap is None else f' chapter {chap}'} skipped: {e}")
            self.thumb_failed.add((d["id"], item["title"], chap))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return True

    def _chap_pending(self, d, title, n):
        return (find_item(d, title) is not None and not os.path.exists(thumb_file(d["id"], title, n))
                and (d["id"], title, n) not in self.thumb_failed)

    def _next_thumb(self, d):
        """(item, is_movie_main, chapter): chapter thumbs first, but one normal thumb after every 3."""
        with self.lock:
            self.chap_queue = [q for q in self.chap_queue if self._chap_pending(d, *q)]
            normal = next(((i, m) for i, m in ordered_items(d)
                           if not os.path.exists(thumb_file(d["id"], i["title"]))
                           and (d["id"], i["title"], None) not in self.thumb_failed), None)
            if self.chap_queue and (normal is None or self.chap_run < 3):
                self.chap_run += 1
                title, n = self.chap_queue.pop(0)
                return find_item(d, title), False, n
            if normal:
                self.chap_run = 0
                return normal[0], normal[1], None
        return None, None, None

    # player ------------------------------------------------------------
    def mpv_running(self):
        return self.mpv is not None and self.mpv.poll() is None

    def stop_mpv(self):
        if self.mpv_running():
            self.mpv.terminate()
            try:
                self.mpv.wait(5)
            except subprocess.TimeoutExpired:
                self.mpv.kill()

    def _launch_mpv(self, dev, title, opts):
        self.stop_mpv()
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(os.path.join(CACHE_DIR, "mpv.log"), "w") as log_file:
            self.mpv = subprocess.Popen(["mpv", f"--dvd-device={dev}", *opts,
                                         f"dvd://{title - 1}"], stdin=subprocess.DEVNULL,
                                        stdout=log_file, stderr=subprocess.STDOUT)
        CHILDREN.add(self.mpv)
        self.mpv_title = title

    # state -------------------------------------------------------------
    def state(self):
        with self.lock:
            d = self.disc
            return {
                "drives": [self.drive] if self.drive else [],
                "scan": {"status": self.status, "error": self.error, "disc": d},
                "names": dict(self.names.get(d["id"], {})) if d else {},
                "thumbs": thumbs_of(d["id"]) if d else [],
                "chapterThumbs": chapter_thumbs_of(d["id"]) if d else {},
                "jobs": self.jobs.public(),
                "playing": {"title": self.mpv_title} if self.mpv_running() else None,
            }

    # public interface (the GUI calls these) ----------------------------
    def rescan(self):
        self.key = None
        self.wake.set()

    def eject(self):
        if not self.drive:
            raise ApiError("No drive")
        p = subprocess.run(["eject", self.drive["device"]], capture_output=True, text=True, timeout=60)
        if p.returncode:
            raise ApiError(p.stderr.strip() or "eject failed")
        self.key = None
        self.wake.set()

    def chapter_thumbs(self, title):
        if not isinstance(title, int):
            raise ApiError("bad title")
        with self.lock:
            if not self.disc:
                raise ApiError("The disc isn't ready")
            item = find_item(self.disc, title)
            if not item:
                raise ApiError("No such title")
            for n in range(1, item["chapters"] + 1):
                span = chapter_span(item, n)  # skips padding-length and uncovered chapters
                if span and span[1] - span[0] >= 2 and (title, n) not in self.chap_queue:
                    self.chap_queue.append((title, n))

    def play(self, title, audio=None, sub=None, chapter=None):
        if not self.drive:
            raise ApiError("No drive")
        with self.lock:
            d = self.disc
        if not d:
            raise ApiError("The disc isn't ready")
        item = check_play(d, title, audio, sub, chapter)
        opts = mpv_track_args(item, audio, sub) + ([f"--start=#{chapter}"] if chapter else [])  # mpv's #n is 1-based
        self._launch_mpv(self.drive["device"], title, opts)

    def export(self, title, quality, audio, subs, folder, filename, chapters=None):
        with self.lock:
            d, dev = self.disc, (self.drive or {}).get("device")
        if self.status != "ready" or not d:
            raise ApiError("The disc isn't ready")
        item, duration, folder, name = check_export(d, title, quality, audio, subs, folder, filename, chapters)
        audio, subs = audio or [], subs or []
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            raise ApiError(f"can't create folder: {e}")
        taken = self.jobs.paths_in_flight()
        path, n = os.path.join(folder, name + ".mkv"), 2
        while os.path.exists(path) or os.path.exists(path + ".part") or path in taken:
            path = os.path.join(folder, f"{name} ({n}).mkv")
            n += 1
        spec = (dev, item["title"], quality, audio, subs, name, chapters)
        return self.jobs.add(spec, path, duration).public()

    def rename(self, title, name):
        name = str(name or "").strip()
        if not isinstance(title, int):
            raise ApiError("bad title")
        with self.lock:
            if not self.disc:
                raise ApiError("No disc")
            names = self.names.setdefault(self.disc["id"], {})
            if name:
                names[str(title)] = name[:200]
            else:
                names.pop(str(title), None)
            write_json(NAMES_FILE, self.names)
            return dict(names)

    def cancel_job(self, jid):
        job = self.jobs.get(jid)
        if not job:
            raise ApiError("No such job")
        self.jobs.cancel(job)

    def reveal_job(self, jid):
        job = self.jobs.get(jid)
        if not job:
            raise ApiError("No such job")
        subprocess.Popen(["xdg-open", os.path.dirname(job.path)], stdin=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)

    def thumb_path(self, disc_id, title, chapter=None):
        if not re.fullmatch(r"[0-9a-f]{16}", str(disc_id)):
            return None
        f = thumb_file(disc_id, title, chapter)
        return f if os.path.isfile(f) else None

    def shutdown(self):
        self.jobs.stop()
        self.stop_mpv()
        for p in list(CHILDREN):
            p.terminate()
        for p in list(CHILDREN):
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="yadr", description="Rip and play DVDs.")
    ap.add_argument("--mock", metavar="FIXTURE.json", help="dev only: use a scanned disc JSON instead of a drive")
    ap.add_argument("--movie", action="store_true", help="with --mock: wrap it into a synthetic movie disc")
    args = ap.parse_args(argv)

    if args.mock:
        from .mock import MockApp
        if not os.path.isfile(args.mock):
            ap.exit(1, f"yadr: no such fixture: {args.mock}\n")
        app = MockApp(args.mock, "movie" if args.movie else "1")
    else:
        app = App()
        threading.Thread(target=app.watch_loop, daemon=True).start()
        threading.Thread(target=app.thumb_loop, daemon=True).start()
    try:
        from .gui import run
        run(app)
    finally:
        app.shutdown()
