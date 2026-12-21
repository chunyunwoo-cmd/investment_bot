# -*- coding: utf-8 -*-
"""
market_bot_gha.py — GitHub Actions 투자봇 (10분마다 실행)
기능:
  - 텔레그램 명령 응답 (시황/포트폴리오/뉴스/종목 분석)
  - 장중 신호 감지 → 텔레그램 알림 (한국장·미국장 각각 해당 시장 종목만)
  - 보유종목(PORTFOLIO_JSON) 평단 대비 수익률·목표가/손절가 도달 알림
  - 관심종목 급등락 알림 (±3% 국내 / ±5% 해외, 종목·방향·날짜당 1회)
  - 속보 뉴스 (한국어·중요도 순)
의존성: yfinance pandas numpy requests

보안: 토큰·chat id·보유 수량/평단가는 코드에 없다. GitHub Secrets로만 주입한다.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8")

from botlib.market import (  # noqa: E402
    KST, KR_TICKERS, US_TICKERS, WATCHLIST, NAME_ALIASES,
    analyze_ticker, market_of, market_sessions, normalize_ticker,
)
from botlib.news import NEWS_QUERIES_MARKET, fetch_news, importance_icon  # noqa: E402
from botlib.portfolio import (  # noqa: E402
    Portfolio, check_surge_alerts, evaluate_level_alerts, fmt_price,
    format_level_alert, format_surge_alert, load_portfolio,
    portfolio_summary_lines, position_metrics, signed_money,
)
from botlib.telegram import Telegram, esc  # noqa: E402

STATE_FILE = os.environ.get("MARKET_STATE_FILE", "market_state.json")


def _env_float(name: str):
    raw = os.environ.get(name, "").strip().strip("\ufeff")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


# 구버전 호환: KORU_AVG_COST 시크릿이 있으면 KORU 평단으로 사용 (없으면 PORTFOLIO_JSON 사용)
KORU_AVG_COST = _env_float("KORU_AVG_COST")


# ── 상태 관리 ─────────────────────────────────────────────────
def _default_state() -> dict:
    return {
        "last_update_id": 0,
        "sent_alerts": {},
        "seen_news": [],
        "portfolio_flags": {},
        "surge": {},
        "last_quote_time": "",
    }


def load_state(path: str | None = None) -> dict:
    path = path or STATE_FILE
    state = _default_state()
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                state.update(loaded)
        except Exception:
            pass
    # 타입 방어
    if not isinstance(state.get("sent_alerts"), dict):
        state["sent_alerts"] = {}
    if not isinstance(state.get("seen_news"), list):
        state["seen_news"] = []
    if not isinstance(state.get("portfolio_flags"), dict):
        state["portfolio_flags"] = {}
    if not isinstance(state.get("surge"), dict):
        state["surge"] = {}
    return state


def save_state(state: dict, path: str | None = None) -> None:
    path = path or STATE_FILE
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


# ── 공용 헬퍼 ─────────────────────────────────────────────────
def cooldown_active(prev: dict, action: str, now: datetime, cooldown_sec: int) -> bool:
    """같은 방향 신호가 쿨다운(초) 이내에 이미 발송됐는지."""
    if not isinstance(prev, dict) or prev.get("action") != action:
        return False
    last_time = prev.get("time", "")
    if not last_time:
        return False
    try:
        last_dt = datetime.fromisoformat(last_time)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        elapsed = (now - last_dt).total_seconds()   # .seconds는 일(day) 성분을 무시 → total_seconds 사용
        return 0 <= elapsed < cooldown_sec
    except Exception:
        return False


def kst_hm(now: datetime) -> str:
    return now.astimezone(KST).strftime("%H:%M")


def fmt_analysis(r: dict, position=None, avg_cost_sub=None) -> str:
    """분석 결과 → 텔레그램 HTML 메시지."""
    is_usd = market_of(r["ticker"]) == "US"
    cur = "USD" if is_usd else "KRW"
    price_str = fmt_price(r["price"], cur)
    action_icon = {"BUY": "📈", "SELL": "📉", "HOLD": "➖"}.get(r["action"], "➖")
    lines = [
        f"{action_icon} <b>{esc(r['name'])}</b> <code>{r['action']}</code> · 점수 <b>{r['score']:+d}</b>",
        f"현재가 {price_str} ({r['change_pct']:+.2f}%)",
        f"RSI {r['rsi']} · ADX {r['adx']}",
    ]
    if position is not None:
        m = position_metrics(position, r["price"], r["change_pct"])
        pcur = position.currency
        lines.append(
            f"📌 평단 {fmt_price(position.avg_cost, pcur)} 대비 <b>{m['pnl_pct']:+.2f}%</b> "
            f"· 평가손익 {signed_money(m['pnl'], pcur)}"
        )
        tgt = position.resolved_target()
        stp = position.resolved_stop()
        if tgt:
            lines.append(f"🎯 목표 {fmt_price(tgt, pcur)} ({(tgt / position.avg_cost - 1) * 100:+.1f}%)")
        if stp:
            lines.append(f"🛑 손절 {fmt_price(stp, pcur)} ({(stp / position.avg_cost - 1) * 100:+.1f}%)")
    elif avg_cost_sub and r["ticker"] == "KORU":
        pnl = (r["price"] - avg_cost_sub) / avg_cost_sub * 100
        lines.append(f"📌 평단 ${avg_cost_sub:.2f} 대비 <b>{pnl:+.2f}%</b>")

    for s_type, s_txt in r["signals"][:3]:
        lines.append(f"{'↑' if s_type == 'BUY' else '↓'} {esc(s_txt)}")
    return "\n".join(lines)


def _position_for(ticker: str, portfolio: Portfolio | None):
    return portfolio.get(ticker) if portfolio else None


def _name_for(ticker: str, portfolio: Portfolio | None) -> str:
    pos = _position_for(ticker, portfolio)
    if pos:
        return pos.name
    return WATCHLIST.get(ticker, ticker)


# ── 신호 알림 ─────────────────────────────────────────────────
def run_signal_check(state: dict, tickers=None, tg: Telegram | None = None,
                     now: datetime | None = None, cooldown_sec: int = 1800,
                     min_score: int = 40, min_adx: float = 18,
                     portfolio: Portfolio | None = None,
                     quotes: dict | None = None) -> dict:
    """지정 종목 신호 체크 → 강한 신호만 텔레그램 발송.

    quotes(dict)를 넘기면 분석한 현재가/등락률을 채워 돌려준다(보유종목 알림 재사용).
    """
    now = now or datetime.now(timezone.utc)
    tg = tg or Telegram()
    quotes = quotes if quotes is not None else {}
    sent_alerts = dict(state.get("sent_alerts", {}))
    hm = kst_hm(now)

    if tickers is None:
        items = list(WATCHLIST.items())
    elif isinstance(tickers, dict):
        items = list(tickers.items())
    else:
        items = [(t, _name_for(t, portfolio)) for t in tickers]

    for ticker, name in items:
        print(f"  [{name}] 분석중...", flush=True)
        r = analyze_ticker(ticker, name)
        if not r:
            continue
        quotes[ticker] = {
            "name": name, "price": r["price"], "change_pct": r["change_pct"],
            "score": r["score"], "action": r["action"], "adx": r["adx"], "rsi": r["rsi"],
        }

        score, action, adx = r["score"], r["action"], r["adx"]
        if abs(score) < min_score or adx < min_adx:
            sent_alerts.pop(ticker, None)   # 약해지면 쿨다운 초기화
            continue

        if cooldown_active(sent_alerts.get(ticker, {}), action, now, cooldown_sec):
            continue

        pos = _position_for(ticker, portfolio)
        msg = f"⚡ <b>[{hm} KST] 신호 발생!</b>\n{fmt_analysis(r, pos, KORU_AVG_COST)}"
        tg.send(msg)
        sent_alerts[ticker] = {"action": action, "time": now.isoformat()}
        print(f"  [{name}] 알림 발송: {action} ({score}점)", flush=True)

    state["sent_alerts"] = sent_alerts
    state["last_quote_time"] = now.isoformat()
    return state


def run_portfolio_alerts(state: dict, quotes: dict, portfolio: Portfolio | None,
                         tg: Telegram | None = None, now: datetime | None = None) -> dict:
    """보유종목 목표가/손절가 도달 + 관심종목 급등락 알림."""
    if not portfolio:
        return state
    now = now or datetime.now(timezone.utc)
    tg = tg or Telegram()

    flags = dict(state.get("portfolio_flags", {}))
    level_alerts = evaluate_level_alerts(portfolio, quotes, flags)
    state["portfolio_flags"] = flags

    surge_state = dict(state.get("surge", {}))
    surge_alerts = check_surge_alerts(quotes, surge_state, now, portfolio)
    state["surge"] = surge_state

    for a in level_alerts:
        tg.send(format_level_alert(a))
        print(f"  [{a['position'].name}] {a['kind']} 알림 발송", flush=True)
    for a in surge_alerts:
        tg.send(format_surge_alert(a))
        print(f"  [{a['name']}] 급등락({a['direction']}) 알림 발송", flush=True)
    return state


# ── 뉴스 속보 체크 ────────────────────────────────────────────
def run_news_check(state: dict, tg: Telegram | None = None,
                   now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    tg = tg or Telegram()

    seen_list = [str(t) for t in state.get("seen_news", [])]
    seen_set = set(seen_list)
    news = fetch_news(NEWS_QUERIES_MARKET, max_age_hours=1, top_n=5, max_zero=2, now=now)
    new_items = [n for n in news if n["title"] not in seen_set]

    if new_items:
        hm = kst_hm(now)
        lines = [f"📰 <b>[{hm} KST] 속보</b>"]
        for n in new_items[:5]:
            title = n["title"]
            short = title if len(title) <= 70 else title[:70] + "…"
            lines.append(f"{importance_icon(n['importance'])} {esc(short)}")
        tg.send("\n".join(lines))
        for n in new_items:
            if n["title"] not in seen_set:
                seen_list.append(n["title"])
                seen_set.add(n["title"])
        # 순서 유지하며 최근 200개만 남김
        state["seen_news"] = seen_list[-200:]
        print(f"  속보 {len(new_items)}건 발송", flush=True)
    else:
        print("  새 뉴스 없음", flush=True)

    return state


# ── 텔레그램 명령 처리 ─────────────────────────────────────────
def parse_ticker_from_text(text: str) -> str | None:
    """메시지에서 종목명/티커 추출. 긴 이름 우선, 영문은 단어 경계로 매칭."""
    up = str(text).upper().strip()
    for key in sorted(NAME_ALIASES, key=len, reverse=True):
        k = key.upper()
        if k.isascii():
            if re.search(r"(?<![A-Z0-9])" + re.escape(k) + r"(?![A-Z0-9])", up):
                return NAME_ALIASES[key]
        elif k in up:
            return NAME_ALIASES[key]
    m = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    if m:
        return normalize_ticker(m.group(1))
    return None


def _all_tickers(portfolio: Portfolio | None) -> list[str]:
    """관심종목 + 보유종목(중복 제거, 순서 유지)."""
    out = list(WATCHLIST.keys())
    if portfolio:
        for t in portfolio.tickers():
            if t not in out:
                out.append(t)
    return out


HELP_TEXT = (
    "📌 <b>사용법</b>\n"
    "• 종목명/티커 입력 → 즉시 분석 (예: <code>삼성전자</code>, <code>SK하이닉스</code>, <code>SOXL</code>, <code>NVDA</code>)\n"
    "• <code>시황</code> → 전체 관심종목 스캔\n"
    "• <code>포트폴리오</code> → 보유종목 수익률 요약\n"
    "• <code>뉴스</code> → 최신 속보\n"
    "• <code>도움</code> → 이 안내"
)


def _analyze_many(tickers: list[str], portfolio: Portfolio | None) -> dict:
    quotes = {}
    for t in tickers:
        r = analyze_ticker(t, _name_for(t, portfolio))
        if not r:
            continue
        quotes[t] = {
            "name": r["name"], "price": r["price"], "change_pct": r["change_pct"],
            "score": r["score"], "action": r["action"], "adx": r["adx"], "rsi": r["rsi"],
        }
    return quotes


def handle_telegram_commands(state: dict, tg: Telegram | None = None,
                             now: datetime | None = None,
                             portfolio: Portfolio | None = None) -> dict:
    """텔레그램 수신 메시지 처리. 등록된 TG_CHAT_ID의 메시지만 응답한다."""
    now = now or datetime.now(timezone.utc)
    tg = tg or Telegram()
    if portfolio is None:
        portfolio = load_portfolio()

    offset = int(state.get("last_update_id", 0) or 0) + 1
    updates = tg.get_updates(offset)
    if not updates:
        return state

    hm = kst_hm(now)
    allowed_chat = str(tg.chat_id or "").strip()

    for upd in updates:
        try:
            upd_id = int(upd.get("update_id", 0))
            if upd_id >= int(state.get("last_update_id", 0) or 0):
                state["last_update_id"] = upd_id
        except Exception:
            pass

        msg = upd.get("message") or upd.get("edited_message") or {}
        text = str(msg.get("text") or "").strip()
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if not text:
            continue

        # 보안: TG_CHAT_ID 이외의 채팅에서 온 명령은 무시 (응답조차 하지 않음)
        if allowed_chat and chat_id != allowed_chat:
            print(f"  TG 무시: 허용되지 않은 chat ({chat_id[:4]}…) — {text[:30]}", flush=True)
            continue

        print(f"  TG 수신: {text[:50]}", flush=True)
        up = text.upper()

        # 도움말
        if any(k in up for k in ["도움", "HELP", "사용법", "명령어"]):
            tg.send(HELP_TEXT, chat_id)

        # 보유종목 수익률
        elif any(k in up for k in ["포트폴리오", "수익률", "보유종목", "내주식", "잔고"]):
            if not portfolio or not portfolio.positions:
                tg.send(
                    "보유종목이 설정되지 않았습니다.\n"
                    "GitHub 저장소 Secrets에 <code>PORTFOLIO_JSON</code>을 등록해 주세요.",
                    chat_id,
                )
                continue
            tg.send("⏳ 보유종목 시세 조회 중...", chat_id)
            quotes = _analyze_many(portfolio.tickers(), portfolio)
            tg.send("\n".join(portfolio_summary_lines(portfolio, quotes, now)), chat_id)

        # 전체 시황
        elif any(k in up for k in ["시황", "전체", "스캔", "모두"]):
            tg.send("⏳ 전체 종목 분석 중... (약 30초)", chat_id)
            quotes = _analyze_many(_all_tickers(portfolio), portfolio)
            if not quotes:
                tg.send("데이터를 가져올 수 있는 종목이 없습니다.", chat_id)
                continue
            lines = [f"📊 <b>[{hm} KST] 전체 시황</b>"]
            for t, q in sorted(quotes.items(), key=lambda kv: -abs(kv[1]["score"])):
                icon = {"BUY": "📈", "SELL": "📉", "HOLD": "➖"}.get(q["action"], "➖")
                cur = "USD" if market_of(t) == "US" else "KRW"
                pos = _position_for(t, portfolio)
                pnl = ""
                if pos:
                    m = position_metrics(pos, q["price"], q["change_pct"])
                    pnl = f" · 평단 대비 {m['pnl_pct']:+.1f}%"
                lines.append(
                    f"{icon} {esc(q['name'])} <b>{q['score']:+d}점</b> "
                    f"{fmt_price(q['price'], cur)} ({q['change_pct']:+.2f}%){pnl}"
                )
            tg.send("\n".join(lines), chat_id)

        # 뉴스
        elif any(k in up for k in ["뉴스", "속보", "NEWS"]):
            news = fetch_news(NEWS_QUERIES_MARKET, max_age_hours=3, top_n=8, max_zero=4, now=now)
            if news:
                lines = [f"📰 <b>[{hm} KST] 최신 뉴스</b>"]
                for n in news:
                    title = n["title"]
                    short = title if len(title) <= 70 else title[:70] + "…"
                    lines.append(f"{importance_icon(n['importance'])} {esc(short)}")
                tg.send("\n".join(lines), chat_id)
            else:
                tg.send("최근 3시간 내 새 뉴스가 없습니다.", chat_id)

        # 종목 분석 (보유종목이면 평단·목표·손절 함께 표시)
        else:
            ticker = parse_ticker_from_text(text)
            if not ticker:
                tg.send(HELP_TEXT, chat_id)
                continue
            pos = _position_for(ticker, portfolio)
            name = _name_for(ticker, portfolio)
            tg.send(f"⏳ {esc(name)} 분석 중...", chat_id)
            r = analyze_ticker(ticker, name)
            if r:
                tg.send(f"📊 <b>[{hm} KST]</b>\n{fmt_analysis(r, pos, KORU_AVG_COST)}", chat_id)
            else:
                tg.send(f"{esc(name)} 데이터를 가져올 수 없습니다.", chat_id)

    return state


# ── 메인 ─────────────────────────────────────────────────────
def main():
    now = datetime.now(timezone.utc)
    kst = now.astimezone(KST)
    print(f"[{kst.strftime('%H:%M')} KST] 마켓봇 실행", flush=True)

    state = load_state()
    tg = Telegram()
    portfolio = load_portfolio()

    # 1) 텔레그램 명령 처리 (항상)
    print("▷ 텔레그램 명령 처리...", flush=True)
    state = handle_telegram_commands(state, tg, now, portfolio)

    # 2) 장중 신호 체크 — 해당 시장의 정규장 시간일 때만 그 시장 종목을 본다
    sessions = market_sessions(now)
    quotes: dict = {}
    if sessions["KR"] or sessions["US"]:
        tickers = []
        if sessions["KR"]:
            tickers += list(KR_TICKERS.keys())
            tickers += portfolio.tickers("KR")
        if sessions["US"]:
            tickers += list(US_TICKERS.keys())
            tickers += portfolio.tickers("US")
        # 중복 제거(순서 유지)
        tickers = list(dict.fromkeys(tickers))
        which = "+".join(k for k in ("KR", "US") if sessions[k])
        print(f"▷ 장중 신호 체크 ({which}, {len(tickers)}종목)...", flush=True)
        state = run_signal_check(state, tickers, tg, now, portfolio=portfolio, quotes=quotes)
        state = run_portfolio_alerts(state, quotes, portfolio, tg, now)
    else:
        print("▷ 장외 — 정규장 신호 체크 생략", flush=True)

    # 3) 뉴스 속보 (매 실행마다)
    print("▷ 속보 뉴스 체크...", flush=True)
    state = run_news_check(state, tg, now)

    save_state(state)
    print("완료", flush=True)


if __name__ == "__main__":
    main()
