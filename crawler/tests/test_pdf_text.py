"""PDF-Text mit Zeitgrenze (Lauf hing am 14.12.2026 an einer kaputten PDF)."""
import guenstig_crawler.extract as ex


def _pdf_with_text(text: str) -> bytes:
    """Kleinste gültige PDF mit einer Textzeile (ohne Zusatzpakete gebaut)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def test_pdf_text_reads_text():
    assert "Schnitzel 9,90" in ex.pdf_to_text(_pdf_with_text("Schnitzel 9,90"))


def test_pdf_text_broken_or_empty_gives_empty():
    assert ex.pdf_to_text(b"kein pdf") == ""
    assert ex.pdf_to_text(b"") == ""


def test_pdf_text_stops_after_time_limit(monkeypatch):
    monkeypatch.setattr(ex, "_PDF_SCRIPT", "import time; time.sleep(30)")
    assert ex.pdf_to_text(b"%PDF", timeout=1) == ""
