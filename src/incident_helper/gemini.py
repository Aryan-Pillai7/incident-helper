# Calls the Gemini API with the standard library.

import json
import time
import urllib.error
import urllib.request

from .diagnosis import SCHEMA, ModelError

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-3.8-flash"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class Gemini:
    """Tries twice, and never takes longer than `budget` seconds in total."""

    def __init__(self, api_key, model=DEFAULT_MODEL, budget=40, url=URL):
        self.api_key, self.budget, self.url = api_key, budget, url.format(model=model)

    def __call__(self, prompt):
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseFormat": {"text": {"mimeType": "application/json", "schema": SCHEMA}}},
        }
        deadline = time.monotonic() + self.budget
        for attempt in (1, 2):
            left = deadline - time.monotonic()
            timeout = left / 2 if attempt == 1 else left
            try:
                return _text(self._post(body, timeout))
            except urllib.error.HTTPError as error:
                problem = f"Gemini answered HTTP {error.code}."
                if error.code not in RETRY_STATUSES:
                    break
            except (OSError, ValueError) as error:
                problem = f"Gemini could not be reached ({type(error).__name__})."
            if attempt == 1:
                time.sleep(1)
        raise ModelError(problem)

    def _post(self, body, timeout):
        request = urllib.request.Request(
            self.url,
            json.dumps(body).encode(),
            {"Content-Type": "application/json", "x-goog-api-key": self.api_key},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)


def _text(answer):
    try:
        parts = answer["candidates"][0]["content"]["parts"]
        return "".join(part.get("text", "") for part in parts if not part.get("thought"))
    except (KeyError, IndexError, TypeError) as error:
        raise ModelError("Gemini returned no answer, perhaps because it was blocked.") from error
