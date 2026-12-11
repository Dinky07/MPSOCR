#!/usr/bin/env python3
"""qc_stage.py - second stage for quality scans (Dino 11 Dec 2026): what the release-note reader holds as "no release
note" (QC scans from Chronoscan\\QCScans and the back-fill of ScanToFile\\Joanne) is split into documents, each one
named and read by qc_reader, and listed in a check workbook - the same way as the purchase orders.

    python3 qc_stage.py scan [--limit N] [--max-pages N]   # look only: reads, writes work/qc_stage/scan/<hash>.json
    python3 qc_stage.py sheet                              # reports/QC documents check <stamp>.xlsx from the scans not yet on a sheet

scan changes nothing in the queues: the held scans stay where they are. Filing the checked rows into their queues
(QCPs, WeldingProcedures, WelderQualifications, CalibrationCertificates, QCRecords) is the next step (apply).
Stop a running scan: touch work/qc_stage/STOP. A scan picks up where the last one ended.

Per held scan: every page gets a class - from its own title in the text layer, else (pages with enough text and no
title) from the vision model's "what is this page" step; pages are grouped into documents; each document's first page
is read for its class's fields. Data book dividers and "not applicable" pages are not documents: they are kept as the
scan's sections (which section of which job's data book holds what, and which sections the book declares empty).
Welder ID numbers are never kept: see qc_reader.
"""
import argparse, glob, json, os, re, subprocess, sys, time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/srv/ocr/pipeline")
import qc_reader as q                                  # noqa: E402

ROOT = Path("/srv/ocr/scans/pipeline")
HOLD = ROOT / "out" / "ReleaseNotes" / "hold"
WORK = ROOT / "work" / "qc_stage"
SCAN = WORK / "scan"
VERSION = "qc_stage 0.1 / qc_reader 0.3"          # 918
SECTION = [("non_conformance", r"NON.{0,3}CONFORM|CONCESSION"), ("data_book_release", r"DATA\s*BOOK\s+RELEASE"), ("index", r"INDEX"),
           ("qcp", r"QUALITY\s+CONTROL\s+PLAN|\bQCP"), ("drawings", r"DRAWING|ISOMETRIC"), ("welding", r"WELD"),
           ("material", r"MATERIAL|MILL\s+CERT"), ("ndt", r"\bNDT\b|\bNDE\b|NON.{0,3}DESTRUCT|X.?RAY|RADIOGRAPH"),
           ("pressure_test", r"HYDRO|PRESSURE\s+TEST"), ("galvanising", r"GALVANI"), ("paint_lining", r"PAINT|RUBBER|LINING|COATING|CORROSION"),
           ("ceramics", r"CERAMIC"), ("fabrication_release", r"FABRICATION|RELEASE|INSPECTION"), ("calibration", r"CALIBRAT")]
SHORT = {"welder_certificate": 8, "calibration_certificate": 4, "galvanising_certificate": 3, "ndt_callout_record": 2, "index_approval": 3,
         "data_book_release": 2, "concession_request": 4, "technical_query": 6}


def run(cmd, timeout=120):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def page_text(pdf, n):
    return run(["pdftotext", "-layout", "-f", str(n), "-l", str(n), str(pdf), "-"]).stdout


def mask(t, n=200):
    """A short piece of page text that is safe to keep: no digit run of 9 or more."""
    return re.sub(r"(?:\d[ ]?){9,}", "<digits> ", re.sub(r"\s+", " ", t or "")).strip()[:n]


def section_of(text):
    t = text or ""
    head = t[:t.upper().find("ITEM")] if "ITEM" in t.upper() else t          # the boxed title stands above "ITEM - n."
    kind = next((k for k, rx in SECTION if re.search(rx, head, re.I)), None) or next((k for k, rx in SECTION if re.search(rx, t, re.I)), "other")
    item = re.search(r"ITEM\s*[-–—.:]?\s*(\d{1,2})\b", t, re.I)
    job = re.search(r"MPS\s*N[O0]\.?\s*:?\s*(\d{4,5})\s?([A-Z])\b", t, re.I)
    return {"kind": kind, "item": int(item.group(1)) if item else None, "job_number": (job.group(1) + job.group(2).upper()) if job else None,
            "text": mask(t)}


def held():
    out = []
    for js in sorted(glob.glob(str(HOLD / "*.json"))):
        try:
            sc = json.load(open(js, encoding="utf-8"))
        except Exception:
            continue
        f = sc.get("fields") or {}
        pdf = HOLD / str(sc.get("file") or "")
        if sc.get("hold_reason") == "no_release_note" and f.get("content_hash") and pdf.is_file():
            out.append((int(f.get("pages") or 0), Path(js), pdf, sc))
    return sorted(out, key=lambda x: (x[0], x[1].name))


def scan_one(js, pdf, sc, c, log):
    f = sc.get("fields") or {}
    n = int(run(["pdfinfo", str(pdf)]).stdout.split("Pages:")[1].split()[0])
    src = [int(x) for x in (sc.get("source_pages") or []) if str(x).isdigit()]
    pages, asked = [], 0
    for i in range(1, n + 1):
        t = page_text(pdf, i)
        cls, how, num, a = q.title_class(t), "title", None, None
        if cls is None:
            if re.search(r"PAGE\s*:?\s*[2-9]\s+OF\s+\d", t, re.I) or q.words(t) < 8:
                how = "continuation"                     # a later page of a form, or a page of pictures: stays with the page before
            else:
                a = q.classify_page(pdf, i, c, t)
                asked += 1
                cls, how = ((a.get("class") or "other"), "model") if a else (None, "model failed")
                num = (a or {}).get("document_number")
                if cls in ("divider", "not_applicable", "blank") and q.words(t) > 90:
                    cls = "other"                        # the model calls a full page a divider: not believed
        pages.append({"no": i, "text": t, "class": cls, "how": how, **({"number": num} if num else {}), "a": a})
    docs, sections, cur_sec = [], [], None
    for d in q.split(pages):
        p1 = pages[d["pages"][0] - 1]
        if d["class"] == "divider":
            cur_sec = dict(section_of(p1["text"]), page=p1["no"], state="empty", documents=0)
            sections.append(cur_sec)
            continue
        if d["class"] == "not_applicable":
            if cur_sec is None:
                cur_sec = dict(section_of(""), page=p1["no"], state="empty", documents=0)
                sections.append(cur_sec)
            cur_sec["state"] = "not applicable"
            continue
        r = q.read_first_page(pdf, p1["no"], c, text=p1["text"], title=d["class"] if p1["how"] == "title" else None, known=p1.get("a"))
        flags = list(r["flags"])
        if len(d["pages"]) > SHORT.get(r["class"], 60):
            flags.append(f"{len(d['pages'])} pages for a {q.label(r['class']).lower()}: check that it is one document")
        if r["class"] == "release_note":
            flags.append("a release note page the release-note reader could not use: it stays held, read it by eye")
        if cur_sec is not None:
            cur_sec["documents"] += 1
            cur_sec["state"] = "content"
        fl = r["fields"]
        if not fl.get("job_number") and cur_sec and cur_sec.get("job_number") and r["class"] not in ("welder_certificate", "welder_continuity", "wps", "pqr", "calibration_certificate"):
            fl["job_number"], fl["job_from"] = cur_sec["job_number"], "section divider"
        docs.append({"idx": len(docs) + 1, "pages": d["pages"], "source_pages": [src[k - 1] for k in d["pages"] if k <= len(src)],
                     "class": r["class"], "title_class": d["class"] if p1["how"] == "title" else None, "fields": fl, "flags": flags, "steps": r["steps"],
                     "section": {k: cur_sec.get(k) for k in ("kind", "item", "job_number")} if cur_sec else None})
    out = {"version": VERSION, "at": datetime.now().astimezone().isoformat(timespec="seconds"), "held_json": js.name, "held_pdf": pdf.name,
           "content_hash": f["content_hash"], "source_file": sc.get("source_file"), "source_folder": sc.get("source_folder"),
           "source_sha256": sc.get("source_sha256"), "pages": n, "model_page_calls": asked,
           "page_classes": [{"no": p["no"], "class": p["class"], "how": p["how"]} for p in pages], "sections": sections, "docs": docs}
    return q.scrub(out)


def scan(a):
    pcfg = json.load(open("/srv/ocr/pipeline/config.json", encoding="utf-8"))
    c = dict(q.DEFAULTS, timeout=1500, ollama_url=pcfg.get("ollama_url", q.DEFAULTS["ollama_url"]), num_ctx=int(pcfg.get("num_ctx", 49152)))
    SCAN.mkdir(parents=True, exist_ok=True)
    todo = [(n, js, pdf, sc) for n, js, pdf, sc in held() if not (SCAN / f"{sc['fields']['content_hash']}.json").exists() and n <= a.max_pages]
    print(f"{len(todo)} held scans to read ({sum(x[0] for x in todo)} pages); limit {a.limit}", flush=True)
    t0, done, ndocs = time.time(), 0, 0
    for n, js, pdf, sc in todo[:a.limit]:
        if (WORK / "STOP").exists():
            print("STOP file: ending", flush=True)
            break
        t1 = time.time()
        try:
            out = scan_one(js, pdf, sc, c, print)
        except Exception as e:
            print(f"FAILED {pdf.name}: {e!r}"[:300], flush=True)
            continue
        tmp = SCAN / f"{out['content_hash']}.json.tmp"
        tmp.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, SCAN / f"{out['content_hash']}.json")
        done += 1
        ndocs += len(out["docs"])
        print(f"{done}/{min(len(todo), a.limit)} {pdf.name[:60]} | {n} p | {len(out['docs'])} documents, {len(out['sections'])} sections, "
              f"{out['model_page_calls']} page calls | {time.time() - t1:.0f}s | " + ", ".join(f"{d['class']}:{len(d['pages'])}" for d in out["docs"])[:200], flush=True)
        (WORK / "progress.json").write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "done": done, "of": min(len(todo), a.limit),
                                                        "documents": ndocs, "seconds": round(time.time() - t0)}), encoding="utf-8")
    print(f"scan ended: {done} held scans, {ndocs} documents, {time.time() - t0:.0f}s", flush=True)
    if done and not a.no_sheet:
        sheet(a)


def sheet(a):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    rows, secs, files = [], [], []
    for p in sorted(glob.glob(str(SCAN / "*.json"))):
        s = json.load(open(p, encoding="utf-8"))
        if s.get("sheet") and not a.all:
            continue
        files.append(p)
        for d in s["docs"]:
            f = d["fields"]
            sp = d.get("source_pages") or d["pages"]
            rows.append({"File it": "Y", "Type": q.label(d["class"]), "Number": f.get("document_number"), "Job": f.get("job_number"), "Date": f.get("date"),
                         "Customer": f.get("customer"), "Issued by": f.get("company"), "Person": f.get("welder_name"),
                         "Pages": len(d["pages"]), "Scan": s["held_pdf"], "Scan pages": f"{d['pages'][0]}-{d['pages'][-1]}" if len(d["pages"]) > 1 else str(d["pages"][0]),
                         "Section": ((d.get("section") or {}).get("kind") or "").replace("_", " "), "Check": "; ".join(d["flags"]), "Summary": f.get("summary"),
                         "Goes to": "stays held (Release Notes)" if d["class"] == "release_note" else q.queue(d["class"]), "Original file": s.get("source_file"),
                         "Original pages": f"{sp[0]}-{sp[-1]}" if len(sp) > 1 else str(sp[0]), "Key": f"{s['content_hash'][:16]}#{d['idx']}",
                         "_link": os.path.relpath(HOLD / s["held_pdf"], ROOT / "reports").replace("/", "\\")})
        for x in s["sections"]:
            secs.append([x.get("job_number"), x.get("item"), (x.get("kind") or "").replace("_", " "), x.get("state"), x.get("documents"), s.get("source_file"), x.get("text")])
    if not rows and not secs:
        print("nothing new for a sheet")
        return
    types = sorted({q.label(k) for k in q.CLASS if q.queue(k)} | {"Release note", "Drawing", "Delivery note", "Job transfer", "Other"})
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Check"
    cols = ["File it", "Type", "Number", "Job", "Date", "Customer", "Issued by", "Person", "Pages", "Scan", "Scan pages", "Section", "Check", "Summary",
            "Goes to", "Original file", "Original pages", "Key"]
    ws.append(cols)
    for cell in ws[1]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
    edit = PatternFill("solid", fgColor="FFF2CC")
    rows.sort(key=lambda r: (r["Original file"] or "", r["Scan"], int(str(r["Scan pages"]).split("-")[0])))
    for r in rows:
        ws.append([r.get(k) for k in cols])
        cell = ws.cell(row=ws.max_row, column=cols.index("Scan") + 1)
        cell.hyperlink, cell.font = r["_link"], Font(color="0563C1", underline="single")
        for k in ("File it", "Type", "Number", "Job", "Date"):
            ws.cell(row=ws.max_row, column=cols.index(k) + 1).fill = edit
    lst = wb.create_sheet("Types")
    for t in types:
        lst.append([t])
    if rows:
        dv = DataValidation(type="list", formula1=f"=Types!$A$1:$A${len(types)}", allow_blank=False)
        ws.add_data_validation(dv)
        dv.add(f"B2:B{len(rows) + 1}")
        yn = DataValidation(type="list", formula1='"Y,N"', allow_blank=False)
        ws.add_data_validation(yn)
        yn.add(f"A2:A{len(rows) + 1}")
    widths = {"File it": 7, "Type": 30, "Number": 24, "Job": 9, "Date": 11, "Customer": 24, "Issued by": 24, "Person": 18, "Pages": 6, "Scan": 46,
              "Scan pages": 9, "Section": 16, "Check": 50, "Summary": 60, "Goes to": 22, "Original file": 34, "Original pages": 10, "Key": 20}
    for i, k in enumerate(cols, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = widths.get(k, 14)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=cols[cell.column - 1] in ("Check", "Summary"), vertical="top")
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    s2 = wb.create_sheet("Sections")
    s2.append(["Job", "Item", "Section", "State", "Documents", "Original file", "Divider text"])
    for cell in s2[1]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
    for x in sorted(secs, key=lambda x: (str(x[5]), x[1] or 0)):
        s2.append(x)
    for i, w in enumerate([9, 6, 20, 16, 10, 40, 80], 1):
        s2.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    h = wb.create_sheet("How")
    for line in ["One row per document the reader found in the held quality scans. Nothing has been filed yet.",
                 "Open the scan (Scan link) at the page in 'Scan pages' and check the yellow columns: Type, Number, Job, Date.",
                 "Correct what is wrong. Type has a drop-down list. 'Check' says what the reader was unsure about.",
                 "File it = N: the pages stay in the hold queue and are not filed.",
                 "If a row is really two documents, or two rows are one document, write that in the Check column.",
                 "'Goes to' is the queue (and SharePoint library) for the reader's type; it follows the Type you set.",
                 "Sections: each data book divider found, and whether its section has documents, is declared not applicable, or is empty.",
                 "Save and close, then tell Claude to apply it."]:
        h.append([line])
    out = ROOT / "reports" / f"QC documents check {datetime.now():%Y-%m-%d %H%M}.xlsx"
    wb.save(out)
    for p in files:
        s = json.load(open(p, encoding="utf-8"))
        s["sheet"] = out.name
        Path(p).write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    print(json.dumps({"sheet": str(out), "documents": len(rows), "held_scans": len(files), "sections": len(secs),
                      "by_type": Counter(r["Type"] for r in rows).most_common(), "with_check_note": sum(1 for r in rows if r["Check"]),
                      "sections_not_applicable": sum(1 for x in secs if x[3] == "not applicable")}, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("scan")
    s.add_argument("--limit", type=int, default=10000)
    s.add_argument("--max-pages", type=int, default=100000)
    s.add_argument("--no-sheet", action="store_true")
    s.add_argument("--all", action="store_true")
    p = sp.add_parser("sheet")
    p.add_argument("--all", action="store_true", help="every scan, also those already on a sheet")
    a = ap.parse_args()
    scan(a) if a.cmd == "scan" else sheet(a)
