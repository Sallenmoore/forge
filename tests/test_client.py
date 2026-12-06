# tests/test_client.py
import httpx
import pytest

from forge.client import ForgejoClient, discover_token
from forge.errors import AuthError, NotFoundError, ServerError, UsageError, ValidationError


def test_token_from_explicit_arg(env_no_token):
    assert discover_token(explicit="t-from-cli", secrets_path=None) == "t-from-cli"


def test_token_from_env(env_no_token, monkeypatch):
    monkeypatch.setenv("FORGEJO_TOKEN", "t-from-env")
    assert discover_token(explicit=None, secrets_path=None) == "t-from-env"


def test_token_from_secrets_file(env_no_token, tmp_path):
    f = tmp_path / "forgejo.env"
    f.write_text("FORGEJO_API_KEY=t-from-file\nOTHER=ignored\n")
    assert discover_token(explicit=None, secrets_path=f) == "t-from-file"


def test_token_explicit_beats_env(env_no_token, monkeypatch):
    monkeypatch.setenv("FORGEJO_TOKEN", "t-from-env")
    assert discover_token(explicit="t-cli", secrets_path=None) == "t-cli"


def test_no_token_raises_auth_error(env_no_token):
    with pytest.raises(AuthError, match="no token"):
        discover_token(explicit=None, secrets_path=None)


def _client_with_handler(mock_transport, handler):
    mock_transport.handler = handler
    return ForgejoClient(host="https://example.test", token="t",
                        transport=mock_transport.transport())


def test_get_returns_parsed_json(mock_transport):
    def handler(request):
        assert request.url.path == "/api/v1/repos/o/r/pulls/1"
        return httpx.Response(200, json={"number": 1, "title": "x"})
    client = _client_with_handler(mock_transport, handler)
    result = client.get("/repos/o/r/pulls/1")
    assert result == {"number": 1, "title": "x"}


def test_404_raises_not_found(mock_transport):
    mock_transport.handler = lambda r: httpx.Response(404, json={"message": "Not Found"})
    client = ForgejoClient(host="https://example.test", token="t",
                          transport=mock_transport.transport())
    with pytest.raises(NotFoundError, match="Not Found"):
        client.get("/repos/o/r/pulls/999")


def test_422_raises_validation_error(mock_transport):
    mock_transport.handler = lambda r: httpx.Response(422, json={"message": "invalid base/head"})
    client = ForgejoClient(host="https://example.test", token="t",
                          transport=mock_transport.transport())
    with pytest.raises(ValidationError, match="invalid base/head"):
        client.post("/repos/o/r/pulls", json={"base": "main", "head": "main"})


def test_500_retried_once_then_raises_server_error(mock_transport, monkeypatch):
    monkeypatch.setattr("forge.client.time.sleep", lambda _: None)
    calls = []
    def handler(r):
        calls.append(r)
        return httpx.Response(500, json={"message": "boom"})
    client = _client_with_handler(mock_transport, handler)
    with pytest.raises(ServerError, match="boom"):
        client.get("/anything")  # uses default retry_backoff=1.0
    assert len(calls) == 2


def test_4xx_not_retried(mock_transport):
    calls = []
    def handler(r):
        calls.append(r)
        return httpx.Response(404, json={"message": "nope"})
    client = _client_with_handler(mock_transport, handler)
    with pytest.raises(NotFoundError):
        client.get("/anything")
    assert len(calls) == 1


def test_default_host_is_the_live_instance(env_no_token):
    # git.stevenamoore.dev was retired; an unset FORGEJO_HOST must not target it (#6).
    from forge.cli._common import resolved_host

    assert resolved_host(None) == "https://forgejo.bu-its.binghamton.edu"


@pytest.mark.parametrize("given, expected", [
    ("forgejo.example", "https://forgejo.example"),
    ("https://forgejo.example/", "https://forgejo.example"),
    ("http://localhost:3000", "http://localhost:3000"),
])
def test_resolved_host_normalizes_scheme_and_trailing_slash(env_no_token, given, expected):
    # A bare FORGEJO_HOST used to reach httpx as a scheme-less URL (#14).
    from forge.cli._common import resolved_host

    assert resolved_host(given) == expected


def test_resolved_host_rejects_other_schemes(env_no_token):
    from forge.cli._common import resolved_host

    with pytest.raises(UsageError, match="ftp"):
        resolved_host("ftp://forgejo.example")


def test_auth_client_normalizes_bare_FORGEJO_HOST(env_no_token, monkeypatch):
    from forge.cli.auth import _build_client

    monkeypatch.setenv("FORGEJO_HOST", "forgejo.example")
    monkeypatch.setenv("FORGEJO_TOKEN", "t")
    assert _build_client(None, None)._host == "https://forgejo.example"


def test_client_debug_logs_request_and_response_to_stderr(capsys, mock_transport):
    from forge.client import ForgejoClient

    def handler(request):
        import httpx
        return httpx.Response(200, json={"ok": True})

    mock_transport.handler = handler
    c = ForgejoClient(
        host="https://forge.example",
        token="t",
        transport=mock_transport.transport(),
        debug=True,
    )
    try:
        c.get("/repos/o/r/pulls/1")
    finally:
        c.close()
    captured = capsys.readouterr()
    assert "> GET https://forge.example/api/v1/repos/o/r/pulls/1" in captured.err
    assert "< 200" in captured.err


def test_client_debug_logs_patch_body(capsys, mock_transport):
    from forge.client import ForgejoClient

    seen = {}
    def handler(request):
        import json as _json

        import httpx
        seen["body"] = _json.loads(request.content)
        return httpx.Response(200, json={"state": "closed"})

    mock_transport.handler = handler
    c = ForgejoClient(
        host="https://forge.example",
        token="secret-token-abc",
        transport=mock_transport.transport(),
        debug=True,
    )
    try:
        c.patch("/repos/o/r/pulls/1", json={"state": "closed"})
    finally:
        c.close()
    err = capsys.readouterr().err
    assert "> PATCH" in err
    assert '"state": "closed"' in err or "{'state': 'closed'}" in err
    # Token MUST NOT appear in stderr
    assert "secret-token-abc" not in err


def test_client_debug_off_by_default_no_stderr_chatter(capsys, mock_transport):
    from forge.client import ForgejoClient

    def handler(request):
        import httpx
        return httpx.Response(200, json={})

    mock_transport.handler = handler
    c = ForgejoClient(
        host="https://forge.example",
        token="t",
        transport=mock_transport.transport(),
    )
    try:
        c.get("/repos/o/r/pulls/1")
    finally:
        c.close()
    assert capsys.readouterr().err == ""


# --- #19: the secrets file can name the host its token belongs to -------------

def _secrets(monkeypatch, tmp_path, text):
    f = tmp_path / "forgejo.env"
    f.write_text(text)
    monkeypatch.setattr("forge.client.DEFAULT_SECRETS_PATH", f)
    return f


def test_resolved_host_falls_back_to_secrets_file_host(env_no_token, monkeypatch, tmp_path):
    from forge.cli._common import resolved_host

    _secrets(monkeypatch, tmp_path, "FORGEJO_API_KEY=k\nFORGEJO_HOST='git.home.test'\n")
    assert resolved_host(None) == "https://git.home.test"


def test_resolved_host_env_beats_secrets_file_host(env_no_token, monkeypatch, tmp_path):
    from forge.cli._common import resolved_host

    _secrets(monkeypatch, tmp_path, "FORGEJO_API_KEY=k\nFORGEJO_HOST=https://git.home.test\n")
    monkeypatch.setenv("FORGEJO_HOST", "https://other.test")
    assert resolved_host(None) == "https://other.test"


def test_secrets_token_refused_for_a_host_the_file_does_not_name(env_no_token, monkeypatch,
                                                                 tmp_path):
    f = _secrets(monkeypatch, tmp_path,
                 "FORGEJO_API_KEY=home-token\nFORGEJO_HOST=https://git.home.test\n")
    with pytest.raises(AuthError) as exc_info:
        discover_token(explicit=None, secrets_path=f, host="https://forgejo.work.test")
    msg = str(exc_info.value)
    assert "git.home.test" in msg and "forgejo.work.test" in msg
    assert "home-token" not in msg


def test_secrets_token_allowed_for_matching_host(env_no_token, monkeypatch, tmp_path):
    f = _secrets(monkeypatch, tmp_path, "FORGEJO_API_KEY=k\nFORGEJO_HOST=git.home.test/\n")
    assert discover_token(explicit=None, secrets_path=f, host="https://git.home.test") == "k"


def test_secrets_token_allowed_when_host_passed_explicitly(env_no_token, monkeypatch, tmp_path):
    f = _secrets(monkeypatch, tmp_path, "FORGEJO_API_KEY=k\nFORGEJO_HOST=https://git.home.test\n")
    assert discover_token(explicit=None, secrets_path=f, host="https://forgejo.work.test",
                          host_explicit=True) == "k"


def test_secrets_file_without_host_line_is_unguarded(env_no_token, monkeypatch, tmp_path):
    f = _secrets(monkeypatch, tmp_path, "FORGEJO_API_KEY=k\n")
    assert discover_token(explicit=None, secrets_path=f, host="https://any.test") == "k"


def test_env_token_is_not_tied_to_the_secrets_file_host(env_no_token, monkeypatch, tmp_path):
    f = _secrets(monkeypatch, tmp_path, "FORGEJO_API_KEY=k\nFORGEJO_HOST=https://git.home.test\n")
    monkeypatch.setenv("FORGEJO_TOKEN", "env-token")
    assert discover_token(explicit=None, secrets_path=f, host="https://any.test") == "env-token"


def test_build_client_refuses_env_host_that_contradicts_secrets(env_no_token, monkeypatch,
                                                                tmp_path):
    # The 2026-11-18 incident, inverted: the env points one way, the file's token the other.
    from forge.cli._common import build_client

    _secrets(monkeypatch, tmp_path, "FORGEJO_API_KEY=k\nFORGEJO_HOST=https://git.home.test\n")
    monkeypatch.setenv("FORGEJO_HOST", "https://forgejo.work.test")
    with pytest.raises(AuthError, match=r"git\.home\.test"):
        build_client(None, None)
    assert build_client(None, "https://forgejo.work.test")._host == "https://forgejo.work.test"


def test_auth_failure_names_the_host_contacted(mock_transport):
    client = _client_with_handler(
        mock_transport,
        lambda req: httpx.Response(401, json={"message": "user does not exist"}),
    )
    with pytest.raises(AuthError, match=r"user does not exist.*https://example\.test"):
        client.get("/user")
