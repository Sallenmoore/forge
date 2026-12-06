# src/forge/client.py
import os
import re
import sys
import time
from pathlib import Path

import httpx

from forge.errors import (
    AuthError,
    ForgeError,
    NotFoundError,
    ServerError,
    UsageError,
    ValidationError,
)

DEFAULT_HOST = "https://forgejo.bu-its.binghamton.edu"
DEFAULT_SECRETS_PATH = Path.home() / ".secrets" / "forgejo.env"


def read_secrets(path: Path | None = None) -> dict[str, str]:
    """`KEY=VALUE` lines of the secrets file, quotes stripped; {} if it's absent."""
    path = path if path is not None else DEFAULT_SECRETS_PATH
    if not path.is_file():
        return {}
    pairs = (re.match(r"\s*(\w+)\s*=\s*(\S+)", line) for line in path.read_text().splitlines())
    return {m.group(1): m.group(2).strip("'\"") for m in pairs if m}


def normalize_host(url: str) -> str:
    """A bare hostname gets https:// (httpx rejects scheme-less URLs, #14); a trailing / goes."""
    url = url.rstrip("/")
    scheme, sep, _ = url.partition("://")
    if not sep:
        return f"https://{url}"
    if scheme not in ("http", "https"):
        raise UsageError(f"host {url!r}: scheme must be http or https, not {scheme}")
    return url


def discover_token(*, explicit: str | None, secrets_path: Path | None,
                   host: str | None = None, host_explicit: bool = False) -> str:
    """The API token: --token, else FORGEJO_TOKEN, else the secrets file.

    When the token comes from the secrets file and that file names a
    FORGEJO_HOST, it is only sent to that host, unless the caller passed the
    host explicitly (#19). Otherwise a shell missing its FORGEJO_HOST export
    hands the home token to the default instance.
    """
    if explicit is not None:
        return explicit
    env = os.environ.get("FORGEJO_TOKEN")
    if env:
        return env
    path = secrets_path if secrets_path is not None else DEFAULT_SECRETS_PATH
    secrets = read_secrets(path)
    if "FORGEJO_API_KEY" in secrets:
        file_host = secrets.get("FORGEJO_HOST")
        if (host and file_host and not host_explicit
                and normalize_host(file_host) != normalize_host(host)):
            raise AuthError(
                f"the token in {path} is for {normalize_host(file_host)}, not {host}; "
                "pass --host or --token to send a token there"
            )
        return secrets["FORGEJO_API_KEY"]
    raise AuthError(
        "no token found — pass --token, set FORGEJO_TOKEN, "
        "or put FORGEJO_API_KEY in ~/.secrets/forgejo.env"
    )


def _raise_for_response(resp: httpx.Response) -> None:
    if resp.is_success:
        return
    try:
        body = resp.json()
        msg = body.get("message", "")
        if "errors" in body:
            msg = f"{msg}: {'; '.join(body['errors'])}".strip(": ")
    except Exception:
        msg = resp.text.strip() or f"HTTP {resp.status_code}"
    code = resp.status_code
    if code == 404:
        raise NotFoundError(msg)
    if code in (401, 403):
        # Name the instance: a token sent to the wrong host fails with an
        # opaque "user does not exist" otherwise (#19).
        url = resp.request.url
        raise AuthError(f"{msg} (at {url.scheme}://{url.netloc.decode()})")
    if code == 422:
        raise ValidationError(msg)
    if 500 <= code < 600:
        raise ServerError(f"{msg} (HTTP {code})")
    raise ForgeError(f"{msg} (HTTP {code})")


class ForgejoClient:
    def __init__(
        self,
        *,
        host: str = DEFAULT_HOST,
        token: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
        debug: bool = False,
    ):
        self._host = host.rstrip("/")
        self._debug = debug
        self._http = httpx.Client(
            base_url=f"{self._host}/api/v1",
            headers={"Authorization": f"token {token}",
                     "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        retry_backoff: float = 1.0,
    ) -> dict | list | None:
        full_url = f"{self._host}/api/v1{path}"
        if self._debug:
            body_note = f" body={json!r}" if json is not None else " (no body)"
            params_note = f" params={params!r}" if params else ""
            sys.stderr.write(f"> {method} {full_url}{params_note}{body_note}\n")
        t0 = time.perf_counter()
        try:
            resp = self._http.request(method, path, json=json, params=params)
        except httpx.TimeoutException as e:
            if retry_backoff > 0:
                time.sleep(retry_backoff)
                resp = self._http.request(method, path, json=json, params=params)
            else:
                raise ServerError(f"timeout: {e}") from e
        if 500 <= resp.status_code < 600 and retry_backoff > 0:
            time.sleep(retry_backoff)
            resp = self._http.request(method, path, json=json, params=params)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        if self._debug:
            sys.stderr.write(
                f"< {resp.status_code} ({len(resp.content)} bytes, {elapsed_ms}ms)\n"
            )
        _raise_for_response(resp)
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    def get(self, path: str, **kwargs) -> dict | list | None:
        return self._request("GET", path, **kwargs)

    def post(self, path: str, json: dict | None = None, **kwargs) -> dict | list | None:
        return self._request("POST", path, json=json, **kwargs)

    def patch(self, path: str, json: dict | None = None, **kwargs) -> dict | list | None:
        return self._request("PATCH", path, json=json, **kwargs)

    def delete(self, path: str, **kwargs) -> dict | list | None:
        return self._request("DELETE", path, **kwargs)

    def paginate(self, path: str, params: dict | None = None, *, limit: int = 50):
        """Yield every row of a paged list endpoint.

        Stops on the first *empty* page, not the first short one: a server whose
        max page size is below `limit` returns short pages that aren't the last.
        """
        page = 1
        while True:
            rows = self.get(path, params={**(params or {}), "limit": limit, "page": page})
            if not rows:
                return
            yield from rows
            page += 1
