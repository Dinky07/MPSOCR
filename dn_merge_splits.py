#!/usr/bin/env python3
"""Put back together delivery notes that dn_reader cut into one document per barcoded page (Dino 10 Dec 2026: IN94012,
a 5-page delivery note with the barcode on every page, came out as IN94012, IN94012_2 ... IN94012_5). From runner 906
dn_reader keeps such pages together; this joins the ones already in the queue.

A group = the documents in out/DeliveryNotes (and its hold/) that came from the same scan (source_sha256) with the same
dn_number. They become one document under the first one's name: PDFs joined in page order (pdfunite), sidecar from the
first, with source_pages / pages_read / pages / extra_pages / content_hash updated and "merged_from" listing the others.
The others (PDF + sidecar) go to deleted/DeliveryNotes/<yyyy-mm>/ with a reason file.
Left alone: groups with a document uploaded (.uploaded beside it) or touched in the last 60 seconds (still being written).

    python3 dn_merge_splits.py [--root /srv/ocr/scans/pipeline] [--apply]
"""
import argparse, hashlib, json, os, shutil, subprocess, tempfile, time
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/srv/ocr/scans/pipeline")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    root = Path(a.root)
    base = root / "out" / "DeliveryNotes"
    docs = []
    for d in (base, base / "hold"):
        if not d.is_dir():
            continue
        for js in d.glob("*.json"):
            try:
                s = json.loads(js.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            f = s.get("fields") or {}
            if not f.get("dn_number") or not s.get("source_sha256"):
                continue
            docs.append((js, s))
    groups = defaultdict(list)
    for js, s in docs:
        groups[(s["source_sha256"], s["fields"]["dn_number"].upper())].append((js, s))
    now = time.time()
    stamp = datetime.now().strftime("%Y-%m")
    trash = root / "deleted" / "DeliveryNotes" / stamp
    merged = skipped = removed = 0
    for (sha, num), members in sorted(groups.items(), key=lambda kv: kv[0][1]):
        if len(members) < 2:
            continue
        members.sort(key=lambda m: int(m[1].get("source_page") or 0))
        pdfs = [m[0].with_suffix(".pdf") for m in members]
        why = None
        if any(not p.exists() for p in pdfs):
            why = "a PDF is missing"
        elif any(p.with_name(p.name + ".uploaded").exists() or p.with_suffix(".uploaded").exists() for p in pdfs):
            why = "already uploaded"
        elif any(now - os.path.getmtime(x) < 60 for m in members for x in (m[0], m[0].with_suffix(".pdf"))):
            why = "still being written"
        names = [p.name for p in pdfs]
        if why:
            skipped += 1
            print(f"skip {num} ({why}): {', '.join(names)}")
            continue
        first_js, first = members[0]
        pages = sorted({int(x) for m in members for x in (m[1].get("source_pages") or [m[1].get("source_page")]) if x})
        extras = [m[1]["fields"].get("extra_pages") for m in members if m[1]["fields"].get("extra_pages")]
        more = len(members) - 1
        extra_txt = "; ".join([f"Delivery note, same number ({sum(int(m[1].get('pages_read') or 1) for m in members[1:])} page"
                               f"{'s' if sum(int(m[1].get('pages_read') or 1) for m in members[1:]) > 1 else ''})"] + extras)
        print(f"{'merge' if a.apply else 'would merge'} {num}: {' + '.join(names)} -> {names[0]} (pages {pages[0]}-{pages[-1]}, {len(pages)})")
        merged += 1
        if not a.apply:
            continue
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "merged.pdf"
            subprocess.run(["pdfunite", *map(str, pdfs), str(out)], check=True, capture_output=True, timeout=300)
            trash.mkdir(parents=True, exist_ok=True)
            # keep the first document's original PDF and sidecar too, so the merge can be undone by hand
            shutil.copy2(pdfs[0], trash / (pdfs[0].stem + ".before-merge.pdf"))
            shutil.copy2(first_js, trash / (first_js.stem + ".before-merge.json"))
            f = first["fields"]
            f["pages"] = len(pages)
            f["source_pages"] = f"{pages[0]}-{pages[-1]}" if len(pages) > 1 else str(pages[0])
            f["extra_pages"] = extra_txt or None
            first["source_pages"] = pages
            first["pages_read"] = len(pages)
            first["merged_from"] = [{"file": m[1].get("file"), "source_page": m[1].get("source_page"), "pages_read": m[1].get("pages_read")}
                                    for m in members]
            first["merged_at"] = datetime.now().isoformat(timespec="seconds")
            tmp_pdf = pdfs[0].with_name(pdfs[0].name + ".part")
            shutil.copyfile(out, tmp_pdf)
            f["content_hash"] = sha256(tmp_pdf).upper()
            os.replace(tmp_pdf, pdfs[0])
            tmp_js = first_js.with_name(first_js.name + ".part")
            tmp_js.write_text(json.dumps(first, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp_js, first_js)
        for js, s in members[1:]:
            p = js.with_suffix(".pdf")
            for x in (p, js):
                shutil.move(str(x), str(trash / x.name))
            (trash / (p.stem + ".reason.txt")).write_text(
                f"{datetime.now():%Y-%m-%d %H:%M} dn_merge_splits: same scan and number as {names[0]}, joined into it\n", encoding="utf-8")
            removed += 1
    print(f"groups {'merged' if a.apply else 'to merge'}: {merged}; documents {'moved to deleted/' if a.apply else 'that would go'}: "
          f"{removed if a.apply else sum(len(v) - 1 for k, v in groups.items() if len(v) > 1)}; skipped: {skipped}")


if __name__ == "__main__":
    main()
