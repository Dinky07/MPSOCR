"""co_reader rules on OCR output (no GPU): the 4665-CWC order of 30 Nov 2026. The stickers print on a roll and 33621E's
barcode landed above "MPS JOB NUMBER" on 33622E's sticker (only barcodes below the label count, Dino 2 Dec); its
total incl. was left blank."""
import csv
import shutil
import tempfile
import unittest
from pathlib import Path

import co_reader as co


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


PAGE = """FRED                                                     33622E
Invoice to: Covalent Water Company Proprietary Limited     Standard Purchase Order 4665, 0
Covalent Operations
Vat Reg No : 4020268674
                         PURCHASE ORDER NUMBER
                         4665-CWC
Type Standard Purchase Order
Order Date 29-NOV-2026
Supplier: MINING PRESSURE SYSTEM (PTY) LTD               {printed}
Line Description                                   Qty  Price
1 HIGH PRESSURE FLANGE STEP BORE - 540 OD
"""
PAGE2 = """Total excl VAT    16 062,00
VAT               2 409,30
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        cust = dict(IsRetired="False", DCLink="1", iDefTaxTypeID="1", On_Hold="False", CreatedDate="2020-01-01")
        write_csv(root / "sage_customers.csv", [
            dict(cust, Account="COV10D", Tax_Number="4020265874", Name="COVALENT WATER COMPANY (PTY) LTD"),
            dict(cust, Account="COV11D", Tax_Number="4020265874", Name="COVALENT WATER COMPANY (PTY) LTD", CreatedDate="2021-01-01"),
            dict(cust, Account="CAS10D", Tax_Number="", Name="CASH SALES"),
        ])
        write_csv(root / "sage_so_history.csv",
                  [dict(Account="COV10D", AutoIndex=str(i), ExtOrderNum=f"{4000 + i}-CWC") for i in range(1, 22)] +
                  [dict(Account="COV11D", AutoIndex=str(100 + i), ExtOrderNum=f"{4100 + i}-CWC") for i in range(1, 4)])
        write_csv(root / "jobs_sage.csv", [dict(JobNumber=f"{n}E", Company="MPS") for n in range(33590, 33650)])
        jf = dict(OrderValue="", FileHanded="FRED", CodOrAccount="", Division="")
        write_csv(root / "jobfile_orders.csv", [
            dict(jf, JobNumber="33620E", OrderNumber="1111-ABC", Customer="SOMEONE"),
            dict(jf, JobNumber="33621E", OrderNumber="CASH SALE", Customer="CASH SALES"),
            dict(jf, JobNumber="33622E", OrderNumber="4665-CWC", Customer="COVALENT WATER COMPANY"),
            dict(jf, JobNumber="33640E", OrderNumber="9999-XYZ", Customer="OTHER"),
        ])
        self.lk = co.Lookups(root)

    def tearDown(self):
        self.td.cleanup()

    def read(self, printed="", barcode="33621E", stickers=None):
        texts = [PAGE.format(printed=printed), PAGE2]
        if stickers is None:          # the real scan: 33621E above the label, the sticker's own barcode not read
            stickers = [{"labels": 1, "below": [], "above": ["33621E"], "printed": ["33622E"]}, {"labels": 0}]
        return co.analyse(texts, [[barcode], []], self.lk, name="DOC301126.pdf", stickers=stickers)


# zbarimg --xml (0.23.93) for a sticker with the previous label's 33621E above "MPS JOB NUMBER" and its own 33622E below
ZBAR_XML = """<barcodes xmlns='http://zbar.sourceforge.net/2008/barcode'><source href='bc-1.pgm'><index num='0'>
<symbol type='CODE-128' quality='52' orientation='UP'><polygon points='+1047,+640 +834,+641 +1047,+690 +834,+691'/><data><![CDATA[33622E]]></data></symbol>
<symbol type='CODE-128' quality='52' orientation='UP'><polygon points='+1047,+452 +834,+453 +1047,+502 +834,+503'/><data><![CDATA[33621E]]></data></symbol>
</index></source></barcodes>"""
WORDS = [(400.0, 258.4, 426.0, 269.5, "MPS"), (429.3, 258.4, 452.7, 269.5, "JOB"), (456.0, 258.4, 508.0, 269.5, "NUMBER"),
         (395.0, 275.0, 484.6, 299.0, "33622E"), (60.0, 130.0, 300.0, 142.0, "PURCHASE")]


class StickerLayout(unittest.TestCase):
    def test_zbar_xml_to_points(self):
        boxes = co.parse_zbar_xml(ZBAR_XML, 150)
        self.assertEqual([b[0] for b in boxes], ["33622E", "33621E"])
        self.assertAlmostEqual(boxes[1][2], 452 * 72 / 150)

    def test_barcode_above_label_ignored(self):
        st = co.sticker_layout(co.job_labels(WORDS), co.parse_zbar_xml(ZBAR_XML, 150), WORDS)
        self.assertEqual(st, {"labels": 1, "below": ["33622E"], "above": ["33621E"], "printed": ["33622E"]})

    def test_only_the_strip_read(self):
        boxes = [b for b in co.parse_zbar_xml(ZBAR_XML, 150) if b[0] == "33621E"]
        st = co.sticker_layout(co.job_labels(WORDS), boxes, WORDS)
        self.assertEqual((st["below"], st["above"], st["printed"]), ([], ["33621E"], ["33622E"]))

    def test_label_words_split_and_number_in_two(self):
        words = [(400.0, 258.4, 452.0, 269.5, "MPSJOB"), (456.0, 258.4, 508.0, 269.5, "NUMBER"),
                 (395.0, 275.0, 470.0, 299.0, "33622"), (472.0, 275.0, 484.6, 299.0, "E")]
        st = co.sticker_layout(co.job_labels(words), [], words)
        self.assertEqual((st["labels"], st["printed"]), (1, ["33622E"]))

    def test_no_label_on_the_page(self):
        st = co.sticker_layout([], co.parse_zbar_xml(ZBAR_XML, 150), WORDS[4:])
        self.assertEqual(st["labels"], 0)


class JobFromSticker(Base):
    def test_strip_above_ignored_printed_number_used(self):
        [o] = self.read()
        self.assertEqual(o["job"], "33622E")
        self.assertEqual(o["fields"]["job_number_from"], "printed")
        self.assertIn("barcode_above_label_ignored: 33621E", o["flags"])
        self.assertIn("job_from_printed_number", o["flags"])
        self.assertFalse(any(x.startswith("job_mismatch") for x in o["flags"]))
        self.assertEqual(o["fields"]["order_number_from"], "scan_confirmed_by_jobfile")
        self.assertEqual(o["hold"], "vat_unknown")      # OCR read 4020268674; the vision model reads the VAT next

    def test_own_barcode_below_wins(self):
        [o] = self.read(barcode="33621E", stickers=[{"labels": 1, "below": ["33622E"], "above": ["33621E"], "printed": []}, {}])
        self.assertEqual((o["job"], o["fields"]["job_number_from"]), ("33622E", "barcode"))
        self.assertNotIn("job_from_printed_number", o["flags"])

    def test_no_label_found_all_barcodes_count_as_before(self):
        [o] = self.read(stickers=[{"labels": 0}, {"labels": 0}])
        self.assertEqual(o["job"], "33621E")
        self.assertEqual(o["hold"], "job_mismatch")

    def test_old_cpu_note_without_stickers(self):
        texts = [PAGE.format(printed=""), PAGE2]
        [o] = co.analyse(texts, [["33621E"], []], self.lk, name="DOC301126.pdf")
        self.assertEqual(o["job"], "33621E")


@unittest.skipUnless(shutil.which("zbarimg") and shutil.which("pdftoppm") and shutil.which("pdftotext"), "zbar / poppler not installed")
class StickerPdf(unittest.TestCase):
    """The whole path on a generated PDF: page image -> zbarimg --xml, text layer -> label, the same coordinates."""
    def make(self, path, own):
        try:
            from reportlab.pdfgen import canvas
            from reportlab.graphics.barcode import code128
        except ImportError:
            self.skipTest("reportlab not installed")
        c = canvas.Canvas(str(path), pagesize=(595, 842))
        code128.Code128("33621E", barHeight=25, barWidth=1.2).drawOn(c, 380, 600)
        c.setFont("Helvetica", 12)
        c.drawString(400, 575, "MPS JOB NUMBER")
        c.setFont("Helvetica", 26)
        c.drawString(395, 545, "33622E")
        if own:
            code128.Code128("33622E", barHeight=25, barWidth=1.2).drawOn(c, 380, 510)
        c.save()

    def test_pdf(self):
        with tempfile.TemporaryDirectory() as td:
            for own, want in ((True, ["33622E"]), (False, [])):
                pdf = Path(td) / f"s{own}.pdf"
                self.make(pdf, own)
                with tempfile.TemporaryDirectory() as t2:
                    words = co.page_words(pdf, 1)
                    st = co.sticker_layout(co.job_labels(words), co.barcode_boxes(pdf, 1, 150, t2), words)
                self.assertEqual((st["below"], st["above"], st["printed"]), (want, ["33621E"], ["33622E"]))


class TotalIncl(Base):
    def test_incl_from_printed_vat(self):
        [o] = self.read()
        self.assertIn("totals_not_found", o["flags"])     # 18 471,30 not on the page (as on the real scan)
        ans = {"order_number": "4665-CWC", "customer_vat_number": "4020265874", "total_excl": None, "total_vat": None,
               "total_incl": None, "lines": [{"description": "4 x HIGH PRESSURE FLANGE STEP BORE", "quantity": 4,
                                              "unit_price": 4015.5, "line_total": 16062}]}
        co.apply_gpu(o, ans, self.lk, co.DEFAULTS)
        f = o["fields"]
        self.assertIsNone(o["hold"])
        self.assertIn("totals_from_lines", o["flags"])
        self.assertEqual((f["total_excl"], f["total_vat"], f["total_incl"]), (16062, 2409.3, 18471.3))
        self.assertEqual(f["vat_number"], "4020265874")
        self.assertEqual(f["customer_account"], "COV10D")


if __name__ == "__main__":
    unittest.main()
