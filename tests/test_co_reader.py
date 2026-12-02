"""co_reader rules on OCR output only (no OCR, no GPU): the 4665-CWC order of 30 Nov 2026, whose sticker's own barcode
was cut off so only the previous label's strip (33621E) was read, and whose total incl. was left blank."""
import csv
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

    def read(self, printed="", barcode="33621E"):
        texts = [PAGE.format(printed=printed), PAGE2]
        return co.analyse(texts, [[barcode], []], self.lk, name="DOC301126.pdf")


class JobFromStrip(Base):
    def test_printed_number_beats_previous_labels_strip(self):
        [o] = self.read(printed="MPS JOB NUMBER\n33622E")
        self.assertEqual(o["job"], "33622E")
        self.assertEqual(o["fields"]["job_number_from"], "printed")
        self.assertEqual(o["hold"], "vat_unknown")      # OCR read 4020268674; the vision model reads the VAT next
        self.assertTrue(any(x.startswith("stray_job_barcode: 33621E") for x in o["flags"]))
        self.assertEqual(o["fields"]["order_number_from"], "scan_confirmed_by_jobfile")

    def test_job_file_order_on_the_next_job(self):
        [o] = self.read()          # the printed number not read by OCR
        self.assertEqual(o["job"], "33622E")
        self.assertEqual(o["fields"]["job_number"], "33622E")
        self.assertEqual(o["fields"]["job_number_from"], "barcode_next+jobfile")
        self.assertEqual(o["hold"], "vat_unknown")      # OCR read 4020268674; the vision model reads the VAT next
        self.assertFalse(any(x.startswith("job_mismatch") for x in o["flags"]))
        self.assertEqual(o["fields"]["order_number_from"], "scan_confirmed_by_jobfile")
        o["lines_ok"] = True
        co.finish(o, self.lk)
        self.assertEqual(o["fields"]["file_customer"], "COVALENT WATER COMPANY")

    def test_order_on_a_job_further_away_still_held(self):
        [o] = self.read(barcode="33620E")      # Job File has 4665-CWC on 33622E: two away, not the next label
        self.assertEqual(o["job"], "33620E")
        self.assertEqual(o["hold"], "job_mismatch")

    def test_printed_number_not_next_is_ignored(self):
        [o] = self.read(printed="MPS JOB NUMBER\n33640E")
        self.assertEqual(o["fields"]["job_number_from"], "barcode_next+jobfile")
        self.assertEqual(o["job"], "33622E")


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
