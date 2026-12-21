# -*- coding: utf-8 -*-
"""
시세 조회·기술적 지표·장 시간 판별.

- yfinance 다운로드는 실패 시 재시도, NaN 종가 행 제거
- 기술적 지표는 pandas만으로 계산 (pandas-ta 불필요)
- 미국장 시간은 America/New_York 기준으로 판별 → 서머타임(DST) 자동 반영
"""
from __future__ import annotations

import time
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

KST = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")

# 관심 종목 (yfinance 티커: 코스피 .KS / 코스닥 .KQ / 미국은 접미사 없음)
WATCHLIST = {
    # 국내
    "005930.KS": "삼성전자",
    "000660.KS": "SK하이닉스",
    "267260.KS": "현대일렉트릭",
    "011070.KS": "LG이노텍",
    "042700.KS": "한미반도체",
    "036930.KQ": "주성엔지니어링",   # 코스닥 → .KQ (기존 .KS는 'No data found' 원인)
    "066570.KS": "LG전자",
    "012330.KS": "현대모비스",
    "307950.KS": "현대오토에버",
    "009150.KS": "삼성전기",
    "034730.KS": "SK",
    # 해외
    "SOXL": "SOXL(반도체3X)",
    "KORU": "KORU(한국3X)",
    "MU": "마이크론",
    "NVDA": "엔비디아",
    "AMD": "AMD",
}

KR_TICKERS = {k: v for k, v in WATCHLIST.items() if k.endswith((".KS", ".KQ"))}
US_TICKERS = {k: v for k, v in WATCHLIST.items() if k not in KR_TICKERS}

# 이름/별칭 → 티커 (긴 이름 우선으로 매칭)
NAME_ALIASES = {
    "삼성전자": "005930.KS",
    "SK하이닉스": "000660.KS", "하이닉스": "000660.KS",
    "현대일렉트릭": "267260.KS", "일렉트릭": "267260.KS",
    "LG이노텍": "011070.KS", "이노텍": "011070.KS",
    "한미반도체": "042700.KS",
    "주성엔지니어링": "036930.KQ", "주성": "036930.KQ",
    "LG전자": "066570.KS",
    "현대모비스": "012330.KS", "모비스": "012330.KS",
    "현대오토에버": "307950.KS", "오토에버": "307950.KS",
    "삼성전기": "009150.KS",
    "SK": "034730.KS",
    "SOXL": "SOXL", "솩슬": "SOXL", "반도체3X": "SOXL",
    "KORU": "KORU", "코루": "KORU", "한국3X": "KORU",
    "마이크론": "MU", "MU": "MU",
    "엔비디아": "NVDA", "NVDA": "NVDA",
    "AMD": "AMD",
}


def market_of(ticker: str) -> str:
    """티커가 속한 시장: 'KR' 또는 'US'."""
    t = str(ticker).upper()
    if t.endswith((".KS", ".KQ")):
        return "KR"
    return "US"


def currency_of(ticker: str) -> str:
    return "KRW" if market_of(ticker) == "KR" else "USD"


def normalize_ticker(ticker: str) -> str:
    """6자리 숫자 코드 → .KS 접미사."""
    t = str(ticker).strip().upper()
    if t.isdigit() and len(t) == 6:
        return t + ".KS"
    return t


def now_kst(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(KST)


def market_sessions(now: datetime | None = None) -> dict:
    """현재 정규장 개장 여부 {'KR': bool, 'US': bool}. 주말 제외, 미국 DST 반영.

    주의: 한국/미국 공휴일은 판별하지 않는다 (휴장일엔 직전 종가로 계산됨).
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    kst = now.astimezone(KST)
    ny = now.astimezone(NY)
    kr_open = kst.weekday() < 5 and dtime(9, 0) <= kst.time() <= dtime(15, 30)
    us_open = ny.weekday() < 5 and dtime(9, 30) <= ny.time() < dtime(16, 0)
    return {"KR": kr_open, "US": us_open}


def session_date(now: datetime | None, market: str) -> str:
    """해당 시장의 '오늘' 날짜(YYYY-MM-DD). KR은 KST, US는 뉴욕 날짜."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    tz = KST if market == "KR" else NY
    return now.astimezone(tz).strftime("%Y-%m-%d")


# ── 기술적 지표 (순수 pandas) ──────────────────────────────
def _rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    g = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    l = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + g / l.replace(0, np.nan))


def _macd_hist(c: pd.Series) -> pd.Series:
    m = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    return m - m.ewm(span=9, adjust=False).mean()


def _bb(c: pd.Series, n: int = 20):
    m = c.rolling(n).mean()
    s = c.rolling(n).std()
    return m - 2 * s, m + 2 * s


def _adx(h: pd.Series, l: pd.Series, c: pd.Series, n: int = 14) -> pd.Series:
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    dp = (h - h.shift()).clip(lower=0)
    dm = (l.shift() - l).clip(lower=0)
    dp = dp.where(dp > dm, 0)
    dm = dm.where(dm > dp, 0)
    atr = tr.ewm(alpha=1 / n, adjust=False).mean()
    di_p = 100 * dp.ewm(alpha=1 / n, adjust=False).mean() / atr.replace(0, np.nan)
    di_m = 100 * dm.ewm(alpha=1 / n, adjust=False).mean() / atr.replace(0, np.nan)
    dx = 100 * (di_p - di_m).abs() / (di_p + di_m).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def _stoch(h: pd.Series, l: pd.Series, c: pd.Series, k: int = 14, d: int = 3):
    lo = l.rolling(k).min()
    hi = h.rolling(k).max()
    k_line = 100 * (c - lo) / (hi - lo).replace(0, np.nan)
    d_line = k_line.rolling(d).mean()
    return k_line, d_line


def _clean_df(df: pd.DataFrame) -> pd.DataFrame:
    """MultiIndex 컬럼 평탄화 + 대소문자/숫자 정리 + NaN 행 제거."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    need = ["Close", "High", "Low"]
    for col in need:
        if col not in df.columns:
            return pd.DataFrame()
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=need)
    try:
        df = df.sort_index()
    except Exception:
        pass
    return df


def _f(v, default: float = 0.0) -> float:
    try:
        f = float(v)
        return default if (np.isnan(f) or np.isinf(f)) else f
    except Exception:
        return default


def analyze_df(ticker: str, name: str, df: pd.DataFrame) -> dict:
    """OHLC 데이터프레임 → {score, action, signals, price, change_pct, rsi, adx, ...}."""
    try:
        df = _clean_df(df)
        if df.empty or len(df) < 30:
            return {}
        c, h, l = df["Close"], df["High"], df["Low"]

        rsi_s = _rsi(c)
        macdh_s = _macd_hist(c)
        bbl_s, bbu_s = _bb(c)
        adx_s = _adx(h, l, c)
        sma5 = c.rolling(5).mean()
        sma20 = c.rolling(20).mean()
        sma60 = c.rolling(60).mean()

        price = _f(c.iloc[-1], np.nan)
        prev = _f(c.iloc[-2], np.nan)
        if np.isnan(price) or np.isnan(prev) or prev == 0:
            return {}
        chg = (price - prev) / prev * 100

        rsi = _f(rsi_s.iloc[-1], np.nan)
        mh = _f(macdh_s.iloc[-1], np.nan)
        pmh = _f(macdh_s.iloc[-2], np.nan)
        bbl = _f(bbl_s.iloc[-1], np.nan)
        bbu = _f(bbu_s.iloc[-1], np.nan)
        adx = _f(adx_s.iloc[-1], 0.0)
        s5 = _f(sma5.iloc[-1], np.nan)
        s20 = _f(sma20.iloc[-1], np.nan)
        s60 = _f(sma60.iloc[-1], np.nan)
        ps5 = _f(sma5.iloc[-2], np.nan)
        ps20 = _f(sma20.iloc[-2], np.nan)

        mult = 1.2 if adx >= 30 else (1.0 if adx >= 20 else 0.7)
        score = 0
        sigs: list[tuple[str, str]] = []

        if not np.isnan(rsi):
            if rsi <= 30:
                score += int(25 * mult)
                sigs.append(("BUY", f"RSI 과매도 {rsi:.0f}"))
            elif rsi >= 70:
                score -= int(25 * mult)
                sigs.append(("SELL", f"RSI 과매수 {rsi:.0f}"))

        if not np.isnan(mh) and not np.isnan(pmh):
            if mh > 0 and pmh <= 0:
                score += int(20 * mult)
                sigs.append(("BUY", "MACD 상향반전"))
            elif mh < 0 and pmh >= 0:
                score -= int(20 * mult)
                sigs.append(("SELL", "MACD 하향반전"))
            elif mh > 0:
                score += int(10 * mult)
            else:
                score -= int(10 * mult)

        if not np.isnan(bbl) and not np.isnan(bbu):
            if price <= bbl * 1.005:
                score += 15
                sigs.append(("BUY", "볼린저 하단"))
            elif price >= bbu * 0.995:
                score -= 15
                sigs.append(("SELL", "볼린저 상단"))

        if not (np.isnan(s5) or np.isnan(s20) or np.isnan(s60)):
            if s5 > s20 > s60:
                score += int(20 * mult)
            elif s5 < s20 < s60:
                score -= int(20 * mult)
        if not (np.isnan(ps5) or np.isnan(ps20) or np.isnan(s5) or np.isnan(s20)):
            if ps5 <= ps20 and s5 > s20:
                sigs.append(("BUY", "골든크로스"))
            elif ps5 >= ps20 and s5 < s20:
                sigs.append(("SELL", "데드크로스"))

        score = max(-100, min(100, score))
        action = "BUY" if score >= 30 else ("SELL" if score <= -30 else "HOLD")

        return {
            "ticker": ticker, "name": name,
            "price": price, "change_pct": round(chg, 2),
            "score": score, "action": action,
            "signals": sigs, "adx": round(adx, 1),
            "rsi": round(rsi, 1) if not np.isnan(rsi) else 0,
            "bbl": round(bbl, 2) if not np.isnan(bbl) else 0,
            "bbu": round(bbu, 2) if not np.isnan(bbu) else 0,
            "sma5": round(s5, 1) if not np.isnan(s5) else 0,
            "sma20": round(s20, 1) if not np.isnan(s20) else 0,
            "sma60": round(s60, 1) if not np.isnan(s60) else 0,
        }
    except Exception as e:
        print(f"  [{name}] 분석 오류: {type(e).__name__}", flush=True)
        return {}


def fetch_history(ticker: str, period: str = "6mo", retries: int = 2,
                  sleep=time.sleep) -> pd.DataFrame:
    """yfinance 시세 다운로드. 실패 시 재시도, 모두 실패하면 빈 DataFrame."""
    try:
        import yfinance as yf
    except ImportError:
        print("  yfinance가 설치되지 않았습니다", flush=True)
        return pd.DataFrame()

    for attempt in range(retries + 1):
        try:
            df = yf.download(
                ticker, period=period, progress=False, auto_adjust=True,
                timeout=15, threads=False,
            )
            if df is not None and not df.empty:
                return df
        except Exception as e:
            print(f"  [{ticker}] 시세 오류: {type(e).__name__}", flush=True)
        if attempt < retries:
            sleep(1.0 * (attempt + 1))
    return pd.DataFrame()


def analyze_ticker(ticker: str, name: str, df: pd.DataFrame | None = None) -> dict:
    """종목 분석. df를 주면 다운로드 없이 그 데이터로 분석(테스트용)."""
    try:
        if df is None:
            df = fetch_history(ticker)
        return analyze_df(ticker, name, df)
    except Exception as e:
        print(f"  [{name}] 분석 오류: {type(e).__name__}", flush=True)
        return {}


def get_quote(ticker: str) -> dict:
    """지수 등 가벼운 현재가/등락률 조회: {'price', 'change_pct'} 또는 {}."""
    df = _clean_df(fetch_history(ticker, period="5d", retries=1))
    if df.empty or len(df) < 1:
        return {}
    price = _f(df["Close"].iloc[-1], np.nan)
    prev = _f(df["Close"].iloc[-2], np.nan) if len(df) > 1 else price
    if np.isnan(price) or np.isnan(prev) or prev == 0:
        return {}
    return {"price": price, "change_pct": round((price - prev) / prev * 100, 2)}
