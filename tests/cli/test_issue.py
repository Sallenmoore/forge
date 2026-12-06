# tests/cli/test_issue.py
import json
from pathlib import Path

import httpx
from click.testing import CliRunner

from forge.cli.main import cli

FIXTURES = Path(__file__).parent.parent / "fixtures"


def _patch_client(monkeypatch, mock_transport):
    from forge.client import ForgejoClient

    def fake_build(token, host, debug=False):
        return ForgejoClient(host=host or "https://git.stevenamoore.dev",
                            token="t", transport=mock_transport.transport(),
                            debug=debug)
    monkeypatch.setattr("forge.cli._common.build_client", fake_build)
    monkeypatch.setenv("FORGEJO_TOKEN", "t")


def _label_page(request, labels):
    """Serve `labels` as page 1 of a paged endpoint; later pages are empty."""
    return labels if request.url.params.get("page", "1") == "1" else []


def test_issue_list_passes_type_issues_param(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["params"] = dict(r.url.params)
        forgejo_issue = json.loads((FIXTURES / "forgejo" / "issue.json").read_text())
        return _paged(r, [forgejo_issue])
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "samoore/storyteller"])
    assert len(result.output.strip().splitlines()) == 1
    assert result.exit_code == 0
    assert captured["params"].get("type") == "issues"
    assert "42" in result.output


def test_issue_list_json_field_validation(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: httpx.Response(200, json=[])
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "samoore/storyteller",
                                       "--json", "nope"])
    assert result.exit_code == 2
    assert "unknown field: nope" in result.output


def test_issue_view_prints_details(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    forgejo_issue = json.loads((FIXTURES / "forgejo" / "issue.json").read_text())
    mock_transport.handler = lambda r: httpx.Response(200, json=forgejo_issue)
    result = CliRunner().invoke(cli, ["issue", "view", "42", "-R", "samoore/storyteller"])
    assert result.exit_code == 0
    assert "Something broke" in result.output
    assert "OPEN" in result.output
    assert "samoore" in result.output


def test_issue_create_resolves_label_names_to_ids(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        if r.url.path.endswith("/labels"):
            return httpx.Response(200, json=_label_page(r, [
                {"id": 1, "name": "bug"},
                {"id": 2, "name": "enhancement"},
            ]))
        captured["body"] = json.loads(r.content)
        return httpx.Response(201, json={
            "number": 43,
            "html_url": "https://git.stevenamoore.dev/o/r/issues/43",
        })
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "issue", "create", "-R", "samoore/storyteller",
        "--title", "x", "--body", "y", "--label", "bug", "--label", "enhancement",
    ])
    assert result.exit_code == 0
    assert captured["body"]["title"] == "x"
    assert captured["body"]["body"] == "y"
    assert sorted(captured["body"]["labels"]) == [1, 2]  # integer IDs
    assert "/issues/43" in result.output


def test_issue_create_unknown_label_exits_2(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: httpx.Response(200, json=_label_page(r, [
        {"id": 1, "name": "bug"},
    ]))
    result = CliRunner().invoke(cli, [
        "issue", "create", "-R", "samoore/storyteller",
        "--title", "x", "--label", "made-up",
    ])
    assert result.exit_code == 2
    assert "label 'made-up' not found" in result.output


def test_issue_close_patches_state(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["method"] = r.method
        captured["body"] = json.loads(r.content)
        return httpx.Response(200, json={"state": "closed"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["issue", "close", "42", "-R", "samoore/storyteller"])
    assert result.exit_code == 0
    assert captured["method"] == "PATCH"
    assert captured["body"] == {"state": "closed"}
    assert "closed" in result.output.lower()


def test_issue_comment_posts_to_comments_endpoint(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["path"] = r.url.path
        captured["body"] = json.loads(r.content)
        return httpx.Response(201, json={"html_url": "https://x/comments/9"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "issue", "comment", "42", "-R", "samoore/storyteller", "--body", "ack"
    ])
    assert result.exit_code == 0
    assert captured["path"] == "/api/v1/repos/samoore/storyteller/issues/42/comments"
    assert captured["body"] == {"body": "ack"}


def _make_git_repo(tmp_path, origin_url):
    """Create a minimal git checkout whose origin remote is origin_url."""
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text(
        '[remote "origin"]\n'
        f"\turl = {origin_url}\n"
    )
    return tmp_path


def test_issue_view_resolves_repo_against_forgejo_host_env(
    mock_transport, monkeypatch, tmp_path, env_no_token
):
    """FORGEJO_HOST must steer repo resolution, not just the API client.

    Without --host, _resolve fell through to DEFAULT_HOST and rejected an
    origin on the instance FORGEJO_HOST names.
    """
    _patch_client(monkeypatch, mock_transport)
    monkeypatch.setenv("FORGEJO_HOST", "https://forgejo.example.com")
    repo = _make_git_repo(
        tmp_path, "https://forgejo.example.com/its-linux-team/unitory.git"
    )
    monkeypatch.chdir(repo)

    forgejo_issue = json.loads((FIXTURES / "forgejo" / "issue.json").read_text())
    mock_transport.handler = lambda r: httpx.Response(200, json=forgejo_issue)

    result = CliRunner().invoke(cli, ["issue", "view", "42"])

    assert result.exit_code == 0, result.output
    assert "Something broke" in result.output


def _issue_and_comments_handler(calls):
    forgejo_issue = json.loads((FIXTURES / "forgejo" / "issue.json").read_text())
    comments = json.loads((FIXTURES / "forgejo" / "issue_comments.json").read_text())

    def handler(r):
        calls.append(r.url.path)
        if r.url.path.endswith("/comments"):
            return httpx.Response(200, json=comments)
        return httpx.Response(200, json=forgejo_issue)
    return handler


def test_issue_view_comments_flag_prints_thread(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    calls = []
    mock_transport.handler = _issue_and_comments_handler(calls)
    result = CliRunner().invoke(cli, ["issue", "view", "42", "-R", "samoore/storyteller",
                                      "--comments"])
    assert result.exit_code == 0, result.output
    assert "/api/v1/repos/samoore/storyteller/issues/42/comments" in calls
    assert "dev-agent" in result.output
    assert "2026-09-23T09:05:00Z" in result.output
    assert "Fixed in #43." in result.output
    # thread follows the body
    assert result.output.index("Fixed in #43.") > result.output.index("Something broke")


def test_issue_view_without_comments_skips_comments_request(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    calls = []
    mock_transport.handler = _issue_and_comments_handler(calls)
    result = CliRunner().invoke(cli, ["issue", "view", "42", "-R", "samoore/storyteller"])
    assert result.exit_code == 0, result.output
    assert not any(p.endswith("/comments") for p in calls)


def test_issue_view_json_comments(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    calls = []
    mock_transport.handler = _issue_and_comments_handler(calls)
    result = CliRunner().invoke(cli, ["issue", "view", "42", "-R", "samoore/storyteller",
                                      "--json", "number,comments"])
    assert result.exit_code == 0, result.output
    expected = json.loads((FIXTURES / "gh" / "issue_comments.json").read_text())
    assert json.loads(result.output) == {"number": 42, "comments": expected}


def test_issue_list_rejects_comments_json_field(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: httpx.Response(200, json=[])
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "samoore/storyteller",
                                      "--json", "comments"])
    assert result.exit_code == 2
    assert "unknown field: comments" in result.output


def test_issue_create_body_file_reads_file(mock_transport, monkeypatch, tmp_path):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["body"] = json.loads(r.content)
        return httpx.Response(201, json={"html_url": "https://x/issues/43"})
    mock_transport.handler = handler
    f = tmp_path / "body.md"
    f.write_text("uses `backticks` and $HOME\n")
    result = CliRunner().invoke(cli, [
        "issue", "create", "-R", "samoore/storyteller", "--title", "x", "--body-file", str(f),
    ])
    assert result.exit_code == 0, result.output
    assert captured["body"]["body"] == "uses `backticks` and $HOME\n"


def test_issue_comment_body_file_dash_reads_stdin(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["body"] = json.loads(r.content)
        return httpx.Response(201, json={"html_url": "https://x/comments/9"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "issue", "comment", "42", "-R", "samoore/storyteller", "--body-file", "-",
    ], input="from stdin")
    assert result.exit_code == 0, result.output
    assert captured["body"] == {"body": "from stdin"}


def test_issue_comment_body_and_body_file_conflict(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    result = CliRunner().invoke(cli, [
        "issue", "comment", "42", "-R", "samoore/storyteller",
        "--body", "a", "--body-file", "-",
    ], input="b")
    assert result.exit_code == 2
    assert "mutually exclusive" in result.output


def test_issue_comment_requires_a_body(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    result = CliRunner().invoke(cli, ["issue", "comment", "42", "-R", "samoore/storyteller"])
    assert result.exit_code == 2
    assert "requires --body or --body-file" in result.output


def test_issue_edit_patches_title_and_body(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    calls = []
    def handler(r):
        calls.append((r.method, r.url.path, json.loads(r.content) if r.content else None))
        return httpx.Response(201, json={"html_url": "https://x/issues/42"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "issue", "edit", "42", "-R", "samoore/storyteller", "--title", "T", "--body", "B",
    ])
    assert result.exit_code == 0, result.output
    assert calls == [("PATCH", "/api/v1/repos/samoore/storyteller/issues/42",
                      {"title": "T", "body": "B"})]
    assert "https://x/issues/42" in result.output


def test_issue_edit_adds_and_removes_labels_by_id(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    calls = []
    def handler(r):
        if r.method == "GET":
            return httpx.Response(200, json=_label_page(r, [
                {"id": 1, "name": "bug"}, {"id": 2, "name": "enhancement"},
            ]))
        calls.append((r.method, r.url.path, json.loads(r.content) if r.content else None))
        return httpx.Response(200, json=[])
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "issue", "edit", "42", "-R", "samoore/storyteller",
        "--add-label", "bug", "--remove-label", "enhancement",
    ])
    assert result.exit_code == 0, result.output
    base = "/api/v1/repos/samoore/storyteller/issues/42/labels"
    assert calls == [("POST", base, {"labels": [1]}), ("DELETE", f"{base}/2", None)]


def test_issue_edit_with_nothing_to_change_exits_2(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    result = CliRunner().invoke(cli, ["issue", "edit", "42", "-R", "samoore/storyteller"])
    assert result.exit_code == 2
    assert "at least one of" in result.output


def test_label_lookup_follows_pagination(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        if r.method == "GET":
            page = r.url.params.get("page")
            return httpx.Response(200, json={"1": [{"id": 1, "name": "bug"}],
                                             "2": [{"id": 51, "name": "late"}]}.get(page, []))
        captured["body"] = json.loads(r.content)
        return httpx.Response(201, json={"html_url": "https://x/issues/43"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "issue", "create", "-R", "samoore/storyteller", "--title", "x", "--label", "late",
    ])
    assert result.exit_code == 0, result.output
    assert captured["body"]["labels"] == [51]


# --- #20: paging, --limit, --search, --label ----------------------------------

def _paged(request, items, max_page=30):
    """Serve `items` like Forgejo: pages of min(limit, max_page) rows, then []."""
    size = min(int(request.url.params.get("limit", 30)), max_page)
    page = int(request.url.params.get("page", 1))
    return httpx.Response(200, json=items[(page - 1) * size: page * size])


def _issue(n, labels=()):
    base = json.loads((FIXTURES / "forgejo" / "issue.json").read_text())
    return {**base, "number": n, "title": f"issue {n}",
            "labels": [{"name": name, "color": "fff"} for name in labels]}


def test_issue_list_pages_past_the_server_page_size(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    items = [_issue(n) for n in range(1, 110)]
    mock_transport.handler = lambda r: _paged(r, items)
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--limit", "200",
                                       "--json", "number"])
    assert result.exit_code == 0, result.output
    assert [row["number"] for row in json.loads(result.output)] == list(range(1, 110))


def test_issue_list_defaults_to_30_like_gh(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    items = [_issue(n) for n in range(1, 110)]
    mock_transport.handler = lambda r: _paged(r, items)
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--json", "number"])
    assert len(json.loads(result.output)) == 30


def test_issue_list_search_passes_q(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    seen = []
    def handler(r):
        seen.append(dict(r.url.params))
        return _paged(r, [_issue(1)])
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--search", "zstd log"])
    assert result.exit_code == 0, result.output
    assert seen[0]["q"] == "zstd log"
    assert seen[0]["type"] == "issues"


def test_issue_list_label_requires_every_label(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    items = [_issue(1, ["bug"]), _issue(2, ["bug", "ui"]), _issue(3, ["ui"])]
    mock_transport.handler = lambda r: _paged(r, items)
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--label", "bug",
                                       "--label", "ui", "--json", "number"])
    assert json.loads(result.output) == [{"number": 2}]


def test_issue_list_limit_counts_rows_after_filtering(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    items = [_issue(n, ["bug"] if n % 10 == 0 else []) for n in range(1, 101)]
    mock_transport.handler = lambda r: _paged(r, items)
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--label", "bug",
                                       "--limit", "5", "--json", "number"])
    assert [row["number"] for row in json.loads(result.output)] == [10, 20, 30, 40, 50]


def test_issue_reopen_patches_state_open(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured.update(method=r.method, path=r.url.path, body=json.loads(r.content))
        return httpx.Response(201, json={"state": "open"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["issue", "reopen", "42", "-R", "o/r"])
    assert result.exit_code == 0, result.output
    assert (captured["method"], captured["path"]) == ("PATCH", "/api/v1/repos/o/r/issues/42")
    assert captured["body"] == {"state": "open"}
    assert "Reopened issue #42" in result.output


# --- #20: --jq ----------------------------------------------------------------

def test_jq_filters_json_output_raw(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: _paged(r, [_issue(1), _issue(2)])
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--json", "number,title",
                                       "--jq", ".[] | .title"])
    assert result.exit_code == 0, result.output
    assert result.output == "issue 1\nissue 2\n"


def test_jq_on_a_single_object(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: httpx.Response(200, json=_issue(7))
    result = CliRunner().invoke(cli, ["issue", "view", "7", "-R", "o/r", "--json", "number",
                                       "-q", ".number"])
    assert result.output == "7\n"


def test_jq_without_json_is_a_usage_error(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: _paged(r, [_issue(1)])
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--jq", ".[]"])
    assert result.exit_code == 2
    assert "--jq requires --json" in result.output


def test_jq_bad_expression_exits_1_like_gh(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: _paged(r, [_issue(1)])
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--json", "number",
                                       "--jq", ".[] |"])
    assert result.exit_code == 1
    assert "--jq" in result.output


def test_jq_missing_binary_exits_1(mock_transport, monkeypatch, tmp_path):
    _patch_client(monkeypatch, mock_transport)
    monkeypatch.setenv("PATH", str(tmp_path))
    mock_transport.handler = lambda r: _paged(r, [_issue(1)])
    result = CliRunner().invoke(cli, ["issue", "list", "-R", "o/r", "--json", "number",
                                       "--jq", ".[]"])
    assert result.exit_code == 1
    assert "jq" in result.output and "PATH" in result.output
