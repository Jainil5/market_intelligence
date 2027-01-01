"""Makes a PDF that looks like a detailed fund statement from CAMS, with made-up people and purchases."""

WIDTHS = {".": 278, ",": 278, "(": 333, ")": 333, "-": 333}  # Helvetica; every digit is 556


def _pdf(pages: list[list[tuple[float, float, str]]]) -> bytes:
    """A PDF with text at (x, y) on each page, written by hand so that tests need no extra library."""
    clean = lambda t: t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")  # noqa: E731
    kids = " ".join(f"{4 + 2 * n} 0 R" for n in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for n, page in enumerate(pages):
        text = "\n".join(f"BT /F1 8 Tf {x:.2f} {y:.2f} Td ({clean(t)}) Tj ET" for x, y, t in page)
        objects += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * n} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>",
                    f"<< /Length {len(text)} >>\nstream\n{text}\nendstream"]
    out, places = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        places.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode("latin-1")
    table = "".join(f"{p:010d} 00000 n \n" for p in places)
    return out + (f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer\n<< /Size {len(objects) + 1} "
                  f"/Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF").encode()


def make(funds: list[dict], start: str = "01-Jan-2015", end: str = "30-Dec-2026") -> bytes:
    """Each fund is {house, folio, code, name, isin, open, nav, rows: [(day, words, amount, units, price)]}."""
    pages: list[list[tuple[float, float, str]]] = [[]]
    y = 800.0

    def line(*cells: tuple[float, str], right: tuple[tuple[float, str], ...] = ()) -> None:
        nonlocal y
        if y < 60:
            pages.append([])
            y = 800
        pages[-1].extend((x, y, t) for x, t in cells)
        for edge, t in right:
            pages[-1].append((edge - sum(WIDTHS.get(c, 556) for c in t) * .008, y, t))
        y -= 13

    line((20, "CAMSCASWS-12345"))
    line((200, "Consolidated Account Statement"))
    line((200, f"{start} To {end}"))
    line((20, "Email Id: someone@example.com"))
    line((20, "Asha Example"))
    line((20, "1 Sample Street, Pune 411001"))
    line((20, "Mobile: +910000000000"))
    line((30, "Date"), (90, "Transaction"), (350, "Amount"), (415, "Units"), (475, "Price"), (520, "Unit Balance"))
    show = lambda v, places: "" if v is None else (  # noqa: E731
        f"({-v:,.{places}f})" if v < 0 else f"{v:,.{places}f}")
    for f in funds:
        line((20, f["house"]))
        line((20, f"Folio No: {f['folio']} / 0"), (300, "PAN: ABCDE1234F"), (420, "KYC: OK"), (480, "PAN: OK"))
        line((20, f"{f['code']}-{f['name']} - ISIN: {f['isin']}(Advisor: ARN-0001)"), (480, "Registrar : CAMS"))
        held = f.get("open", 0)
        line((90, f"Opening Unit Balance: {held:,.3f}"))
        for day, words, amount, units, price in f["rows"]:
            held += units or 0
            line((30, day), (90, words), right=((377, show(amount, 2)), (435, show(units, 3)), (495, show(price, 4)),
                                                (565, show(held, 3) if units else "")))
        line((20, f"Closing Unit Balance: {held:,.3f}"), (200, f"NAV on {end}: INR {f['nav']:,.4f}"),
             (380, f"Market Value on {end}: INR {held * f['nav']:,.2f}"))
    return _pdf(pages)
