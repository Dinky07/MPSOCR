#!/usr/bin/env python3
"""Rules applied to a test certificate after the reader (tc_reader.to_fields), before the sidecar is written.
30 Nov 2026 (Dino: "add rules and training to the test cert OCR pipeline"). No model call: the same page reading in,
fields with the reading's known slips put right, or flagged where they cannot be put right.

Every rule was drawn from certs Dino or Claude checked against the page (fields_read = what the reader said, fields =
what the checker kept) and is scored on all of them by `python3 tc_rules.py score` before it goes live (and again by
the weekly training). A value a rule changes keeps the value it had in "before_rules" on the line ({key: value}; not
<key>_read, which tc_copies and the old-site heat check already use for their own corrections); each line lists the
rules that touched it in "rules". Running apply() twice gives the same result (it starts from "before_rules").

  size      Size NB from printed sizes the reader leaves empty: an outside diameter ("73.000 OD X 9.530 WT X 9.144 L",
            "33.400(mm)"), a bare inch fraction ("2-1/2"), a bare inch figure on a pipe or fitting line ("18", "6" when
            the OD says inches), "250mm" on a SANS 1123 flange line. A reducer printed "150 X 50NB" is 150NB (size 2:
            50NB). HDPE flange sizes are OD in mm, not NB: no Size NB. A plate has no Size NB.
  length    Length m written in millimetres (6000, 12192) is divided by 1000; an empty length is taken from the size
            ("88.900 OD X 7.620 WT X 6.000 L", "711*9.53*12192").
  wall      A wall thickness printed with three decimals ("10.970") was cut to "10mm": taken from the size again.
            A plate's thickness from its size ("16*2400*12000").
  unit      pcs / PCE / PCS / PC / EA -> pcs; M / MTR / METER -> m; KG / KGS -> kg.
  total     A cert's total ("TOTAL: 636 PCS") copied into the lines' quantity: the quantity is emptied and flagged.
  standard  Family / Product (Ronin stock group; pipe: weld type) / Class / Description (Ronin stock syntax), Dino's
            decisions of 27 and 29 Nov 2026 - tc_standard.py.

    python3 tc_rules.py score [--root <pipeline data folder>]     # A/B on every checked cert; report in training/tc/reports
    python3 tc_rules.py backfill [--root ...] [--apply] [--synced] # apply to out/TestCerts (+ hold; + synced with --synced)
"""
import argparse, copy, glob, json, os, re, shutil, sys, time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tc_reader as TR          # noqa: E402  sizes, schedules
import tc_standard              # noqa: E402

VERSION = "tc_rules 1 (30 Nov 2026)"
_ITEM_KEYS = ("size_nb", "size2_nb", "length_m", "schedule", "unit", "qty")
_NBS = set(TR.NB_LIST)


def _txt(*vals):
    return " ".join(str(v) for v in vals if v not in (None, "")).upper().replace("”", '"').replace("''", '"')


def _f(v):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def _parts(s):
    """'88.900 OD X 7.620 WT X 6.000 L' -> [88.9, 7.62, 6.0]; '711*9.53*12192' -> [711, 9.53, 12192]; None if not that shape."""
    bits = re.split(r"\s*[X×*]\s*", str(s or "").upper())
    if len(bits) < 2:
        return None
    out = []
    for b in bits:
        m = re.fullmatch(r"\(?(\d{1,5}(?:[.,]\d{1,3})?)\)?\s*(?:\(?MM\)?|OD|O\.D\.|WT|W\.T\.|L|M|MTR|METRES?|METERS?)?\.?", b.strip())
        if not m:
            return None
        out.append(float(m.group(1).replace(",", ".")))
    return out


# ------------------------------------------------------------------------------------------------ size
def _base(it, k):
    """A line's value as it was before the rules."""
    b = it.get("before_rules") or {}
    return b[k] if k in b else it.get(k)


def _size(it, fam):
    """-> (size_nb, size2_nb, rule) for a line, from its values before the rules; rule None when nothing changes."""
    nb, nb2 = _base(it, "size_nb"), _base(it, "size2_nb")
    st = _txt(it.get("size_text"))
    words = _txt(it.get("product_read", it.get("product")), it.get("description_read", it.get("description")), it.get("size_text"))
    if fam == "Plate" and not re.search(r"O\s*/\s*D|\bOD\b|WALL|\bWT\b", st):
        return (None, None, "size: plate has no NB") if nb or nb2 else (nb, nb2, None)
    if "HDPE" in words:
        return (None, nb2, "size: HDPE size is OD mm, not NB") if nb else (nb, nb2, None)
    # reducer / reducing tee printed large end first: "150 X 50NB", "125X100NB", "DN150 X DN100"
    m = re.match(r"\s*(?:DN)?\s*(\d{2,4})\s*(?:NB)?\s*[X×*]\s*(?:DN)?\s*(\d{2,4})\s*(?:NB|MM)?\b", st)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a in _NBS and b in _NBS and a > b and nb == b and nb2 in (None, b, a):
            return a, b, "size: reducer large end first"
    if nb:
        return nb, nb2, None
    od = _f(it.get("od_mm"))
    if od and od >= 1000 and TR.nb_from_od(od / 1000):          # 73000 read for "73.000"
        od = od / 1000
    # an outside diameter in mm: '73.000 OD X ...', '33.400(mm)', '168.3*7.11*12000'
    m = re.match(r"\s*(\d{2,4}[.,]\d{1,3})\s*(?:\(?MM\)?)?\s*(?:O\.?D\.?)?\s*(?:[X×*]|$)", st)
    if m:
        n = TR.nb_from_od(float(m.group(1).replace(",", ".")))
        if n:
            return n, nb2, "size: from the outside diameter"
    # a bare inch fraction: '2-1/2', '1 1/2', '3/4'
    m = re.fullmatch(r"\s*(\d{1,2})\s*[- ]\s*(\d)\s*/\s*(\d)\s*", st) or re.fullmatch(r"\s*(\d)\s*/\s*(\d)\s*", st)
    if m:
        key = f"{m.group(1)} {m.group(2)}/{m.group(3)}" if len(m.groups()) == 3 else f"{m.group(1)}/{m.group(2)}"
        if key in TR.INCH_NB:
            return TR.INCH_NB[key], nb2, "size: inch fraction"
    # a bare figure: inches when the OD says so, or on a pipe / fitting line when it is not an NB at all ('18', '14')
    m = re.fullmatch(r"\s*(\d{1,2})\s*", st)
    if m and m.group(1) in TR.INCH_NB:
        n = int(m.group(1))
        if od and abs(od - n * 25.4) <= 1.5 or (od and TR.nb_from_od(od) == TR.INCH_NB[m.group(1)]):
            return TR.INCH_NB[m.group(1)], nb2, "size: inches (the OD agrees)"
        if fam in ("Pipe", "Fittings") and n not in _NBS:
            return TR.INCH_NB[m.group(1)], nb2, "size: bare inch figure"
    # '250mm' on a SANS 1123 / weld-on flange line
    if fam == "Flanges":
        m = re.search(r"(?<![\d.])(\d{2,4})\s*MM\b", st)
        if m and int(m.group(1)) in _NBS:
            return int(m.group(1)), nb2, "size: flange NB in mm"
    # the OD the reader put in od_mm
    if od and TR.nb_from_od(od):
        return TR.nb_from_od(od), nb2, "size: from the outside diameter"
    return nb, nb2, None


# ------------------------------------------------------------------------------------------------ length, wall, unit
def _length(it, fam):
    """Pipe lengths only (5-13 m: 5.8, 6, 6.1, 9.144, 11.8, 12, 12.192 ...); a plate keeps its dimensions as printed,
    and a figure that is not a pipe length in mm (a total in metres, a weight) is left alone."""
    ln = _base(it, "length_m")
    if fam == "Plate":
        return ln, None
    v = _f(ln)
    if v is not None and v > 100 and 5 <= v / 1000 <= 13:
        return round(v / 1000, 3), "length: mm to m"
    if v is None:
        p = _parts(it.get("size_text"))
        if p and len(p) >= 3 and TR.nb_from_od(p[0]):                # OD x WT x length
            x = p[-1]
            if 5000 <= x <= 13000:
                return round(x / 1000, 3), "length: from the size"
            if 5 <= x <= 13:
                return round(x, 3), "length: from the size"
    return ln, None


def _wall(it, fam):
    sch = _base(it, "schedule")
    p = _parts(it.get("size_text"))
    if not p:
        return sch, None
    if fam == "Plate":
        t = min(p)
        if 1 <= t <= 300 and not sch:
            return TR.norm_sch(f"{t:g}") or f"{t:g}mm", "wall: plate thickness from the size"
        return sch, None
    if len(p) >= 3 and 0.5 <= p[1] <= 80 and p[0] > p[1]:              # OD x WT x length
        wt = round(p[1], 2)
        have = _f(re.sub(r"(?i)mm$", "", str(sch or "")))
        if (sch is None or (have is not None and str(sch).lower().endswith("mm") and abs(have - wt) < 1 and have != wt)) \
                and TR.nb_from_od(p[0]):
            return TR.norm_sch(f"{wt:g}") or f"{wt:g}mm", "wall: from the size"
    return sch, None


_UNITS = {"PCS": "pcs", "PCE": "pcs", "PC": "pcs", "PCES": "pcs", "PIECES": "pcs", "PIECE": "pcs", "EA": "pcs", "NOS": "pcs",
          "NO": "pcs", "POS": "pcs", "M": "m", "MTR": "m", "MTRS": "m", "METER": "m", "METERS": "m", "METRES": "m",
          "KG": "kg", "KGS": "kg"}


def _unit(it):
    u = _base(it, "unit")
    k = re.sub(r"[^A-Z]", "", str(u or "").upper())
    if k in _UNITS and _UNITS[k] != u:
        return _UNITS[k], "unit"
    return u, None


# ------------------------------------------------------------------------------------------------ totals
_TOTAL = re.compile(r"\bTOTAL\b\W*(\d[\d,. ]*)", re.I)


def _totals(items):
    """Lines whose quantity is the cert's total ('TOTAL: 636 PCS' in the line's text, the same figure on several lines)."""
    bad = set()
    seen = {}
    for n, it in enumerate(items):
        m = _TOTAL.search(_txt(it.get("description_read", it.get("description")), it.get("product_read", it.get("product")),
                               it.get("size_text")))
        if m:
            tv = _f(re.sub(r"[ ,]", "", m.group(1)))
            q = _f(_base(it, "qty"))
            if tv and q == tv:
                seen.setdefault(tv, []).append(n)
    for tv, ns in seen.items():
        if len(ns) >= 2 or len(items) == 1:
            bad.update(ns)
    return bad


# ------------------------------------------------------------------------------------------------ apply
def apply(fields, flags=None):
    """Rewrite fields (a test-cert sidecar's fields) in place. Returns the list of changes made ('line 3: size: ...')."""
    items = [i for i in (fields.get("items") or []) if isinstance(i, dict)]
    changes = []
    fields.setdefault("grade_summary_read", fields.get("grade_summary"))    # the header's rating as read (tc_standard)
    totals = _totals(items)
    for n, it in enumerate(items):
        fam = it.get("family_read", it.get("family"))
        g = tc_standard.group(dict(it, product=it.get("product_read", it.get("product")),
                                   description=it.get("description_read", it.get("description")),
                                   **{"class": it.get("class_read", it.get("class")), "family": fam}), fields)
        fam2 = g["family"] or fam
        new, why = {}, []
        new["size_nb"], new["size2_nb"], r = _size(it, fam2)
        why += [r] if r else []
        new["length_m"], r = _length(it, fam2)
        why += [r] if r else []
        new["schedule"], r = _wall(it, fam2)
        why += [r] if r else []
        new["unit"], r = _unit(it)
        why += [r] if r else []
        new["qty"] = _base(it, "qty")
        if n in totals:
            new["qty"] = None
            why.append("total: the cert's total, not the line's quantity")
        before = {k: _base(it, k) for k in new}
        changed = {k: before[k] for k in new if new[k] != before[k]}
        it.update(new)
        if changed:
            it["before_rules"] = changed
        else:
            it.pop("before_rules", None)
        if "size_nb" in changed or "schedule" in changed:
            it["schedule_names"] = sorted(TR.sch_names_for(it["size_nb"], it["schedule"])) or None
        it["rules"] = why or None
        changes += [f"line {it.get('#')}: {w}" for w in why]
    tc_standard.apply(fields)       # family / product / class / description (decisions 29 Nov); its notes stay on the line

    # checks: a size the rules found is no longer "not a standard NB"; the totals are flagged
    chk = [c for c in (fields.get("checks") or []) if not _resolved(c, items)]
    for it in items:
        if "total: the cert's total, not the line's quantity" in (it.get("rules") or []):
            c = f"item {it.get('#')} quantity {(it.get('before_rules') or {}).get('qty')} is the cert's total: emptied"
            if c not in chk:
                chk.append(c)
    if flags is not None:
        old = {"check: " + c for c in (fields.get("checks") or [])}
        flags[:] = [x for x in flags if x not in old] + ["check: " + c for c in chk]
    fields["checks"] = chk
    fields["review"] = "; ".join(chk) or None
    _summaries(fields)
    fields["rules_version"] = VERSION
    return changes


def _resolved(check, items):
    m = re.match(r"item (\d+) size '.*' not a standard NB$", check)
    if not m:
        return False
    for it in items:
        if str(it.get("#")) == m.group(1):
            return bool(it.get("size_nb")) or "HDPE" in _txt(it.get("description"), it.get("product_read"), it.get("description_read"))
    return False


def _summaries(f):
    items = [i for i in (f.get("items") or []) if isinstance(i, dict)]
    f["item_count"] = len(items)
    f["items_text"] = "\n".join(
        " ".join(str(x) for x in [i.get("qty") if i.get("qty") is not None else "", i.get("unit") or "",
                                  "x" if i.get("qty") is not None else "",
                                  i.get("description") or (f"{i['size_nb']}NB" if i.get("size_nb") else (i.get("size_text") or "")),
                                  f"heat {i['heat_no']}" if i.get("heat_no") else ""] if x != "")
        for i in items) or f.get("items_text")
    grades = list(dict.fromkeys(x for x in [f.get("standard"), f.get("grade")] if x))
    classes = list(dict.fromkeys(i.get("class") for i in items if i.get("class")))
    f["grade_summary"] = " ".join(grades + classes)[:255] or None


def undo(fields):
    """The fields as the reader gave them, before apply() (the dashboard keeps fields_read from after the rules)."""
    for it in [i for i in (fields.get("items") or []) if isinstance(i, dict)]:
        it.update(it.pop("before_rules", None) or {})
        for k in ("product", "description", "class", "family"):
            if k + "_read" in it:
                it[k] = it.pop(k + "_read")
        for k in ("rules", "ronin_group", "standard_note"):
            it.pop(k, None)
    for k in ("family", "grade_summary"):
        if k + "_read" in fields:
            fields[k] = fields.pop(k + "_read")
    fields.pop("rules_version", None)
    return fields


# ------------------------------------------------------------------------------------------------ score (A/B on checked certs)
def _compare(read, ver):
    """tc_training.compare's item metrics, plus the cert family."""
    num = lambda v: None if v in (None, "") else round(float(v), 3)
    hk = lambda s: re.sub(r"[^A-Z0-9]", "", str(s or "").upper())
    res = {}
    ri = [i for i in (read.get("items") or []) if isinstance(i, dict)]
    vi = [i for i in (ver.get("items") or []) if isinstance(i, dict)]
    if ri or vi:
        n = max(len(vi), 1)
        res["lines_count"] = (int(len(ri) == len(vi)), 1)
        for k, key in (("line_size_nb", "size_nb"), ("line_qty", "qty"), ("line_length", "length_m")):
            res[k] = (sum(1 for x, y in zip(ri, vi) if num(x.get(key)) == num(y.get(key))), n)
        res["line_heat"] = (sum(1 for x, y in zip(ri, vi) if hk(x.get("heat_no_read") or x.get("heat_no")) == hk(y.get("heat_no"))), n)
    a, b = read.get("family"), ver.get("family")
    if a or b:
        res["family"] = (int(a == b), 1)
    return res


def _tot(pairs):
    t = {}
    for r, v in pairs:
        for k, (x, c) in _compare(r, v).items():
            s = t.setdefault(k, [0, 0])
            s[0] += x
            s[1] += c
    return {k: {"right": r, "counted": c, "acc": round(r / c, 4) if c else None} for k, (r, c) in t.items()}


def score(root, log=print):
    """Checked certs with the reader's own reading (fields_read): reading vs reading + rules, both against what the
    checker kept. Checked certs without fields_read (kept as read, or read by eye): the rules must not change their
    sizes, quantities or lengths - every change there is counted as a break."""
    edited, kept, breaks = [], [], []
    for pat in ("out/TestCerts/*.json", "out/TestCerts/hold/*.json", "synced/TestCerts/*/*.json"):
        for p in glob.glob(os.path.join(root, pat)):
            try:
                sc = json.load(open(p, encoding="utf-8-sig"))
            except Exception:
                continue
            f = sc.get("fields") or {}
            if sc.get("doc_type") != "test_cert" or not f.get("checked"):
                continue
            ver = f
            if sc.get("fields_read"):
                r0 = undo(copy.deepcopy(sc["fields_read"]))
                r1 = copy.deepcopy(r0)
                apply(r1)
                edited.append((r0, r1, ver, sc.get("file")))
            else:
                r0 = undo(copy.deepcopy(f))                             # what the checker kept, rules taken off
                r1 = copy.deepcopy(r0)
                apply(r1)
                kept.append((r0, r1, sc.get("file")))
                for a, b in zip(f.get("items") or [], r1.get("items") or []):    # rules vs what the checker kept
                    for k in ("size_nb", "qty", "length_m"):
                        if a.get(k) != b.get(k):
                            breaks.append((sc.get("file"), a.get("#"), k, a.get(k), b.get(k), a.get("size_text"), b.get("rules")))
    before = _tot([(r0, v) for r0, r1, v, _ in edited])
    after = _tot([(r1, v) for r0, r1, v, _ in edited])
    # a field worse by more than a point, or more than 1 % of the kept certs' lines changed, fails the rules. (Checkers
    # sometimes kept a length in mm or a reducer's small end as its size: a few such "breaks" are the label, not the rule.)
    worse = [k for k in before if (after.get(k) or {}).get("acc") is not None and before[k]["acc"] is not None
             and after[k]["acc"] < before[k]["acc"] - 0.01]
    kept_lines = sum(len(r1.get("items") or []) for _, r1, _ in kept)
    rate = len(breaks) / kept_lines if kept_lines else 0.0
    rep = {"kind": "tc-rules-postread", "version": VERSION, "at": datetime.now().isoformat(timespec="seconds"),
           "edited_checked": len(edited), "kept_checked": len(kept), "kept_lines": kept_lines, "before": before, "after": after,
           "worse_fields": worse, "breaks_on_kept": len(breaks), "break_rate": round(rate, 4), "breaks": breaks[:200],
           "verdict": "PASS" if not worse and rate <= 0.01 else "FAIL"}
    log(f"{len(edited)} checked certs with the reader's reading, {len(kept)} kept as read / read by eye")
    for k in sorted(before):
        log(f"  {k:13s} {before[k]['acc']}  ->  {(after.get(k) or {}).get('acc')}")
    log(f"  kept certs: {len(breaks)} of {kept_lines} lines' size / qty / length changed ({rate:.2%})  ->  {rep['verdict']}")
    return rep


# ------------------------------------------------------------------------------------------------ backfill
def backfill(root, do_apply=False, synced=False, log=print):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    pats = ["out/TestCerts/*.json", "out/TestCerts/hold/*.json"] + (["synced/TestCerts/*/*.json"] if synced else [])
    n_docs = n_lines = 0
    for pat in pats:
        for p in sorted(glob.glob(os.path.join(root, pat))):
            try:
                sc = json.load(open(p, encoding="utf-8-sig"))
            except Exception as e:
                log(f"  not read: {p} ({e})")
                continue
            f = sc.get("fields") or {}
            if sc.get("doc_type") != "test_cert" or not f.get("items"):
                continue
            before = json.dumps(f, sort_keys=True)
            fl = list(sc.get("flags") or [])
            ch = apply(f, fl)
            if json.dumps(f, sort_keys=True) == before:
                continue
            n_docs += 1
            n_lines += len(ch)
            if do_apply:
                rel = os.path.relpath(p, root)
                bak = os.path.join(root, "work", "tcrules", "backup-" + stamp, rel)
                os.makedirs(os.path.dirname(bak), exist_ok=True)
                shutil.copy2(p, bak)
                sc["flags"] = fl
                sc["needs_review"] = bool(f.get("review")) or bool(sc.get("needs_review") and f.get("review"))
                with open(p + ".tmp", "w", encoding="utf-8") as fh:
                    json.dump(sc, fh, ensure_ascii=False, indent=1)
                os.replace(p + ".tmp", p)
    log(f"{n_docs} certs, {n_lines} line changes {'written (backups in work/tcrules/backup-' + stamp + ')' if do_apply else '(dry run)'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["score", "backfill"])
    ap.add_argument("--root", default="/srv/ocr/scans/pipeline")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--synced", action="store_true")
    ap.add_argument("--report", default=None)
    a = ap.parse_args()
    if a.command == "score":
        rep = score(a.root)
        out = a.report or os.path.join(a.root, "training", "tc", "reports", f"tc-rules-postread-{time.strftime('%Y%m%d-%H%M')}.json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        json.dump(rep, open(out, "w"), indent=1, default=str)
        print("report:", out)
        sys.exit(0 if rep["verdict"] == "PASS" else 1)
    backfill(a.root, a.apply, a.synced)


if __name__ == "__main__":
    main()
