#!/usr/bin/env python3
"""qc_reader.py - quality documents other than release notes (Dino 10-11 Dec 2026: "make a reader for all the
different types", "OCR queues, readers and SharePoint flags ... so that all documents in this folder are filed
correctly", "populate the NCR Register ... repeatable ... data to MPSBusiness and MPSDocs").

Input: the documents the release-note reader holds as "no release note" (QC scans from Chronoscan\\QCScans and the
back-fill of ScanToFile\\Joanne): upright PDFs with a text layer. This module
  1. gives every page a class from its TITLE in the text layer (tight patterns only - loose word hits mis-classed 4 of
     the first 8 pages read by eye: an index approval names the WPS and the galvaniser in its rows),
  2. splits the scan into documents (a divider page, a title page, a new certificate or report number start one),
  3. reads each document's first page with the vision model in two short steps: A. what is it (class, number, date,
     job) - skipped when the title already says; B. the fields of that class (its own small schema: one big schema
     for every class ran past the answer limit on handwritten pages - test 916).
A welder's identity number is printed on qualification certificates, on every continuity page and on MPS's PQR form.
It is never read: the prompts forbid it and every answer is scrubbed of 13-digit numbers before it is kept.

v0.2 (917): two-step read with a schema per class; NCR, concession request, technical query and "not applicable"
pages; job numbers and dates checked in code.
v0.3 (918): no names offered in the prompt (the model listed all three MPS signatories on a welder certificate);
a title the model's own class step agrees with is kept without a second field read; day-first dates accepted;
certificate numbers digits only; long digit runs removed from welder documents; classify_page() for pages without a
title; split() takes classes given by the caller. Used by qc_stage.py.
Test against the pages read by eye (scans/pipeline/work/qc_eye/batch*.json):   python3 qc_reader.py --test
"""
import argparse, base64, datetime, glob, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, "/srv/ocr/pipeline")
try:
    import model_call
except Exception:                                    # pragma: no cover - outside the box
    model_call = None

DEFAULTS = {"model": "qwen3-vl:8b-instruct", "px": 1800, "timeout": 600, "keep_alive": "4h", "num_ctx": 49152,
            "ollama_url": "http://127.0.0.1:11434"}
ID13 = re.compile(r"(?<!\d)\d{6}[ ]?\d{4}[ ]?\d{3}(?!\d)")
JOB = re.compile(r"^\d{4,5}[A-Z]$")
HEX = re.compile(r"[0-9A-Fa-f]{16,64}(-[pq]\d+)?")

# ---- the classes: label, queue (where it is filed), the key that numbers it, its fields (name, json type, what it is)
S, N, B, L = "string", "number", "boolean", "list"
CLASS = {
 "qcp": ("Quality control plan", "QCPs", "qcp_number", [
    ("qcp_number", S, "the QCP number, e.g. MPS/32032E/001 or SIB/9852/30844/001"), ("revision", S, ""), ("date", S, "the QCP's date"),
    ("qcp_type", S, "one of: Fabrication, Painting, Rubber lining, Galvanising, HDPE lining, Other"),
    ("job_number", S, ""), ("customer", S, ""), ("project", S, ""), ("order_number", S, "customer's order number"), ("contract_number", S, ""),
    ("equipment_description", S, ""), ("issued_by", S, "company whose plan it is"), ("approved_by", S, "customer's approver, name"),
    ("approved_date", S, ""), ("third_party", S, "third-party inspector's company, if a column or signature names one"),
    ("line_count", N, "number of numbered operation lines"), ("lines_signed", N, "lines whose first (manufacturer) control column carries a signature or stamp"),
    ("all_lines_signed", B, "true only if every line is signed off")]),
 "index_approval": ("Index approval", "QCRecords", None, [
    ("job_number", S, ""), ("customer", S, ""), ("project", S, ""), ("order_number", S, ""), ("contract_number", S, ""),
    ("section_count", N, "number of index rows"), ("sections", L, "the index rows' titles, in order"),
    ("approved_by_mps", S, "name"), ("approved_by_customer", S, "name"), ("date", S, "approval date")]),
 "data_book_release": ("Data book release", "QCRecords", None, [
    ("job_number", S, ""), ("customer", S, ""), ("contract_number", S, ""), ("description", S, ""), ("accepted", B, "true if the acceptance block is signed"),
    ("accepted_by", S, "name"), ("date", S, "acceptance date")]),
 "wps": ("Welding procedure specification", "WeldingProcedures", "wps_number", [
    ("wps_number", S, "beside 'WPS No' - not the test house's 'REF'"), ("revision", S, ""), ("date", S, ""), ("pqr_number", S, "supporting PQR"),
    ("code", S, "e.g. ASME Section IX (2010)"), ("process", S, "e.g. GTAW, SMAW, GMAW"), ("material", S, "base metal specification"), ("p_no", S, ""),
    ("thickness_range", S, ""), ("diameter_range", S, ""), ("positions", S, ""), ("filler", S, ""), ("company", S, "whose procedure it is"),
    ("test_house", S, ""), ("test_house_ref", S, "the 'REF' number")]),
 "pqr": ("Procedure qualification record", "WeldingProcedures", "pqr_number", [
    ("pqr_number", S, "beside 'PQR No' - not the form's name (QW-483) and not the test house's 'REF'"), ("wps_number", S, ""), ("date", S, ""),
    ("code", S, ""), ("process", S, ""), ("material", S, ""), ("p_no", S, ""), ("coupon_thickness", S, ""), ("coupon_diameter", S, ""),
    ("position", S, ""), ("filler", S, ""), ("welder_name", S, "name only"), ("company", S, ""), ("test_house", S, ""), ("test_house_ref", S, "")]),
 "welder_certificate": ("Welder qualification certificate", "WelderQualifications", "certificate_number", [
    ("certificate_number", S, ""), ("welder_name", S, "name only"), ("stamp_no", S, "welder's stamp number or letter"), ("wps_number", S, ""),
    ("code", S, ""), ("process", S, ""), ("material", S, ""), ("date", S, "the TEST date (date of test / welding), not the form's revision date"),
    ("revision", S, ""), ("revision_date", S, "the form's revision date"), ("position", S, "test position"), ("range_thickness", S, ""),
    ("range_diameter", S, ""), ("range_positions", S, ""), ("company", S, "employer"), ("test_house", S, "")]),
 "welder_continuity": ("Welder continuity record", "WelderQualifications", "certificate_number", [
    ("certificate_number", S, "the certificate the page belongs to"), ("welder_name", S, "name only"), ("wps_number", S, ""),
    ("continuity_dates", L, "the date of EVERY signed row, YYYY-MM-DD, including any pair of signatures and dates written below the last printed box"),
    ("rows_signed", N, "")]),
 "ndt_report": ("NDT report", "QCRecords", "report_number", [
    ("report_number", S, ""), ("date", S, ""), ("method", S, "MT, PT, RT or UT"), ("job_number", S, ""), ("customer", S, ""), ("contract_number", S, ""),
    ("wps_number", S, ""), ("acceptance_criteria", S, ""), ("technician", S, "name"), ("accepted_count", N, "items accepted"),
    ("rejected_count", N, "items rejected"), ("result", S, "Accepted, Rejected or Mixed"), ("company", S, "the NDT company")]),
 "ndt_callout_record": ("NDT call-out record", "QCRecords", "sheet_number", [
    ("sheet_number", S, "the sheet's own printed (often red) number"), ("date", S, ""),
    ("job_number", S, "the MPS job, wherever it is written: on the 'Order No' line or as 'JN:' across the item rows"), ("customer", S, "the client"),
    ("method", S, "methods ticked or written: MT, PT, RT, UT"), ("technician", S, "name"), ("items_text", S, "the item rows in a few words"), ("company", S, "")]),
 "calibration_certificate": ("Calibration certificate", "CalibrationCertificates", "certificate_number", [
    ("certificate_number", S, ""), ("date", S, "calibration date"), ("recalibration_date", S, ""), ("instrument", S, "what was calibrated"),
    ("manufacturer", S, ""), ("serial_number", S, ""), ("equipment_id", S, "the owner's own ID for the instrument, if given"), ("company", S, "the laboratory"),
    ("customer", S, ""), ("result", S, "Pass, Pass after adjustment or Fail, if stated")]),
 "galvanising_certificate": ("Galvanising certificate", "QCRecords", "certificate_number", [
    ("certificate_number", S, ""), ("date", S, ""),
    ("job_number", S, "the MPS job (4 or 5 digits and a letter, e.g. 30915E), often written in by hand anywhere on the certificate"), ("order_number", S, ""),
    ("job_transfers", L, "numbers written as J.T. or JT, digits only"), ("average_microns", N, ""), ("total_mass_kg", N, ""), ("inspector", S, "name"),
    ("company", S, "the galvaniser")]),
 "coating_lining_report": ("Coating / lining report", "QCRecords", "report_number", [
    ("report_number", S, ""), ("date", S, ""), ("job_number", S, ""), ("customer", S, ""), ("company", S, "the painter or liner"),
    ("report_type", S, "e.g. DFT readings, blast profile, spark test, hardness, inspection release"), ("coating_system", S, ""),
    ("dft_min", N, ""), ("dft_max", N, ""), ("dft_average", N, ""), ("result", S, "Accepted or Rejected, if stated")]),
 "subcontractor_data_book_index": ("Subcontractor data book index", "QCRecords", None, [
    ("company", S, "the subcontractor"), ("job_number", S, "the MPS job, often handwritten beside 'MPS NO'"), ("subcontractor_job", S, ""), ("date", S, ""),
    ("customer", S, ""), ("sections", L, "index rows")]),
 "hydro_test": ("Pressure test certificate", "QCRecords", "certificate_number", [
    ("certificate_number", S, ""), ("date", S, ""), ("job_number", S, ""), ("customer", S, ""), ("test_pressure", S, "with unit"), ("test_duration", S, ""),
    ("test_medium", S, ""), ("items_text", S, "what was tested, in a few words"), ("result", S, "Passed or Failed"), ("witnessed_by", S, "name"), ("company", S, "")]),
 "ncr": ("Non-conformance report", "NCRs", "ncr_number", [
    ("ncr_number", S, "the NCR's own number, e.g. VUP-OPMQAS-O-NCR-0092 - not the form's document number in the footer"), ("date", S, "date raised"),
    ("customer", S, ""), ("project", S, ""), ("company", S, "who issued the form"), ("raised_by", S, "originator's name"), ("order_number", S, ""),
    ("job_number", S, ""), ("supplier", S, "supplier / contractor / location named"), ("description", S, "the non-conformance, as written (shortened if long)"),
    ("category", S, "e.g. Category 2 (minor)"), ("disposition_text", S, "boxes ticked: Accept as is, Reject / Scrap, Repair / Rework, Return to sender ..."),
    ("corrective_action", S, ""), ("target_date", S, "estimated completion date"), ("closed_date", S, "close-out date"), ("verified_by", S, "who closed it out"),
    ("cancelled", B, "true if the page is stamped CANCELLED")]),
 "concession_request": ("Concession request", "NCRs", "concession_number", [
    ("concession_number", S, ""), ("date", S, ""), ("concession_title", S, ""), ("customer", S, "whose form it is"), ("project", S, "vote name / project"),
    ("order_number", S, "vote no / order"), ("job_number", S, ""), ("originator", S, ""), ("drawing_specification", S, ""), ("revision", S, ""),
    ("description", S, "the deviation, as written (shortened if long)"), ("client_decision", S, "Accept or Reject, only if marked"), ("signed", B, "true if any signature is on the page")]),
 "technical_query": ("Technical query", "QCRecords", "tq_number", [
    ("tq_number", S, ""), ("date", S, ""), ("tq_title", S, ""), ("customer", S, ""), ("project", S, ""), ("job_number", S, ""), ("originator", S, ""),
    ("description", S, "the query, shortened"), ("answer", S, "the answer, if on the page")]),
 "inspection_report": ("Inspection report", "QCRecords", "report_number", [
    ("report_number", S, ""), ("date", S, "date of the inspection or report"), ("customer", S, ""), ("project", S, ""),
    ("company", S, "whose report it is (the customer's inspector, an inspection agency)"), ("inspector", S, "name"), ("job_number", S, ""),
    ("order_number", S, "purchase order / contract number"), ("items_text", S, "what was inspected, in a few words"),
    ("result", S, "the outcome in a few words: released, accepted, rejected, open punch-list items ...")]),
 "material_certificate": ("Material certificate", "QCRecords", "certificate_number", [
    ("certificate_number", S, ""), ("date", S, ""), ("company", S, "the mill or stockist"), ("material", S, "grade / specification"), ("standard", S, ""),
    ("heat_numbers", L, "heat / cast numbers"), ("order_number", S, "")]),
 "divider": ("Data book divider", None, None, [
    ("section_title", S, "the boxed title"), ("item_number", S, "the number after ITEM"), ("customer", S, ""), ("contract_number", S, ""), ("job_number", S, "after MPS NO")]),
 "not_applicable": ("Section not applicable", None, None, [("customer", S, ""), ("contract_number", S, ""), ("date", S, "stamped date")]),
}
OTHER = ["release_note", "drawing", "delivery_note", "job_transfer", "other", "blank"]
CLASSES = list(CLASS) + OTHER
DEFAULT_QUEUE = "QCRecords"

# ---- 1. page class from the title (text layer). Order matters; each pattern is a form's own title, not a word in a row.
TITLE = [
    ("welder_continuity", re.compile(r"SIX.?MONTHLY\s+AUTHENTICATION\s+OF\s+COMP", re.I)),
    ("welder_certificate", re.compile(r"WELDER\s+QUALIFICATION\s+TEST\s+CERTIFICATE|WELDER\s*/\s*OPERATOR\s+(PERFORMANCE\s+)?QUALIFICATION", re.I)),
    ("index_approval", re.compile(r"INDEX\s+CONTROL\s+LISTING|INDEX\s+APPROVAL", re.I)),
    ("qcp", re.compile(r"QUALITY\s+CONTROL\s+PLAN.{0,2500}(CONTROL\s+ACTIVITY|DESCRIPTION\s+OF\s+OPERATION|ACCEPTANCE\s+(STANDARD|CRITERIA)|VERIFYING\s+DOCUMENT)|"
                       r"(CONTROL\s+ACTIVITY|DESCRIPTION\s+OF\s+OPERATION|ACCEPTANCE\s+(STANDARD|CRITERIA)|VERIFYING\s+DOCUMENT).{0,2500}QUALITY\s+CONTROL\s+PLAN", re.I | re.S)),
    ("release_note", re.compile(r"INSPECTION\s+REPORT\s*/\s*RELEASE\s+NUMBER|^\s*RELEASE\s+NOTE\s*$", re.I | re.M)),
    ("ncr", re.compile(r"NON.?CONFORMANCE\s+REPORT\s+\(NCR\)\s+FORM|NON.?CONFORMANCE\s+AND\s+CORRECTIVE\s+ACTION\s+REPORT|NON.?CONFORMANCE\s+RESPONSE|"
                       r"^\s*NON.?CONFORMANCE\s+REPORT\s*$", re.I | re.M)),
    ("concession_request", re.compile(r"CONCESSION\s+REQUEST", re.I)),
    ("technical_query", re.compile(r"TECHNICAL\s+QUERY\s*(\(ANNEXURE|\s*$)|TQ\s*N[O0]\.?\s*:", re.I | re.M)),
    ("ndt_callout_record", re.compile(r"DAILY\s+CALL\s*OUT\s+WORK\s+RECORD", re.I)),
    ("inspection_report", re.compile(r"QUALITY\s+SURVEILLANCE\s+FIELD\s+REPORT|INSPECTION\s*.{0,3}\s*EXPEDITING\s+REPORT", re.I)),
    ("ndt_report", re.compile(r"(MAGNETIC\s+PARTICLE|(DYE|LIQUID)\s+PENETRANT|RADIOGRAPHIC|ULTRASONIC)\s+(INSPECTION\s+|EXAMINATION\s+)?(TEST\s+)?REPORT", re.I)),
    ("subcontractor_data_book_index", re.compile(r"DATA\s*BOOK\s+(\w+\s+){0,3}INDEX", re.I)),
    ("calibration_certificate", re.compile(r"(CERTIFICATE\s+OF\s+CALIBRATION|CALIBRATION\s+CERTIFICATE)(?=.{0,3000}(SERIAL|RE.?CALIBRATION|CALIBRATED\s+BY|TRACEAB))", re.I | re.S)),
    ("pqr", re.compile(r"PROCEDURE\s+QUALIFICATION\s+RECORD\s*\(?\s*PQR|QW.?483", re.I)),
    ("wps", re.compile(r"WELDING\s+PROCEDURE\s+SPECIFICATION\s*\(WPS\)|QW.?482", re.I)),
    ("galvanising_certificate", re.compile(r"GALVANI[SZ]ERS.{0,400}(RELEASE\s+CERTIFICATE|FINAL\s+INSPECTION\s+TEST\s+SHEET)|"
                                           r"(RELEASE\s+CERTIFICATE|FINAL\s+INSPECTION\s+TEST\s+SHEET).{0,400}GALVANI[SZ]", re.I | re.S)),
    ("hydro_test", re.compile(r"(HYDRO(STATIC)?|PRESSURE)\s+TEST\s+(CERTIFICATE|REPORT|RECORD)", re.I)),
    ("material_certificate", re.compile(r"MILL\s+TEST\s+CERTIFICATE|INSPECTION\s+CERTIFICATE\s+(EN\s*)?10204|EN\s*10204\s*[-:]?\s*3\.[12]", re.I)),
]
DIVIDER_ITEM = re.compile(r"ITEM\s*[-–—.:]?\s*\d{1,2}\b", re.I)
DIVIDER_HEAD = re.compile(r"MPS\s*N[O0]\b|CONTRACT\s+N|PROJECT\s+N", re.I)
DATA_BOOK_RELEASE = re.compile(r"DATA\s*BOOK\s+RELEASE", re.I)
NOT_APPLICABLE = re.compile(r"^\s*(NOT\s+APPLICABLE|N\s*/\s*A)\s*$", re.I | re.M)
STARTS = {"subcontractor_data_book_index", "inspection_report", "welder_certificate", "index_approval", "release_note", "ndt_callout_record", "ndt_report", "calibration_certificate", "pqr", "wps",
          "galvanising_certificate", "qcp", "ncr", "concession_request", "technical_query", "hydro_test", "data_book_release", "divider", "not_applicable"}


def words(t):
    return len(re.findall(r"[A-Za-z]{4,}", t or ""))


def title_class(t):
    """A class the page's own title gives, or None (the vision model decides)."""
    t = t or ""
    if len(re.sub(r"\W", "", t)) < 25:
        return "blank"
    if DIVIDER_ITEM.search(t) and DIVIDER_HEAD.search(t) and words(t) < 90:
        return "divider"
    if NOT_APPLICABLE.search(t) and words(t) < 70:
        return "not_applicable"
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
            "galvanising_certificate": r"CERTIFICATE\s*N[O0]\.?\s*:?\s*(\d{4,})", "ncr": r"NCR\s*NUMBER\s*:?\s*([A-Z0-9][A-Z0-9/-]{5,})",
            "inspection_report": r"REPORT\s*N(?:O|UMBER)\.?\s*:?\s*([A-Z0-9][A-Z0-9/-]{5,})",
            "qcp": r"QCP\s*N(?:O|UMBER)\.?\s*:?\s*([A-Z]{2,4}\s?/\s?[A-Z0-9]{3,8}(?:\s?/\s?[A-Z0-9]{1,8}){0,3})"}
    m = re.search(pats.get(cls, r"$^"), t or "", re.I)
    return re.sub(r"\s", "", m.group(1)).upper() if m else None


# ---- 2. split a scan's pages into documents
SINGLE = {"welder_certificate", "galvanising_certificate", "ndt_callout_record", "data_book_release", "subcontractor_data_book_index"}
SUPPORT = (None, "other", "drawing", "blank")           # a page of these kinds stays with the document before it


def same_no(a, b):
    """Two readings of one number: equal once the letters OCR confuses with digits (O/0, I/L/1, S/5, B/8, Z/2, G/6) are
    read as digits. Not looser than that: 49551 and 49552 are two certificates."""
    t = str.maketrans("OILSBZGQD", "011582600")
    a, b = (re.sub(r"[^A-Z0-9]", "", str(x).upper()).translate(t) for x in (a, b))
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 5 and (a in b or b in a)))


def split(pages):
    """pages: [{"no", "text", optional "class" (given by the caller: the title's or the model's), optional "number"}]
    -> [{"pages": [...], "class", "number", "section"}]. A divider is a one-page document; it names the section for
    what follows. A page without a class of its own stays with the document before it."""
    docs, section = [], None
    for p in pages:
        cls = p["class"] if "class" in p else title_class(p["text"])
        num = p.get("number") or doc_number(cls, p["text"])
        p["title_class"] = cls
        if cls == "blank":
            continue
        cur = docs[-1] if docs else None
        if cur is not None and cur["class"] not in ("divider", "not_applicable") and cls in SUPPORT:
            cur["pages"].append(p["no"])
            continue
        new = cur is None or cur["class"] in ("divider", "not_applicable") or cls in STARTS or cls != cur["class"]
        if cls == "welder_continuity" and cur and cur["class"] in ("welder_certificate", "welder_continuity") and (not num or not cur["number"] or same_no(num, cur["number"])):
            new = False                              # the continuity pages belong to the certificate before them
        elif cls in STARTS and cur and cur["class"] == cls and cls not in ("divider", "release_note", "not_applicable"):
            # the same form again: a later page of the same document unless its number differs
            same = bool(num and cur["number"]) and same_no(num, cur["number"])
            differs = bool(num and cur["number"]) and not same
            later = re.search(r"PAGE\s*:?\s*[2-9]\s+OF\s+\d", p["text"] or "", re.I)
            new = not (same or (later and not differs) or (cls not in SINGLE and not differs))
        elif cur and cls == cur["class"] and cls not in STARTS:
            new = bool(num and cur["number"]) and not same_no(num, cur["number"])   # same kind named by the model: one document unless the number changes
        if new:
            docs.append({"pages": [], "class": cls, "number": num, "section": section})
        docs[-1]["pages"].append(p["no"])
        if cls == "divider":
            section = re.sub(r"\s+", " ", (p["text"] or ""))[:160]
    return docs


# ---- 3. the first page read by the vision model
NO_ID = ('NEVER copy an identity number: a 13-digit number printed after "ID no", "ID No" or "I.D." beside a person\'s name must not appear '
         "anywhere in your answer.")
HEAD = ("You read one scanned page from the quality records of Mining Pressure Systems (MPS), a pipe fabricator in South Africa. "
        "Return ONE JSON object. Read only what is on the page; use null (or an empty list) for anything the page does not show. "
        "Dates are YYYY-MM-DD (South African dates are day first: 04/02/2026 is 2026-02-04). " + NO_ID)
JOB_HINT = ('job_number is the MPS job: 4 or 5 digits and a letter, such as 32032E or 8831E, written without spaces. It may be labelled "MPS NO", '
            '"MPS PROJECT NUMBER", "JOB NO", "JN:", or stand under "Order No", "Contract No" or "QCP Number". null if the page has none.')
WHAT = """"class" - what the page is, from its title and layout (not from a word in a table row):
- divider: an MPS data book divider: logo, a boxed section title, "ITEM - n.", customer, contract number, "MPS NO:".
- not_applicable: an MPS page that says only "NOT APPLICABLE" (or N/A) above the customer and contract box.
- release_note: MPS "RELEASE NOTE" with "INSPECTION REPORT / RELEASE NUMBER NO".
- qcp: "QUALITY CONTROL PLAN": a table of numbered operations with control columns holding codes such as H, W, R, V, A and SIGN / DATE cells;
  also a subcontractor's or mill's quality plan / inspection and test plan (ITP).
- index_approval: "INDEX CONTROL LISTING" and "INDEX APPROVAL": a short numbered list of the data book's sections with tick columns.
- data_book_release: a page titled "DATA BOOK RELEASE" with project details and a sign-off block.
- wps: "WELDING PROCEDURE SPECIFICATION (WPS)".   - pqr: "PROCEDURE QUALIFICATION RECORD (PQR)".
- welder_certificate: "Welder Qualification Test Certificate".   - welder_continuity: "SIX-MONTHLY AUTHENTICATION OF COMPLIANCE".
- ndt_report: a typed NDT report (magnetic particle, dye penetrant, radiographic, ultrasonic) with a report number and a result per item.
- ndt_callout_record: DEKRA "DAILY CALL OUT WORK RECORD SHEET", mostly handwritten.
- calibration_certificate: "CERTIFICATE OF CALIBRATION" for a measuring instrument.
- galvanising_certificate: a galvaniser's "RELEASE CERTIFICATE" or "FINAL INSPECTION TEST SHEET".
- coating_lining_report: a painter's or rubber liner's report (DFT readings, blast profile, spark test, hardness, inspection release).
- subcontractor_data_book_index: the cover / index page of a subcontractor's own data pack (e.g. Polymer Liners "DATA BOOK PAINT INDEX").
- hydro_test: a pressure or hydrostatic test certificate.
- ncr: a non-conformance report (a customer's NCR form, a corrective action report, or MPS's non-conformance response).
- concession_request: a "CONCESSION REQUEST" or deviation request.   - technical_query: a "TECHNICAL QUERY" (TQ).
- inspection_report: a customer's or third party's inspection, surveillance or expediting report on the work
  (e.g. "Quality Surveillance Field Report", "Inspection-Expediting Report").
- material_certificate: a mill test certificate (chemical and mechanical tables, heat numbers).
- drawing: an engineering drawing, isometric or workshop sheet.   - delivery_note, job_transfer, other, blank."""
T = {S: ["string", "null"], N: ["number", "null"], B: ["boolean", "null"]}


def schema_for(cls):
    props = {"is_this_class": {"type": "boolean"}}
    for name, typ, _ in CLASS[cls][3]:
        props[name] = {"type": "array", "items": {"type": "string"}, "maxItems": 24} if typ == L else {"type": T[typ]}
    props.update({"signed_by": {"type": "array", "maxItems": 6, "items": {"type": "object", "properties": {
        "party": {"type": ["string", "null"]}, "name": {"type": ["string", "null"]}, "date": {"type": ["string", "null"]}}, "required": ["party", "name", "date"]}},
        "summary": {"type": ["string", "null"]}, "legibility": {"type": "string", "enum": ["good", "fair", "poor"]}})
    return {"type": "object", "properties": props, "required": list(props)}


def prompt_for(cls):
    label, _, _, fields = CLASS[cls]
    lines = [HEAD, "", f'The page should be a {label} ("{cls}"). Set is_this_class to false if the image clearly shows something else.', "", "Fields:"]
    for name, typ, hint in fields:
        if name == "job_number" and not hint:
            hint = JOB_HINT
        lines.append(f"- {name}{' (list)' if typ == L else ''}{': ' + hint if hint else ''}")
    lines += ["- signed_by: one entry per party that signed or stamped the page: party (MPS, the customer's name, 3rd party ...), name, date. "
              "Only names you can actually read on this page; never guess a name. At most 6.",
              "- summary: one line saying what the page is about (items, sizes, result).", "- legibility: good, fair or poor."]
    return "\n".join(lines)


SCHEMA_A = {"type": "object", "properties": {"class": {"type": "string", "enum": CLASSES}, "title": {"type": ["string", "null"]},
                                             "document_number": {"type": ["string", "null"]}, "date": {"type": ["string", "null"]},
                                             "job_number": {"type": ["string", "null"]}, "company": {"type": ["string", "null"]},
                                             "summary": {"type": ["string", "null"]}},
            "required": ["class", "title", "document_number", "date", "job_number", "company", "summary"]}
PROMPT_A = HEAD + "\n\n" + WHAT + ("\n\nOther fields: title (the page's printed title), document_number (the document's own number: certificate, report, sheet, QCP, "
                                 "WPS, PQR, NCR number - not a test house's 'REF'), date (the document's date), " + JOB_HINT +
                                 " company (who issued it), summary (one line).")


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
        return x if HEX.fullmatch(x) else ID13.sub("[id removed]", x)   # a file hash is not an identity number (919: 7 hashes were damaged)
    return x


def _ask(c, png_b64, system, ask, schema, num_predict):
    body = {"model": c["model"], "stream": False, "keep_alive": c["keep_alive"], "format": schema,
            "options": {"temperature": 0, "num_ctx": int(c["num_ctx"]), "num_predict": num_predict},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": ask, "images": [png_b64]}]}
    raw = model_call.chat_content(c["ollama_url"], body, int(c["timeout"]))
    m = re.search(r"\{.*\}", raw, re.S)
    return scrub(json.loads(m.group(0) if m else raw))


def _date(v, flags, name):
    if not v:
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", str(v).strip())
    m2 = re.match(r"^(\d{1,2})[/.\- ](\d{1,2})[/.\- ](\d{2,4})$", str(v).strip())      # day first
    try:
        if m2:
            y = int(m2.group(3)); y += 2000 if y < 100 else 0
            d = datetime.date(y, int(m2.group(2)), int(m2.group(1)))
        else:
            d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if 1985 <= d.year <= datetime.date.today().year + 3:
            return d.isoformat()
    except Exception:
        pass
    flags.append(f"{name} read as {v!r}: not a usable date")
    return None


def clean(cls, f):
    """Checks in code what the model may get wrong: the job's shape, dates, the last continuity date."""
    flags = []
    j = re.sub(r"[\s./-]", "", str(f.get("job_number") or "")).upper()
    if f.get("job_number") and not JOB.match(j):
        flags.append(f"job read as {f['job_number']!r}: not an MPS job number")
        j = ""
    f["job_number"] = j or None
    for k in [k for k in f if k == "date" or k.endswith("_date")]:
        f[k] = _date(f[k], flags, k)
    if cls == "welder_continuity":
        ds = sorted({d for d in (_date(x, [], "") for x in f.get("continuity_dates") or []) if d})
        f["continuity_dates"], f["date"] = ds, (ds[-1] if ds else None)
    if isinstance(f.get("job_transfers"), list):
        f["job_transfers"] = [x for x in (re.sub(r"\D", "", str(v)) for v in f["job_transfers"]) if 4 <= len(x) <= 6]
    if cls in ("welder_certificate", "welder_continuity") and f.get("certificate_number"):
        m = re.search(r"\d{3,6}", str(f["certificate_number"]))
        f["certificate_number"] = m.group(0) if m else None
    if cls in ("welder_certificate", "welder_continuity", "pqr"):          # nothing ID-like survives on a welder's document
        f = _no_long_digits(f)
    key = CLASS.get(cls, (0, 0, None))[2]
    f["document_number"] = (f.get(key) if key else None) or f.get("document_number")
    return f, flags


LONG_DIGITS = re.compile(r"(?<!\d)(?:\d[ ]?){10,}(?!\d)")


def _no_long_digits(x):
    if isinstance(x, dict):
        return {k: _no_long_digits(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_no_long_digits(v) for v in x]
    return LONG_DIGITS.sub("[number removed]", x) if isinstance(x, str) else x


def label(cls):
    return CLASS[cls][0] if cls in CLASS else {"release_note": "Release note", "drawing": "Drawing", "delivery_note": "Delivery note",
                                               "job_transfer": "Job transfer", "blank": "Blank"}.get(cls, "Other")


def queue(cls):
    return (CLASS[cls][1] if cls in CLASS else DEFAULT_QUEUE) or None


def _png(pdf, page, px, rotate=0):
    with tempfile.TemporaryDirectory() as tmp:
        png = render(pdf, page, int(px), os.path.join(tmp, "p.png"), rotate)
        return base64.b64encode(open(png, "rb").read()).decode()


def _hint(text):
    return ("\n\nThe page's OCR text (a hint only; letters and digits are often wrong, trust the image):\n" + ID13.sub("[id removed]", text)[:2500]) if text else ""


def classify_page(pdf, page, c, text=None, rotate=0, b64=None):
    """Step A alone: what is this page? -> {"class", "document_number", "date", "job_number", "company", "summary", "title"} (None on failure)."""
    b64 = b64 or _png(pdf, page, c["px"], rotate)
    for h in (_hint(text), ""):
        try:
            return _ask(c, b64, PROMPT_A, "What is this page? Return the JSON object." + h, SCHEMA_A, 700)
        except Exception:
            continue
    return None


def read_first_page(pdf, page, c, text=None, title=None, rotate=0, known=None):
    """-> {"class", "fields", "flags", "steps"}. title: the class the text layer's title gave. known: a step A answer
    the caller already has for this page (then step A is not asked again)."""
    b64 = _png(pdf, page, c["px"], rotate)
    hint, steps = _hint(text), []

    def fields_of(cls):
        for h in (hint, ""):                             # an unusable answer: once more without the OCR text
            try:
                return _ask(c, b64, prompt_for(cls), "Read this page and return the JSON object." + h, schema_for(cls), 2200)
            except Exception as e:
                steps.append(f"B {cls} failed: {e!r}"[:160])
        return None

    def done(cls, f, a, flags):
        if f is None:
            f, fl = clean(cls, {k: (a or {}).get(k) for k in ("document_number", "date", "job_number", "company", "summary", "title")})
            if cls in CLASS:
                fl.append(f"the {CLASS[cls][0].lower()}'s fields could not be read: read it by eye")
        else:
            f.pop("is_this_class", None)
            f, fl = clean(cls, f)
        return {"class": cls, "fields": f, "flags": flags + fl, "steps": steps}

    a = known
    cls = title if title in CLASS else None
    if cls:
        f = fields_of(cls)
        steps.append(f"B: {cls}")
        if f is None or f.get("is_this_class") is not False:
            return done(cls, f, a, [])
        a = a or classify_page(pdf, page, c, text, b64=b64)              # the page said "not this": ask what it is
        steps.append(f"A: {(a or {}).get('class')}")
        if not a or a.get("class") == cls:
            return done(cls, f, a, [])                                   # the class step agrees with the title: keep the read
        cls2 = a["class"]
        f2 = fields_of(cls2) if cls2 in CLASS else None
        return done(cls2, f2, a, [f"the title says {label(cls).lower()}, the page reads as {label(cls2).lower()}: check the type"])
    a = a or classify_page(pdf, page, c, text, b64=b64)
    if not a:
        return {"class": "other", "fields": {}, "flags": ["the page could not be classed: read it by eye"], "steps": steps + ["A failed"]}
    cls = a.get("class") or "other"
    steps.append(f"A: {cls}")
    f = fields_of(cls) if cls in CLASS else None
    if f is not None:
        steps.append(f"B: {cls}")
    return done(cls, f, a, [])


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
           "pqr": "pqr_number", "wps": "wps_number", "galvanising_certificate": "certificate_number", "ncr": "ncr_number",
           "concession_request": "concession_number", "technical_query": "tq_number"}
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
            r = {"class": "ERROR", "fields": {}, "flags": [repr(e)[:200]], "steps": []}
        secs = round(time.time() - t1, 1)
        f, g = a["fields"], r["fields"]
        want = {"class": a["class"], "number": f.get(key.get(a["class"], "")), "job": f.get("job_number"),
                "date": f.get("test_date") or f.get("continuity_date") or f.get("calibration_date") or f.get("accepted_date") or f.get("date")}
        got = {"class": r["class"], "number": g.get("document_number"), "job": g.get("job_number"), "date": g.get("date")}
        ok = {k: (_norm(want[k]) == _norm(got[k]) if want[k] else None) for k in want}
        rows.append({"file": a["file"], "page": page, "title_class": tc, "secs": secs, "want": want, "got": got, "ok": ok, "answer": r})
        m = lambda k: "" if ok[k] is None else ("ok" if ok[k] else "NO want " + str(want[k]))
        print(f"{a['file'][:30]:30s} p{page} | title {str(tc):22s} | model {str(got['class']):22s} {'ok' if ok['class'] else 'NO want ' + want['class']} | "
              f"number {got['number']!s:.22s} {m('number')} | job {got['job']!s:.8s} {m('job')} | date {got['date']!s:.10s} {m('date')} | "
              f"{secs}s | {'; '.join(r['steps'])} {('| ' + '; '.join(r['flags'])) if r['flags'] else ''}", flush=True)
    json.dump(rows, open(out / "results.json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    n = len(rows)
    tot = lambda k: f"{sum(1 for r in rows if r['ok'][k])}/{sum(1 for r in rows if r['ok'][k] is not None)}"
    print(f"\n{n} pages in {time.time() - t0:.0f}s | title rule right {sum(1 for r in rows if r['title_class'] == r['want']['class'])}/{n}, "
          f"wrong {sum(1 for r in rows if r['title_class'] not in (None, r['want']['class']))}, undecided {sum(1 for r in rows if r['title_class'] is None)}"
          f" | model: class {tot('class')}, number {tot('number')}, job {tot('job')}, date {tot('date')}")
    ids = sum(1 for r in rows if ID13.search(json.dumps(r["answer"])))
    print(f"answers holding a 13-digit number after the scrub: {ids} | results: {out / 'results.json'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    if a.test:
        test(a)
