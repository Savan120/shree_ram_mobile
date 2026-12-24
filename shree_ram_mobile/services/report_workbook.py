"""Versioned, report-only workbook format for SRM device movements."""

from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

SCHEMA = "srm-movement-report/1"
HEADERS = ("name", "imei", "movement", "item", "moved_on", "amount", "cost", "voucher_type", "voucher_no", "cancelled")
MAX_ROWS = 200_000
MAX_FILE = 32 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024


def write_report(target, rows, metadata):
    book = Workbook(write_only=True)
    cover = book.create_sheet("Backup Metadata")
    _configure(cover, ("Key", "Value"))
    _append(cover, ("schema", SCHEMA))
    _append(cover, ("scope", "report-only"))
    for key, value in metadata.items():
        _append(cover, (key, value))

    history = book.create_sheet("IMEI History")
    _configure(history, HEADERS)
    count = 0
    for row in rows:
        count += 1
        if count > MAX_ROWS:
            raise ValueError("The report exceeds the row limit.")
        _append(history, tuple(row[field] for field in HEADERS))
    history.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{count + 1}"
    _append(cover, ("record_count", count))
    book.save(target)


def inspect_report(source, business):
    """Check the report structure and count rows without writing business records."""
    source.seek(0, 2)
    if source.tell() > MAX_FILE:
        raise ValueError("The workbook exceeds the file size limit.")
    source.seek(0)
    with ZipFile(source) as archive:
        entries = archive.infolist()
        if len(entries) > 128 or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
            raise ValueError("The workbook exceeds package limits.")
        names = [entry.filename for entry in entries]
        if len(set(names)) != len(names) or any(
            name.startswith(("xl/externalLinks/", "xl/embeddings/"))
            or "vbaproject" in name.lower() for name in names
        ):
            raise ValueError("The workbook contains unsupported package entries.")
    source.seek(0)
    book = load_workbook(source, read_only=True, keep_links=False, data_only=False)
    try:
        if book.sheetnames != ["Backup Metadata", "IMEI History"]:
            raise ValueError("The workbook has unexpected worksheets.")
        meta_rows = _checked_rows(book["Backup Metadata"], 2, 32)
        if next(meta_rows, None) != ("Key", "Value"):
            raise ValueError("The workbook has invalid metadata headers.")
        metadata = {}
        for key, value in meta_rows:
            if not isinstance(key, str) or key in metadata:
                raise ValueError("The workbook has invalid metadata keys.")
            metadata[key] = value
        if (
            metadata.get("schema") != SCHEMA
            or metadata.get("scope") != "report-only"
            or metadata.get("business") != business
        ):
            raise ValueError("The workbook schema, scope or business does not match.")
        history = _checked_rows(book["IMEI History"], len(HEADERS), MAX_ROWS + 1)
        if next(history, None) != HEADERS:
            raise ValueError("The history worksheet has invalid headers.")
        count = sum(1 for _ in history)
        if count != metadata.get("record_count"):
            raise ValueError("The history row count does not match the metadata.")
        return {"rows": count, "restore_supported": False}
    finally:
        book.close()


def _checked_rows(sheet, width, limit):
    # Stored worksheet dimensions can omit populated cells.
    sheet.reset_dimensions()
    for number, row in enumerate(sheet.iter_rows(), 1):
        if number > limit or len(row) != width:
            raise ValueError("The worksheet exceeds its row or column limits.")
        if any(cell.data_type in ("f", "e") for cell in row):
            raise ValueError("The workbook contains a formula or error cell.")
        yield tuple(cell.value for cell in row)


def _configure(sheet, headers):
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    for index, header in enumerate(headers, 1):
        sheet.column_dimensions[get_column_letter(index)].width = max(24, len(header) + 4)
    _append(sheet, headers, header=True)


def _append(sheet, values, header=False):
    cells = []
    for value in values:
        cell = WriteOnlyCell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
            cell.number_format = "@"
        cell.font = Font(name="Helvetica Neue", size=10, bold=header)
        if header:
            cell.fill = PatternFill("solid", fgColor="F2F2F2")
        cells.append(cell)
    sheet.append(cells)
