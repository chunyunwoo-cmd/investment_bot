# -*- coding: utf-8 -*-
import json
from datetime import datetime, timedelta, timezone

import market_close_gha as close_bot
import morning_brief_gha as morning_bot
from botlib.portfolio import load_portfolio

UTC = timezone.utc


class FakeTG:
    def __init__(self, chat_id="555", ok=True):
        self.chat_id = chat_id
        self.configured = True
        self.ok = ok
        self.sent = []

    def send(self, msg, chat_id=None, parse_mode="HTML"):
        self.sent.append({"text": msg, "chat_id": chat_id or self.chat_id})
        return self.ok

    def get_updates(self, *a, **k):
        return []


def make_result(ticker, name, score=45, action="BUY", adx=25.0, price=75000.0, chg=1.5, rsi=28.0):
    return {
        "ticker": ticker, "name": name, "price": price, "change_pct": chg,
        "score": score, "action": action, "adx": adx, "rsi": rsi,
        "signals": [], "bbl": 0, "bbu": 0, "sma5": 0, "sma20": 0, "sma60": 0,
    }


def sample_portfolio():
    # 테스트 전용 예시 값 (실제 보유 수량·평단가와 무관)
    data = {"positions": [
        {"ticker": "005930.KS", "name": "삼성전자", "qty": 10, "avg_cost": 70000},
        {"ticker": "SOXL", "name": "SOXL(반도체3X)", "qty": 5, "avg_cost": 30.0},
    ]}
    return load_portfolio(env_value=json.dumps(data))


# ── 아침 브리핑 ───────────────────────────────────────────
def test_morning_brief_sends_once_per_day(monkeypatch, tmp_path):
    monkeypatch.setattr(morning_bot, "analyze_ticker", lambda t, n: make_result(t, n, price=100000.0))
    monkeypatch.setattr(morning_bot, "fetch_news", lambda *a, **k: [{"title": "반도체 급등", "importance": 3}])
    pf = sample_portfolio()
    state_path = str(tmp_path / "morning_state.json")
    now = datetime(2026, 12, 21, 22, 50, tzinfo=UTC)  # 07:50 KST 12/22

    tg = FakeTG()
    state = morning_bot.run(now, tg, False, pf, state_path)
    assert len(tg.sent) == 1
    msg = tg.sent[0]["text"]
    assert "아침 브리핑" in msg and "12/22(화)" in msg
    assert "① 간밤 미국 시황" in msg
    assert "② 내 보유종목" in msg and "삼성전자" in msg
    assert "③ 주요 뉴스" in msg and "반도체 급등" in msg
    assert "④ 종목 스코어" not in msg  # 오타 확인용 아님: 아래 실제 제목 확인
    assert "④ 종목 스캔" in msg
    assert state["last_date"] == "2026-12-22"

    # 같은 날 두 번째 크론(백업) → 생략
    tg2 = FakeTG()
    morning_bot.run(now + timedelta(minutes=10), tg2, False, pf, state_path)
    assert tg2.sent == []

    # 다음 날 → 발송
    tg3 = FakeTG()
    morning_bot.run(now + timedelta(days=1), tg3, False, pf, state_path)
    assert len(tg3.sent) == 1

    # force → 같은 날도 재발송
    tg4 = FakeTG()
    morning_bot.run(now + timedelta(days=1, minutes=5), tg4, True, pf, state_path)
    assert len(tg4.sent) == 1


def test_morning_brief_without_portfolio(monkeypatch, tmp_path):
    monkeypatch.setattr(morning_bot, "analyze_ticker", lambda t, n: make_result(t, n, price=100000.0))
    monkeypatch.setattr(morning_bot, "fetch_news", lambda *a, **k: [])
    from botlib.portfolio import Portfolio
    tg = FakeTG()
    morning_bot.run(datetime(2026, 12, 21, 22, 50, tzinfo=UTC), tg, False, Portfolio(), str(tmp_path / "m.json"))
    assert len(tg.sent) == 1
    assert "② 내 보유종목" not in tg.sent[0]["text"]


def test_morning_brief_send_failure_does_not_mark_date(monkeypatch, tmp_path):
    monkeypatch.setattr(morning_bot, "analyze_ticker", lambda t, n: make_result(t, n))
    monkeypatch.setattr(morning_bot, "fetch_news", lambda *a, **k: [])
    from botlib.portfolio import Portfolio
    state_path = str(tmp_path / "m.json")
    now = datetime(2026, 12, 21, 22, 50, tzinfo=UTC)
    morning_bot.run(now, FakeTG(ok=False), False, Portfolio(), state_path)
    assert morning_bot.load_state(state_path).get("last_date") is None
    # 재시도 성공
    tg = FakeTG(ok=True)
    morning_bot.run(now + timedelta(minutes=10), tg, False, Portfolio(), state_path)
    assert len(tg.sent) == 1
    assert morning_bot.load_state(state_path)["last_date"] == "2026-12-22"


# ── 장 마감 요약 ──────────────────────────────────────────
def _patch_close(monkeypatch):
    def fake_quote(ticker):
        return {"^KS11": {"price": 3123.45, "change_pct": 0.85},
                "^KQ11": {"price": 812.34, "change_pct": -0.2},
                "^GSPC": {"price": 6100.0, "change_pct": 0.5},
                "^IXIC": {"price": 20000.0, "change_pct": 0.9},
                "^SOX": {"price": 5000.0, "change_pct": 1.5}}.get(ticker, {})

    def fake_analyze(ticker, name):
        chg = -3.2 if ticker == "000660.KS" else 2.1
        return make_result(ticker, name, score=50 if ticker == "005930.KS" else 5,
                           action="BUY" if ticker == "005930.KS" else "HOLD",
                           price=360000.0 if ticker.endswith(".KS") else 55.0, chg=chg)

    monkeypatch.setattr(close_bot, "get_quote", fake_quote)
    monkeypatch.setattr(close_bot, "analyze_ticker", fake_analyze)


def test_resolve_market_auto():
    assert close_bot.resolve_market(datetime(2026, 12, 22, 6, 40, tzinfo=UTC), "AUTO") == "KR"
    assert close_bot.resolve_market(datetime(2026, 12, 22, 20, 10, tzinfo=UTC), "AUTO") == "US"
    assert close_bot.resolve_market(datetime(2026, 12, 22, 6, 40, tzinfo=UTC), "US") == "US"


def test_kr_close_summary_once_per_day(monkeypatch, tmp_path):
    _patch_close(monkeypatch)
    pf = sample_portfolio()
    state_path = str(tmp_path / "close.json")
    now = datetime(2026, 12, 22, 6, 40, tzinfo=UTC)  # 15:40 KST

    tg = FakeTG()
    state = close_bot.run("KR", now, tg, False, pf, state_path)
    assert len(tg.sent) == 1
    msg = tg.sent[0]["text"]
    assert "한국장 마감 요약" in msg and "12/22(화) 15:40" in msg
    assert "코스피 3,123.45 (+0.85%)" in msg
    assert "삼성전자" in msg and "보유종목 마감 기준" in msg
    assert "SOXL" not in msg  # 한국장 요약에는 해외 보유종목 제외
    assert "관심종목 등락" in msg and "SK하이닉스" in msg
    assert "신호 요약" in msg
    assert state["sent"]["KR"] == "2026-12-22"

    # 같은 날 재실행 → 생략
    tg2 = FakeTG()
    close_bot.run("KR", now + timedelta(minutes=10), tg2, False, pf, state_path)
    assert tg2.sent == []


def test_close_summary_outside_time_window_skipped(monkeypatch, tmp_path):
    _patch_close(monkeypatch)
    from botlib.portfolio import Portfolio
    state_path = str(tmp_path / "close.json")
    # 11:00 KST (허용 시간대 15~22시 밖) → 크론이 크게 지연된 경우로 보고 생략
    tg = FakeTG()
    close_bot.run("KR", datetime(2026, 12, 22, 2, 0, tzinfo=UTC), tg, False, Portfolio(), state_path)
    assert tg.sent == []


def test_us_close_summary(monkeypatch, tmp_path):
    _patch_close(monkeypatch)
    pf = sample_portfolio()
    state_path = str(tmp_path / "close.json")
    now = datetime(2026, 12, 22, 20, 10, tzinfo=UTC)  # 12/23 05:10 KST, 뉴욕 12/22 15:10 EST

    tg = FakeTG()
    state = close_bot.run("US", now, tg, False, pf, state_path)
    assert len(tg.sent) == 1
    msg = tg.sent[0]["text"]
    assert "미국장 마감 요약" in msg
    assert "S&amp;P500 6,100.00" in msg and "나스닥" in msg
    assert "SOXL" in msg and "보유종목 마감 기준" in msg
    assert "삼성전자" not in msg  # 미국장 요약에는 국내 보유종목 제외
    assert state["sent"]["US"] == "2026-12-22"


def test_close_summary_force_resends(monkeypatch, tmp_path):
    _patch_close(monkeypatch)
    from botlib.portfolio import Portfolio
    state_path = str(tmp_path / "close.json")
    now = datetime(2026, 12, 22, 6, 40, tzinfo=UTC)
    close_bot.run("KR", now, FakeTG(), False, Portfolio(), state_path)
    tg = FakeTG()
    close_bot.run("KR", now + timedelta(minutes=5), tg, True, Portfolio(), state_path)
    assert len(tg.sent) == 1
