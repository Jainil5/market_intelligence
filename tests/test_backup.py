import json
from datetime import date

import pytest

from brokers import csv_import
from engine import alerts, backup, checkup, database, notify, portfolio
from tests.conftest import day


@pytest.fixture
def filled():
    portfolio.add(symbol="TCS", type="buy", quantity="10.5", price="3000.123", date=day(9), note="=1+1", account="A")
    portfolio.add(symbol="TCS", type="sell", quantity=4, price=3100, date=day(3), account="A")
    alerts.create("INFY", "price_above", 2000)
    database.watch("main", "ITC")
    database.add_instrument("MYCO", "My Company", "IN")
    portfolio.add(symbol="MYCO", type="buy", quantity=1, price=5, date=day(2))
    checkup.set_limit(40)
    with database.connect() as db:
        db.executemany("INSERT INTO settings VALUES (?,?)", [
            ("telegram_chat", "12345"), ("share_change:TCS:2020-01-01", "split")])
        db.execute("INSERT INTO predictions (symbol,kind,horizon,as_of,base_price,predicted_price,low,high,"
                   "model_version,created_at) VALUES ('TCS','live',1,'2026-01-01',1,2,1,3,'v1','x')")


def everything() -> dict:
    return json.loads(backup.make())["tables"]


def test_a_round_trip_on_a_new_computer(filled, monkeypatch, tmp_path):
    content, before = backup.make(), everything()
    assert b"12345" not in content and b"telegram" not in content
    monkeypatch.setenv("MI_DATA_DIR", str(tmp_path / "new"))
    assert backup.now()["trades"] == 0
    done = backup.restore(content)
    assert everything() == before and done["trades"] == 3 and done["saved_first"] is None
    assert portfolio.positions()[1]["quantity"] == portfolio.Decimal("6.5") and checkup.limit() == 40


def test_restore_replaces_and_can_be_undone(filled):
    content = backup.make()
    portfolio.add(symbol="ITC", type="buy", quantity=1, price=400, date=day(1))
    later = everything()
    done = backup.restore(content)
    assert "ITC" not in portfolio.owned_symbols()
    assert notify.telegram_chat() == "12345"  # what belongs to this computer stays
    with open(done["saved_first"], "rb") as f:
        backup.restore(f.read())
    assert everything() == later


def change(content: bytes, how) -> bytes:
    found = json.loads(content)
    how(found)
    return json.dumps(found).encode()


@pytest.mark.parametrize("how, words", [
    (lambda f: f.update(app="other"), "not a backup"), (lambda f: f.update(version=2), "newer version"),
    (lambda f: f.update(mode="demo"), "Demo"), (lambda f: f["tables"].pop("alerts"), "a part is missing"),
    (lambda f: f["tables"]["alerts"][0].pop("value"), "alerts cannot be read"),
    (lambda f: f["tables"]["settings"].append({"key": "telegram_chat", "value": "9"}), "do not belong"),
    (lambda f: f["tables"]["transactions"][0].update(quantity="NaN"), "a trade in it"),
    (lambda f: f["tables"]["transactions"][0].update(quantity="1"), "does not add up"),
    (lambda f: f["tables"]["transactions"][0].update(symbol="NOPE"), "does not add up")])
def test_a_bad_file_changes_nothing(filled, how, words):
    content, before = backup.make(), everything()
    with pytest.raises(backup.BackupError, match=words):
        backup.restore(change(content, how))
    assert everything() == before


@pytest.mark.parametrize("junk", [b"", b"PK\x03\x04", b"[]", b"{}", b"\xff\xfe"])
def test_junk_is_refused(junk):
    with pytest.raises(backup.BackupError, match="not a backup"):
        backup.read(junk)


def test_daily_files_in_two_places(filled, tmp_path):
    other = tmp_path / "usb"
    with pytest.raises(backup.BackupError, match="no folder"):
        backup.set_folder(str(other))
    other.mkdir()
    (other / "holiday.jpg").write_text("mine")
    backup.set_folder(str(other))
    for n in range(1, 29):
        for month in ("01", "02"):
            (other / f"market-intelligence-2026-{month}-{n:02}.json").write_text("{}")
    assert backup.save() == []
    names = [f.name for f in backup.saved(other)]
    assert names[0] == f"market-intelligence-{date.today()}.json" == backup.saved()[0].name
    assert len(names) == backup.KEEP_DAYS + 2  # the newest, and the first of both months
    assert names[-2:] == ["market-intelligence-2026-02-01.json", "market-intelligence-2026-01-01.json"]
    assert (other / "holiday.jpg").exists()


def test_a_missing_drive_is_told_once_and_the_other_copy_is_made(filled, tmp_path):
    from worker import main as worker
    other = tmp_path / "usb"
    other.mkdir()
    backup.set_folder(str(other))
    other.rmdir()
    worker.backup_job()
    worker.backup_job()
    assert backup.saved() and [n["kind"] for n in notify.latest()] == ["backup"]


def test_an_empty_app_does_not_push_out_good_backups():
    assert backup.save() == [] and backup.saved() == []


def test_trades_as_excel_can_be_imported_again(filled, monkeypatch, tmp_path):
    content, before = backup.trades_excel(), portfolio.positions()[1]
    monkeypatch.setenv("MI_DATA_DIR", str(tmp_path / "new"))
    database.add_instrument("MYCO", "My Company", "IN")
    assert csv_import.load(content, "my-trades.xlsx")["added"] == 3
    after = portfolio.positions()[1]
    assert (after["quantity"], after["cost"], after["notes"]) == (before["quantity"], before["cost"], ["=1+1"])
