# -*- coding: utf-8 -*-
"""Google News RSS 뉴스 수집 — 한국어 제목만, 중요도 키워드 정렬."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET

import requests

# 중요도 키워드 (제목에 많이 포함될수록 중요)
IMPORTANT_KW = [
    "급등", "급락", "폭등", "폭락", "급변", "급반등", "급반락",
    "실적", "어닝", "서프라이즈", "쇼크", "어닝쇼크", "깜짝실적",
    "금리", "연준", "Fed", "FOMC", "기준금리", "인상", "인하",
    "신고가", "52주", "역대최고", "사상최고", "신저가",
    "호재", "악재", "수급", "외국인", "기관", "대규모",
    "AI", "인공지능", "반도체", "HBM", "엔비디아", "마이크론",
    "삼성전자", "SK하이닉스", "한미반도체", "현대일렉트릭",
    "수출", "환율", "달러", "무역", "관세", "제재",
    "합병", "인수", "분할", "상장", "상폐", "감산", "증산",
    "주의", "경고", "위기", "붕괴", "충격", "공포",
]

NEWS_QUERIES_MARKET = [
    "반도체 주가 급등 급락",
    "코스피 코스닥 증시 속보",
    "미국 증시 나스닥 시황",
    "환율 달러 금리 연준",
    "SK하이닉스 삼성전자 뉴스",
]

NEWS_QUERIES_MORNING = [
    "미국 증시 간밤 시황 반도체",
    "코스피 코스닥 증시 오늘 전망",
    "반도체 주가 뉴스 SK하이닉스 삼성전자",
    "미국 나스닥 다우 S&P 시황",
    "환율 달러 원 금리 연준",
    "SOXL KORU 미국 ETF",
]


def score_news(title: str) -> int:
    """제목 중요도 점수 (중요 키워드 매칭 수)."""
    t = str(title).upper()
    return sum(1 for kw in IMPORTANT_KW if kw.upper() in t)


def _korean_ratio(title: str) -> float:
    return sum(1 for ch in title if "가" <= ch <= "힣") / max(len(title), 1)


def fetch_news(queries: list[str], max_age_hours: float = 1, per_query: int = 6,
               top_n: int | None = None, max_zero: int | None = None,
               now: datetime | None = None, get=None) -> list[dict]:
    """한국어 뉴스만 수집 → 중요도 내림차순 정렬.

    top_n을 주면 상위 top_n개만 반환한다. max_zero를 주면 중요도 0인 뉴스는
    그 개수까지만 포함한다.
    """
    get = get or requests.get
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now - timedelta(hours=max_age_hours)

    seen: set[str] = set()
    candidates: list[dict] = []

    for q in queries:
        url = f"https://news.google.com/rss/search?q={requests.utils.quote(q)}&hl=ko&gl=KR&ceid=KR:ko"
        try:
            r = get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
            if getattr(r, "status_code", 200) != 200:
                continue
            root = ET.fromstring(r.content)
            for item in root.findall(".//item")[:per_query]:
                title = (item.findtext("title") or "").strip()
                if not title or title in seen:
                    continue
                if _korean_ratio(title) < 0.2:   # 영어 기사 제외
                    continue
                pub = item.findtext("pubDate") or ""
                if pub:
                    try:
                        pub_dt = parsedate_to_datetime(pub).astimezone(timezone.utc)
                        if pub_dt < cutoff:
                            continue
                    except Exception:
                        pass
                seen.add(title)
                candidates.append({"title": title, "importance": score_news(title)})
        except Exception:
            continue

    candidates.sort(key=lambda x: -x["importance"])
    if top_n is None:
        return candidates

    result = []
    zero_count = 0
    for c in candidates:
        if c["importance"] == 0 and max_zero is not None:
            if zero_count >= max_zero:
                continue
            zero_count += 1
        result.append(c)
        if len(result) >= top_n:
            break
    return result


def importance_icon(score: int) -> str:
    if score >= 3:
        return "🔥"
    if score >= 1:
        return "⚡"
    return "📰"
