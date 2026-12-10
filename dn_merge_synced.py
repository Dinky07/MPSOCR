#!/usr/bin/env python3
"""Delivery notes already synced to SharePoint as one file per barcoded page (before runner 906): join them.
Dino, 10 Dec 2026 11:09: yes.

  --plan    For every scan in synced/DeliveryNotes whose same delivery-note number went up as several files
            (IN101992, IN101992_2 ... _8): the PDFs joined in page order -> work/dn_merge_sp/<stamp>/<first name>.pdf,
            and plan.csv with the first file's SharePoint item (its content is replaced) and the others' items
            (deleted to the site recycle bin) from the .uploaded markers. Changes nothing in synced/.
            The PC script C:\\MPS\\ocr-sync\\Merge-SplitDeliveryNotes.ps1 -Plan <plan.csv> does the SharePoint part.
  --finish <results.csv>   After the PC script: for each delivery note it reports "done", the local copy follows -
            the first file's PDF and sidecar become the joined ones (pages, extra pages, content hash, merged_from),
            the others (PDF, sidecar, marker) go to deleted/DeliveryNotes/<yyyy-mm>/synced-split/.

    python3 dn_merge_synced.py [--root /srv/ocr/scans/pipeline] --plan
    python3 dn_merge_synced.py [--root ...] --finish <work/dn_merge_sp/<stamp>/results.csv>
"""
import argparse, csv, glob, hashlib, json, os, shutil, subprocess
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def groups(root):
    g = defaultdict(list)
    for js in glob.glob(str(root / "synced" / "DeliveryNotes" / "**" / "*.json"), recursive=True):
        js = Path(js)
        try:
            s = json.loads(js.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        n = (s.get("fields") or {}).get("dn_number")
        if n and s.get("source_sha256"):
            g[(s["source_sha256"], n.upper())].append((js, s))
    out = []
    for k, v in g.items():
        if len(v) > 1:
            v.sort(key=lambda m: int(m[1].get("source_page") or 0))
            out.append((k, v))
    return sorted(out, key=lambda kv: kv[0][1])


def marker(js):
    p = Path(str(js) + ".uploaded")
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def plan(root):
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    wd = root / "work" / "dn_merge_sp" / stamp
    wd.mkdir(parents=True, exist_ok=True)
    rows, skipped = [], []
    for (sha, num), members in groups(root):
        pdfs = [js.with_name(s["file"]) for js, s in members]
        mks = [marker(js) for js, s in members]
        why = None
        if any(not p.exists() for p in pdfs):
            why = "a PDF is missing locally"
        elif any(not m or not m.get("itemId") or not m.get("driveId") for m in mks):
            why = "a piece has no SharePoint item id"
        elif len({m["itemId"] for m in mks}) != len(mks):
            why = "two pieces point at the same SharePoint item"
        if why:
            skipped.append((num, why, [p.name for p in pdfs]))
            continue
        first_js, first = members[0]
        dst = wd / pdfs[0].name
        subprocess.run(["pdfunite", *map(str, pdfs), str(dst)], check=True, capture_output=True, timeout=300)
        pages = sorted({int(x) for _, s in members for x in (s.get("source_pages") or [s.get("source_page")]) if x})
        n_more = sum(int(s.get("pages_read") or 1) for _, s in members[1:])
        extras = [s["fields"].get("extra_pages") for _, s in members if (s.get("fields") or {}).get("extra_pages")]
        extra = "; ".join([f"Delivery note, same number ({n_more} page{'s' if n_more > 1 else ''})"] + extras)
        rows.append({
            "dn_number": num, "first_name": mks[0].get("name") or pdfs[0].name, "driveId": mks[0]["driveId"], "itemId": mks[0]["itemId"],
            "webUrl": mks[0].get("webUrl", ""), "merged_pdf": dst.name, "bytes": dst.stat().st_size, "content_hash": sha256(dst).upper(),
            "pages": len(pages), "source_pages": f"{pages[0]}-{pages[-1]}" if len(pages) > 1 else str(pages[0]), "extra_pages": extra,
            "delete": ";".join(f"{m['driveId']}|{m['itemId']}|{m.get('name') or p.name}" for m, p in zip(mks[1:], pdfs[1:])),
            "local_sidecars": ";".join(str(js.relative_to(root)) for js, _ in members), "source_sha256": sha})
    with open(wd / "plan.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["dn_number"])
        w.writeheader()
        w.writerows(rows)
    print(f"plan: {wd / 'plan.csv'}")
    print(f"delivery notes to join: {len(rows)}; SharePoint files to replace: {len(rows)}; to delete: {sum(len(r['delete'].split(';')) for r in rows)}")
    print(f"largest joined PDF: {max((r['bytes'] for r in rows), default=0) / 1e6:.1f} MB")
    for num, why, names in skipped:
        print(f"skipped {num}: {why} ({', '.join(names)})")
    for r in rows[:5]:
        print(f"  {r['dn_number']}: {r['pages']} pages, {len(r['delete'].split(';'))} files to delete")


def finish(root, results):
    res = {r["dn_number"]: r for r in csv.DictReader(open(results, encoding="utf-8-sig"))}
    plan_rows = {r["dn_number"]: r for r in csv.DictReader(open(Path(results).with_name("plan.csv"), encoding="utf-8-sig"))}
    trash = root / "deleted" / "DeliveryNotes" / datetime.now().strftime("%Y-%m") / "synced-split"
    trash.mkdir(parents=True, exist_ok=True)
    done = left = 0
    for num, p in plan_rows.items():
        r = res.get(num)
        if not r or r.get("result") != "done":
            left += 1
            print(f"left as it is: {num} ({(r or {}).get('result', 'not in results')})")
            continue
        sidecars = [root / x for x in p["local_sidecars"].split(";")]
        if not all(x.exists() for x in sidecars):
            left += 1
            print(f"left as it is: {num} (a local sidecar moved since the plan)")
            continue
        first_js = sidecars[0]
        s = json.loads(first_js.read_text(encoding="utf-8-sig"))
        old_pdf = first_js.with_name(s["file"])
        shutil.copy2(old_pdf, trash / (old_pdf.stem + ".before-merge.pdf"))
        shutil.copy2(first_js, trash / (first_js.stem + ".before-merge.json"))
        merged = Path(results).with_name(p["merged_pdf"])
        tmp = old_pdf.with_name(old_pdf.name + ".part")
        shutil.copyfile(merged, tmp)
        os.replace(tmp, old_pdf)
        members = [json.loads(x.read_text(encoding="utf-8-sig")) for x in sidecars]
        f = s["fields"]
        f["pages"], f["source_pages"], f["extra_pages"], f["content_hash"] = int(p["pages"]), p["source_pages"], p["extra_pages"], p["content_hash"]
        a, b = p["source_pages"].split("-") if "-" in p["source_pages"] else (p["source_pages"], p["source_pages"])
        s["source_pages"] = list(range(int(a), int(b) + 1))
        s["pages_read"] = int(p["pages"])
        s["merged_from"] = [{"file": m.get("file"), "source_page": m.get("source_page"), "pages_read": m.get("pages_read")} for m in members]
        s["merged_at"] = datetime.now().isoformat(timespec="seconds")
        tmpj = first_js.with_name(first_js.name + ".part")
        tmpj.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmpj, first_js)
        for x, m in zip(sidecars[1:], members[1:]):
            for y in (x.with_name(m["file"]), x, Path(str(x) + ".uploaded")):
                if y.exists():
                    shutil.move(str(y), str(trash / y.name))
            (trash / (Path(m["file"]).stem + ".reason.txt")).write_text(
                f"{datetime.now():%Y-%m-%d %H:%M} dn_merge_synced: joined into {s['file']} (SharePoint file replaced, this one deleted)\n",
                encoding="utf-8")
        done += 1
    print(f"local copies joined: {done}; left as they were: {left}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/srv/ocr/scans/pipeline")
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--finish")
    a = ap.parse_args()
    if a.plan:
        plan(Path(a.root))
    elif a.finish:
        finish(Path(a.root), a.finish)
    else:
        ap.error("--plan or --finish")
