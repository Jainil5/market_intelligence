"""Load holdings from Zerodha through its official Kite Connect API. Read only.

The user logs in on Zerodha's own page. This then makes three requests: swap the one-time code for an access
token, read the holdings, log out. The token could also place orders, so it is never saved and nothing here can order.
"""

import hashlib
import json
import re
import secrets
from decimal import Decimal
from hmac import compare_digest
from urllib.parse import quote, urlencode

import httpx
import keyring
from keyring.errors import KeyringError

from engine import config, database, portfolio

API = "https://api.kite.trade"
LOGIN = "https://kite.zerodha.com/connect/login"
REDIRECT = "http://127.0.0.1:8501/Portfolio"
SERVICE = "market-intelligence"
SOURCE = "zerodha"
_SERIES = re.compile(r"-(EQ|BE|BZ)$")  # how a share trades, not a different share


class ZerodhaError(ValueError):
    """Safe to show: never contains a key or token."""


def _keys() -> tuple[str, str] | None:
    try:
        saved = keyring.get_password(SERVICE, "zerodha")
    except KeyringError as e:
        raise ZerodhaError("The laptop's password store is not available") from e
    return tuple(json.loads(saved)) if saved else None


def is_on() -> bool:
    return not config.is_demo() and _keys() is not None


def turn_on(key: str, secret: str) -> None:
    if not (re.fullmatch(r"\w{8,64}", key) and re.fullmatch(r"\w{8,64}", secret)):
        raise ZerodhaError("That does not look like an API key and secret")
    try:
        keyring.set_password(SERVICE, "zerodha", json.dumps([key, secret]))
    except KeyringError as e:
        raise ZerodhaError("The laptop's password store is not available, so nothing was saved") from e


def turn_off() -> None:
    """Forget the keys. Holdings already loaded stay."""
    if _keys():
        try:
            keyring.delete_password(SERVICE, "zerodha")
        except KeyringError as e:
            raise ZerodhaError("The saved keys could not be removed") from e


def login_url() -> str:
    """Zerodha's login page. The code it carries proves that the answer belongs to a login started here."""
    if not (keys := _keys()):
        raise ZerodhaError("Zerodha is not set up. Run: mi zerodha on")
    with database.connect() as db:
        db.execute("INSERT OR IGNORE INTO settings VALUES ('zerodha_state', ?)", (secrets.token_urlsafe(24),))
        state = db.execute("SELECT value FROM settings WHERE key = 'zerodha_state'").fetchone()[0]
    return f"{LOGIN}?" + urlencode({"v": 3, "api_key": keys[0], "redirect_params": f"state={quote(state)}"})


def _use_state(state: str) -> None:
    with database.connect() as db:
        saved = db.execute("SELECT value FROM settings WHERE key = 'zerodha_state'").fetchone()
        good = bool(saved) and compare_digest(saved[0].encode(), state.encode())
        if good:
            db.execute("DELETE FROM settings WHERE key = 'zerodha_state'")
    if not good:
        raise ZerodhaError("This login was not started here, or was already used. Start again.")


def _call(method: str, path: str, **sent):
    headers = {"X-Kite-Version": "3", **sent.pop("headers", {})}
    # Never include the request in an error: it holds the keys.
    try:
        response = httpx.request(method, API + path, headers=headers, timeout=15, **sent)
        answer = json.loads(response.text, parse_float=Decimal)
        if answer["status"] == "success":
            return answer["data"]
        kind = answer.get("error_type")
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise ZerodhaError(f"Zerodha could not be reached ({type(e).__name__})") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ZerodhaError(f"Zerodha sent an answer that could not be read ({response.status_code})") from None
    if kind == "TokenException":
        raise ZerodhaError("Zerodha did not accept the login. Log in again. If it keeps failing, check your API key "
                           "and secret with: mi zerodha on")
    raise ZerodhaError(f"Zerodha refused ({response.status_code}, {kind})")


def fetch(request_token: str, state: str) -> dict:
    """Finish a login and read the holdings. Saves nothing."""
    _use_state(state)
    if not (keys := _keys()):
        raise ZerodhaError("Zerodha is not set up. Run: mi zerodha on")
    key, secret = keys
    checksum = hashlib.sha256(f"{key}{request_token}{secret}".encode()).hexdigest()
    session = _call("POST", "/session/token",
                    data={"api_key": key, "request_token": request_token, "checksum": checksum})
    try:
        token = session["access_token"]
    except (KeyError, TypeError):
        raise ZerodhaError("Zerodha sent a login answer in a new format") from None
    try:
        found = _call("GET", "/portfolio/holdings", headers={"Authorization": f"token {key}:{token}"})
    finally:
        try:
            _call("DELETE", "/session/token", params={"api_key": key, "access_token": token})
        except ZerodhaError:
            pass  # Zerodha ends it at 6 the next morning anyway
    return read(found)


def read(found: list[dict]) -> dict:
    """Turn Zerodha's answer into {symbol: holding}, plus what the user should check."""
    holdings, check = {}, []
    markets = {r["symbol"]: r["market"] for r in database.rows("SELECT symbol, market FROM instruments")}
    try:
        for row in found:
            symbol = _SERIES.sub("", row["tradingsymbol"].strip().upper())
            # Shares bought yesterday are listed apart until they reach the demat account.
            quantity = Decimal(row["quantity"]) + Decimal(row["t1_quantity"])
            price = Decimal(row["average_price"])
            # Zerodha does not document whether these are already inside `quantity`, so the user decides.
            for label, count in (("pledged", row.get("collateral_quantity")),
                                 ("bought on margin (MTF)", (row.get("mtf") or {}).get("quantity")),
                                 ("sold today", row.get("used_quantity"))):
                if count:
                    check.append(f"{symbol}: Zerodha also lists {count} {label}. This loads {quantity}. "
                                 "Compare that with Kite.")
            if not quantity:
                continue
            if quantity < 0 or price < 0:
                raise ValueError
            if not price:
                check.append(f"{symbol}: left out, because Zerodha has no buy price for it.")
                continue
            if markets.get(symbol, "IN") != "IN":
                check.append(f"{symbol}: left out, because that symbol is already used for something else here.")
                continue
            if other := holdings.get(symbol):  # the same share held through NSE and BSE
                total = other["quantity"] + quantity
                price = (other["quantity"] * other["price"] + quantity * price) / total
                quantity = total
            holdings[symbol] = {"quantity": quantity, "price": price, "exchange": row["exchange"]}
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        raise ZerodhaError("Zerodha sent holdings in a new format, so nothing was loaded") from None
    return {"holdings": holdings, "check": check}


def _saved() -> dict[str, dict]:
    return {r["symbol"]: r for r in database.rows("SELECT * FROM transactions WHERE source = ?", (SOURCE,))}


def compare(holdings: dict[str, dict]) -> list[dict]:
    """What saving would change. `elsewhere` names other accounts that already hold the same share."""
    saved, elsewhere = _saved(), {}
    history: dict[tuple, list] = {}
    for t in portfolio.transactions():
        if t["source"] != SOURCE:
            history.setdefault((t["symbol"], t["account"]), []).append(t)
    traded = {}  # what the imported tradebook adds up to
    for (symbol, account), trades in history.items():
        if lots := portfolio.replay(trades)[0]:
            elsewhere.setdefault(symbol, []).append(account)
            if account == "Zerodha":
                traded[symbol] = sum(lot.quantity for lot in lots)
    return [{"symbol": s, "before": Decimal(saved[s]["quantity"]) if s in saved else portfolio.ZERO,
             "after": holdings[s]["quantity"] if s in holdings else portfolio.ZERO,
             "price": holdings[s]["price"] if s in holdings else None,
             "imported": traded.get(s, portfolio.ZERO),
             "elsewhere": elsewhere.get(s, []) if s in holdings else []}
            for s in sorted(saved.keys() | holdings.keys())]


def save(holdings: dict[str, dict], leave_out: list[str] = ()) -> dict[str, int]:
    """Make the Zerodha account match. Only rows that came from Zerodha are ever changed."""
    wanted = {s: h for s, h in holdings.items() if s not in leave_out}
    saved, count = _saved(), {"added": 0, "changed": 0, "removed": 0}
    listed = {r["symbol"] for r in database.rows("SELECT symbol FROM instruments")}
    for symbol in wanted.keys() - listed:
        database.add_instrument(symbol, symbol, "IN",
                                yahoo=f"{symbol}.{'BO' if wanted[symbol]['exchange'] == 'BSE' else 'NS'}")
    with database.connect() as db:
        for symbol, h in wanted.items():
            if not (old := saved.get(symbol)):
                portfolio.insert(db, symbol=symbol, type="buy", quantity=h["quantity"], price=h["price"],
                                 date=database.now()[:10], account="Zerodha", source=SOURCE,
                                 fingerprint=f"{SOURCE}:{symbol}")
                count["added"] += 1
            elif (Decimal(old["quantity"]), Decimal(old["price"])) != (h["quantity"], h["price"]):
                db.execute("UPDATE transactions SET quantity = ?, price = ? WHERE id = ?",
                           (str(h["quantity"]), str(h["price"]), old["id"]))
                count["changed"] += 1
        for symbol in saved.keys() - wanted.keys():
            db.execute("DELETE FROM transactions WHERE id = ?", (saved[symbol]["id"],))
            count["removed"] += 1
    return count
