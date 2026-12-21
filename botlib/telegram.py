# -*- coding: utf-8 -*-
"""
텔레그램 공용 클라이언트.

- HTML parse_mode 사용 (종목명의 괄호·대괄호 때문에 Markdown보다 깨짐이 적음)
- 4096자 제한은 줄 경계 우선으로 분할
- 429(레이트리밋)·5xx·네트워크 오류는 지수 백오프 재시도
- HTML 파싱 실패(400) 시 평문으로 1회 재시도
- 예외 메시지에 API URL(봇 토큰 포함)이 찍히지 않도록 토큰을 마스킹
  (공개 리포의 Actions 로그는 누구나 볼 수 있으므로 중요)
"""
from __future__ import annotations

import html
import os
import re
import time

import requests

MAX_MESSAGE_LEN = 4000  # 텔레그램 한도 4096자보다 여유 있게


def esc(text) -> str:
    """HTML parse_mode용 이스케이프."""
    return html.escape(str(text), quote=False)


def strip_html(text: str) -> str:
    """태그 제거 + 엔티티 복원 (평문 폴백용)."""
    plain = re.sub(r"<[^>]+>", "", text)
    return html.unescape(plain)


def split_message(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    """줄 경계를 우선으로 limit 이하의 청크로 분할한다.

    한 줄이 limit보다 길면 그 줄만 강제로 나눈다.
    """
    if not text:
        return [""]
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    cur = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        add = line if not cur else "\n" + line
        if len(cur) + len(add) > limit:
            if cur:
                chunks.append(cur)
            cur = line
        else:
            cur += add
    if cur:
        chunks.append(cur)
    return chunks


class Telegram:
    """텔레그램 Bot API 래퍼.

    테스트에서는 session(requests 대체 객체)과 sleep을 주입해 네트워크 없이 검증한다.
    """

    def __init__(self, token: str | None = None, chat_id: str | None = None,
                 session=None, sleep=time.sleep, max_retries: int = 3):
        if token is None:
            token = os.environ.get("TG_BOT_TOKEN", "")
        if chat_id is None:
            chat_id = os.environ.get("TG_CHAT_ID", "")
        self.token = str(token).strip()
        self.chat_id = str(chat_id).strip()
        self.session = session or requests
        self.sleep = sleep
        self.max_retries = max(1, int(max_retries))

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _redact(self, text) -> str:
        s = str(text)
        if self.token:
            s = s.replace(self.token, "***")
        return s

    def _log(self, msg: str) -> None:
        print(self._redact(msg), flush=True)

    def _api(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.token}/{method}"

    def _request(self, method: str, *, json_body: dict | None = None,
                 params: dict | None = None, timeout: int = 10):
        """API 호출 + 재시도. (ok, data) 반환. 오류 문구는 토큰 마스킹."""
        last_err = "unknown error"
        for attempt in range(self.max_retries):
            try:
                if json_body is not None:
                    r = self.session.post(self._api(method), json=json_body, timeout=timeout)
                else:
                    r = self.session.get(self._api(method), params=params, timeout=timeout)
            except Exception as e:  # requests 예외 문자열에 URL(토큰)이 포함될 수 있음
                last_err = type(e).__name__
                self._log(f"TG {method} 네트워크 오류: {last_err} ({attempt + 1}/{self.max_retries})")
                if attempt < self.max_retries - 1:
                    self.sleep(1.0 * (attempt + 1))
                continue

            if r.status_code == 200:
                try:
                    return True, r.json()
                except Exception:
                    return True, {}

            if r.status_code == 429:
                wait = 1.0
                try:
                    wait = float(r.json().get("parameters", {}).get("retry_after", 1))
                except Exception:
                    pass
                wait = min(max(wait, 1.0), 30.0)
                last_err = "HTTP 429"
                self._log(f"TG {method} 레이트리밋(429) — {wait:.0f}초 대기")
                self.sleep(wait)
                continue

            if r.status_code >= 500:
                last_err = f"HTTP {r.status_code}"
                self._log(f"TG {method} 서버 오류 {last_err} ({attempt + 1}/{self.max_retries})")
                if attempt < self.max_retries - 1:
                    self.sleep(1.0 * (attempt + 1))
                continue

            body = ""
            try:
                body = r.text[:200]
            except Exception:
                pass
            return False, {"status": r.status_code, "text": self._redact(body)}

        return False, {"text": last_err}

    def _send_chunk(self, text: str, chat_id: str, parse_mode: str | None):
        body = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if parse_mode:
            body["parse_mode"] = parse_mode
        return self._request("sendMessage", json_body=body)

    def send(self, text: str, chat_id: str | None = None, parse_mode: str | None = "HTML") -> bool:
        """메시지 전송. 미설정이면 콘솔에 출력만 한다."""
        cid = str(chat_id if chat_id is not None else self.chat_id or "")
        if not self.token or not cid:
            print(f"[TG 미설정]\n{strip_html(text)[:500]}", flush=True)
            return False

        ok_all = True
        for chunk in split_message(text):
            ok, data = self._send_chunk(chunk, cid, parse_mode)
            if not ok and parse_mode and data.get("status") == 400:
                # HTML 엔티티 오류 등 → 태그 제거한 평문으로 1회 재시도
                ok, data = self._send_chunk(strip_html(chunk), cid, None)
            if not ok:
                self._log(f"TG 전송 실패: {data.get('status', '')} {str(data.get('text', ''))[:120]}")
                ok_all = False
        return ok_all

    def get_updates(self, offset: int = 0, timeout: int = 0, limit: int = 20) -> list:
        """텔레그램 수신 메시지 조회. 실패 시 빈 리스트."""
        if not self.token:
            return []
        ok, data = self._request(
            "getUpdates",
            params={"offset": offset, "timeout": timeout, "limit": limit},
        )
        if not ok:
            if data.get("status") == 409:
                self._log("TG getUpdates 409 — 웹훅이 설정돼 있으면 getUpdates를 쓸 수 없습니다")
            return []
        if isinstance(data, dict):
            result = data.get("result", [])
            return result if isinstance(result, list) else []
        return []

