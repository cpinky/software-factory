"""A small JSON-over-HTTPS client on urllib, so the Lambdas need no packages
beyond what the Lambda runtime already ships."""

import json
import urllib.error
import urllib.request


class HttpError(Exception):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} from {url}: {body[:300]}")
        self.status, self.body = status, body


def request(method: str, url: str, headers: dict | None = None, body=None, timeout: int = 20):
    """Returns (parsed JSON or None, response headers)."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json", "User-Agent": "cloudagent-factory",
        **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {}),
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https URLs built by our adapters
            raw = resp.read()
            return (json.loads(raw) if raw.strip() else None), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raise HttpError(exc.code, exc.read().decode("utf-8", "replace"), url) from None
