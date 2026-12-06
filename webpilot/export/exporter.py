"""Export validated TaskDocument records to JSON, CSV, and Excel XLSX."""

from __future__ import annotations

import csv
import io
import zipfile
from xml.sax.saxutils import escape

from webpilot.models import TaskDocument


def export_task_json(doc: TaskDocument) -> bytes:
    """Export the exact validated TaskDocument JSON."""
    return doc.model_dump_json(indent=2).encode("utf-8")


def _build_tabular_rows(doc: TaskDocument) -> tuple[list[str], list[list[str]]]:
    col_keys = [c.key for c in doc.output_schema]
    headers = [c.label for c in doc.output_schema]

    # Ensure core metadata columns are always preserved in exports
    meta_headers = ["Record ID", "Validation Status", "Source Website", "Evidence"]
    if "source_url" not in col_keys:
        col_keys.append("source_url")
        headers.append("Source URL")
    headers.extend(meta_headers)

    rows: list[list[str]] = []
    for rec in doc.records:
        row: list[str] = []
        for k in col_keys:
            val = rec.fields.get(k, "")
            if isinstance(val, list):
                val = ", ".join(str(x) for x in val)
            row.append("" if val is None else str(val))

        evidence_text = " | ".join(e.extracted_evidence for e in rec.evidence[:2])
        row.extend([
            rec.record_id,
            rec.validation_status.value,
            rec.source_website,
            evidence_text,
        ])
        rows.append(row)
    return headers, rows


def export_task_csv(doc: TaskDocument) -> bytes:
    headers, rows = _build_tabular_rows(doc)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def _col_letter(idx_1based: int) -> str:
    res = ""
    n = idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def export_task_xlsx(doc: TaskDocument) -> bytes:
    """Export records to a valid .xlsx workbook using openpyxl if installed or pure stdlib OOXML."""
    headers, rows = _build_tabular_rows(doc)

    try:
        import openpyxl  # type: ignore

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Extracted Records"
        ws.append(headers)
        for r in rows:
            ws.append(r)

        ws_meta = wb.create_sheet("Task Summary")
        ws_meta.append(["Field", "Value"])
        ws_meta.append(["Task ID", doc.task_id])
        ws_meta.append(["Instruction", doc.user_instruction])
        ws_meta.append(["Status", doc.status.value])
        ws_meta.append(["Websites Visited", doc.metrics.websites_visited])
        ws_meta.append(["Records Extracted", doc.metrics.records_extracted])
        ws_meta.append(["Unique Records", doc.metrics.unique_records])
        ws_meta.append(["Duplicates Removed", doc.metrics.duplicates_removed])

        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
    except ImportError:
        pass

    # Pure-Python valid OOXML (.xlsx) fallback so export always succeeds
    all_rows = [headers] + rows
    sheet_rows_xml: list[str] = []
    for r_idx, row in enumerate(all_rows, start=1):
        cells_xml: list[str] = []
        for c_idx, val in enumerate(row, start=1):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            safe_val = escape(str(val or ""))
            cells_xml.append(f'<c r="{ref}" t="inlineStr"><is><t>{safe_val}</t></is></c>')
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        '</worksheet>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Extracted Records" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml)
    return out.getvalue()
