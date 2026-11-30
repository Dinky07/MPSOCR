"""Standard Family / Product / Class / Description for test cert items.
Staged 29 Nov 2026 (Dino's decisions of 27 and 29 Nov), NOT installed. Project doc
"Test certificates - standard product, class, description - decisions (2026-11-29)".

  Family      Pipe, Fittings, Flanges, Plate, Other - worked out from the product, so a flange cannot sit under Pipe.
  Product     flanges and fittings: Ronin's stock group (description, code in ronin_group); pipe: the weld type.
  Class       flange rating in Ronin's stock spelling: 1000/3, TABLE D, ASA 150#, BS4504 16/3; forged fittings 3000#.
  Description built in Ronin's stock syntax: 400NB X 1000/3 X F/F S/O FLANGE. The printed text is kept in *_read.

apply(fields) rewrites fields['items'] in place and is safe to run again (it always starts from the *_read values).
Nothing is guessed beyond two rules Dino confirmed: a flange with no face stated is flat face; an elbow with no radius
stated is 1.5D. A bend with no radius, a flange with no type and a pipe with no weld type keep an empty Product."""
import re

RONIN = {  # code: (family, product label = Ronin's group description without its sequence letter, description tail)
 'SOFF': ('Flanges', 'SLIP ON FLAT FACE', 'F/F S/O FLANGE'), 'RFSO': ('Flanges', 'SLIP ON RAISED FACE', 'R/F S/O FLANGE'),
 'BL': ('Flanges', 'BLANK FLANGES', 'F/F BLANK FLANGE'), 'BLRF': ('Flanges', 'BLANK FLANGE R/F', 'R/F BLANK FLANGE'),
 'ST': ('Flanges', 'STEPBORE', 'F/F STEPBORE FLANGE'), 'RFST': ('Flanges', 'STEPBORE RAISED FACE', 'R/F STEPBORE FLANGE'),
 'WN': ('Flanges', 'WELDNECK', 'F/F W/N FLANGE'), 'RFWN': ('Flanges', 'WELDNECK RAISED FACE', 'R/F W/N FLANGE'),
 'BAFLG': ('Flanges', 'BACKING FLANGE', 'BACKING FLANGE'), 'SCRD': ('Flanges', 'SCREWED FLANGES', 'SCREWED FLANGE'),
 'SW': ('Flanges', 'SOCKET WELD FLANGES', 'S/W FLANGE'),
 '9015D': ('Fittings', '90° 1.5D ELBOWS', 'LR ELBOW'), '4515D': ('Fittings', '45° 1.5D ELBOWS', 'LR ELBOW'),
 '903D': ('Fittings', '90° 3D PULLED BENDS', '3D BEND'), '453D': ('Fittings', '45° 3D BENDS', '3D BEND'),
 '905D': ('Fittings', '90° 5D PULLED BENDS', '5D BEND'), '455D': ('Fittings', '45° 5D PULLED BENDS', '5D BEND'),
 '902D': ('Fittings', '90° 2D PULLED BENDS', '2D BEND'), '452D': ('Fittings', '45° 2D PULLED BENDS', '2D BEND'),
 '901D': ('Fittings', '90° 1D SHORT RADIUS ELBOWS', 'SR ELBOW'), '451D': ('Fittings', '45° 1D SHORT RADIUS ELBOWS', 'SR ELBOW'),
 'CONR': ('Fittings', 'CONCENTRIC REDUCERS', 'CON REDUCER'), 'ECCR': ('Fittings', 'ECCENTRIC REDUCERS', 'ECC REDUCER'),
 'TEE': ('Fittings', 'EQUAL TEES', 'TEE'), 'RTEE': ('Fittings', 'REDUCING TEES', 'REDUCING TEE'),
 'CLAMP': ('Fittings', 'CLAMPS', 'CLAMP'), 'STUBS': ('Fittings', 'STUBS AND RINGS', 'STUB END'),
 'COUP': ('Fittings', 'COUPLINGS AND NIPPLES', 'COUPLING'), 'ENDC': ('Fittings', 'END CAPS AND PLUGS', 'END CAP'),
 'THRE': ('Fittings', 'THREADED FITTINGS', 'THREADED FITTING'), 'FABR': ('Fittings', 'FABRICATED FITTINGS', 'FABRICATED FITTING'),
 'BELL': ('Fittings', 'BELLOWS & EXPANSION JOINTS', 'BELLOWS'), 'FAST': ('Other', 'FASTENERS - BOLTS, NUTS & WASHERS', 'FASTENER'),
 'OTHER': ('Other', 'OTHER', None)}          # 930D in Ronin stock is a duplicate of 903D and is not used (Dino, 29 Nov)


def _blob(i):
    return ' '.join(str(i.get(k) or '') for k in ('product', 'description', 'size_text', 'class', 'ends')).upper()


_SANS = r'\b(?:600|1000|1600|2500|4000|6400)\s?/\s?[3468]\b'
_STRONG_FLANGE = re.compile(r'1123|\bWOFF?\b|\bPLFF\b|\bSOFF\b|\bFFWD\b|\bBLFF\b|\bTABLE\s?[DEFH]\b|\bBS\s?10\b|' + _SANS)
_BLANK = re.compile(r'\bBLANK\b|\bBLIND\b|\bBL\s?[FR]F\b|\bBLD\b')
_KINDS = [(n, re.compile(p)) for n, p in [
    ('STUB', r'\bSTUB\s?ENDS?\b'),
    ('RTEE', r'\bRED(UC\w*)?\.?\s*TEE\b|\bTEE\s*RED\w*|\bRTEE\b|OUTLET REDUCING|\bT WPB\b.*\d\s?X\s?\d'),
    ('TEE', r'\bTEES?\b|\bT WPB\b|EQUAL'),
    ('ECC', r'\bECC\w*|\bRE WPB\b'),
    ('CON', r'\bCONC?\w*\.?\s*RED\w*|\bCON\b|\bRC WPB\b|\bREDUCERS?\b|\bCONCENTRIC\b'),
    ('BEND', r'\bBENDS?\b|\b[235]D\b'),
    ('ELBOW', r'\bELBOWS?\b|\bELL?B?\b|\bELBLR\b|\b(90|45)\s?(°|DEG)'),
    ('CAP', r'\b(END )?CAPS?\b|\bPLUG\b'),
    ('COUP', r'\bCPLG\b|COUPLING|\bSOCKET\b|\bNIPPLE\b'),
    ('THRE', r'\bUNION\b|\bBUSH\b|\bSOCKERS?\b'),
    ('FLANGE', r'FLANGE|\bFLG\b|\bFLP\b|\b(SO|S/O|WO|W/O|WN|PL)\s?[FR]F\b|\bBS\s?4504\b|\bASA\b|\bWNR[FG]\b|\bSORF\b|\bT\d{3,4}\b'),
    ('PLATE', r'\bPLATE\b|\bSHEET\b|\bCOIL\b'),
    ('PIPE', r'\bPIPES?\b|\bTUB(E|ES|ING)\b|SEAMLESS|\bSMLS\b|\bERW\b|\bLSAW\b|\bSSAW\b')]]


def kind(i):
    b = _blob(i)
    fam = i.get('family')
    if re.search(r'\bCLAMPS?\b', b): return 'CLAMP'
    if re.search(r'BELLOWS|EXPANSION JOINT', b): return 'BELL'
    if re.search(r'\bBOLTS?\b|\bNUTS?\b|\bSTUDS?\b|\bWASHERS?\b', b): return 'FAST'
    fitting_word = re.search(r'ELBOW|\bTEE\b|REDUCER|\bBEND\b|\bCAP\b|STUB', b)
    if _STRONG_FLANGE.search(b) and not fitting_word: return 'FLANGE'
    if _BLANK.search(b) and not fitting_word: return 'FLANGE'
    for name, rx in _KINDS:
        if rx.search(b):
            if name == 'PIPE' and fam in ('Fittings', 'Flanges'): continue
            if name == 'FLANGE' and fam == 'Fittings' and 'FLANGE' not in b: continue
            return name
    return {'Pipe': 'PIPE', 'Flanges': 'FLANGE', 'Plate': 'PLATE'}.get(fam)


_RATINGS = [(f, re.compile(p)) for f, p in [
    (lambda g: '%s/%s' % (g[0], g[1]), r'\b(600|1000|1600|2500|4000|6400)\s?/\s?([3468])\b'),
    (lambda g: '%s/3' % g[0], r'\bT\s?(600|1000|1600|2500|4000)\b(?!\s?/)'),
    (lambda g: 'BS4504 %s/%s' % (g[0], g[1]), r'\b(6|10|16|25|40)\s?/\s?([348])\b'),
    (lambda g: 'BS4504 %s/3' % g[0], r'\bT\s?(6|10|16|25|40)\b(?!\s?/)|\bPN\s?(6|10|16|25|40)\b'),
    (lambda g: 'TABLE %s' % g[0], r'\bTABLE\s?([DEFH])\b|\bT[/-]([DEFH])\b|\bBS\s?10\s?([DEFH])\b|\bT([DE])\b'),
    (lambda g: 'ASA %s#' % g[0], r'\b(?:ASA|ANSI|CLASS|CL\.?)\s?(150|300|600|900|1500|2500)\b|\b(150|300|600|900|1500|2500)\s?(?:LBS?|#)|^(150|300|600|900|1500)\s(?:WN|SO|BL|WA)'),
    (lambda g: '%s#' % g[0], r'\b(2000|3000|6000|9000)\s?#')]]


def rating(i, doc, k):
    """-> (class, where from). Flanges and forged / threaded fittings only; pipe and butt-weld fittings use Schedule."""
    if k not in ('FLANGE', 'COUP', 'CAP', 'THRE', 'STUB'): return None, None
    doc = doc or {}
    head = doc['grade_summary_read'] if 'grade_summary_read' in doc else doc.get('grade_summary')   # as read, not as rebuilt
    for src, text in (('line', _blob(i)), ('header', str(head or '').upper())):
        hits = []
        for f, rx in _RATINGS:
            for m in rx.finditer(text):
                g = [x for x in m.groups() if x]
                if g: hits.append(f(g))
        hits = list(dict.fromkeys(hits))
        if len(hits) == 1: return hits[0], src
        if len(hits) > 1 and src == 'line':
            sans = [h for h in hits if re.fullmatch(r'\d{3,4}/\d', h)]
            return (sans[0], 'line') if len(sans) == 1 else (None, 'several: ' + ', '.join(hits))
    return None, None


def group(i, doc=None):
    """-> dict(family, ronin_group, product, class, class_from, note)."""
    b = _blob(i)
    k = kind(i)
    cls, src = rating(i, doc, k)

    def out(fam, code, prod=None, note=None):
        return {'family': fam, 'ronin_group': code, 'product': prod or (RONIN[code][1] if code else None),
                'class': cls, 'class_from': src, 'note': note}

    if k in ('CLAMP', 'BELL'): return out('Fittings', k)
    if k == 'FAST': return out('Other', 'FAST')
    if k == 'PLATE': return out('Plate', None, 'Plate')
    if k == 'PIPE':
        return out('Pipe', None, 'Seamless' if re.search(r'SEAMLESS|\bSMLS\b|\bSM\.?S\b', b) else 'ERW' if re.search(r'\bERW\b|\bHFW\b|\bHFI\b', b)
                   else 'LSAW' if re.search(r'\bLSAW\b|\bSAWL\b', b) else 'SSAW' if re.search(r'\bSSAW\b|SPIRAL|\bSAWH\b', b)
                   else 'Welded' if re.search(r'WELD', b) else None)
    if k == 'FLANGE':
        m = re.fullmatch(r'(?:BS4504 )?\d+/(\d)', cls or '')
        digit = m.group(1) if m else None                              # SANS 1123 / BS 4504 type digit after the slash
        rf = bool(re.search(r'\bR/?F\b|RAISED|\b(SO|WN|BL|PL)RF\b', b))
        ff = bool(re.search(r'\bF/?F\b|FLAT FACE|\b(SO|WO|PL|BL)FF\b|\bFFWD\b|\bWOFF\b', b))
        wn = re.search(r'\bW/?N\b|WELD\s?NECK|\bWNR[FG]\b', b)
        so = re.search(r'\bS/?O\b|SLIP|\bSO[FR]F\b|\bW/?O\b|\bWOFF?\b|WELD.?ON|\bFFWD\b|WELDABLE|\bPL[FR]F\b|\bPLATE\b', b)
        if _BLANK.search(b) or digit == '8': c = 'BLRF' if rf else 'BL'
        elif re.search(r'STEP\s?BORE|\bS/B\b', b): c = 'RFST' if rf else 'ST'
        elif re.search(r'BACKING|\bLOOSE\b|LAP\s?JOINT', b) or digit == '6': c = 'BAFLG'
        elif wn: c = 'RFWN' if rf else 'WN'
        elif re.search(r'SCREWED|\bNPT\b|\bBSP\b|THREAD', b) or digit == '4': c = 'SCRD'
        elif re.search(r'\bS/W\b|SOCKET\s?WELD', b): c = 'SW'
        elif so or digit == '3': c = 'RFSO' if rf else 'SOFF'
        else: return out('Flanges', None, note='flange type not stated')
        return out('Flanges', c, note='face not stated: taken as flat' if c in ('SOFF', 'BL', 'ST', 'WN') and not ff else None)
    if k is None: return out(i.get('family') or 'Other', None, note='product not recognised')
    thr = re.search(r'\bNPT\b|\bBSPT?\b|SCREWED|THREAD', b)
    a45 = bool(re.search(r'\b45\b|45\s?(°|DEG|D\b)', b))
    if k == 'BEND':
        m = re.search(r'\b(1\.5|[1235])\s?D\b|R\s?=\s?(1\.5|[1235])', b)
        r = (m.group(1) or m.group(2)) if m else None
        c = {'1.5': ('9015D', '4515D'), '1': ('901D', '451D'), '2': ('902D', '452D'), '3': ('903D', '453D'), '5': ('905D', '455D')}.get(r)
        if not c: return out('Fittings', None, note='bend radius not stated')
        return out('Fittings', c[1] if a45 else c[0])
    if k == 'ELBOW':
        if thr: return out('Fittings', 'THRE')
        if re.search(r'\bSR\b|\bS/R\b|SHORT', b): return out('Fittings', '451D' if a45 else '901D')
        return out('Fittings', '4515D' if a45 else '9015D',
                   note=None if re.search(r'\bLR\b|\bL/R\b|LONG|1\.5\s?D', b) else 'radius not stated: taken as 1.5D')
    if k in ('TEE', 'RTEE') and thr: return out('Fittings', 'THRE')
    return out('Fittings', {'TEE': 'TEE', 'RTEE': 'RTEE', 'CON': 'CONR', 'ECC': 'ECCR', 'STUB': 'STUBS', 'COUP': 'COUP',
                            'CAP': 'ENDC', 'THRE': 'THRE'}[k])


def description(i, g):
    """Ronin stock syntax, or None when the size (Size NB) or, for a flange, the rating is not known."""
    nb, nb2 = i.get('size_nb'), i.get('size2_nb')
    if not nb: return None
    if nb2 and nb2 > nb: nb, nb2 = nb2, nb                       # reducers and reducing tees: large end first
    parts = ['%gNB' % nb] + (['%gNB' % nb2] if nb2 else [])
    code, fam = g['ronin_group'], g['family']
    sch = re.sub(r'\s', '', str(i.get('schedule') or '').upper()) or None
    if fam == 'Flanges':
        if not code or not g['class']: return None
        return ' X '.join(parts + [g['class'], RONIN[code][2]])
    if fam == 'Pipe':
        tail = ' '.join(x for x in (str(i.get('standard') or '').upper(), str(i.get('grade') or '').upper(),
                                    (g['product'] or '').upper(), 'PIPE') if x)
        return ' X '.join(parts + ([sch] if sch else []) + [tail])
    if not code or not RONIN[code][2]: return None
    m = re.match(r'(90|45)°', RONIN[code][1])
    return ' X '.join(parts + ([m.group(1) + '°'] if m else []) + ([sch] if sch else [])
                      + ([g['class']] if g['class'] else []) + [RONIN[code][2]])


def apply(fields):
    """Rewrite fields['items'] (and fields['family']) to the standard. Returns the number of lines changed."""
    changed = 0
    for it in fields.get('items') or []:
        for k in ('product', 'description', 'class', 'family'):
            it.setdefault(k + '_read', it.get(k))
        src = dict(it)
        src.update({'product': it['product_read'], 'description': it['description_read'], 'class': it['class_read'],
                    'family': it['family_read']})
        g = group(src, fields)
        new = {'family': g['family'], 'ronin_group': g['ronin_group'], 'product': g['product'], 'class': g['class'],
               'description': description(src, g), 'standard_note': g['note']}
        if any(it.get(k) != v for k, v in new.items()): changed += 1
        it.update(new)
    fams = list(dict.fromkeys(it['family'] for it in fields.get('items') or [] if it.get('family')))
    if fams:
        fields.setdefault('family_read', fields.get('family'))
        fields['family'] = fams[0] if len(fams) == 1 else 'Mixed'
    return changed
