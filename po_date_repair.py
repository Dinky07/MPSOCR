#!/usr/bin/env python3
"""909 (review 10 Dec 2026, Dino: yes). Orders whose date the PDF scan stamp moved into 2000-2009.

The Canon MF440's clock is 21 years slow; until 909 mps_jobs.scan_date accepted its stamps once they reached 2005, and
apply_scan_date then swapped the year of a date the reader had right (A85156: read 2026-10-26, stamp 2006-01-07,
"corrected" to 2005-10-26). This puts the reader's own date back:

  an order (queue, hold or synced; PurchaseOrders, PolymerOrders, RoninOrders) whose fields.date is before 2010 while
  its date_read (fields, else fields_read) is 2017 or later  ->  date = date_read, date_corrected false, the scan-stamp
  check line removed, an edits entry. Orders the buying register has already given a date are not touched (their date
  is no longer before 2010).

It also lists every synced file whose NAME still carries a 2000-2009 date, with the name it should have and its
SharePoint item (from the .uploaded marker), for the PC to rename: reports/po date repair <stamp> rename plan.csv.
Nothing is renamed here.

    python3 po_date_repair.py            # dry run: counts and the two reports
    python3 po_date_repair.py --apply
"""
import argparse, csv, glob, json, os, re, sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/srv/ocr/pipeline")
import sidecar_lock                                # noqa: E402

ROOT = Path("/srv/ocr/scans/pipeline")
TYPES = ("PurchaseOrders", "PolymerOrders", "RoninOrders")
STAMP_LINE = re.compile(r"date read as \d{4}-\d{2}-\d{2} but the PDF's scan stamp says scanned 200\d-\d{2}-\d{2}", re.I)
NAME_DATE = re.compile(r"-(\d{2})-(\d{2})-(200\d)(?=(?:[-_ ][^.\\/]*)?\.[A-Za-z]{3,4}$)")
ap = argparse.ArgumentParser()
ap.add_argument("--apply", action="store_true")
a = ap.parse_args()
stamp = datetime.now().isoformat(timespec="seconds")


def year(v):
    m = re.match(r"^(\d{4})-\d{2}-\d{2}$", str(v or ""))
    return int(m.group(1)) if m else None


def files():
    for t in TYPES:
        for pat in (f"out/{t}/*.json", f"out/{t}/hold/*.json", f"synced/{t}/*/*.json"):
            for js in sorted(glob.glob(str(ROOT / pat))):
                yield t, Path(js)


rows, res, plan = [], Counter(), []
for t, js in files():
    try:
        sc = json.load(open(js, encoding="utf-8"))
    except Exception:
        continue
    if sc.get("doc_type") != "po":
        continue
    f = sc.get("fields") or {}
    y = year(f.get("date"))
    read = f.get("date_read") or (sc.get("fields_read") or {}).get("date_read")
    place = js.relative_to(ROOT).parts[0] + ("/hold" if js.parent.name == "hold" else "")
    if y is not None and y < 2010:
        if year(read) is None or year(read) < 2017:
            res["date before 2010, no usable date_read (left, listed)"] += 1
            rows.append({"type": t, "place": place, "file": js.name, "order": f.get("order_number"), "old": f.get("date"), "new": "",
                         "result": "left: no date_read", "checked": bool(f.get("checked"))})
        else:
            r = "would repair"
            if a.apply:
                try:
                    with sidecar_lock.locked(js, "po_date_repair"):
                        sc = json.load(open(js, encoding="utf-8"))
                        f = sc.setdefault("fields", {})
                        if year(f.get("date")) is None or year(f.get("date")) >= 2010:
                            r = "skipped (changed meanwhile)"
                        else:
                            old = f.get("date")
                            f["date"], f["date_corrected"] = read, False
                            f["checks"] = [c for c in (f.get("checks") or []) if not STAMP_LINE.search(str(c))]
                            f["review"] = "; ".join(str(c) for c in f["checks"]) or None
                            sc["flags"] = [x for x in (sc.get("flags") or []) if not STAMP_LINE.search(str(x))]
                            if not sc["flags"]:
                                sc["needs_review"] = False
                            sc.setdefault("edits", []).append({"at": stamp, "by": "po_date_repair (909: scan-stamp year put back, review 10 Dec)",
                                                               "changes": [{"field": "date", "old": old, "new": read}]})
                            tmp = js.with_name(js.name + ".dr.tmp")
                            tmp.write_text(json.dumps(sc, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
                            os.replace(tmp, js)
                            r = "repaired"
                except sidecar_lock.Locked:
                    r = "locked (run again)"
            res[r] += 1
            rows.append({"type": t, "place": place, "file": js.name, "order": f.get("order_number"), "old": f"{y:04d}{str(f.get('date'))[4:]}" if r != "repaired" else "",
                         "new": read, "result": r, "checked": bool(f.get("checked"))})
            f = dict(f, date=read)                     # for the rename plan below (dry run and apply alike)
    # ---- rename plan: synced files whose name still says 2000-2009
    name = str(sc.get("file") or "")
    m = NAME_DATE.search(name)
    if place == "synced" and m:
        d = str(f.get("date") or "")
        new = ""
        if year(d) is not None and year(d) >= 2010:
            new = name[:m.start()] + f"-{d[8:10]}-{d[5:7]}-{d[0:4]}" + name[m.end():]
        mk = Path(str(js) + ".uploaded")
        sp = {}
        if mk.exists():
            try:
                sp = json.load(open(mk, encoding="utf-8-sig"))
            except Exception:
                sp = {}
        plan.append({"type": t, "json": str(js.relative_to(ROOT)), "file": name, "new_name": new, "date": d,
                     "order": f.get("order_number"), "driveId": sp.get("driveId", ""), "itemId": sp.get("itemId", ""),
                     "sp_name": sp.get("name", ""), "webUrl": sp.get("webUrl", "")})
        res["rename: name carries 2000-2009" + ("" if new else " but no good date (left)") + ("" if sp.get("itemId") else " [no marker]")] += 1

out = ROOT / "reports" / f"po date repair {datetime.now():%Y-%m-%d %H%M}{'' if a.apply else ' dry run'}"
for suffix, data in ((".csv", rows), (" rename plan.csv", plan)):
    with open(f"{out}{suffix}", "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(data[0].keys()) if data else ["file"])
        w.writeheader()
        w.writerows(data)
print(json.dumps({"applied": a.apply, "results": dict(res.most_common()), "report": f"{out}.csv",
                  "rename_plan": f"{out} rename plan.csv", "rename_rows": len(plan)}, indent=1))
