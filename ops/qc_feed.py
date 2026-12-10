#!/usr/bin/env python3
"""914 (Dino 10 Dec 2026 18:59): "Leave all her files in place but send a copy to the reader. Do all the files that
are related to QC, so any certificates, reports, records, QCPs and NDTs."

Copies the QC scans of ScanToFile/Joanne into in/ReleaseNotes a few at a time, so the release-note reader works
through them without holding up the day's other scans. The originals are never moved or changed (read-only mount).

Which files: the page census (ops/qc_census.py -> harvest/fp/qc_census_911/files/) says what each file holds.
  fed    a file with at least one QC page (release note, QCP, WPS, PQR, welder certificate, continuity page, NDT report,
         coating / lining report, galvanising or calibration certificate, material certificate, NCR, hydro test, data
         book divider / index / release), or whose text has QC words (lining, pressure test, weld, certificate ...)
  asked  everything else (no recognisable words, drawings only, delivery notes, lists): harvest/fp/qc_feed/ask.csv,
         fed only when harvest/fp/qc_feed/FEED_ASK exists (Dino's answer)
Order: files with release-note pages first, then newest first. Scans over 80 pages only between 19:00 and 05:00.
At most KEEP files wait in in/ReleaseNotes at a time. Stop: touch harvest/fp/qc_feed/STOP. Log: harvest/fp/qc_feed/feed.log
"""
import csv, glob, hashlib, json, os, re, shutil, sqlite3, sys, time

SRC = "/mnt/nas-scans/ScanToFile/Joanne"
CENSUS = "/srv/ocr/scans/harvest/fp/qc_census_911/files"
OUT = "/srv/ocr/scans/harvest/fp/qc_feed"
INQ = "/srv/ocr/scans/pipeline/in/ReleaseNotes"
KEEP, SLEEP = 5, 180
QC = {"release note", "qcp", "wps", "pqr", "welder certificate", "continuity page", "ndt report", "coating / lining report",
      "galvanising certificate", "calibration certificate", "material certificate", "ncr", "hydro test", "data book release", "index", "divider"}
KW = re.compile(r"POLYMER|LINING|RUBBER|PRESSURE|HYDRO|WELD|INSPECTION\s+REPORT|CERTIFICAT|CERAMIC|GALV|\bQCP\b|QUALITY")


def log(msg):
    with open(os.path.join(OUT, "feed.log"), "a", encoding="utf-8") as fh:
        fh.write(time.strftime("%F %T ") + msg + "\n")


def plan():
    """[(order key, name, pages, feed?)] from the census, for files still in the source folder."""
    rows = []
    for f in glob.glob(CENSUS + "/*.jsonl"):
        try:
            pages = [json.loads(l) for l in open(f, encoding="utf-8")]
        except Exception:
            continue
        if not pages:
            continue
        name = pages[0]["file"]
        cl = {p.get("class") for p in pages}
        txt = " ".join((p.get("text") or "") for p in pages).upper()
        feed = bool(cl & QC) or bool(KW.search(txt)) or "QCP" in name.upper()
        rows.append(((0 if "release note" in cl else 1, -int(pages[0].get("mtime") or 0)), name, len(pages), feed))
    return sorted(rows)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    fedf = os.path.join(OUT, "fed.jsonl")
    fed = set()
    if os.path.exists(fedf):
        fed = {json.loads(l)["file"] for l in open(fedf, encoding="utf-8") if l.strip()}
    log(f"feeder started; {len(fed)} file(s) fed before")
    while not os.path.exists(os.path.join(OUT, "STOP")):
        rows = plan()
        ask = [r for r in rows if not r[3]]
        with open(os.path.join(OUT, "ask.csv"), "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh); w.writerow(["file", "pages"]); w.writerows([[r[1], r[2]] for r in ask])
        todo = [r for r in rows if (r[3] or os.path.exists(os.path.join(OUT, "FEED_ASK"))) and r[1] not in fed]
        waiting = [n for n in os.listdir(INQ) if os.path.isfile(os.path.join(INQ, n))] if os.path.isdir(INQ) else []
        json.dump({"at": time.strftime("%F %T"), "census_files": len(rows), "to_feed": sum(1 for r in rows if r[3]), "ask": len(ask),
                   "fed": len(fed), "left": len(todo), "waiting_in_queue": len(waiting)}, open(os.path.join(OUT, "status.json"), "w"))
        night = time.localtime().tm_hour >= 19 or time.localtime().tm_hour < 5
        room = KEEP - len(waiting)
        for key, name, pages, _ in todo:
            if room <= 0:
                break
            if pages > 80 and not night:
                continue
            src = os.path.join(SRC, name)
            if not os.path.isfile(src):
                fed.add(name); continue
            try:
                digest = sha(src)
                db = sqlite3.connect("file:/srv/ocr/pipeline/state.db?mode=ro", uri=True, timeout=20)
                have = db.execute("SELECT status FROM processed WHERE sha256 = ?", (digest,)).fetchone()
                db.close()
                if have:
                    res = f"skipped: already read ({have[0]})"
                else:
                    os.makedirs(os.path.join(INQ, "_meta"), exist_ok=True)
                    dst = os.path.join(INQ, name)
                    if os.path.exists(dst):
                        res = "skipped: a file of that name is waiting"
                    else:
                        with open(os.path.join(INQ, "_meta", name + ".json"), "w", encoding="utf-8") as fh:
                            json.dump({"source_folder": "ScanToFile\\Joanne"}, fh)
                        shutil.copyfile(src, dst + ".part")          # the worker ignores .part files
                        os.replace(dst + ".part", dst)
                        res = "fed"; room -= 1
            except Exception as e:
                res = "error: " + repr(e)[:120]
                log(f"{name}: {res}")
                time.sleep(30)
                continue
            fed.add(name)
            with open(fedf, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"file": name, "pages": pages, "sha256": digest, "result": res, "at": time.strftime("%F %T")}) + "\n")
            log(f"{name} ({pages} p): {res}")
        time.sleep(SLEEP)
    log("STOP seen; feeder ended")


if __name__ == "__main__":
    main()
