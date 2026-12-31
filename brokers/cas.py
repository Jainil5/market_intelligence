"""Reads a mutual fund statement (CAS) from CAMS, KFintech, NSDL or CDSL.

The file and its password stay in memory. The name, address, PAN, email and phone number in it are never saved, and
only the end of a folio number is kept.
"""

import io
import logging
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal

MAX_BYTES = 15_000_000
ORDER = "https://www.camsonline.com/Investors/Statements/Consolidated-Account-Statement"
log = logging.getLogger(__name__)


class StatementError(ValueError):
    pass


def _day(value) -> str:
    if isinstance(value, date):
        return value.isoformat()
    for form in ("%Y-%m-%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(str(value).strip(), form).date().isoformat()
        except ValueError:
            continue
    return ""


def _transactions(scheme) -> list[dict]:
    entries = []
    if scheme.open:
        entries.append({"date": "", "kind": "opening", "units": scheme.open, "amount": None})
    for t in scheme.transactions:
        day, kind = _day(t.date), str(getattr(t.type, "value", t.type)).lower()
        if day and (t.units or (t.amount and kind != "misc")):
            entries.append({"date": day, "kind": kind, "units": t.units or Decimal(0), "amount": t.amount})
    return entries


def _text(content: bytes, password: str) -> str:
    import pypdfium2
    pdf = pypdfium2.PdfDocument(content, password=password)
    try:
        return "\n".join(page.get_textpage().get_text_bounded() for page in pdf)
    finally:
        pdf.close()


def _isin(code: str, text: str) -> str:
    """The reader only knows funds that existed when it was made. For newer ones the ISIN is taken from the page."""
    found = re.search(rf"(?<!\w){re.escape(code)}\s*-.{{0,300}}?ISIN\s*:\s*(INF[0-9A-Z]{{9}})\b", text, re.S)
    return found.group(1) if found else ""


def _from_registrar(data, content: bytes, password: str) -> list[dict]:
    found = []
    missing = any(not s.isin for folio in data.folios for s in folio.schemes)
    text = _text(content, password) if missing else ""
    for folio in data.folios:
        for s in folio.schemes:
            found.append({"name": s.scheme, "isin": s.isin or _isin(s.rta_code, text), "code": s.amfi or "",
                          "folio": folio.folio, "units": s.close, "nav": s.valuation.nav or None,
                          "nav_date": _day(s.valuation.date),
                          "entries": _transactions(s) or [
                              {"date": "", "kind": "opening", "units": s.close, "amount": None}]})
    return found


def _from_depository(data) -> list[dict]:
    return [{"name": m.name or m.isin, "isin": m.isin, "code": m.amfi or "", "folio": m.folio or "",
             "units": m.balance, "nav": m.nav or None, "nav_date": _day(data.statement_period.to),
             "entries": [{"date": "", "kind": "opening", "units": m.balance, "amount": None}]}
            for a in data.accounts for m in a.mutual_funds]


def read(content: bytes, password: str) -> dict:
    """What the statement says, without saving anything. Raises StatementError with a readable reason."""
    if len(content) > MAX_BYTES:
        raise StatementError("The file is too large to be a fund statement")
    if not content.startswith(b"%PDF"):
        raise StatementError("This is not a PDF. Choose the PDF that came by email")
    import casparser
    from casparser.exceptions import IncorrectPasswordError
    try:
        data = casparser.read_cas_pdf(io.BytesIO(content), password)
    except IncorrectPasswordError as e:
        raise StatementError("The password is wrong. It is the one you chose when you asked for the statement, or "
                             "your PAN in capitals for one from NSDL or CDSL") from e
    except Exception as e:  # the reader fails in many ways on a file it does not know
        log.warning("A fund statement could not be read (%s)", type(e).__name__)
        raise StatementError("This PDF could not be read as a fund statement. Use the original file from CAMS, "
                             "KFintech, NSDL or CDSL, not a copy that was printed or saved again") from e
    registrar = hasattr(data, "folios")
    holdings = _from_registrar(data, content, password) if registrar else _from_depository(data)
    holdings = [h for h in holdings if h["units"] or any(e["units"] for e in h["entries"])]
    if not holdings:
        raise StatementError("No mutual funds were found in this statement")
    seen: Counter = Counter()
    for h in holdings:
        h["source"] = "statement"
        end = h["folio"].replace(" ", "").split("/")[0][-4:]
        seen[(h["isin"], end)] += 1
        n = seen[(h["isin"], end)]
        h["folio"] = f"…{end}{f' ({n})' if n > 1 else ''}" if end else ""
    detailed = registrar and str(getattr(data.cas_type, "value", data.cas_type)) == "DETAILED"
    return {"from": _day(data.statement_period.from_), "to": _day(data.statement_period.to),
            "kind": "detailed" if detailed else "summary", "holdings": holdings,
            "doubts": len(data.parse_warnings)}
