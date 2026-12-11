#!/usr/bin/env python3
"""qc_reader.py - quality documents other than release notes (Dino 10-11 Dec 2026: "make a reader for all the
different types", "OCR queues, readers and SharePoint flags ... so that all documents in this folder are filed
correctly").

Input: the documents the release-note reader holds as "no release note" (QC scans from Chronoscan\\QCScans and the
back-fill of ScanToFile\\Joanne): upright PDFs with a text layer. This module
  1. gives every page a class from its TITLE in the text layer (tight patterns only - loose word hits mis-classed 4 of
     the first 8 pages read by eye: an index approval names the WPS and the galvaniser in its rows),
  2. splits the scan into documents (a divider page, a title page, a new certificate or report number start one),
  3. reads each document's first page with the vision model: class (the model settles pages no pattern knew) and the
     header fields its SharePoint library wants.
A welder's identity number is printed on qualification certificates, on every continuity page and on MPS's PQR form.
It is never read: the prompt forbids it and every answer is scrubbed of 13-digit numbers before it is kept.

v0.1 (916): classes, split and the first-page read, with a test against the pages read by eye
(scans/pipeline/work/qc_eye/batch*.json):   python3 qc_reader.py --test
Queues, sidecars and the sync come next; this file changes nothing in the pipeline.
"""
import argparse, base64, glob, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, "/srv/ocr/pipeline")
try:
    import model_call
except Exception:                                    # pragma: no cover - outside the box
    model_call = None

DEFAULTS = {"model": "qwen3-vl:8b-instruct", "px": 1800, "timeout": 600, "keep_alive": "4h", "num_ctx": 49152,
            "ollama_url": "http://127.0.0.1:11434"}
CLASSES = ["divider", "release_note", "qcp", "index_approval", "data_book_release", "wps", "pqr", "welder_certificate",
           "welder_continuity", "ndt_report", "ndt_callout_record", "calibration_certificate", "galvanising_certificate",
           "coating_lining_report", "subcontractor_data_book_index", "hydro_test", "ncr", "material_certificate", "drawing",
           "delivery_note", "job_transfer", "other", "blank"]
# where each class is filed (Dino 10 Dec): its own library where one exists, else Documents/General on MPS Quality Control
QUEUE = {"qcp": "QCPs", "wps": "WeldingProcedures", "pqr": "WeldingProcedures", "welder_certificate": "WelderQualifications",
         "welder_continuity": "WelderQualifications", "calibration_certificate": "CalibrationCertificates"}
DEFAULT_QUEUE = "QCRecords"
ID13 = re.compile(r"(?<!\d)\d{6}[ ]?\d{4}[ ]?\d{3}(?!\d)")

# ---- 1. page class from the title (text layer). Order matters; each pattern is a form's own title, not a word in a row.
_T = lambda *w: r"\s+".join(w)
TITLE = [
    ("welder_continuity", re.compile(r"SIX.?MONTHLY\s+AUTHENTICATION\s+OF\s+COMP", re.I)),
    ("welder_certificate", re.compile(r"WELDER\s+QUALIFICATION\s+TEST\s+CERTIFICATE|WELDER\s*/\s*OPERATOR\s+(PERFORMANCE\s+)?QUALIFICATION", re.I)),
    ("index_approval", re.compile(r"INDEX\s+CONTROL\s+LISTING|INDEX\s+APPROVAL", re.I)),
    ("release_note", re.compile(r"INSPECTION\s+REPORT\s*/\s*RELEASE\s+NUMBER|^\s*RELEASE\s+NOTE\s*$", re.I | re.M)),
    ("ndt_callout_record", re.compile(r"DAILY\s+CALL\s*OUT\s+WORK\s+RECORD", re.I)),
    ("ndt_report", re.compile(r"(MAGNETIC\s+PARTICLE|(DYE|LIQUID)\s+PENETRANT|RADIOGRAPHIC|ULTRASONIC)\s+(INSPECTION\s+|EXAMINATION\s+)?(TEST\s+)?REPORT", re.I)),
    ("calibration_certificate", re.compile(r"CERTIFICATE\s+OF\s+CALIBRATION|CALIBRATION\s+CERTIFICATE", re.I)),
    ("pqr", re.compile(r"PROCEDURE\s+QUALIFICATION\s+RECORD", re.I)),
    ("wps", re.compile(r"WELDING\s+PROCEDURE\s+SPECIFICATION\s*\(WPS\)", re.I)),
    ("galvanising_certificate", re.compile(r"GALVANI[SZ]ERS.{0,400}(RELEASE\s+CERTIFICATE|FINAL\s+INSPECTION\s+TEST\s+SHEET)|"
                                           r"(RELEASE\s+CERTIFICATE|FINAL\s+INSPECTION\s+TEST\s+SHEET).{0,400}GALVANI[SZ]", re.I | re.S)),
    ("qcp", re.compile(r"QUALITY\s+CONTROL\s+PLAN.{0,1500}(CONTROL\s+ACTIVITY|DESCRIPTION\s+OF\s+OPERATION|ACCEPTANCE\s+STANDARD)", re.I | re.S)),
    ("ncr", re.compile(r"NON.?CONFORMANCE\s+REPORT|CONCESSION\s+REQUEST", re.I)),
    ("hydro_test", re.compile(r"(HYDRO(STATIC)?|PRESSURE)\s+TEST\s+(CERTIFICATE|REPORT|RECORD)", re.I)),
    ("material_certificate", re.compile(r"MILL\s+TEST\s+CERTIFICATE|INSPECTION\s+CERTIFICATE\s+(EN\s*)?10204|EN\s*10204\s*[-:]?\s*3\.[12]", re.I)),
]
DIVIDER_ITEM = re.compile(r"ITEM\s*[-–—.:]?\s*\d{1,2}\b", re.I)
DIVIDER_HEAD = re.compile(r"MPS\s*N[O0]\b|CONTRACT\s+N|PROJECT\s+N", re.I)
DATA_BOOK_RELEASE = re.compile(r"DATA\s*BOOK\s+RELEASE", re.I)
STARTS = {"welder_certificate", "index_approval", "release_note", "ndt_callout_record", "ndt_report", "calibration_certificate",
          "pqr", "wps", "galvanising_certificate", "qcp", "ncr", "hydro_test", "data_book_release", "divider"}


def words(t):
    return len(re.findall(r"[A-Za-z]{4,}", t or ""))


def title_class(t):
    """A class the page's own title gives, or None (the vision model decides)."""
    t = t or ""
    if len(re.sub(r"\W", "", t)) < 25:
        return "blank"
    if DIVIDER_ITEM.search(t) and DIVIDER_HEAD.search(t) and words(t) < 90:
        return "divider"
    if DATA_BOOK_RELEASE.search(t) and words(t) < 90 and re.search(r"DOCUMENT\s+TYPE|DISCIPLINE", t, re.I):
        return "data_book_release"
    for k, rx in TITLE:
        if rx.search(t):
            return k
    return None


def doc_number(cls, t):
    """The number that tells one document of a class from the next (certificate, report, sheet), from the text layer."""
    pats = {"welder_certificate": r"CERTIFICATE\s*N[O0]\.?\s*:?\s*([0-9]{4,6})", "welder_continuity": r"CERTIFICATE\s*:?\s*([0-9]{4,6})",
            "ndt_report": r"REPORT\s*N[O0]\.?\s*:?\s*([A-Z0-9_/-]{5,})", "calibration_certificate": r"CERT\.?\s*N[O0]\.?\s*:?\s*([A-Z]?\d{4,})",
            "galvanising_certificate": r"CERTIFICATE\s*N[O0]\.?\s*:?\s*(\d{4,})"}
    m = re.search(pats.get(cls, r"$^"), t or "", re.I)
    return m.group(1).upper() if m else None


# ---- 2. split a scan's pages into documents
def split(pages):
    """pages: [{"no", "text"}] -> [{"pages": [...], "class": title class or None, "number": str or None, "section": ..., }]
    A divider is a one-page document; it names the section for what follows."""
    docs, section = [], None
    for p in pages:
        cls = title_class(p["text"])
        num = doc_number(cls, p["text"])
        p["title_class"] = cls
        if cls == "blank":
            continue
        cur = docs[-1] if docs else None
        new = cur is None or cur["class"] == "divider" or cls in STARTS
        if cls == "welder_continuity" and cur and cur["class"] in ("welder_certificate", "welder_continuity") and (not num or not cur["number"] or num == cur["number"]):
            new = False                              # the continuity pages belong to the certificate before them
        elif cls in STARTS and cur and cur["class"] == cls and cls not in ("divider", "release_note"):
            # the same form again: a second page of the same document unless its number differs
            same_no = num and cur["number"] and num == cur["number"]
            new = not (same_no or (not num and re.search(r"PAGE\s+[2-9]\s+OF\s+\d", p["text"] or "", re.I)))
        if new:
            docs.append({"pages": [], "class": cls, "number": num, "section": section})
        docs[-1]["pages"].append(p["no"])
        if cls == "divider":
            section = re.sub(r"\s+", " ", (p["text"] or ""))[:160]
    return docs


# ---- 3. the first page read by the vision model
S = {"type": ["string", "null"]}
N = {"type": ["number", "null"]}
SCHEMA = {"type": "object", "properties": {
    "class": {"type": "string", "enum": CLASSES}, "title": S, "document_number": S, "revision": S, "date": S, "job_number": S,
    "customer": S, "project": S, "company": S, "order_number": S, "contract_number": S,
    "person_name": S, "wps_number": S, "pqr_number": S, "code": S, "process": S, "material": S, "thickness_range": S,
    "diameter_range": S, "positions": S, "test_house": S,
    "method": S, "technician": S, "acceptance_criteria": S, "accepted_count": N, "rejected_count": N,
    "instrument": S, "serial_number": S, "recalibration_date": S,
    "average_microns": N, "job_transfers": {"type": "array", "items": {"type": "string"}},
    "line_count": N, "lines_signed": N,
    "signoff": {"type": "array", "items": {"type": "object", "properties": {"party": S, "name": S, "designation": S, "date": S,
                                                                             "signed": {"type": ["boolean", "null"]}},
                                           "required": ["party", "name", "designation", "date", "signed"]}},
    "continuity_dates": {"type": "array", "items": {"type": "string"}},
    "summary": S, "legibility": {"type": "string", "enum": ["good", "fair", "poor"]}},
    "required": ["class", "title", "document_number", "revision", "date", "job_number", "customer", "project", "company", "order_number",
                 "contract_number", "person_name", "wps_number", "pqr_number", "code", "process", "material", "thickness_range",
                 "diameter_range", "positions", "test_house", "method", "technician", "acceptance_criteria", "accepted_count",
                 "rejected_count", "instrument", "serial_number", "recalibration_date", "average_microns", "job_transfers",
                 "line_count", "lines_signed", "signoff", "continuity_dates", "summary", "legibility"]}

PROMPT = """You read one scanned page from the quality records of Mining Pressure Systems (MPS), a pipe fabricator in South Africa.
Return ONE JSON object. Read only what is on the page; use null (or an empty list) for anything the page does not show.

NEVER copy an identity number: a 13-digit number printed after "ID no", "ID No" or "I.D." beside a welder's name must not appear
anywhere in your answer.

"class" - what the page is, from its title and layout (not from a word in a table row):
- divider: an MPS data book divider: logo, a boxed section title, "ITEM - n.", customer, contract number, "MPS NO:". Put the section title in "title".
- release_note: MPS "RELEASE NOTE" with "INSPECTION REPORT / RELEASE NUMBER NO".
- qcp: "QUALITY CONTROL PLAN": a table of numbered operations with control columns holding codes such as H, W, R, V, A and SIGN / DATE cells.
  Also a subcontractor's or mill's quality plan / inspection and test plan (ITP).
- index_approval: "INDEX CONTROL LISTING" and "INDEX APPROVAL": a short numbered list of the data book's sections with tick columns.
- data_book_release: a page titled "DATA BOOK RELEASE" with project details and a sign-off block.
- wps: "WELDING PROCEDURE SPECIFICATION (WPS)".   - pqr: "PROCEDURE QUALIFICATION RECORD (PQR)".
- welder_certificate: "Welder Qualification Test Certificate" (welder / operator, WPS, test results, qualification range).
- welder_continuity: "SIX-MONTHLY AUTHENTICATION OF COMPLIANCE": rows of signature, position and date pairs.
- ndt_report: a typed NDT report (magnetic particle, dye penetrant, radiographic, ultrasonic) with a report number and a result per item.
- ndt_callout_record: DEKRA "DAILY CALL OUT WORK RECORD SHEET", mostly handwritten: the technician's record of a visit.
- calibration_certificate: "CERTIFICATE OF CALIBRATION" for a measuring instrument.
- galvanising_certificate: a galvaniser's "RELEASE CERTIFICATE" or "FINAL INSPECTION TEST SHEET" (Galferro, Armco).
- coating_lining_report: a painter's or rubber liner's report (DFT readings, blast profile, spark test, hardness, weather conditions, inspection release).
- subcontractor_data_book_index: the cover / index page of a subcontractor's own data pack (e.g. Polymer Liners "DATA BOOK PAINT INDEX").
- hydro_test: a pressure or hydrostatic test certificate or record.   - ncr: a non-conformance report or concession.
- material_certificate: a mill test certificate (chemical and mechanical tables, heat numbers).
- drawing: an engineering drawing, isometric or workshop sheet.   - delivery_note, job_transfer, other, blank.

Fields (strings exactly as printed unless said otherwise):
- document_number: the document's own number: QCP number, certificate number, report number, call-out sheet number (the red number),
  WPS number, PQR number, release number. Not a reference of the test house ("REF").
- date: the document's date as YYYY-MM-DD (South African dates are day first: 04/02/2026 is 2026-02-04). recalibration_date likewise.
- job_number: the MPS job: 4 or 5 digits and a letter, such as 32032E or 8831E. It may be labelled "MPS NO", "MPS PROJECT NUMBER",
  "JOB NO", "JN:", or stand under "Order No", "Contract No" or "QCP Number". Write it without spaces. null if none.
- customer, project, order_number, contract_number: as labelled. company: who issued the document (MPS, DEKRA, Galferro, Polymer Liners,
  Midlands Metrology, Mines & Industrial Inspection Services ...).
- person_name: the welder on a welder certificate, continuity page or PQR (name only).
- wps_number, pqr_number, code (e.g. ASME Section IX (2010)), process (GTAW, GMAW/SMAW ...), material, thickness_range, diameter_range,
  positions, test_house: welding documents.
- method (MT, PT, RT, UT), technician, acceptance_criteria, accepted_count, rejected_count (items accepted / rejected): NDT.
- instrument, serial_number: calibration. average_microns, job_transfers (numbers written as "J.T. 78855"): galvanising.
- line_count: numbered lines of a QCP or index. lines_signed: how many of them carry a signature or stamp in the first (MPS) control column.
- signoff: one entry per party in the sign-off block that has a name, signature or date: party (MPS, customer's name, 3rd party ...),
  name, designation, date (YYYY-MM-DD), signed. Known names: Steenberg, Branco, Scholtz (MPS QC); Holt (PTS QC, external).
- continuity_dates: on a welder_continuity page every signed row's date, YYYY-MM-DD, oldest first, including a pair written below the last box.
- summary: one line saying what the page is about (items, sizes, result)."""


def render(pdf, page, px, out_png, rotate=0):
    subprocess.run(["pdftoppm", "-png", "-scale-to", str(px), "-f", str(page), "-l", str(page), "-singlefile", str(pdf), out_png[:-4]],
                   capture_output=True, timeout=300, check=True)
    if rotate:
        from PIL import Image
        with Image.open(out_png) as im:
            im.rotate(-rotate, expand=True).save(out_png)
    return out_png


def scrub(x):
    """No 13-digit identity number survives in anything kept."""
    if isinstance(x, dict):
        return {k: scrub(v) for k, v in x.items()}
    if isinstance(x, list):
        return [scrub(v) for v in x]
    if isinstance(x, str):
        return ID13.sub("[id removed]", x)
    return x


def read_first_page(pdf, page, c, text=None, title=None, rotate=0):
    with tempfile.TemporaryDirectory() as tmp:
        png = render(pdf, page, int(c["px"]), os.path.join(tmp, "p.png"), rotate)
        ask = "Read this page and return the JSON object described."
        if title:
            ask += f'\nIts title in the OCR text says it is a "{title}" page; say otherwise only if the image clearly shows another class.'
        if text:
            ask += "\n\nThe page's OCR text (a hint only; letters and digits are often wrong, trust the image):\n" + ID13.sub("[id removed]", text)[:3000]
        body = {"model": c["model"], "stream": False, "keep_alive": c["keep_alive"], "format": SCHEMA,
                "options": {"temperature": 0, "num_ctx": int(c["num_ctx"]), "num_predict": 3000},
                "messages": [{"role": "system", "content": PROMPT},
                             {"role": "user", "content": ask, "images": [base64.b64encode(open(png, "rb").read()).decode()]}]}
        raw = model_call.chat_content(c["ollama_url"], body, int(c["timeout"]))
    m = re.search(r"\{.*\}", raw, re.S)
    return scrub(json.loads(m.group(0) if m else raw))


# ---- test against the pages read by eye
def _norm(v):
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def test(args):
    c = dict(DEFAULTS, timeout=1500)                 # the worker shares the model: a call may wait behind a long page
    src = Path("/mnt/nas-scans/ScanToFile/Joanne")
    out = Path("/srv/ocr/scans/pipeline/work/qc_eye/test_" + time.strftime("%Y%m%d-%H%M"))
    out.mkdir(parents=True, exist_ok=True)
    ans = []
    for f in sorted(glob.glob("/srv/ocr/scans/pipeline/work/qc_eye/batch*.json")):
        ans += json.load(open(f, encoding="utf-8"))
    key = {"release_note": "release_number", "qcp": "qcp_number", "welder_certificate": "certificate_number", "welder_continuity": "certificate_number",
           "ndt_callout_record": "sheet_number", "ndt_report": "report_number", "calibration_certificate": "certificate_number",
           "pqr": "pqr_number", "wps": "wps_number", "galvanising_certificate": "certificate_number"}
    rows, t0 = [], time.time()
    for a in ans:
        pdf, page, rot = src / a["file"], a["pages"][0], int(a.get("rotate") or 0)
        with tempfile.TemporaryDirectory() as tmp:
            png = render(pdf, page, 1300, os.path.join(tmp, "t.png"), rot)
            text = subprocess.run(["tesseract", png, "stdout", "--psm", "3"], capture_output=True, text=True, timeout=180).stdout
        tc = title_class(text)
        t1 = time.time()
        try:
            r = read_first_page(pdf, page, c, text=text, title=tc if tc not in (None, "blank") else None, rotate=rot)
        except Exception as e:
            r = {"class": "ERROR", "error": repr(e)[:200]}
        secs = round(time.time() - t1, 1)
        f = a["fields"]
        want = {"class": a["class"], "number": f.get(key.get(a["class"], "")), "job": f.get("job_number"),
                "date": f.get("date") or f.get("calibration_date") or f.get("accepted_date") or f.get("continuity_date") or f.get("test_date")}
        got = {"class": r.get("class"), "number": r.get("document_number"), "job": r.get("job_number"), "date": r.get("date")}
        if a["class"] == "welder_continuity":
            got["date"] = (r.get("continuity_dates") or [None])[-1]
        if a["class"] == "pqr" and not want["number"]:
            want["number"] = f.get("pqr_number")
        ok = {k: (_norm(want[k]) == _norm(got[k]) if want[k] else None) for k in want}
        rows.append({"file": a["file"], "page": page, "title_class": tc, "secs": secs, "want": want, "got": got, "ok": ok, "answer": r})
        print(f"{a['file'][:34]:34s} p{page} | title {str(tc):22s} | model {str(got['class']):24s} | want {want['class']:24s} | "
              f"class {'ok' if ok['class'] else 'NO'} | number {got['number']!s:18.18s} {'' if ok['number'] is None else ('ok' if ok['number'] else 'NO want ' + str(want['number']))} | "
              f"job {got['job']!s:8.8s} {'' if ok['job'] is None else ('ok' if ok['job'] else 'NO want ' + str(want['job']))} | "
              f"date {got['date']!s:10.10s} {'' if ok['date'] is None else ('ok' if ok['date'] else 'NO want ' + str(want['date']))} | {secs}s", flush=True)
    json.dump(rows, open(out / "results.json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    n = len(rows)
    tot = lambda k: (sum(1 for r in rows if r["ok"][k]), sum(1 for r in rows if r["ok"][k] is not None))
    print(f"\n{n} pages in {time.time() - t0:.0f}s | title rule right {sum(1 for r in rows if r['title_class'] == r['want']['class'])}/{n}, "
          f"wrong {sum(1 for r in rows if r['title_class'] not in (None, r['want']['class']))}, undecided {sum(1 for r in rows if r['title_class'] is None)}"
          f" | model: class {tot('class')[0]}/{tot('class')[1]}, number {tot('number')[0]}/{tot('number')[1]}, job {tot('job')[0]}/{tot('job')[1]}, date {tot('date')[0]}/{tot('date')[1]}")
    ids = sum(1 for r in rows if ID13.search(json.dumps(r["answer"])))
    print(f"answers holding a 13-digit number after the scrub: {ids} | results: {out / 'results.json'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    if a.test:
        test(a)
