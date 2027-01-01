import random

from streamlit.testing.v1 import AppTest

from engine import market, replay
from engine.config import ROOT


def test_a_guess_is_judged_on_the_price_five_days_later(give_prices):
    give_prices("TCS", [100, 90, 90, 90, 90, 110, 100, 100, 100, 100, 110])
    bars = market.candles("TCS")
    assert replay.result(bars, 0, True)["right"] and not replay.result(bars, 0, False)["right"]
    flat = replay.result(bars, 5, False)
    assert flat["right"] and not flat["rose"] and flat["change_pct"] == 0
    s = replay.score([replay.result(bars, 0, True), flat])
    assert (s["right"], s["always_higher"], s["too_few"]) == (2, 1, True)


def test_a_surprise_leaves_room_on_both_sides(give_prices):
    give_prices("TCS", [100.0] * 200)
    give_prices("INFY", [100.0] * 60)
    for seed in range(50):
        symbol, at = replay.surprise(random.Random(seed))
        assert symbol == "TCS" and replay.SHOWN <= at <= 149


def test_the_screen_never_shows_the_future(give_prices, monkeypatch):
    from app import ui
    seen = []
    monkeypatch.setattr(ui, "price_chart", lambda bars, **_: seen.append(bars["date"].iloc[-1]))
    give_prices("TCS", [100.0 + i for i in range(200)])
    page = AppTest.from_file(str(ROOT / "app/screens/replay_page.py"), default_timeout=30)
    page.session_state["replay"] = {"symbol": "TCS", "at": 130, "hidden": True, "guesses": []}
    page.run()
    days = list(market.candles("TCS")["date"])
    assert seen[-1] == days[130] and "Tata" not in str([m.value for m in [*page.markdown, *page.subheader]])
    next(b for b in page.button if b.label.startswith("Higher")).click().run()
    assert not page.exception and seen[-1] == days[135] and page.success
    assert [m.value for m in page.metric] == ["1 of 1", "1 of 1"]
    next(b for b in page.button if b.label == "Show the name").click().run()
    assert "Tata" in page.subheader[0].value
