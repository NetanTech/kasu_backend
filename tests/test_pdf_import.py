"""PDF statements and price lists go through the same staged review as CSV and Excel (PRD §7.1)."""

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

HEADER = ["Date", "Item", "Qty", "Amount", "Type"]


def _ruled_table_pdf(rows) -> bytes:
    """A PDF whose table is drawn with grid lines, repeating the header on each page."""
    buf = io.BytesIO()
    table = Table(rows, repeatRows=1)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(buf, pagesize=A4).build([table])
    return buf.getvalue()


def _aligned_text_pdf(rows) -> bytes:
    """A PDF with columns lined up by position only: no ruling lines, like many statements."""
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4)
    x_positions = [50, 150, 320, 390, 470]
    y = 780
    for row in rows:
        for x, cell in zip(x_positions, row, strict=False):
            pdf.drawString(x, y, str(cell))
        y -= 20
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def _blank_pdf() -> bytes:
    buf = io.BytesIO()
    canvas.Canvas(buf, pagesize=A4).save()
    return buf.getvalue()


def _upload(api, data: bytes, name="statement.pdf"):
    return api.post("/imports", files={"file": (name, data, "application/pdf")})


def _by_number(batch):
    return {r["row_number"]: r for r in batch["rows"]}


def test_ruled_pdf_table_is_staged_for_review(api):
    pdf = _ruled_table_pdf(
        [
            HEADER,
            ["01/10/2026", "Rice", "2", "320,000", "purchase"],
            ["03/10/2026", "Rice", "1", "200000", "sale"],
            ["04/10/2026", "Shop rent", "", "50000", "expense"],
        ]
    )
    res = _upload(api, pdf)
    assert res.status_code == 201, res.text
    batch = res.json()
    assert batch["status"] == "needs_review"
    assert batch["column_mapping"]["amount"] == 3
    assert batch["column_mapping"]["date"] == 0

    rows = _by_number(batch)
    # Three data rows; the header is not imported as a transaction.
    assert len(rows) == 3
    assert {r["parsed"]["amount"] for r in rows.values()} == {
        "320000.00",
        "200000.00",
        "50000.00",
    }
    assert rows[2]["parsed"]["kind"] == "purchase"
    assert not any(i["blocking"] for r in rows.values() for i in r["issues"])


def test_header_repeated_on_each_page_is_not_imported_twice(api):
    data_rows = [
        [f"{(i % 28) + 1:02d}/10/2026", f"Item {i}", "1", f"{1000 + i}", "sale"]
        for i in range(90)  # enough to run across several pages
    ]
    res = _upload(api, _ruled_table_pdf([HEADER, *data_rows]))
    assert res.status_code == 201, res.text
    batch = res.json()
    assert len(batch["rows"]) == 90  # one per data row, none for the repeated headers
    assert not any(r["parsed"].get("product") == "Item" for r in batch["rows"])


def test_aligned_text_table_without_grid_lines_is_read(api):
    pdf = _aligned_text_pdf(
        [
            HEADER,
            ["01/10/2026", "Rice", "2", "320000", "purchase"],
            ["03/10/2026", "Rice", "1", "200000", "sale"],
            ["04/10/2026", "Shop rent", "", "50000", "expense"],
        ]
    )
    res = _upload(api, pdf)
    assert res.status_code == 201, res.text
    amounts = {r["parsed"].get("amount") for r in res.json()["rows"]}
    assert {"320000.00", "200000.00", "50000.00"} <= amounts


def test_pdf_without_selectable_text_is_refused_with_a_reason(api):
    res = _upload(api, _blank_pdf())
    assert res.status_code == 422
    assert "no selectable text" in res.json()["detail"]


def test_corrupt_pdf_is_refused(api):
    res = _upload(api, b"%PDF-1.4 this is not really a pdf")
    assert res.status_code == 422
    assert "Could not read" in res.json()["detail"]
