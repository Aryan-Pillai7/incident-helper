# Talks to a fake Gemini server over real HTTP.

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from incident_helper.diagnosis import ModelError
from incident_helper.gemini import Gemini


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    replies, requests = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.path, self.headers, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            status, body = replies.pop(0)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{http.server_port}/{{model}}:generateContent"
    yield Gemini("secret-key", "some-model", budget=5, url=url), replies, requests
    http.shutdown()


def answer(*parts):
    return 200, {"candidates": [{"content": {"parts": list(parts)}}]}


def test_request_and_answer(server):
    gemini, replies, requests = server
    replies.append(answer({"text": "thinking", "thought": True}, {"text": '{"causes"'}, {"text": ": []}"}))
    assert gemini("why?") == '{"causes": []}'
    path, headers, body = requests[0]
    assert path == "/some-model:generateContent" and headers["x-goog-api-key"] == "secret-key"
    assert body["contents"][0]["parts"][0]["text"] == "why?"
    assert body["generationConfig"]["responseFormat"]["text"]["mimeType"] == "application/json"


def test_busy_server_is_tried_twice(server):
    gemini, replies, requests = server
    replies += [(503, {}), answer({"text": "ok"})]
    assert gemini("x") == "ok"
    replies += [(429, {}), (429, {})]
    with pytest.raises(ModelError, match="429"):
        gemini("x")
    assert len(requests) == 4


@pytest.mark.parametrize("reply", [(400, {}), (403, {}), (200, {"promptFeedback": {"blockReason": "SAFETY"}})])
def test_hopeless_answers_are_not_retried(server, reply):
    gemini, replies, requests = server
    replies.append(reply)
    with pytest.raises(ModelError) as error:
        gemini("x")
    assert len(requests) == 1 and "secret-key" not in str(error.value)


def test_unreachable_server():
    with pytest.raises(ModelError, match="could not be reached"):
        Gemini("k", budget=3, url="http://127.0.0.1:9/{model}")("x")
