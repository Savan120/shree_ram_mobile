from io import BytesIO
from unittest import TestCase

from openpyxl import load_workbook

from shree_ram_mobile.services.report_workbook import HEADERS, inspect_report, write_report


class TestReportWorkbook(TestCase):
    def test_export_preserves_text_and_validates_count(self):
        workbook = BytesIO()
        row = dict(zip(HEADERS, ("move-1", "012345678901234", "IN", "=1+1",
                                 "2026-12-24", 124.25, 124.25, "Purchase Invoice", "PI-1", 0), strict=True))
        write_report(workbook, [row], {"business": "Demo"})
        workbook.seek(0)
        book = load_workbook(workbook)
        self.assertEqual(book["IMEI History"]["B2"].value, "012345678901234")
        self.assertEqual(book["IMEI History"]["D2"].data_type, "s")
        self.assertEqual(book["IMEI History"]["F2"].value, 124.25)
        self.assertEqual(inspect_report(workbook, "Demo"), {"rows": 1, "restore_supported": False})
        with self.assertRaisesRegex(ValueError, "business"):
            inspect_report(workbook, "Other")

        book["IMEI History"]["D2"] = "=1+1"
        modified = BytesIO()
        book.save(modified)
        with self.assertRaisesRegex(ValueError, "formula"):
            inspect_report(modified, "Demo")
