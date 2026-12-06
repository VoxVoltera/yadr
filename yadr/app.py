"""YADR backend: HTTP API, drive watcher, thumbnail worker, export jobs, window."""
import argparse
import hmac
import json
import os
import queue
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import disc

HERE = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(HERE, "ui")
CACHE_DIR = os.path.expanduser("~/.cache/yadr")
NAMES_FILE = os.path.expanduser("~/.local/share/yadr/names.json")
DRIVE = threading.Lock()  # the one DVD drive: every ffmpeg read (thumbnail or export) holds it
CHILDREN = set()          # live ffmpeg/mpv processes, terminated on shutdown
QUALITY = ("original", "h264", "h265")


class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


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


class App:
    def __init__(self, token):
        self.token = token
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.window = None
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

    def _save_names(self):
        os.makedirs(os.path.dirname(NAMES_FILE), exist_ok=True)
        tmp = NAMES_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.names, f, indent=1)
        os.replace(tmp, NAMES_FILE)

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
        if d is None or self.jobs.active() or self.mpv_running():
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

    def play(self, dev, title, opts):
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
                "names": self.names.get(d["id"], {}) if d else {},
                "thumbs": thumbs_of(d["id"]) if d else [],
                "chapterThumbs": chapter_thumbs_of(d["id"]) if d else {},
                "jobs": self.jobs.public(),
                "playing": {"title": self.mpv_title} if self.mpv_running() else None,
            }

    # POST routes -------------------------------------------------------
    def post(self, path, body):
        if path == "/api/scan":
            self.key = None
            self.wake.set()
            return 200, {"ok": True}
        if path == "/api/eject":
            if not self.drive:
                raise ApiError(409, "No drive")
            p = subprocess.run(["eject", self.drive["device"]], capture_output=True, text=True, timeout=60)
            if p.returncode:
                raise ApiError(500, p.stderr.strip() or "eject failed")
            self.key = None
            self.wake.set()
            return 200, {"ok": True}
        if path == "/api/chapthumbs":
            return self._chapthumbs(body)
        if path == "/api/play":
            return self._play(body)
        if path == "/api/export":
            return self._export(body)
        if path == "/api/rename":
            return self._rename(body)
        if path == "/api/choose-folder":
            return 200, {"dir": self._choose_folder(body.get("start"))}
        m = re.fullmatch(r"/api/jobs/(\d+)/(cancel|reveal)", path)
        if m:
            job = self.jobs.get(m[1])
            if not job:
                raise ApiError(404, "No such job")
            if m[2] == "cancel":
                self.jobs.cancel(job)
                return 200, job.public()
            subprocess.Popen(["xdg-open", os.path.dirname(job.path)], stdin=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return 200, {"ok": True}
        raise ApiError(404, "not found")

    def _chapthumbs(self, body):
        title = body.get("title")
        if not isinstance(title, int):
            raise ApiError(400, "bad title")
        with self.lock:
            if not self.disc:
                raise ApiError(409, "The disc isn't ready")
            item = find_item(self.disc, title)
            if not item:
                raise ApiError(404, "No such title")
            for n in range(1, item["chapters"] + 1):
                span = chapter_span(item, n)  # skips padding-length and uncovered chapters
                if span and span[1] - span[0] >= 2 and (title, n) not in self.chap_queue:
                    self.chap_queue.append((title, n))
        return 200, {"ok": True}

    def _play(self, body):
        if not self.drive:
            raise ApiError(409, "No drive")
        with self.lock:
            d = self.disc
        if not d:
            raise ApiError(409, "The disc isn't ready")
        title, audio, sub = body.get("title"), body.get("audio"), body.get("sub")
        if not isinstance(title, int) or not 1 <= title <= 99:
            raise ApiError(400, "bad title")
        item = find_item(d, title)
        if not item:
            raise ApiError(404, "No such title")
        if (audio is not None and audio not in [a["id"] for a in item["audio"]]) or \
                (sub is not None and sub not in [s["id"] for s in item["subs"]]):
            raise ApiError(400, "bad track selection")
        chapter = body.get("chapter")
        if chapter is not None and not (type(chapter) is int and 1 <= chapter <= item["chapters"]):
            raise ApiError(400, "bad chapter")
        opts = mpv_track_args(item, audio, sub) + ([f"--start=#{chapter}"] if chapter else [])  # mpv's #n is 1-based
        self.play(self.drive["device"], title, opts)
        return 200, {"ok": True, "playing": {"title": title}}

    def _export(self, body):
        with self.lock:
            d, dev = self.disc, (self.drive or {}).get("device")
        if self.status != "ready" or not d:
            raise ApiError(409, "The disc isn't ready")
        item = find_item(d, body.get("title"))
        if not item:
            raise ApiError(404, "No such title")
        if not item["exportable"]:
            raise ApiError(400, "This title can't be exported")
        quality = body.get("quality")
        if quality not in QUALITY:
            raise ApiError(400, "bad quality")
        audio, subs = body.get("audio") or [], body.get("subs") or []
        if not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in (audio, subs)):
            raise ApiError(400, "bad track selection")
        if not (set(audio) <= {a["id"] for a in item["audio"]} and set(subs) <= {s["id"] for s in item["subs"]}):
            raise ApiError(400, "bad track selection")
        chapters, duration = body.get("chapters"), item["duration"]
        if chapters is not None:
            ok = isinstance(chapters, list) and len(chapters) == 2 and all(type(c) is int for c in chapters) \
                and 1 <= chapters[0] <= chapters[1] <= item["chapters"]
            spans = ok and chapter_span(item, chapters[0]) and chapter_span(item, chapters[1])
            if not spans:  # bad range, or chapterTimes doesn't cover it
                raise ApiError(400, "bad chapter range")
            duration = spans[1][1] - spans[0][0]
        folder = os.path.expanduser(str(body.get("dir") or "~/Videos"))
        if not os.path.isabs(folder):
            raise ApiError(400, "folder must be an absolute path")
        name = re.sub(r"[\x00-\x1f\x7f/]", "", str(body.get("filename") or item["defaultName"])).strip()[:200]
        name = name or f"Title {item['title']}"
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            raise ApiError(400, f"can't create folder: {e}")
        taken = self.jobs.paths_in_flight()
        path, n = os.path.join(folder, name + ".mkv"), 2
        while os.path.exists(path) or os.path.exists(path + ".part") or path in taken:
            path = os.path.join(folder, f"{name} ({n}).mkv")
            n += 1
        spec = (dev, item["title"], quality, audio, subs, name, chapters)
        return 200, self.jobs.add(spec, path, duration).public()

    def _rename(self, body):
        title, name = body.get("title"), str(body.get("name") or "").strip()
        if not isinstance(title, int):
            raise ApiError(400, "bad title")
        with self.lock:
            if not self.disc:
                raise ApiError(409, "No disc")
            names = self.names.setdefault(self.disc["id"], {})
            if name:
                names[str(title)] = name[:200]
            else:
                names.pop(str(title), None)
            self._save_names()
            return 200, {"ok": True, "names": dict(names)}

    def _choose_folder(self, start):
        start = os.path.expanduser(str(start or ""))
        start = start if os.path.isdir(start) else None
        if self.window is None:  # browser mode
            cmd = ["zenity", "--file-selection", "--directory"] + ([f"--filename={start}/"] if start else [])
            p = subprocess.run(cmd, capture_output=True, text=True)
            return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None
        return self._gtk_folder(start)

    def _gtk_folder(self, start):
        from gi.repository import GLib, Gtk
        result, done = {}, threading.Event()

        def ask():  # runs on the GTK main thread
            dlg = Gtk.FileChooserNative.new("Choose a folder", self.window,
                                            Gtk.FileChooserAction.SELECT_FOLDER, "Choose", "Cancel")
            if start:
                dlg.set_current_folder(start)
            if dlg.run() == Gtk.ResponseType.ACCEPT:
                result["dir"] = dlg.get_filename()
            dlg.destroy()
            done.set()
            return False

        GLib.idle_add(ask)
        done.wait(600)
        return result.get("dir")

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


def make_handler(app):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=UI_DIR, **kw)

        def log_message(self, fmt, *args):
            pass

        def send_bytes(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, code, obj):
            self.send_bytes(code, "application/json", json.dumps(obj).encode())

        def authorized(self, u):
            supplied = self.headers.get("X-YADR-Token")
            if supplied is None and u.path.startswith("/api/thumb/"):  # <img> can't send headers
                supplied = parse_qs(u.query).get("t", [None])[0]
            return hmac.compare_digest(supplied or "", app.token)

        def do_GET(self):
            u = urlsplit(self.path)
            if not u.path.startswith("/api/"):
                return super().do_GET()
            if not self.authorized(u):
                return self.send_json(403, {"error": "forbidden"})
            if u.path == "/api/state":
                return self.send_json(200, app.state())
            m = re.fullmatch(r"/api/thumb/([0-9a-f]{16})/([0-9]+)(?:-c([0-9]+))?\.jpg", u.path)
            if m:
                f_path = thumb_file(m[1], int(m[2]), int(m[3]) if m[3] else None)
                if os.path.isfile(f_path):
                    with open(f_path, "rb") as f:
                        return self.send_bytes(200, "image/jpeg", f.read())
            self.send_json(404, {"error": "not found"})

        def do_POST(self):
            u = urlsplit(self.path)
            if not u.path.startswith("/api/") or not self.authorized(u):
                return self.send_json(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n < 0:
                    raise ValueError
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self.send_json(400, {"error": "body must be a JSON object"})
            try:
                code, obj = app.post(u.path, body)
            except ApiError as e:
                code, obj = e.code, {"error": str(e)}
            except Exception as e:
                log("request failed:", u.path, e)
                code, obj = 500, {"error": str(e)}
            self.send_json(code, obj)

    return Handler


def run_window(app, url):
    from gi.repository import GLib, Gtk, WebKit2
    win = Gtk.Window(title="YADR")
    win.set_default_size(1180, 780)
    win.set_size_request(900, 600)
    view = WebKit2.WebView()
    view.load_uri(url)
    win.add(view)
    win.connect("destroy", lambda *_: Gtk.main_quit())
    app.window = win
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="yadr", description="Rip and play DVDs.")
    ap.add_argument("--browser", action="store_true", help="serve the UI to the system browser")
    ap.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: random)")
    ap.add_argument("--no-open", action="store_true", help="in browser mode, don't open a browser")
    args = ap.parse_args(argv)

    if not args.browser:
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            gi.require_version("WebKit2", "4.1")
            from gi.repository import Gtk, WebKit2  # noqa: F401
        except (ImportError, ValueError) as e:
            print(f"YADR: GTK/WebKit unavailable ({e}); using the browser instead.")
            args.browser = True

    app = App(secrets.token_urlsafe(24))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(app))
    url = f"http://127.0.0.1:{server.server_address[1]}/?t={app.token}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=app.watch_loop, daemon=True).start()
    threading.Thread(target=app.thumb_loop, daemon=True).start()
    print(f"YADR: {url}", flush=True)

    if not args.browser:
        try:
            run_window(app, url)
        finally:
            app.shutdown()
            server.shutdown()
        return

    if not args.no_open:
        subprocess.Popen(["xdg-open", url], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        app.shutdown()
        server.shutdown()
