#!/usr/bin/env python3
"""910 (review 10 Dec 2026, Dino: yes). Synced orders changed on the box -> their SharePoint columns and file names.

The PC sync only fills EMPTY library columns, so an order corrected after it synced (po_date_repair, po_autocheck
--synced) keeps its old columns in SharePoint. This lists what the PC must overwrite, and which files to rename:

    python3 po_sp_plan.py --since 2026-12-10T12:00      # -> work/po_sp_update/<stamp>/plan.csv  (changes nothing)
    python3 po_sp_plan.py --finish <results.csv>        # after the PC ran Update-SyncedOrders.ps1 -Apply:
                                                        # the files renamed in SharePoint are renamed here too

A row is written for a synced PurchaseOrders / PolymerOrders document that has its SharePoint marker and
  - an edit by po_date_repair or po_autocheck (auto: spreadsheet ...) at or after --since  -> columns to overwrite, or
  - a file name that still carries a 2000-2009 date while the order's date is good        -> new_name.
A new name that is already taken in the same library gets _2, _3 ... before the extension.
"""
import argparse, csv, glob, json, os, re, sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/srv/ocr/pipeline")
import sidecar_lock                                # noqa: E402

ROOT = Path("/srv/ocr/scans/pipeline")
COLS = {"PurchaseOrders": {"POSupplier": "supplier", "POOrderMethod": "order_method", "POContact": "att_of", "PODate": "date",
                           "POJobNumber": "job_number", "POSignedBy": "signed_by", "POChecked": "checked", "POLines": "lines_text",
                           "POLineCount": "line_count", "POValue": "order_value", "POValueNote": "value_note", "POReview": "review"},
        "PolymerOrders": {"PLSupplier": "supplier", "PLAttention": "att_of", "PLOrderMethod": "order_method", "PLDate": "date",
                          "PLLines": "lines_text", "PLValue": "order_value", "PLChecked": "checked", "PLReview": "review"}}
CLEARABLE = {"POReview", "PLReview"}               # written as empty when the order has no review text left
NAME_DATE = re.compile(r"-(\d{2})-(\d{2})-(200\d)(?=(?:[-_ ][^.\\/]*)?\.[A-Za-z]{3,4}$)")
BY = re.compile(r"^(po_date_repair|po_autocheck \(auto: spreadsheet)")
ap = argparse.ArgumentParser()
ap.add_argument("--since", default="")
ap.add_argument("--finish", default="")
a = ap.parse_args()


def marker(js):
    mk = Path(str(js) + ".uploaded")
    if not mk.exists():
        return {}
    try:
        return json.load(open(mk, encoding="utf-8-sig"))
    except Exception:
        return {}


if a.finish:
    done = Counter()
    for r in csv.DictReader(open(a.finish, encoding="utf-8-sig")):
        new = (r.get("renamed_to") or "").strip()
        if r.get("result") != "done" or not new:
            continue
        js = ROOT / r["json"]
        if not js.exists():
            done["sidecar not found (renamed already?)"] += 1
            continue
        try:
            with sidecar_lock.locked(js, "po_sp_plan finish"):
                sc = json.load(open(js, encoding="utf-8"))
                old = str(sc.get("file") or "")
                if old == new:
                    done["already renamed"] += 1
                    continue
                new_js = js.with_name(Path(new).stem + ".json")
                if (js.parent / new).exists() or new_js.exists():
                    done["left: the new name exists here"] += 1
                    continue
                if (js.parent / old).is_file():
                    os.rename(js.parent / old, js.parent / new)
                sc["file"] = new
                sc.setdefault("edits", []).append({"at": datetime.now().isoformat(timespec="seconds"), "by": "po_sp_plan --finish (910: file renamed with its date)",
                                                   "changes": [{"field": "file", "old": old, "new": new}]})
                tmp = js.with_name(js.name + ".sp.tmp")
                tmp.write_text(json.dumps(sc, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
                os.replace(tmp, js)
                mk = Path(str(js) + ".uploaded")
                sp = marker(js)
                if sp:
                    sp["name"] = new
                    if r.get("webUrl"):
                        sp["webUrl"] = r["webUrl"]
                    mk.write_text(json.dumps(sp, indent=2), encoding="utf-8")
                for ext in (".uploaded", ".attempts"):
                    q = Path(str(js) + ext)
                    if q.exists():
                        os.rename(q, Path(str(new_js) + ext))
                os.rename(js, new_js)
                done["renamed here"] += 1
        except sidecar_lock.Locked:
            done["locked (run --finish again)"] += 1
    print(json.dumps({"finish": a.finish, "results": dict(done)}, indent=1))
    sys.exit(0)

assert a.since, "--since <iso time> or --finish <results.csv>"
rows, res = [], Counter()
for t, cols in COLS.items():
    docs = []
    for js in sorted(glob.glob(str(ROOT / "synced" / t / "*" / "*.json"))):
        try:
            sc = json.load(open(js, encoding="utf-8"))
        except Exception:
            continue
        if sc.get("doc_type") == "po":
            docs.append((Path(js), sc))
    taken = Counter(str(sc.get("file") or "").lower() for _, sc in docs)
    for js, sc in docs:
        f = sc.get("fields") or {}
        changed = any(str(e.get("at") or "") >= a.since and BY.search(str(e.get("by") or "")) for e in (sc.get("edits") or []) if isinstance(e, dict))
        name = str(sc.get("file") or "")
        m = NAME_DATE.search(name)
        d = str(f.get("date") or "")
        new = ""
        sp = marker(js)
        # a file that SharePoint holds under another name than the box (28 Kusasa IGTs) is left as it is there
        if m and re.match(r"^20[1-9]\d-\d{2}-\d{2}$", d) and (sp.get("name") or name) == name:
            new = name[:m.start()] + f"-{d[8:10]}-{d[5:7]}-{d[0:4]}" + name[m.end():]
            stem, ext = os.path.splitext(new)
            n = 2
            while taken[new.lower()]:
                new = f"{stem}_{n}{ext}"
                n += 1
            taken[new.lower()] += 1
        if not changed and not new:
            continue
        if not sp.get("itemId") or not sp.get("driveId"):
            res[f"{t}: no SharePoint marker (left out)"] += 1
            continue
        vals = {}
        if changed:
            for col, k in cols.items():
                v = f.get(k)
                if v in (None, ""):
                    if col in CLEARABLE:
                        vals[col] = None
                    continue
                vals[col] = v
        rows.append({"type": t, "json": str(js.relative_to(ROOT)), "order": f.get("order_number"), "driveId": sp["driveId"], "itemId": sp["itemId"],
                     "sp_name": sp.get("name") or name, "new_name": new, "fields": json.dumps(vals, ensure_ascii=False) if vals else ""})
        res[f"{t}: " + ("columns and rename" if changed and new else "columns" if changed else "rename only")] += 1
out = ROOT / "work" / "po_sp_update" / datetime.now().strftime("%Y%m%d-%H%M")
out.mkdir(parents=True, exist_ok=True)
with open(out / "plan.csv", "w", encoding="utf-8-sig", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=["type", "json", "order", "driveId", "itemId", "sp_name", "new_name", "fields"])
    w.writeheader()
    w.writerows(rows)
print(json.dumps({"plan": str(out / "plan.csv"), "rows": len(rows), "results": dict(sorted(res.items()))}, indent=1))
