# -*- coding: utf-8 -*-
import pytest

from botlib.telegram import Telegram, esc, split_message, strip_html


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"ok": True}
        self.text = text or str(self._payload)

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.posts = []
        self.gets = []

    def post(self, url, json=None, timeout=None):
        self.posts.append({"url": url, "json": json, "timeout": timeout})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def get(self, url, params=None, timeout=None):
        self.gets.append({"url": url, "params": params, "timeout": timeout})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_esc_escapes_html():
    assert esc("<b>&삼성</b>") == "&lt;b&gt;&amp;삼성&lt;/b&gt;"


def test_strip_html():
    assert strip_html("<b>삼성 &amp; 하이닉스</b>") == "삼성 & 하이닉스"


def test_split_message_short():
    assert split_message("hello") == ["hello"]


def test_split_message_prefers_line_boundaries():
    lines = [f"line {i:03d} " + "x" * 50 for i in range(200)]
    text = "\n".join(lines)
    chunks = split_message(text, limit=1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks) == text
    # 모든 청크가 줄 경계에서 시작/끝남
    for c in chunks:
        assert not c.startswith(" ") and not c.endswith(" ")


def test_split_message_hard_splits_long_line():
    text = "a" * 2500
    chunks = split_message(text, limit=1000)
    assert [len(c) for c in chunks] == [1000, 1000, 500]
    assert "".join(chunks) == text


def test_send_html_success():
    sess = FakeSession([FakeResponse(200, {"ok": True, "result": {"message_id": 1}})])
    tg = Telegram(token="123:ABC", chat_id="555", session=sess, sleep=lambda s: None)
    assert tg.send("<b>안녕</b>") is True
    assert len(sess.posts) == 1
    body = sess.posts[0]["json"]
    assert body["chat_id"] == "555"
    assert body["parse_mode"] == "HTML"
    assert body["text"] == "<b>안녕</b>"
    assert sess.posts[0]["url"].endswith("/bot123:ABC/sendMessage")


def test_send_falls_back_to_plain_on_400():
    sess = FakeSession([
        FakeResponse(400, {"ok": False, "description": "can't parse entities"}, "Bad Request"),
        FakeResponse(200, {"ok": True}),
    ])
    tg = Telegram(token="123:ABC", chat_id="555", session=sess, sleep=lambda s: None)
    assert tg.send("<b>삼성 & 하이닉스</b>") is True
    assert "parse_mode" not in sess.posts[1]["json"]
    assert sess.posts[1]["json"]["text"] == "삼성 & 하이닉스"


def test_send_retries_429_with_retry_after():
    sleeps = []
    sess = FakeSession([
        FakeResponse(429, {"ok": False, "parameters": {"retry_after": 2}}, "Too Many Requests"),
        FakeResponse(200, {"ok": True}),
    ])
    tg = Telegram(token="123:ABC", chat_id="555", session=sess, sleep=sleeps.append)
    assert tg.send("hi") is True
    assert 2.0 in sleeps
    assert len(sess.posts) == 2


def test_send_retries_5xx_then_succeeds():
    sleeps = []
    sess = FakeSession([FakeResponse(502, {}, "bad gateway"), FakeResponse(200, {"ok": True})])
    tg = Telegram(token="123:ABC", chat_id="555", session=sess, sleep=sleeps.append)
    assert tg.send("hi") is True
    assert sleeps  # 백오프 대기


def test_send_network_error_does_not_leak_token(capsys):
    token = "123456789:SECRET_TOKEN_VALUE_abcdefghijklmnop"
    sess = FakeSession([RuntimeError(f"connection failed for https://api.telegram.org/bot{token}/sendMessage")])
    tg = Telegram(token=token, chat_id="555", session=sess, sleep=lambda s: None, max_retries=1)
    assert tg.send("hi") is False
    out = capsys.readouterr().out
    assert token not in out


def test_send_unconfigured_prints_only(capsys):
    tg = Telegram(token="", chat_id="")
    assert tg.send("<b>테스트</b>") is False
    out = capsys.readouterr().out
    assert "테스트" in out
    assert "<b>" not in out


def test_send_splits_long_message():
    sess = FakeSession([FakeResponse(200, {"ok": True}) for _ in range(3)])
    tg = Telegram(token="123:ABC", chat_id="555", session=sess, sleep=lambda s: None)
    text = "\n".join("y" * 100 for _ in range(100))  # 10,100자
    assert tg.send(text) is True
    assert len(sess.posts) == 3
    assert all(len(p["json"]["text"]) <= 4000 for p in sess.posts)


def test_get_updates_returns_result():
    sess = FakeSession([FakeResponse(200, {"ok": True, "result": [{"update_id": 10}]})])
    tg = Telegram(token="123:ABC", chat_id="555", session=sess, sleep=lambda s: None)
    assert tg.get_updates(offset=5) == [{"update_id": 10}]
    assert sess.gets[0]["params"]["offset"] == 5


def test_get_updates_409_returns_empty(capsys):
    sess = FakeSession([FakeResponse(409, {"ok": False, "description": "webhook is active"}, "Conflict")])
    tg = Telegram(token="123:ABC", chat_id="555", session=sess, sleep=lambda s: None)
    assert tg.get_updates() == []
    assert "409" in capsys.readouterr().out
