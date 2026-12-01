"""HTTP clients for the controller, gateway and Kubernetes API."""
import json
import ssl
import time
from base64 import b64encode
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

PREFIX = "/api/controller/v2/"


class StatusError(RuntimeError):
    def __init__(self, method, path, status):
        self.status = status
        super().__init__(f"{method} {path}: HTTP {status}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class API:
    def __init__(self, url, token="", context=None, basic=None, scheme="Bearer"):
        self.url = url.rstrip("/") + "/"
        self.auth = f"{scheme} {token}" if token else ""
        if basic:
            self.auth = "Basic " + b64encode(basic.encode()).decode()
        self.opener = build_opener(NoRedirect(), HTTPSHandler(context=context or ssl.create_default_context()))

    def request(self, method, path, body=None, content_type="application/json"):
        url = urljoin(self.url, path)
        if urlparse(url)[:2] != urlparse(self.url)[:2]:
            raise RuntimeError("Refusing credentials to a different origin")
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": content_type}
        if self.auth:
            headers["Authorization"] = self.auth
        req = Request(url, data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=30) as response:
                content = response.read()
                return json.loads(content) if content else {}
        except HTTPError as exc:
            # API responses can contain credential inputs. Never print bodies.
            raise StatusError(method, urlparse(url).path, exc.code) from None
        except (URLError, TimeoutError):
            raise RuntimeError(f"{method} {urlparse(url).path}: connection failed") from None

    def listing(self, resource, prefix=PREFIX, **params):
        path = prefix + resource + "/?" + urlencode(params)
        result = []
        while path:
            page = self.request("GET", path)
            result.extend(page["results"])
            path = page.get("next")
        return result


def wait_for(operation, description, timeout=600):
    deadline = time.monotonic() + timeout
    while True:
        try:
            result = operation()
            if result:
                return result
        except StatusError as exc:
            if exc.status not in (404, 429) and exc.status < 500:
                raise
        except RuntimeError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("Timed out waiting for " + description)
        time.sleep(5)
