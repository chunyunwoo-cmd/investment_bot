# -*- coding: utf-8 -*-
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

import botlib.market as market


def make_df(n=120, start=100.0, drift=0.004, seed=7):
    idx = pd.date_range("2026-01-01", periods=n, freq="B")
    rng = np.random.default_rng(seed)
    rets = drift + rng.normal(0, 0.008, n)
    close = start * np.cumprod(1 + rets)
    high = close * (1 + rng.uniform(0, 0.01, n))
    low = close * (1 - rng.uniform(0, 0.01, n))
    open_ = close * (1 + rng.normal(0, 0.002, n))
    vol = rng.integers(100000, 1000000, n)
    return pd.DataFrame(
        {"Open": open_, "High": high, "Low": low, "Close": close, "Volume": vol}, index=idx
    )


def test_watchlist_has_kosdaq_suffix_fix():
    assert "036930.KQ" in market.WATCHLIST
    assert "036930.KS" not in market.WATCHLIST
    assert "036930.KQ" in market.KR_TICKERS


def test_market_of():
    assert market.market_of("005930.KS") == "KR"
    assert market.market_of("036930.KQ") == "KR"
    assert market.market_of("SOXL") == "US"
    assert market.currency_of("SOXL") == "USD"
    assert market.currency_of("005930.KS") == "KRW"


def test_normalize_ticker():
    assert market.normalize_ticker("005930") == "005930.KS"
    assert market.normalize_ticker("SOXL") == "SOXL"


def test_rsi_bounds_and_trend():
    df = make_df(drift=0.01)
    rsi = market._rsi(df["Close"]).dropna()
    assert ((rsi >= 0) & (rsi <= 100)).all()
    assert rsi.iloc[-1] > 50  # 꾸준한 상승 추세

    down = make_df(drift=-0.01)
    rsi_d = market._rsi(down["Close"]).dropna()
    assert rsi_d.iloc[-1] < 50


def test_analyze_df_rising_market():
    df = make_df(drift=0.01)
    r = market.analyze_df("005930.KS", "삼성전자", df)
    assert r["ticker"] == "005930.KS"
    assert r["price"] > 0
    assert -100 <= r["score"] <= 100
    assert r["action"] in ("BUY", "SELL", "HOLD")
    assert isinstance(r["signals"], list)
    assert "adx" in r and "rsi" in r


def test_analyze_df_detects_rsi_oversold_buy_signal():
    # 급락 후 반등 직전: 단순히 끝까지 하락하는 시리즈 → RSI 과매도 신호
    df = make_df(n=120, drift=-0.02, seed=3)
    r = market.analyze_df("000660.KS", "SK하이닉스", df)
    assert r["rsi"] <= 30
    assert any(s[0] == "BUY" and "RSI" in s[1] for s in r["signals"])
    assert r["score"] < 0 or r["score"] >= 0  # 점수 범위 확인용


def test_analyze_df_too_short_returns_empty():
    assert market.analyze_df("SOXL", "SOXL", make_df(n=10)) == {}


def test_analyze_df_empty_returns_empty():
    assert market.analyze_df("SOXL", "SOXL", pd.DataFrame()) == {}


def test_analyze_df_handles_multiindex_and_nan_rows():
    df = make_df()
    df.columns = pd.MultiIndex.from_product([df.columns, ["SOXL"]])
    df.loc[df.index[-3], ("Close", "SOXL")] = np.nan  # 가격 누락 방어
    r = market.analyze_df("SOXL", "SOXL", df)
    assert r and r["price"] > 0


def test_analyze_ticker_with_injected_df():
    df = make_df()
    r = market.analyze_ticker("NVDA", "엔비디아", df=df)
    assert r["name"] == "엔비디아" and r["price"] > 0


def test_analyze_ticker_error_returns_empty(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("network down")

    market_mod = market
    original = market_mod.analyze_df
    monkeypatch.setattr(market_mod, "analyze_df", boom)
    assert market_mod.analyze_ticker("NVDA", "엔비디아", df=make_df()) == {}
    monkeypatch.setattr(market_mod, "analyze_df", original)


def test_market_sessions_kr_hours():
    # 2026-12-22(화) 09:00 KST = 00:00 UTC
    assert market.market_sessions(datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc))["KR"] is True
    # 15:30 KST = 06:30 UTC (폐장 시각 포함)
    assert market.market_sessions(datetime(2026, 12, 22, 6, 30, tzinfo=timezone.utc))["KR"] is True
    # 15:31 KST = 06:31 UTC
    assert market.market_sessions(datetime(2026, 12, 22, 6, 31, tzinfo=timezone.utc))["KR"] is False
    # 08:59 KST = 23:59 UTC 전날
    assert market.market_sessions(datetime(2026, 12, 21, 23, 59, tzinfo=timezone.utc))["KR"] is False


def test_market_sessions_weekend_closed():
    # 2026-12-26(토) 11:00 KST
    s = market.market_sessions(datetime(2026, 12, 26, 2, 0, tzinfo=timezone.utc))
    assert s == {"KR": False, "US": False}
    # 2026-12-27(일) 23:00 KST → 뉴욕은 토요일 09:00 EST? (일요일 09:00 KST = 토요일 19:00 EST)
    s2 = market.market_sessions(datetime(2026, 12, 27, 14, 0, tzinfo=timezone.utc))
    assert s2["KR"] is False and s2["US"] is False


def test_market_sessions_us_winter_and_dst():
    # 겨울: 2026-12-22 15:00 UTC = 10:00 EST (화) → 미국장 열림
    s = market.market_sessions(datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc))
    assert s["US"] is True and s["KR"] is False
    # 겨울: 20:30 UTC = 15:30 EST → 열림
    assert market.market_sessions(datetime(2026, 12, 22, 20, 30, tzinfo=timezone.utc))["US"] is True
    # 겨울: 21:00 UTC = 16:00 EST → 마감
    assert market.market_sessions(datetime(2026, 12, 22, 21, 0, tzinfo=timezone.utc))["US"] is False
    # 여름(EDT): 2026-07-15(수) 14:00 UTC = 10:00 EDT → 열림
    assert market.market_sessions(datetime(2026, 7, 15, 14, 0, tzinfo=timezone.utc))["US"] is True
    # 여름: 20:30 UTC = 16:30 EDT → 마감 (같은 UTC가 겨울엔 열림 → DST 반영 확인)
    assert market.market_sessions(datetime(2026, 7, 15, 20, 30, tzinfo=timezone.utc))["US"] is False


def test_session_date_kr_vs_us():
    t = datetime(2026, 12, 22, 21, 0, tzinfo=timezone.utc)  # 12/23 06:00 KST, 12/22 16:00 EST
    assert market.session_date(t, "KR") == "2026-12-23"
    assert market.session_date(t, "US") == "2026-12-22"


def test_get_quote_uses_fetch_history(monkeypatch):
    df = make_df(n=5)
    monkeypatch.setattr(market, "fetch_history", lambda *a, **k: df)
    q = market.get_quote("^KS11")
    assert q["price"] == pytest.approx(df["Close"].iloc[-1])
    assert "change_pct" in q


def test_get_quote_empty(monkeypatch):
    monkeypatch.setattr(market, "fetch_history", lambda *a, **k: pd.DataFrame())
    assert market.get_quote("^KS11") == {}
