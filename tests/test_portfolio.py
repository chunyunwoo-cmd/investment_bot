# -*- coding: utf-8 -*-
import json
from datetime import datetime, timedelta, timezone

from botlib.portfolio import (
    Portfolio, Position, check_surge_alerts, evaluate_level_alerts,
    fmt_price, format_level_alert, format_surge_alert, load_portfolio,
    portfolio_summary_lines, position_metrics,
)

KST = timezone(timedelta(hours=9))

SAMPLE = {
    "positions": [
        {"ticker": "005930.KS", "name": "삼성전자", "qty": 10, "avg_cost": 70000,
         "target_price": 90000, "stop_price": 60000},
        {"ticker": "SOXL", "name": "SOXL(반도체3X)", "qty": 5, "avg_cost": 30.0,
         "target_pct": 20, "stop_pct": -12},
    ],
    "surge_pct": {"KR": 3.0, "US": 5.0},
}


def test_load_portfolio_from_env():
    pf = load_portfolio(env_value=json.dumps(SAMPLE))
    assert len(pf.positions) == 2
    sam = pf.get("005930.KS")
    assert sam.name == "삼성전자" and sam.qty == 10 and sam.avg_cost == 70000
    assert sam.target_price == 90000 and sam.stop_price == 60000
    soxl = pf.get("SOXL")
    assert soxl.currency == "USD"
    assert soxl.resolved_target() == 36.0  # +20%
    assert round(soxl.resolved_stop(), 2) == 26.4  # -12%


def test_load_portfolio_aliases_and_6digit_code():
    data = {"positions": [{"종목코드": "000660", "수량": "3", "평단가": "120,000", "목표가": 150000, "손절률": -10}]}
    pf = load_portfolio(env_value=json.dumps(data))
    p = pf.get("000660.KS")
    assert p is not None and p.qty == 3 and p.avg_cost == 120000
    assert p.resolved_target() == 150000
    assert p.resolved_stop() == 120000 * 0.9


def test_load_portfolio_invalid_json_is_safe(capsys):
    pf = load_portfolio(env_value="{not json 005930")
    assert not pf
    out = capsys.readouterr().out
    assert "005930" not in out  # 원문 값 미출력


def test_load_portfolio_empty():
    assert not load_portfolio(env_value="")
    assert not load_portfolio(env_value="   ")


def test_load_portfolio_skips_bad_entries():
    data = {"positions": [{"ticker": "SOXL", "qty": 0, "avg_cost": 30}, {"ticker": "SOXL", "qty": 2, "avg_cost": 30}]}
    pf = load_portfolio(env_value=json.dumps(data))
    assert len(pf.positions) == 1
    assert pf.positions[0].qty == 2


def test_position_metrics():
    pos = Position(ticker="005930.KS", name="삼성전자", qty=10, avg_cost=70000)
    m = position_metrics(pos, 90000, 10.0)
    assert m["value"] == 900000
    assert m["cost"] == 700000
    assert m["pnl"] == 200000
    assert round(m["pnl_pct"], 2) == 28.57
    # 전일 종가 = 900000 / 1.1
    assert round(m["day_pnl"], 2) == 81818.18


def test_fmt_price():
    assert fmt_price(291500, "KRW") == "291,500원"
    assert fmt_price(38.0, "USD") == "$38.00"


def test_level_alerts_target_once_and_rearm():
    pf = load_portfolio(env_value=json.dumps(SAMPLE))
    flags = {}
    quotes = {"005930.KS": {"price": 91000, "change_pct": 2.0},
              "SOXL": {"price": 30.0, "change_pct": 0.0}}
    alerts = evaluate_level_alerts(pf, quotes, flags)
    assert [a["kind"] for a in alerts] == ["target"]
    assert flags["005930.KS:target"] is True

    # 같은 상태로 다시 호출 → 중복 알림 없음
    assert evaluate_level_alerts(pf, quotes, flags) == []

    # 목표 아래로 내려가면 재무장
    quotes["005930.KS"]["price"] = 89000
    assert evaluate_level_alerts(pf, quotes, flags) == []
    assert "005930.KS:target" not in flags

    # 다시 돌파 → 다시 알림
    quotes["005930.KS"]["price"] = 90000
    assert [a["kind"] for a in evaluate_level_alerts(pf, quotes, flags)] == ["target"]


def test_level_alerts_stop():
    pf = load_portfolio(env_value=json.dumps(SAMPLE))
    flags = {}
    quotes = {"005930.KS": {"price": 59000, "change_pct": -5.0},
              "SOXL": {"price": 26.0, "change_pct": -4.0}}
    alerts = evaluate_level_alerts(pf, quotes, flags)
    kinds = sorted((a["position"].ticker, a["kind"]) for a in alerts)
    assert kinds == [("005930.KS", "stop"), ("SOXL", "stop")]
    assert evaluate_level_alerts(pf, quotes, flags) == []


def test_level_alert_format():
    pf = load_portfolio(env_value=json.dumps(SAMPLE))
    flags = {}
    quotes = {"005930.KS": {"price": 91000, "change_pct": 2.0}}
    a = evaluate_level_alerts(pf, quotes, flags)[0]
    msg = format_level_alert(a)
    assert "목표가 도달" in msg and "삼성전자" in msg
    assert "91,000원" in msg and "90,000원" in msg
    assert "+30.00%" in msg  # (91000-70000)/70000


def test_surge_alerts_once_per_day_per_direction():
    pf = load_portfolio(env_value=json.dumps(SAMPLE))
    now = datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc)  # 10:00 KST
    state = {}
    quotes = {
        "005930.KS": {"name": "삼성전자", "price": 73500, "change_pct": 3.5},
        "SOXL": {"name": "SOXL(반도체3X)", "price": 27.0, "change_pct": -5.5},
        "NVDA": {"name": "엔비디아", "price": 180.0, "change_pct": 5.1},
        "MU": {"name": "마이크론", "price": 100.0, "change_pct": 1.0},  # 기준 미달
    }
    alerts = check_surge_alerts(quotes, state, now, pf)
    got = sorted((a["ticker"], a["direction"]) for a in alerts)
    assert got == [("005930.KS", "up"), ("NVDA", "up"), ("SOXL", "down")]
    # 보유종목이면 position 포함
    assert next(a for a in alerts if a["ticker"] == "005930.KS")["position"] is not None

    # 같은 날 재호출 → 없음
    assert check_surge_alerts(quotes, state, now, pf) == []

    # 다음 날 → 다시 알림
    next_day = now + timedelta(days=1)
    alerts2 = check_surge_alerts(quotes, state, next_day, pf)
    assert len(alerts2) == 3
    # 이전 날짜 키 정리
    assert all("2026-12-22" not in k for k in state)


def test_surge_alert_format_contains_pnl():
    pf = load_portfolio(env_value=json.dumps(SAMPLE))
    a = {
        "ticker": "005930.KS", "name": "삼성전자",
        "quote": {"price": 73500, "change_pct": 3.5},
        "direction": "up", "threshold": 3.0,
        "position": pf.get("005930.KS"),
    }
    msg = format_surge_alert(a)
    assert "급등 알림" in msg and "+3.50%" in msg
    assert "평단 대비" in msg and "10주" in msg


def test_summary_lines_and_html_escape():
    data = {"positions": [
        {"ticker": "005930.KS", "name": "<삼성>&전자", "qty": 10, "avg_cost": 70000,
         "target_price": 90000},
        {"ticker": "SOXL", "name": "SOXL", "qty": 5, "avg_cost": 30.0},
    ]}
    pf = load_portfolio(env_value=json.dumps(data))
    quotes = {
        "005930.KS": {"price": 77000, "change_pct": 1.0},
        "SOXL": {"price": 36.0, "change_pct": 2.0},
    }
    now = datetime(2026, 12, 22, 0, 10, tzinfo=timezone.utc)
    lines = portfolio_summary_lines(pf, quotes, now)
    text = "\n".join(lines)
    assert "&lt;삼성&gt;&amp;전자" in text
    assert "<b>" in text
    assert "+10.00%" in text   # 삼성전자 평단 대비
    assert "+20.00%" in text   # SOXL 평단 대비
    assert "합계(국내)" in text and "합계(해외)" in text
    assert "목표 90,000원" in text
    # 시세 없는 종목 표시
    lines2 = portfolio_summary_lines(pf, {"005930.KS": quotes["005930.KS"]}, now)
    assert any("시세 없음" in l for l in lines2)
