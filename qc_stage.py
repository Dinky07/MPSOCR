#!/usr/bin/env python3
"""qc_stage.py - second stage for quality scans (Dino 11 Dec 2026): what the release-note reader holds as "no release
note" (QC scans from Chronoscan\\QCScans and the back-fill of ScanToFile\\Joanne) is split into documents, each one
named and read by qc_reader, and listed in a check workbook - the same way as the purchase orders.

    python3 qc_stage.py scan [--limit N] [--max-pages N]   # look only: reads, writes work/qc_stage/scan/<hash>.json
    python3 qc_stage.py sheet                              # reports/QC documents check <stamp>.xlsx from the scans not yet on a sheet
    python3 qc_stage.py welders                            # look only: newest continuity date for welder certificates scanned without it
    python3 qc_stage.py apply --sheet FILE [--apply]       # file the checked rows; without --apply: counts only

scan changes nothing in the queues: the held scans stay where they are. apply cuts each checked row's pages into a
PDF with a sidecar in out/<queue> (QCPs, WeldingProcedures, WelderQualifications, CalibrationCertificates, QCRecords):
a row whose Check cell still has text goes to that queue's hold. A held scan whose pages are all filed moves to
work/qc_stage/done (nothing is deleted); one with pages left stays held with a note. One welder certificate or
welding procedure is filed once: the copy with the newest continuity date wins (the same certificate is in every
data book).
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
VERSION = "qc_stage 0.3 / qc_reader 0.3"          # 920
QDOC = {"QCPs": "qcp", "WeldingProcedures": "welding_procedure", "WelderQualifications": "welder_qualification",
        "CalibrationCertificates": "calibration_certificate", "QCRecords": "qc_record"}
OTHER_LABEL = {"Release note": "release_note", "Drawing": "drawing", "Delivery note": "delivery_note", "Job transfer": "job_transfer", "Other": "other", "Blank": "blank"}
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
            cur_sec = dict(section_of(p1["text"]), page=p1["no"], state="nothing held after the divider", documents=0)
            sections.append(cur_sec)
            continue
        if d["class"] == "not_applicable":
            if cur_sec is None:
                cur_sec = dict(section_of(p1["text"]), page=p1["no"], state="", documents=0)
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
        if r["class"] == "welder_certificate":
            fl.update(continuity(pdf, d["pages"], pages, c, flags))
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


def continuity(pdf, doc_pages, pages, c, flags):
    """The newest signed continuity row of a welder certificate: its continuity pages are read one by one."""
    dates, read = [], 0
    for k in doc_pages[1:]:
        p = pages[k - 1]
        t = p.get("text") if isinstance(p, dict) and "text" in p else page_text(pdf, k)
        if q.title_class(t) != "welder_continuity" and (p.get("class") if isinstance(p, dict) else None) != "welder_continuity":
            continue
        r = q.read_first_page(pdf, k, c, text=t, title="welder_continuity")
        read += 1
        dates += r["fields"].get("continuity_dates") or []
    dates = sorted(set(dates))
    if not read:
        flags.append("no continuity page with this certificate: continuity date not known")
    elif not dates:
        flags.append("continuity pages read but no date could be used: read the newest signed row by eye")
    return {"continuity_dates": dates, "continuity_date": dates[-1] if dates else None, "continuity_pages_read": read}


def fix_hashes():
    """919: until then the ID scrub also hit 13-digit runs inside file hashes (5 of 112 scan results). Put the true
    hashes back from the held scan's own sidecar and give the scan result its true name; the old key is kept so a
    workbook made before still finds it."""
    n = 0
    for p in sorted(glob.glob(str(SCAN / "*.json"))):
        try:
            s = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if all(re.fullmatch(r"[0-9A-Fa-f]{64}", str(s.get(k) or "")) for k in ("content_hash", "source_sha256")) and re.fullmatch(r"[0-9A-F]{64}", Path(p).stem):
            continue
        js = HOLD / s["held_json"]
        if not js.exists():
            cand = glob.glob(str(WORK / "done" / "*" / s["held_json"]))
            js = Path(cand[0]) if cand else js
        if not js.exists():
            continue
        sc = json.load(open(js, encoding="utf-8"))
        true = str((sc.get("fields") or {}).get("content_hash") or "")
        if not re.fullmatch(r"[0-9A-Fa-f]{64}", true):
            continue
        s.setdefault("old_key", Path(p).stem[:16])
        s["content_hash"], s["source_sha256"] = true, sc.get("source_sha256")
        new = SCAN / f"{true}.json"
        if new.exists() and new != Path(p):
            other = json.load(open(new, encoding="utf-8"))
            if other.get("applied") or (other.get("sheet") and not s.get("sheet")):
                s = dict(other, old_key=s["old_key"])                     # the copy already on a sheet stands
        new.write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
        if new != Path(p):
            dup = WORK / "done" / "renamed"
            dup.mkdir(parents=True, exist_ok=True)
            os.replace(p, dup / Path(p).name)
        n += 1
    if n:
        print(f"fix_hashes: {n} scan results given their true hash", flush=True)


def config():
    pcfg = json.load(open("/srv/ocr/pipeline/config.json", encoding="utf-8"))
    return dict(q.DEFAULTS, timeout=1500, ollama_url=pcfg.get("ollama_url", q.DEFAULTS["ollama_url"]), num_ctx=int(pcfg.get("num_ctx", 49152)))


def welders(a):
    """Scans made before 919 read only the certificate page: add the continuity date (look only, scan files updated)."""
    fix_hashes()
    c, n = config(), 0
    for p in sorted(glob.glob(str(SCAN / "*.json"))):
        s = json.load(open(p, encoding="utf-8"))
        todo = [d for d in s["docs"] if d["class"] == "welder_certificate" and "continuity_pages_read" not in d["fields"]]
        pdf = HOLD / s["held_pdf"]
        if not todo or not pdf.is_file() or (WORK / "STOP").exists():
            continue
        pcs = {x["no"]: x for x in s["page_classes"]}
        for d in todo:
            fl = []
            d["fields"].update(q.scrub(continuity(pdf, d["pages"], [pcs.get(i + 1, {}) for i in range(s["pages"])], c, fl)))
            d["flags"] += fl
            n += 1
            print(f"{s['held_pdf'][:50]} cert {d['fields'].get('certificate_number')}: continuity {d['fields'].get('continuity_date')} ({d['fields']['continuity_pages_read']} pages) {fl}", flush=True)
        Path(p).write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"welders: {n} certificates updated")


def scan(a):
    c = config()
    SCAN.mkdir(parents=True, exist_ok=True)
    fix_hashes()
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


PACK = ("coating_lining_report", "material_certificate")


def regroup(s):
    """920, on a scan result (no model call): drawings that followed another document become a document of their own
    (a 150-page 'QCP' was one QCP page and 149 drawings), and a run of coating / lining reports or of material
    certificates in one section becomes one pack (a subcontractor's 85 single DFT sheets are one record for the job)."""
    if s.get("regrouped") == 3:
        return False
    pc = {x["no"]: x.get("class") for x in s["page_classes"]}
    docs = sorted(s["docs"], key=lambda d: d["pages"][0])
    nxt, out = max([d["idx"] for d in docs] + [0]) + 1, []
    for d in docs:
        cut = None if d["class"] == "drawing" else next((i for i, k in enumerate(d["pages"]) if i > 0 and pc.get(k) == "drawing"), None)
        if cut is None:
            out.append(d)
            continue
        sp = d.get("source_pages") or []
        same = len(sp) == len(d["pages"])
        tail = {"idx": nxt, "pages": d["pages"][cut:], "source_pages": sp[cut:] if same else [], "class": "drawing", "title_class": None,
                "fields": {"summary": f"{len(d['pages']) - cut} drawing pages that followed a {q.label(d['class']).lower()}"}, "flags": [],
                "steps": ["920: split off"], "section": d.get("section")}
        nxt += 1
        d["pages"], d["source_pages"] = d["pages"][:cut], (sp[:cut] if same else sp)
        d["flags"] = [x for x in d["flags"] if "check that it is one document" not in x]
        out += [d, tail]
    def pack(d):                                         # a subcontractor's instrument certificate travels with its coating reports
        if d["class"] == "calibration_certificate" and not own_equipment(d["fields"]):
            return "coating_lining_report"
        return d["class"] if d["class"] in PACK else None

    prev = None
    for d in out:
        if d.get("merged_into"):
            continue
        if prev and pack(d) and pack(d) == pack(prev) and d["pages"][0] <= prev["pages"][-1] + 2 and (d.get("section") or {}) == (prev.get("section") or {}):
            pf, n = prev["fields"], d["fields"].get("document_number")
            if prev["class"] == "calibration_certificate" and d["class"] == "coating_lining_report":
                prev["class"] = "coating_lining_report"      # the pack is named after its reports
                for k in ("company", "customer", "summary", "report_type", "coating_system"):
                    if d["fields"].get(k):
                        pf[k] = d["fields"][k]
                pf["document_number"] = None
            nums = pf.setdefault("report_numbers", [pf["document_number"]] if pf.get("document_number") else [])
            if n and n not in nums:
                nums.append(n)
            prev["pages"] = prev["pages"] + d["pages"]
            prev["source_pages"] = (prev.get("source_pages") or []) + (d.get("source_pages") or [])
            prev["flags"] = list(dict.fromkeys(prev["flags"] + d["flags"]))
            if not pf.get("job_number") and d["fields"].get("job_number"):
                pf["job_number"] = d["fields"]["job_number"]
            d["merged_into"] = prev["idx"]
            continue
        prev = d
    for d in out:
        if d["class"] in PACK and not d.get("merged_into"):
            d["flags"] = [x for x in d["flags"] if "check that it is one document" not in x and "calibration certificate's fields" not in x]
            if len(d["fields"].get("report_numbers") or []) > 1:
                d["fields"]["document_number"] = None             # a pack: its report numbers are listed, none is "the" number
    s["docs"], s["regrouped"] = out, 3
    return True


def dup_key(d):
    """What makes two scans the same document: a welder's certificate, a welding procedure and a calibration
    certificate are copied into every data book."""
    f, c = d["fields"], d["class"]
    n = re.sub(r"[^A-Z0-9]", "", str(f.get("document_number") or "").upper())
    if c in ("welder_certificate", "welder_continuity"):
        if f.get("certificate_number"):
            return "welder:" + str(f["certificate_number"])
        nm = re.sub(r"[^A-Z]", "", str(f.get("welder_name") or "").upper())
        return f"welder:{nm}:{f.get('date') or ''}" if len(nm) >= 5 else None
    if c in ("wps", "pqr") and n:
        return f"{c}:{n}"
    if c == "calibration_certificate" and n:
        return "cal:" + n
    return None


def scan_date(s):
    m = re.search(r"DOC(\d\d)(\d\d)(\d\d)-", str(s.get("source_file") or ""))
    return f"20{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else ""


def own_equipment(f):
    return bool(re.search(r"mining\s+pressure|\bMPS\b", " ".join(str(f.get(k) or "") for k in ("customer", "summary")), re.I))


def goes_to(cls, f):
    if cls == "release_note":
        return "stays held (Release Notes)"
    if cls == "material_certificate":
        return "stays held (for the test certificate reader)"
    if cls == "calibration_certificate" and not own_equipment(f):
        return "QCRecords"                               # a subcontractor's instrument: with the job's records, not in MPS's register
    return "QCRecords" if q.queue(cls) == "NCRs" else q.queue(cls)


def sheet(a):
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    fix_hashes()
    rows, secs, files, loaded = [], [], [], {}
    redo = getattr(a, "redo", None)
    for p in sorted(glob.glob(str(SCAN / "*.json"))):
        s = json.load(open(p, encoding="utf-8"))
        if s.get("sheet") and not a.all and s.get("sheet") != redo:
            continue
        if s.get("applied"):
            continue
        regroup(s)
        files.append(p)
        loaded[p] = s
    # one row per document: the copies of a certificate or procedure stand behind the newest scan of it
    groups = {}
    for p, s in loaded.items():
        for d in s["docs"]:
            d.pop("dup_of", None)
            d.pop("copies", None)
            k = None if d.get("merged_into") else dup_key(d)
            if k:
                groups.setdefault(k, []).append((d["class"] == "welder_certificate", scan_date(s), len(d["pages"]), p, d))
    for k, m in groups.items():
        m.sort(key=lambda x: x[:3], reverse=True)
        head = m[0]
        head[4]["copies"] = len(m)
        for x in m[1:]:
            x[4]["dup_of"] = f"{loaded[head[3]]['content_hash'][:16]}#{head[4]['idx']}"
    c = None
    for p, s in loaded.items():
        pdf = HOLD / s["held_pdf"]
        pcs = {x["no"]: x for x in s["page_classes"]}
        for d in s["docs"]:
            if d["class"] == "welder_certificate" and not d.get("dup_of") and not d.get("merged_into") and "continuity_pages_read" not in d["fields"] \
                    and pdf.is_file() and not (WORK / "STOP").exists():
                c = c or config()
                fl = []
                d["fields"].update(q.scrub(continuity(pdf, d["pages"], [pcs.get(i + 1, {}) for i in range(s["pages"])], c, fl)))
                d["flags"] += fl
                print(f"continuity {s['held_pdf'][:44]} cert {d['fields'].get('certificate_number')}: {d['fields'].get('continuity_date')}", flush=True)
    for p, s in loaded.items():
        for d in s["docs"]:
            if d.get("merged_into") or d.get("dup_of"):
                continue
            f = d["fields"]
            sp = d.get("source_pages") or d["pages"]
            if d["class"] == "material_certificate" and not any("test certificate reader" in x for x in d["flags"]):
                d["flags"].append("material certificates belong to the test certificate reader: left held unless File it is set to Y")
            rows.append({"File it": "N" if d["class"] in ("material_certificate", "drawing", "release_note") else "Y", "Copies": d.get("copies") or 1,
                         "Report numbers": ", ".join(str(x) for x in f.get("report_numbers") or [])[:250] or None, "Type": q.label(d["class"]), "Number": f.get("document_number"), "Job": f.get("job_number"), "Date": f.get("date"),
                         "Customer": f.get("customer"), "Issued by": f.get("company"), "Person": f.get("welder_name"), "Continuity": f.get("continuity_date"),
                         "Pages": len(d["pages"]), "Scan": s["held_pdf"], "Scan pages": f"{d['pages'][0]}-{d['pages'][-1]}" if len(d["pages"]) > 1 else str(d["pages"][0]),
                         "Section": ((d.get("section") or {}).get("kind") or "").replace("_", " "), "Check": "; ".join(d["flags"]), "Summary": f.get("summary"),
                         "Goes to": goes_to(d["class"], f), "Original file": s.get("source_file"),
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
    cols = ["File it", "Type", "Number", "Job", "Date", "Customer", "Issued by", "Person", "Continuity", "Pages", "Copies", "Scan", "Scan pages", "Section", "Check",
            "Summary", "Report numbers", "Goes to", "Original file", "Original pages", "Key"]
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
                 "Clear the Check cell once you are happy with the row: a row that still has text there goes to its queue's hold, not straight through.",
                 "File it = N: the pages stay in the hold queue and are not filed.",
                 "If a row is really two documents, or two rows are one document, write that in the Check column.",
                 "'Goes to' is the queue (and SharePoint library) for the reader's type; it follows the Type you set.",
                 "Sections: each data book divider found, and whether its section has documents, is declared not applicable, or is empty.",
                 "Copies: how many scans of the same certificate or procedure were found; the row shows the newest, the others are not filed.",
                 "A run of coating / lining reports is one row (a pack); its report numbers are listed in 'Report numbers'.",
                 "Material certificates, drawings and release notes start with File it = N: they stay held for their own readers.",
                 "Save and close, then tell Claude to apply it."]:
        h.append([line])
    out = ROOT / "reports" / f"QC documents check {datetime.now():%Y-%m-%d %H%M}.xlsx"
    wb.save(out)
    for p in files:
        s = loaded[p]
        if s.get("sheet") and s["sheet"] != out.name:
            s.setdefault("sheets_before", []).append(s["sheet"])
        s["sheet"] = out.name
        Path(p).write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    print(json.dumps({"sheet": str(out), "documents": len(rows), "held_scans": len(files), "sections": len(secs),
                      "by_type": Counter(r["Type"] for r in rows).most_common(), "with_check_note": sum(1 for r in rows if r["Check"]),
                      "sections_not_applicable": sum(1 for x in secs if x[3] == "not applicable")}, indent=1))


def sha256(p):
    import hashlib
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def safe(s, n=70):
    return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|#%&{}~\r\n\t]', " ", str(s or ""))).strip()[:n].strip(" .")


def derive(cls, f, npages, review):
    """The values the SharePoint columns and SQL want, from what was read (see config.json Types on the PC)."""
    f = {k: v for k, v in f.items() if k not in ("is_this_class",)}
    sb = [x for x in (f.get("signed_by") or []) if isinstance(x, dict) and (x.get("name") or x.get("party"))]
    f.update({"qc_class": cls, "qc_type": q.label(cls), "library_doc_type": q.label(cls), "pages": npages, "review": review or None,
              "signed_by_text": "; ".join(" ".join(str(x.get(k)) for k in ("party", "name", "date") if x.get(k)) for x in sb)[:250] or None})
    if cls == "qcp":
        f["qcp_status"] = "Signed off" if f.get("all_lines_signed") else "Approved" if f.get("approved_by") else None
    if cls in ("wps", "pqr"):
        f["wps_doc_type"] = cls.upper()
        f["pqr_ref"] = f.get("pqr_number") if cls == "wps" else None
        f["process_list"] = "; ".join(x for x in ("SMAW", "GMAW", "FCAW", "GTAW", "SAW") if re.search(rf"\b{x}\b", str(f.get("process") or ""), re.I)) or None
    if cls == "welder_continuity" and not f.get("continuity_date"):
        f["continuity_date"] = f.get("date")
    if cls in ("ncr", "concession_request"):
        f["ncr_register"] = True
        f["result"] = "Cancelled" if f.get("cancelled") else f.get("client_decision") or ("Closed" if f.get("closed_date") else None)
    return f


def apply(a):
    import openpyxl, shutil
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    ws = openpyxl.load_workbook(a.sheet, read_only=True, data_only=True)["Check"]
    it = ws.iter_rows(values_only=True)
    hdr = [str(x or "") for x in next(it)]
    rows = [dict(zip(hdr, r)) for r in it if r and r[hdr.index("Key")]]
    lab2cls = {**{q.label(k): k for k in q.CLASS}, **OTHER_LABEL}
    fix_hashes()
    scans = {Path(p).stem[:16]: p for p in glob.glob(str(SCAN / "*.json"))}
    for p in list(scans.values()):
        ok = json.load(open(p, encoding="utf-8")).get("old_key")
        if ok:
            scans.setdefault(ok, p)
    widx_p, pidx_p = WORK / "welder_index.json", WORK / "procedure_index.json"
    widx = json.load(open(widx_p, encoding="utf-8")) if widx_p.exists() else {}
    pidx = json.load(open(pidx_p, encoding="utf-8")) if pidx_p.exists() else {}
    res, by_scan = {}, {}

    def count(k):
        res[k] = res.get(k, 0) + 1

    for r in rows:
        h, idx = str(r["Key"]).split("#")
        by_scan.setdefault(h, []).append((int(idx), r))
    for h, p in scans.items():                           # scans of this workbook that have no row of their own (all copies)
        if h not in by_scan and len(h) == 16 and json.load(open(p, encoding="utf-8")).get("sheet") == Path(a.sheet).name:
            by_scan[h] = []
    for h, rs in sorted(by_scan.items()):
        if h not in scans:
            count("scan result gone")
            continue
        s = json.load(open(scans[h], encoding="utf-8"))
        js, pdf = HOLD / s["held_json"], HOLD / s["held_pdf"]
        if not js.exists() or not pdf.is_file() or Path(str(js) + ".uploaded").exists():
            count("held scan gone (moved, released or synced since)")
            continue
        applied = s.setdefault("applied", {})
        docs = {d["idx"]: d for d in s["docs"]}
        plan = []
        for idx, r in sorted(rs):
            d = docs.get(idx)
            key = str(idx)
            if d is None or (key in applied and "left" not in applied[key]):
                count("already applied" if d else "row not in the scan result")
                continue
            if str(r.get("File it") or "").strip().upper() != "Y":
                plan.append((d, r, None, "File it = N"))
                continue
            cls = lab2cls.get(str(r.get("Type") or "").strip())
            if cls is None:
                plan.append((d, r, None, f"type {r.get('Type')!r} not known"))
                continue
            if cls not in q.CLASS or not q.queue(cls):
                plan.append((d, r, None, f"{q.label(cls)}: not a quality document type, stays held"))
                continue
            if cls == "welder_certificate" and "continuity_pages_read" not in d["fields"]:
                plan.append((d, r, None, "continuity pages not read yet: run the welders pass first"))
                continue
            plan.append((d, r, cls, None))
        todo = []
        for d, r, cls, why in plan:
            if cls is None:
                count("left held: " + why.split(":")[0])
                if a.apply:
                    applied[str(d["idx"])] = {"left": why, "at": stamp}
                continue
            f, edits = dict(d["fields"]), []
            numkey = q.CLASS[cls][2]
            for col, fk in (("Number", "document_number"), ("Job", "job_number"), ("Date", "date"), ("Customer", "customer"), ("Issued by", "company"),
                            ("Person", "welder_name"), ("Continuity", "continuity_date")):
                if col not in hdr:
                    continue                             # a sheet made before the column existed: the read value stands
                v = r.get(col)
                v = v.strftime("%Y-%m-%d") if hasattr(v, "strftime") else (str(v).strip() if v not in (None, "") else None)
                if fk in ("date", "continuity_date") and v and not re.fullmatch(r"\d{4}-\d\d-\d\d", v):
                    v = q._date(v, [], fk)
                if fk == "job_number" and v:
                    v = re.sub(r"[\s./-]", "", v).upper()
                if (v or None) != (f.get(fk) or None) and (col not in ("Person", "Continuity") or cls.startswith("welder") or cls == "pqr"):
                    edits.append({"field": fk, "old": f.get(fk), "new": v})
                    f[fk] = v
                    if fk == "document_number" and numkey:
                        f[numkey] = v
            if cls != d["class"]:
                edits.append({"field": "qc_class", "old": d["class"], "new": cls})
            note = str(r.get("Check") or "").strip()
            queue = goes_to(cls, f)
            queue = queue if queue in QDOC else "QCRecords"
            # one welder certificate / one procedure is filed once
            if cls in ("welder_certificate", "welder_continuity") and f.get("certificate_number"):
                k, new, old = str(f["certificate_number"]), f.get("continuity_date") or "", widx.get(str(f["certificate_number"]))
                if old and new <= (old.get("continuity") or ""):
                    count("not filed: this welder certificate is already filed with the same or a newer continuity date")
                    if a.apply:
                        applied[str(d["idx"])] = {"skipped": f"certificate {k} already filed ({old.get('file')}, continuity {old.get('continuity')})", "at": stamp}
                    continue
                f["_replaces"] = old
                widx[k] = {"continuity": new, "file": None}
            if cls in ("wps", "pqr") and f.get("document_number"):
                k = cls + ":" + re.sub(r"[^A-Z0-9]", "", str(f["document_number"]).upper())
                if k in pidx:
                    count("not filed: this welding procedure is already filed")
                    if a.apply:
                        applied[str(d["idx"])] = {"skipped": f"{cls.upper()} {f['document_number']} already filed ({pidx[k].get('file')})", "at": stamp}
                    continue
                pidx[k] = {"file": None}
            todo.append((d, cls, queue, f, edits, note))
            count(f"{'would file' if not a.apply else 'filed'}: {queue}{' (hold: check note)' if note else ''}")
        if not a.apply:
            continue
        sc = json.load(open(js, encoding="utf-8"))
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            for d, cls, queue, f, edits, note in todo:
                dest = ROOT / "out" / queue / ("hold" if note else "")
                dest.mkdir(parents=True, exist_ok=True)
                singles = []
                for k in d["pages"]:
                    one = os.path.join(td, f"{d['idx']}-{k:04d}.pdf")
                    run(["pdfseparate", "-f", str(k), "-l", str(k), str(pdf), one])
                    singles.append(one)
                part = os.path.join(td, f"{d['idx']}.pdf")
                if len(singles) == 1:
                    shutil.copy(singles[0], part)
                else:
                    run(["pdfunite", *singles, part], 300)
                if not os.path.exists(part) or os.path.getsize(part) < 500:
                    count("FAILED to cut the pages")
                    continue
                replaces = f.pop("_replaces", None)
                f = derive(cls, f, len(d["pages"]), note)
                f["content_hash"] = sha256(part).upper()
                f["checked"], f["checked_how"] = True, f"sheet: {Path(a.sheet).name}"
                f["source_pages"] = ",".join(str(x) for x in (d.get("source_pages") or d["pages"]))
                sec = d.get("section") or {}
                f["section_kind"], f["section_item"] = sec.get("kind"), sec.get("item")
                stem0 = Path(str(s.get("source_file") or s["held_pdf"])).stem
                name = safe(" ".join(x for x in (q.label(cls), f.get("document_number"), f.get("job_number"), f.get("welder_name") if cls.startswith("welder") else None) if x), 90)
                name = f"{name} - {safe(stem0, 50)} p{(d.get('source_pages') or d['pages'])[0]}"
                n, stem = 2, name
                while (dest / f"{stem}.pdf").exists() or (dest / f"{stem}.json").exists() or (dest.parent / f"{stem}.json").exists():
                    stem, n = f"{name}_{n}", n + 1
                side = {"schema_version": 1, "doc_id": f"{str(s.get('source_sha256') or s['content_hash'])[:16]}-q{(d.get('source_pages') or d['pages'])[0]:03d}",
                        "doc_type": QDOC[queue], "folder": queue, "file": f"{stem}.pdf", "source_file": s.get("source_file"),
                        **({"source_folder": s["source_folder"]} if s.get("source_folder") else {}), "source_sha256": s.get("source_sha256"),
                        "source_page": (d.get("source_pages") or d["pages"])[0], "source_pages": d.get("source_pages") or d["pages"], "pages_read": 1,
                        "processed_at": stamp, "model": q.DEFAULTS["model"], "extractor": "qc", "reader": VERSION, "page_prep": sc.get("page_prep"),
                        **({"hold_reason": "check", "needs_review": True} if note else {"needs_review": False}),
                        "flags": [x for x in d["flags"] if x and x in note], "fields": f,
                        "previous": {"folder": "ReleaseNotes", "held_file": s["held_pdf"], "held_pages": d["pages"], "read_class": d["class"]},
                        "edits": [{"at": stamp, "by": f"qc_stage apply ({Path(a.sheet).name})", "changes": edits}] if edits else []}
                shutil.move(part, dest / f"{stem}.pdf")                       # PDF first, JSON last
                tmp = dest / f"{stem}.json.tmp"
                tmp.write_text(json.dumps(q.scrub(side), indent=2, ensure_ascii=False, default=str), encoding="utf-8")
                os.replace(tmp, dest / f"{stem}.json")
                applied[str(d["idx"])] = {"queue": queue, "hold": bool(note), "file": f"{stem}.pdf", "at": stamp}
                if cls in ("welder_certificate", "welder_continuity") and f.get("certificate_number"):
                    widx[str(f["certificate_number"])]["file"] = f"{stem}.pdf"
                    if replaces and replaces.get("file"):                   # the older copy: out of the queue if it has not been synced
                        for where in ("", "hold"):
                            op = ROOT / "out" / queue / where / replaces["file"]
                            oj = op.with_suffix(".json")
                            if op.exists() and oj.exists() and not Path(str(oj) + ".uploaded").exists():
                                sup = WORK / "done" / "superseded"
                                sup.mkdir(parents=True, exist_ok=True)
                                shutil.move(str(op), sup / op.name)
                                shutil.move(str(oj), sup / oj.name)
                                count("older copy of a welder certificate taken out of the queue")
                if cls in ("wps", "pqr") and f.get("document_number"):
                    pidx[cls + ":" + re.sub(r"[^A-Z0-9]", "", str(f["document_number"]).upper())]["file"] = f"{stem}.pdf"
        for d in s["docs"]:                                 # what stands behind another row needs no row of its own
            if str(d["idx"]) not in applied and (d.get("merged_into") or d.get("dup_of")):
                applied[str(d["idx"])] = {"skipped": f"part of pack #{d['merged_into']}" if d.get("merged_into") else f"copy of {d['dup_of']}", "at": stamp}
                count("not filed: a copy or part of a pack")
        # the held scan: gone to done/ when every document is filed or skipped as a duplicate, else it stays with a note
        left = [d for d in s["docs"] if str(d["idx"]) not in applied or "left" in applied[str(d["idx"])]]
        with open(WORK / "sections.jsonl", "a", encoding="utf-8") as fh:
            for x in s["sections"]:
                fh.write(json.dumps({**x, "source_file": s.get("source_file"), "source_sha256": s.get("source_sha256"), "at": stamp}, ensure_ascii=False) + "\n")
        if not left:
            done = WORK / "done" / datetime.now().strftime("%Y-%m-%d")
            done.mkdir(parents=True, exist_ok=True)
            shutil.move(str(pdf), done / pdf.name)
            shutil.move(str(js), done / js.name)
            s["held_moved_to"] = str((done / pdf.name).relative_to(ROOT))
            count("held scan fully filed: moved to work/qc_stage/done")
        else:
            sc.setdefault("fields", {})["review"] = ("Quality documents filed from this scan by qc_stage; still here: " +
                                                     "; ".join(f"p{d['pages'][0]}{'-' + str(d['pages'][-1]) if len(d['pages']) > 1 else ''} {q.label(d['class']).lower()}" for d in left))[:900]
            tmp = Path(str(js) + ".tmp")
            tmp.write_text(json.dumps(sc, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
            os.replace(tmp, js)
            count("held scan kept: pages left in it")
        Path(scans[h]).write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
    if a.apply:
        widx_p.write_text(json.dumps(widx, indent=1), encoding="utf-8")
        pidx_p.write_text(json.dumps(pidx, indent=1), encoding="utf-8")
    print(json.dumps({"applied": bool(a.apply), "rows": len(rows), **dict(sorted(res.items()))}, indent=1))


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
    p.add_argument("--redo", help="name of a workbook to make again (its scans, regrouped) together with the scans not yet on a sheet")
    sp.add_parser("welders")
    p = sp.add_parser("apply")
    p.add_argument("--sheet", required=True)
    p.add_argument("--apply", action="store_true", help="without it: dry run (counts only)")
    a = ap.parse_args()
    {"scan": scan, "sheet": sheet, "welders": welders, "apply": apply}[a.cmd](a)
