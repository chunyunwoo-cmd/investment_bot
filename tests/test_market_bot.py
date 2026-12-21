# -*- coding: utf-8 -*-
import json
from datetime import datetime, timedelta, timezone

import pytest

import market_bot_gha as bot
from botlib.portfolio import Portfolio, Position, load_portfolio

NOW = datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc)  # 10:00 KST


class FakeTG:
    def __init__(self, chat_id="555", updates=None):
        self.chat_id = chat_id
        self.configured = True
        self.sent = []
        self.updates = updates or []

    def send(self, msg, chat_id=None, parse_mode="HTML"):
        self.sent.append({"text": msg, "chat_id": chat_id or self.chat_id})
        return True

    def get_updates(self, offset=0, timeout=0, limit=20):
        return [u for u in self.updates if u.get("update_id", 0) >= offset]


def make_result(ticker, name, score=50, action="BUY", adx=25.0,
                price=75000.0, chg=1.5, rsi=28.0):
    return {
        "ticker": ticker, "name": name, "price": price, "change_pct": chg,
        "score": score, "action": action, "adx": adx, "rsi": rsi,
        "signals": [("BUY", "RSI 과매도 28")], "bbl": 0, "bbu": 0,
        "sma5": 0, "sma20": 0, "sma60": 0,
    }


def sample_portfolio():
    # 테스트 전용 예시 값 (실제 보유 수량·평단가와 무관)
    data = {"positions": [
        {"ticker": "005930.KS", "name": "삼성전자", "qty": 10, "avg_cost": 70000,
         "target_price": 90000, "stop_price": 60000},
        {"ticker": "SOXL", "name": "SOXL(반도체3X)", "qty": 5, "avg_cost": 30.0},
    ]}
    return load_portfolio(env_value=json.dumps(data))


# ── 쿨다운 ────────────────────────────────────────────────
def test_cooldown_active_basic():
    prev = {"action": "BUY", "time": (NOW - timedelta(minutes=10)).isoformat()}
    assert bot.cooldown_active(prev, "BUY", NOW, 1800) is True
    assert bot.cooldown_active(prev, "SELL", NOW, 1800) is False


def test_cooldown_expires_after_30min():
    prev = {"action": "BUY", "time": (NOW - timedelta(minutes=31)).isoformat()}
    assert bot.cooldown_active(prev, "BUY", NOW, 1800) is False


def test_cooldown_uses_total_seconds_not_seconds_component():
    # 회귀 테스트: 예전 코드는 timedelta.seconds만 봐서 '1일 5분 전'을 300초로 오판했다.
    prev = {"action": "BUY", "time": (NOW - timedelta(days=1, minutes=5)).isoformat()}
    assert bot.cooldown_active(prev, "BUY", NOW, 1800) is False


def test_cooldown_handles_naive_and_bad_timestamps():
    naive = (NOW - timedelta(minutes=5)).replace(tzinfo=None).isoformat()
    assert bot.cooldown_active({"action": "BUY", "time": naive}, "BUY", NOW, 1800) is True
    assert bot.cooldown_active({"action": "BUY", "time": "not-a-date"}, "BUY", NOW, 1800) is False
    assert bot.cooldown_active({}, "BUY", NOW, 1800) is False


# ── 신호 체크 ─────────────────────────────────────────────
def test_run_signal_check_sends_and_cools_down(monkeypatch):
    monkeypatch.setattr(bot, "analyze_ticker", lambda t, n: make_result(t, n))
    tg = FakeTG()
    state = bot._default_state()
    quotes = {}

    state = bot.run_signal_check(state, {"005930.KS": "삼성전자"}, tg, NOW, quotes=quotes)
    assert len(tg.sent) == 1
    assert "신호 발생" in tg.sent[0]["text"] and "삼성전자" in tg.sent[0]["text"]
    assert quotes["005930.KS"]["price"] == 75000.0
    assert state["sent_alerts"]["005930.KS"]["action"] == "BUY"

    # 10분 뒤 같은 방향 → 쿨다운으로 스킵
    state = bot.run_signal_check(state, {"005930.KS": "삼성전자"}, tg, NOW + timedelta(minutes=10))
    assert len(tg.sent) == 1

    # 31분 뒤 → 다시 발송
    state = bot.run_signal_check(state, {"005930.KS": "삼성전자"}, tg, NOW + timedelta(minutes=31))
    assert len(tg.sent) == 2


def test_run_signal_check_skips_weak_signal_and_resets(monkeypatch):
    results = {"r": make_result("005930.KS", "삼성전자", score=50)}
    monkeypatch.setattr(bot, "analyze_ticker", lambda t, n: results["r"])
    tg = FakeTG()
    state = bot._default_state()
    state = bot.run_signal_check(state, {"005930.KS": "삼성전자"}, tg, NOW)
    assert len(tg.sent) == 1

    # 약신호 → 쿨다운 초기화
    results["r"] = make_result("005930.KS", "삼성전자", score=10, action="HOLD")
    state = bot.run_signal_check(state, {"005930.KS": "삼성전자"}, tg, NOW + timedelta(minutes=5))
    assert "005930.KS" not in state["sent_alerts"]

    # 다시 강신호 → 즉시 발송 (쿨다운 없음)
    results["r"] = make_result("005930.KS", "삼성전자", score=50)
    state = bot.run_signal_check(state, {"005930.KS": "삼성전자"}, tg, NOW + timedelta(minutes=10))
    assert len(tg.sent) == 2


def test_run_signal_check_requires_adx(monkeypatch):
    monkeypatch.setattr(bot, "analyze_ticker", lambda t, n: make_result(t, n, adx=10.0))
    tg = FakeTG()
    state = bot.run_signal_check(bot._default_state(), {"005930.KS": "삼성전자"}, tg, NOW)
    assert tg.sent == []


def test_run_signal_check_survives_analysis_error(monkeypatch):
    monkeypatch.setattr(bot, "analyze_ticker", lambda t, n: {})
    tg = FakeTG()
    state = bot.run_signal_check(bot._default_state(), {"005930.KS": "삼성전자"}, tg, NOW)
    assert tg.sent == []


# ── 보유종목 알림 ─────────────────────────────────────────
def test_run_portfolio_alerts_target_and_surge_once():
    pf = sample_portfolio()
    tg = FakeTG()
    state = bot._default_state()
    quotes = {"005930.KS": {"name": "삼성전자", "price": 95000, "change_pct": 3.5}}
    state = bot.run_portfolio_alerts(state, quotes, pf, tg, NOW)
    texts = "\n".join(m["text"] for m in tg.sent)
    assert "목표가 도달" in texts
    assert "급등 알림" in texts

    # 같은 날 다시 → 중복 없음
    before = len(tg.sent)
    state = bot.run_portfolio_alerts(state, quotes, pf, tg, NOW + timedelta(minutes=10))
    assert len(tg.sent) == before

    # 다음 날 다시 급등 알림은 발송(목표 플래그는 유지되므로 목표 알림은 없음)
    state = bot.run_portfolio_alerts(state, quotes, pf, tg, NOW + timedelta(days=1))
    new_texts = "\n".join(m["text"] for m in tg.sent[before:])
    assert "급등 알림" in new_texts
    assert "목표가 도달" not in new_texts


def test_run_portfolio_alerts_no_portfolio_is_noop():
    tg = FakeTG()
    state = bot._default_state()
    assert bot.run_portfolio_alerts(state, {}, Portfolio(), tg, NOW) == state
    assert tg.sent == []


# ── 뉴스 ──────────────────────────────────────────────────
def test_run_news_check_escapes_and_dedupes(monkeypatch):
    items = [{"title": "<속보> 삼성전자 급등", "importance": 3},
             {"title": "코스피 시황", "importance": 0}]
    monkeypatch.setattr(bot, "fetch_news", lambda *a, **k: items)
    tg = FakeTG()
    state = bot._default_state()
    state["seen_news"] = ["이전뉴스"]

    state = bot.run_news_check(state, tg, NOW)
    assert len(tg.sent) == 1
    assert "&lt;속보&gt;" in tg.sent[0]["text"]
    assert "<속보>" not in tg.sent[0]["text"]
    assert state["seen_news"] == ["이전뉴스", "<속보> 삼성전자 급등", "코스피 시황"]

    # 같은 뉴스 다시 → 발송 안 함
    state = bot.run_news_check(state, tg, NOW)
    assert len(tg.sent) == 1


def test_run_news_check_trims_to_200(monkeypatch):
    monkeypatch.setattr(bot, "fetch_news", lambda *a, **k: [{"title": "새뉴스", "importance": 1}])
    tg = FakeTG()
    state = bot._default_state()
    state["seen_news"] = [f"old-{i}" for i in range(250)]
    state = bot.run_news_check(state, tg, NOW)
    assert len(state["seen_news"]) == 200
    assert state["seen_news"][-1] == "새뉴스"


# ── 종목명 파싱 ───────────────────────────────────────────
@pytest.mark.parametrize("text,expected", [
    ("삼성전자", "005930.KS"),
    ("SK하이닉스 분석해줘", "000660.KS"),
    ("SK", "034730.KS"),
    ("하이닉스", "000660.KS"),
    ("삼성전기 어때", "009150.KS"),
    ("SOXL", "SOXL"),
    ("코루", "KORU"),
    ("005930", "005930.KS"),
    ("TASK", None),
    ("오늘 날씨", None),
])
def test_parse_ticker_from_text(text, expected):
    assert bot.parse_ticker_from_text(text) == expected


# ── 텔레그램 명령 ─────────────────────────────────────────
def _update(update_id, text, chat_id="555"):
    return {"update_id": update_id, "message": {"text": text, "chat": {"id": int(chat_id)}}}


def test_handle_commands_ignores_unauthorized_chat():
    tg = FakeTG(chat_id="555", updates=[_update(1, "시황", chat_id="999")])
    state = bot.handle_telegram_commands(bot._default_state(), tg, NOW, Portfolio())
    assert tg.sent == []
    assert state["last_update_id"] == 1


def test_handle_commands_portfolio(monkeypatch):
    monkeypatch.setattr(bot, "analyze_ticker", lambda t, n: make_result(t, n, price=75000.0, chg=1.0))
    pf = sample_portfolio()
    tg = FakeTG(updates=[_update(10, "포트폴리오")])
    state = bot.handle_telegram_commands(bot._default_state(), tg, NOW, pf)
    texts = "\n".join(m["text"] for m in tg.sent)
    assert "내 보유종목 수익률" in texts
    assert "삼성전자" in texts and "SOXL" in texts
    assert state["last_update_id"] == 10


def test_handle_commands_portfolio_not_configured():
    tg = FakeTG(updates=[_update(11, "수익률")])
    bot.handle_telegram_commands(bot._default_state(), tg, NOW, Portfolio())
    assert any("PORTFOLIO_JSON" in m["text"] for m in tg.sent)


def test_handle_commands_scan(monkeypatch):
    monkeypatch.setattr(bot, "analyze_ticker", lambda t, n: make_result(t, n))
    tg = FakeTG(updates=[_update(12, "시황")])
    bot.handle_telegram_commands(bot._default_state(), tg, NOW, Portfolio())
    assert len(tg.sent) == 2
    assert "전체 시황" in tg.sent[-1]["text"]


def test_handle_commands_help_and_ticker(monkeypatch):
    monkeypatch.setattr(bot, "analyze_ticker", lambda t, n: make_result(t, "삼성전자"))
    tg = FakeTG(updates=[_update(13, "도움"), _update(14, "삼성전자")])
    state = bot.handle_telegram_commands(bot._default_state(), tg, NOW, Portfolio())
    assert "사용법" in tg.sent[0]["text"]
    assert "삼성전자" in tg.sent[-1]["text"]
    assert state["last_update_id"] == 14


def test_handle_commands_offsets_prevent_reprocessing():
    tg = FakeTG(updates=[_update(20, "도움")])
    state = bot.handle_telegram_commands(bot._default_state(), tg, NOW, Portfolio())
    assert len(tg.sent) == 1
    # 같은 업데이트를 다시 조회하지 않음 (offset = 21)
    bot.handle_telegram_commands(state, tg, NOW, Portfolio())
    assert len(tg.sent) == 1


def test_handle_commands_news(monkeypatch):
    monkeypatch.setattr(bot, "fetch_news", lambda *a, **k: [{"title": "속보 제목", "importance": 2}])
    tg = FakeTG(updates=[_update(30, "뉴스")])
    bot.handle_telegram_commands(bot._default_state(), tg, NOW, Portfolio())
    assert any("속보 제목" in m["text"] for m in tg.sent)


# ── 포맷 ──────────────────────────────────────────────────
def test_fmt_analysis_with_position_and_escaping():
    r = make_result("005930.KS", "<삼성>&전자", price=95000.0, chg=1.0)
    pos = Position(ticker="005930.KS", name="<삼성>&전자", qty=10, avg_cost=70000,
                   target_price=90000, stop_price=60000)
    msg = bot.fmt_analysis(r, pos)
    assert "&lt;삼성&gt;&amp;전자" in msg
    assert "평단 70,000원 대비" in msg
    assert "목표 90,000원" in msg and "손절 60,000원" in msg
    assert "95,000원" in msg


def test_fmt_analysis_koru_legacy_avg_cost():
    r = make_result("KORU", "KORU(한국3X)", price=80.0, chg=1.0)
    msg = bot.fmt_analysis(r, None, avg_cost_sub=100.0)
    assert "평단 $100.00 대비" in msg and "-20.00%" in msg


def test_state_roundtrip(tmp_path):
    p = tmp_path / "state.json"
    state = bot._default_state()
    state["last_update_id"] = 42
    state["seen_news"] = ["a", "b"]
    bot.save_state(state, str(p))
    loaded = bot.load_state(str(p))
    assert loaded["last_update_id"] == 42
    assert loaded["seen_news"] == ["a", "b"]
    assert bot.load_state(str(tmp_path / "missing.json"))["last_update_id"] == 0
