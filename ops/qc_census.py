#!/usr/bin/env python3
"""911 (10 Dec 2026): look-only census of the QC scans in ScanToFile/Joanne, page by page.

Dino wants the quality paper (data book sections, QCPs, welding records, NDT reports, release notes) read into the new
quality libraries. Before any reader or router is built this says what the 1,339 scans are: every page is rendered at
110 dpi grey, read with Tesseract, and given a page class by the words on it (data book divider + section, release
note, QCP, WPS, PQR, welder certificate, continuity page, NDT report, material certificate, ...).

Reads the NAS read-only mount; writes only under harvest/fp/qc_census_911/. Nothing is queued, read by the pipeline,
published or synced. 13-digit numbers (ID numbers on welder certificates) are masked before any text is kept.
Stops between files when harvest/fp/qc_census_911/STOP exists; run again to carry on (finished files are skipped).
"""
import glob, json, os, re, subprocess, sys, tempfile, time
from multiprocessing import Pool

SRC = "/mnt/nas-scans/ScanToFile/Joanne"
OUT = "/srv/ocr/scans/harvest/fp/qc_census_911"
ID13 = re.compile(r"(?<!\d)\d{6}[ ]?\d{4}[ ]?\d{3}(?!\d)")
SECTIONS = [("index approval", r"INDEX\s+APPROVAL|^\s*INDEX\s*$"), ("qcp", r"QUALITY\s+CONTROL\s+PLAN|\bQCP\b"),
            ("drawings", r"DRAWING"), ("welding records", r"WELD"), ("material certificates", r"MATERIAL\s+CERT|MILL\s+CERT"),
            ("ndt", r"\bNDT\b|NON.?DESTRUCTIVE"), ("fabrication release", r"FABRICATION|INSPECTION\s+RELEASE"),
            ("ceramics / corrosion", r"CERAMIC|CORROSION"), ("galvanising", r"GALVANI[SZ]"),
            ("paint / rubber lining", r"PAINT|RUBBER|LINING"), ("non-conformance", r"NON.?CONFORMANCE|CONCESSION"),
            ("data book release", r"DATA\s*BOOK\s+RELEASE")]
RULES = [("release note", r"RELEASE\s+NOTE"),
         ("continuity page", r"AUTHENTICATION\s+OF\s+COMPLIANCE|SIX.?MONTHLY"),
         ("welder certificate", r"WELDER.{0,40}(QUALIFICATION|PERFORMANCE|CERTIFICATE)|(QUALIFICATION|PERFORMANCE).{0,30}WELDER"),
         ("pqr", r"PROCEDURE\s+QUALIFICATION\s+RECORD"),
         ("wps", r"WELDING\s+PROCEDURE\s+SPECIFICATION|\bWPS\b"),
         ("pqr", r"\bPQR\b"),
         ("ndt report", r"MAGNETIC\s+PARTICLE|PENETRANT|RADIOGRAPH|ULTRASONIC|DEKRA|\bNDT\s+REPORT"),
         ("ncr", r"NON.?CONFORMANCE\s+REPORT|\bNCR\s*(NO|NUMBER|#)"),
         ("calibration certificate", r"CALIBRATION\s+CERTIFICATE|CERTIFICATE\s+OF\s+CALIBRATION"),
         ("qcp", r"QUALITY\s+CONTROL\s+PLAN|INSPECTION\s+(AND|&)\s+TEST\s+PLAN|\bQCP\s*(NO|NUMBER|#|:)|\bITP\b"),
         ("hydro test", r"HYDRO.?(STATIC)?\s*(TEST|PRESSURE)|PRESSURE\s+TEST\s+CERT"),
         ("galvanising certificate", r"GALVANI[SZ]"),
         ("material certificate", r"MILL\s+TEST|INSPECTION\s+CERTIFICATE|EN\s*10204|TEST\s+CERTIFICATE|HEAT\s*(NO|NUMBER)|CHEMICAL\s+(COMPOSITION|ANALYSIS)"),
         ("coating / lining report", r"\bDFT\b|DRY\s+FILM|SPARK\s+TEST|HOLIDAY|SHORE\s+(A|HARDNESS)|ADHESION|RUBBER\s+LIN|SURFACE\s+PROFILE"),
         ("data book release", r"DATA\s*BOOK\s+RELEASE"), ("index", r"INDEX\s+APPROVAL|DATA\s*BOOK\s+INDEX"),
         ("job transfer", r"JOB\s+TRANSFER"), ("delivery note", r"DELIVERY\s+NOTE"),
         ("workshop sheet / drawing", r"WORKSHOP|DRAWING\s*(NO|NUMBER)|\bDRG\b|\bISO(METRIC)?\b|SPOOL")]


def ocr(png, rot=0):
    src = png
    if rot:
        src = png[:-4] + f"_r{rot}.png"
        from PIL import Image
        with Image.open(png) as im:
            im.rotate(-rot, expand=True).save(src)          # clockwise, like the page turned by hand
    try:
        return subprocess.run(["tesseract", src, "stdout", "--psm", "3"], capture_output=True, text=True, timeout=120).stdout
    except Exception:
        return ""


def words(t):
    return len(re.findall(r"[A-Za-z]{4,}", t))


def classify(t):
    u = t.upper()
    if len(re.sub(r"\W", "", u)) < 25:
        return "blank", None, None
    job = None
    m = re.search(r"MPS\s*N[O0][.:]?\s*[:.]?\s*([0-9]{4,5}\s?[A-Z])\b", u)
    if m:
        job = m.group(1).replace(" ", "")
    if re.search(r"ITEM\s*[-–—.:]?\s*\d{1,2}\b", u) and (m or re.search(r"CONTRACT\s+N|PROJECT\s+N", u)) and words(t) < 90:
        for name, pat in SECTIONS:
            if re.search(pat, u, re.M):
                return "divider", name, job
        return "divider", "?", job
    for name, pat in RULES:
        if re.search(pat, u, re.S):
            return name, None, job
    return "other", None, job


def one(path):
    name = os.path.basename(path)
    done = os.path.join(OUT, "files", re.sub(r"[^A-Za-z0-9._-]", "_", name) + ".jsonl")
    if os.path.exists(done) or os.path.exists(os.path.join(OUT, "STOP")):
        return name, 0
    os.nice(15)
    rows = []
    with tempfile.TemporaryDirectory(dir=os.path.join(OUT, "tmp")) as td:
        try:
            subprocess.run(["pdftoppm", "-r", "110", "-gray", "-png", path, os.path.join(td, "p")], capture_output=True, timeout=3600)
        except Exception as e:
            rows.append({"file": name, "page": 0, "class": "unreadable pdf", "note": repr(e)[:80]})
        pngs = sorted(glob.glob(os.path.join(td, "p*.png")), key=lambda p: int(re.search(r"(\d+)\.png$", p).group(1)))
        for i, png in enumerate(pngs, 1):
            t = ocr(png); rot = 0
            if words(t) < 12:                      # turned page? try the other three ways and keep the wordiest
                for r in (180, 90, 270):
                    t2 = ocr(png, r)
                    if words(t2) > max(words(t), 11):
                        t, rot = t2, r
            t = ID13.sub("<13 digits>", t)
            cls, section, job = classify(t)
            rows.append({"file": name, "page": i, "pages": len(pngs), "class": cls, "section": section, "job": job, "rot": rot,
                         "words": words(t), "text": re.sub(r"\s+", " ", t)[:700]})
        if not pngs and not rows:
            rows.append({"file": name, "page": 0, "class": "unreadable pdf"})
    tmp = done + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for r in rows:
            r["mtime"] = int(os.path.getmtime(path)); r["bytes"] = os.path.getsize(path)
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, done)
    return name, len(rows)


if __name__ == "__main__":
    for d in ("files", "tmp"):
        os.makedirs(os.path.join(OUT, d), exist_ok=True)
    files = sorted(glob.glob(SRC + "/*.pdf") + glob.glob(SRC + "/*.PDF"), key=os.path.getmtime, reverse=True)
    t0 = time.time(); n = pages = 0
    with Pool(3) as pool:
        for name, k in pool.imap_unordered(one, files):
            n += 1; pages += k
            if n % 20 == 0 or n == len(files):
                json.dump({"files": len(files), "done_this_run": n, "pages_this_run": pages, "minutes": round((time.time() - t0) / 60, 1),
                           "at": time.strftime("%F %T"), "finished": n == len(files)}, open(os.path.join(OUT, "progress.json"), "w"))
    print("census finished", n, "files", pages, "pages", round((time.time() - t0) / 60), "min")
