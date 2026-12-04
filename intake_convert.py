#!/usr/bin/env python3
"""879 (Dino 4 Dec 2026: "can we convert xls files to pdf and then process? for email messages can we remove attachments
in the message, read the attachment and then discard the email"): files in a pipeline in/<Type> folder that are not a
PDF or an image but can become one.

  Office files (.xls .xlsx .xlsm .ods .doc .docx .rtf .odt)  -> PDF with LibreOffice (a sheet = one page), queued in the
      same in/<Type> folder under the same name; the original is kept in done/<Type>/<yyyy-mm>/converted/.
  Emails (.msg .eml)  -> every PDF, scan image and Office attachment is taken out (Office ones converted) and queued in
      the same in/<Type> folder; signature pictures are left out; attachments of a forwarded email inside are taken too.
      The email itself goes to deleted/<Type>/ (the pipeline's recycle folder). An email with nothing to read fails.

handle() is called by the worker's queue scan. It claims the file with a rename first, so two workers never convert the
same file, and puts it back if anything fails (the worker then moves it to failed/ with the reason).
Every conversion is a line in reports/intake_convert.jsonl.   CLI test: intake_convert.py <file> <out dir>"""
import email, email.policy, json, os, re, shutil, subprocess, sys, tempfile, time, uuid
from datetime import datetime
from pathlib import Path

OFFICE = {".xls", ".xlsx", ".xlsm", ".ods", ".doc", ".docx", ".rtf", ".odt"}
SHEETS = {".xls", ".xlsx", ".xlsm", ".ods"}
MAIL = {".msg", ".eml"}
CONVERT = OFFICE | MAIL
READABLE = {".pdf", ".jpg", ".jpeg", ".png"}
SMALL_PICTURE = 50_000                    # bytes: logos and signature pictures in an email are smaller than a scan
BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _soffice():
    return shutil.which("soffice") or shutil.which("libreoffice")


def office_to_pdf(src, out_dir, timeout=180):
    """src (an Office file) -> out_dir/<stem>.pdf. One page per sheet for spreadsheets, so totals stay with the lines."""
    exe = _soffice()
    if not exe:
        raise RuntimeError("LibreOffice is not installed on this box (sudo apt install --no-install-recommends libreoffice-calc libreoffice-writer)")
    src, out_dir = Path(src), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    flt = 'pdf:calc_pdf_Export:{"SinglePageSheets":{"type":"boolean","value":"true"}}' if src.suffix.lower() in SHEETS else "pdf"
    with tempfile.TemporaryDirectory(prefix="mps-lo-") as prof:
        r = subprocess.run([exe, "--headless", "--norestore", "--nolockcheck", f"-env:UserInstallation=file://{prof}",
                            "--convert-to", flt, "--outdir", str(out_dir), str(src)],
                           capture_output=True, text=True, timeout=timeout)
    pdf = out_dir / (src.stem + ".pdf")
    if not pdf.is_file() or pdf.stat().st_size < 200:
        raise RuntimeError(f"LibreOffice made no PDF from {src.name}: {(r.stderr or r.stdout).strip()[:200]}")
    return pdf


def _clean(name, fallback):
    name = BAD.sub("_", str(name or "").strip().strip(".")) or fallback
    return name[:150]


def _msg_attachments(path):
    """[(file name, bytes)] of an Outlook .msg, including those of emails attached inside it."""
    import olefile
    out = []
    with olefile.OleFileIO(str(path)) as ole:
        entries = ole.listdir(streams=True, storages=True)

        def text(parts):
            for suf, enc in (("001F", "utf-16-le"), ("001E", "cp1252")):
                p = parts[:-1] + [parts[-1] + suf]
                if ole.exists(p):
                    return ole.openstream(p).read().decode(enc, "replace").rstrip("\x00")
            return None

        def walk(prefix):
            atts = sorted({tuple(e[:len(prefix) + 1]) for e in entries
                           if len(e) > len(prefix) and e[:len(prefix)] == prefix and e[len(prefix)].startswith("__attach_version1.0_")})
            for a in atts:
                a = list(a)
                data = a + ["__substg1.0_37010102"]
                if ole.exists(data) and ole.get_type(data) == olefile.STGTY_STREAM:
                    name = text(a + ["__substg1.0_3707"]) or text(a + ["__substg1.0_3704"]) or text(a + ["__substg1.0_3001"])
                    out.append((name, ole.openstream(data).read()))
                elif ole.exists(a + ["__substg1.0_3701000D"]):
                    walk(a + ["__substg1.0_3701000D"])              # an email attached to the email
        walk([])
    return out


def _eml_attachments(path):
    out = []

    def walk(msg):
        for part in msg.walk():
            if part.get_content_type() == "message/rfc822":
                continue
            fn = part.get_filename()
            if fn and not part.is_multipart():
                data = part.get_payload(decode=True)
                if data:
                    out.append((fn, data))
    with open(path, "rb") as fh:
        walk(email.message_from_binary_file(fh, policy=email.policy.default))
    return out


def mail_attachments(path):
    """The attachments worth reading: [(clean name, bytes)]; and the names left out."""
    raw = _msg_attachments(path) if Path(path).suffix.lower() == ".msg" else _eml_attachments(path)
    keep, left = [], []
    for i, (name, data) in enumerate(raw, 1):
        name = _clean(name, f"attachment-{i}")
        ext = Path(name).suffix.lower()
        if not ext and data[:5] == b"%PDF-":
            name, ext = name + ".pdf", ".pdf"
        picture = ext in (".jpg", ".jpeg", ".png")
        if ext not in READABLE | OFFICE or (picture and (len(data) < SMALL_PICTURE or re.match(r"image\d+\.", name, re.I))):
            left.append(name)
            continue
        if ext == ".pdf" and data[:1024].find(b"%PDF-") < 0:
            left.append(name + " (not a PDF inside)")
            continue
        keep.append((name, data))
    return keep, left


def _unique(d, name):
    p = Path(d) / name
    n = 2
    while p.exists() or p.with_name(p.name + ".tmp").exists():
        p = Path(d) / f"{Path(name).stem}_{n}{Path(name).suffix}"
        n += 1
    return p


def _publish(src, dest_dir, name):
    """src -> dest_dir/name (unique), appearing whole: copied as .tmp (the worker ignores those), then renamed."""
    dst = _unique(dest_dir, name)
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    return dst


def convert(path, td):
    """path -> ([files ready to queue, in td], [names left out]). Raises RuntimeError with the reason when nothing can be read."""
    path, td = Path(path), Path(td)
    ext = path.suffix.lower()
    if ext in OFFICE:
        return [office_to_pdf(path, td / "pdf")], []
    if ext not in MAIL:
        raise RuntimeError(f"unsupported file type {ext}")
    keep, left = mail_attachments(path)
    if not keep:
        raise RuntimeError("email has no PDF, scan or Office attachment to read" + (f" (left out: {', '.join(left)[:200]})" if left else ""))
    out, errors = [], []
    (td / "att").mkdir(parents=True, exist_ok=True)
    for name, data in keep:
        p = _unique(td / "att", name)
        p.write_bytes(data)
        if p.suffix.lower() in OFFICE:
            try:
                p = office_to_pdf(p, td / "pdf")
            except Exception as e:
                errors.append(f"{name}: {e}")
                continue
        out.append(p)
    if errors:                                          # all or nothing: an email is never half-read
        raise RuntimeError("; ".join(errors)[:400])
    return out, left


def handle(path, folder, root, log=None):
    """Convert in/<folder>/<file>; queue the result in the same folder. Returns {"queued": [...], "kept": path}."""
    path, root = Path(path), Path(root)
    claim_dir = root / "work" / "intake" / uuid.uuid4().hex[:12]
    claim_dir.mkdir(parents=True)
    claimed = claim_dir / path.name
    try:
        os.rename(path, claimed)                        # atomic: the other worker gets FileNotFoundError
    except FileNotFoundError:
        shutil.rmtree(claim_dir, ignore_errors=True)
        return None
    try:
        files, left = convert(claimed, claim_dir)
        mail = claimed.suffix.lower() in MAIL
        month = datetime.now().strftime("%Y-%m")
        keep_dir = (root / "deleted" / folder) if mail else (root / "done" / folder / month / "converted")
        keep_dir.mkdir(parents=True, exist_ok=True)
        # 882: the note the collector wrote for the source (_meta/<name>.json: source folder ...) goes with each result
        meta_dir = path.parent / "_meta"
        src_meta = meta_dir / (path.name + ".json")
        base = {}
        if src_meta.is_file():
            try:
                base = json.loads(src_meta.read_text(encoding="utf-8-sig"))
            except Exception:
                base = {}
        queued = []
        for f in files:
            dst = _unique(path.parent, f.name)
            note = {**{k: v for k, v in base.items() if k != "original_name"}, "original_name": dst.name, "converted_from": path.name}
            meta_dir.mkdir(exist_ok=True)
            tmp = meta_dir / (dst.name + ".json.tmp")
            tmp.write_text(json.dumps(note, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, meta_dir / (dst.name + ".json"))
            queued.append(_publish(f, path.parent, dst.name))
        kept = _unique(keep_dir, path.name)
        shutil.move(str(claimed), str(kept))
        if src_meta.is_file():
            shutil.move(str(src_meta), str(_unique(keep_dir, kept.name + ".meta.json")))
        rec = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "type": folder, "source": path.name,
               "kind": "email" if mail else "office", "queued": [q.name for q in queued], "left_out": left,
               "source_kept": str(kept.relative_to(root))}
        (root / "reports").mkdir(exist_ok=True)
        with open(root / "reports" / "intake_convert.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if log:
            log.info("converted %s %s -> %s%s", folder, path.name, ", ".join(rec["queued"]),
                     f" (left out: {', '.join(left)})" if left else "")
        return rec
    except Exception:
        if claimed.exists() and not path.exists():
            os.rename(claimed, path)                    # back where it was: the worker files it under failed/
        raise
    finally:
        shutil.rmtree(claim_dir, ignore_errors=True)


if __name__ == "__main__":
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    with tempfile.TemporaryDirectory() as td:
        files, left = convert(src, td)
        out.mkdir(parents=True, exist_ok=True)
        for f in files:
            print("->", _publish(f, out, f.name).name)
        if left:
            print("left out:", ", ".join(left))
