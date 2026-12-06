# tests/cli/test_pr.py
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


def test_pr_list_default_output_is_tab_separated(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    forgejo_pr = json.loads((FIXTURES / "forgejo" / "pr.json").read_text())
    mock_transport.handler = lambda r: _paged(r, [forgejo_pr])
    result = CliRunner().invoke(cli, ["pr", "list", "-R", "samoore/forge"])
    assert result.exit_code == 0
    lines = result.output.strip().splitlines()
    assert len(lines) == 1
    cols = lines[0].split("\t")
    assert cols[0] == "7"            # number
    assert "Add forge CLI" in cols[1]
    assert "feat/forge" in cols[2]   # head ref
    assert "OPEN" in cols[3]         # state


def test_pr_list_json_flag_returns_translated_shape(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    forgejo_pr = json.loads((FIXTURES / "forgejo" / "pr.json").read_text())
    mock_transport.handler = lambda r: _paged(r, [forgejo_pr])
    result = CliRunner().invoke(cli, ["pr", "list", "-R", "samoore/forge",
                                       "--json", "number,title,state"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data == [{"number": 7, "title": "Add forge CLI", "state": "OPEN"}]


def test_pr_list_unknown_json_field_exits_2(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: httpx.Response(200, json=[])
    result = CliRunner().invoke(cli, ["pr", "list", "-R", "samoore/forge",
                                       "--json", "nope"])
    assert result.exit_code == 2
    assert "unknown field: nope" in result.output


def test_pr_view_prints_details(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    forgejo_pr = json.loads((FIXTURES / "forgejo" / "pr.json").read_text())
    mock_transport.handler = lambda r: httpx.Response(200, json=forgejo_pr)
    result = CliRunner().invoke(cli, ["pr", "view", "7", "-R", "samoore/forge"])
    assert result.exit_code == 0
    assert "Add forge CLI" in result.output
    assert "OPEN" in result.output
    assert "feat/forge" in result.output


def test_pr_view_404_exits_3(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: httpx.Response(404, json={"message": "not found"})
    result = CliRunner().invoke(cli, ["pr", "view", "999", "-R", "samoore/forge"])
    assert result.exit_code == 3


def test_pr_create_posts_payload_and_returns_url(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["method"] = r.method
        captured["path"] = r.url.path
        captured["body"] = json.loads(r.content)
        return httpx.Response(201, json={
            "number": 8, "html_url": "https://git.stevenamoore.dev/o/r/pulls/8",
            "title": "x", "state": "open", "merged": False, "draft": False,
            "user": {"login": "samoore"},
            "head": {"ref": "feat/x", "sha": "1"}, "base": {"ref": "main", "sha": "2"},
            "created_at": "2026-05-26T14:00:00Z", "labels": [],
        })
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "pr", "create", "-R", "samoore/forge",
        "--title", "x", "--body", "y", "--base", "main", "--head", "feat/x",
    ])
    assert result.exit_code == 0
    assert captured["method"] == "POST"
    assert captured["body"] == {"title": "x", "body": "y", "base": "main", "head": "feat/x"}
    assert "/pulls/8" in result.output


def test_pr_merge_sends_capital_Do_field(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["body"] = json.loads(r.content)
        return httpx.Response(200, json={"merged": True})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "merge", "7", "-R", "samoore/forge"])
    assert result.exit_code == 0
    assert captured["body"] == {"Do": "merge"}  # capital D — Forgejo quirk
    assert "merged" in result.output.lower()


def test_pr_merge_with_squash(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["body"] = json.loads(r.content)
        return httpx.Response(200, json={})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "merge", "7", "-R", "samoore/forge", "--squash"])
    assert result.exit_code == 0
    assert captured["body"] == {"Do": "squash"}


def test_pr_checks_lists_combined_status(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    calls = []
    def handler(r):
        calls.append(r.url.path)
        if "/pulls/" in r.url.path:
            return httpx.Response(200, json={"head": {"sha": "abc123"}})
        return httpx.Response(200, json={
            "state": "failure",
            "statuses": [
                {"context": "build (3.12)", "status": "failure"},
                {"context": "build (3.13)", "status": "success"},
            ],
        })
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "checks", "7", "-R", "samoore/forge"])
    assert result.exit_code == 0
    assert "build (3.12)" in result.output
    assert "failure" in result.output
    assert "build (3.13)" in result.output


def test_pr_comment_posts_to_issues_endpoint(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["path"] = r.url.path
        captured["body"] = json.loads(r.content)
        return httpx.Response(201, json={"html_url": "https://x/comments/1"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, [
        "pr", "comment", "7", "-R", "samoore/forge", "--body", "Looks good"
    ])
    assert result.exit_code == 0
    assert captured["path"] == "/api/v1/repos/samoore/forge/issues/7/comments"
    assert captured["body"] == {"body": "Looks good"}


def _make_git_repo(tmp_path, origin_url):
    """Create a minimal git checkout whose origin remote is origin_url."""
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text(
        '[remote "origin"]\n'
        f"\turl = {origin_url}\n"
    )
    return tmp_path


def test_pr_view_resolves_repo_against_forgejo_host_env(
    mock_transport, monkeypatch, tmp_path, env_no_token
):
    """FORGEJO_HOST must steer repo resolution, not just the API client."""
    _patch_client(monkeypatch, mock_transport)
    monkeypatch.setenv("FORGEJO_HOST", "https://forgejo.example.com")
    repo = _make_git_repo(
        tmp_path, "https://forgejo.example.com/its-linux-team/unitory.git"
    )
    monkeypatch.chdir(repo)

    forgejo_pr = json.loads((FIXTURES / "forgejo" / "pr.json").read_text())
    mock_transport.handler = lambda r: httpx.Response(200, json=forgejo_pr)

    result = CliRunner().invoke(cli, ["pr", "view", "7"])

    assert result.exit_code == 0, result.output
    assert "Add forge CLI" in result.output


def test_pr_close_patches_state_closed(monkeypatch, mock_transport):
    """pr close N → PATCH /repos/o/r/pulls/N {state: closed}."""
    import json as _json

    import httpx
    from click.testing import CliRunner

    from forge.cli.main import cli

    seen = {}
    def handler(request):
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = _json.loads(request.content) if request.content else None
        return httpx.Response(200, json={"number": 5, "state": "closed"})

    mock_transport.handler = handler
    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(cli, ["pr", "close", "5", "-R", "o/r"])
    assert result.exit_code == 0, result.output
    assert seen == {
        "method": "PATCH",
        "path": "/api/v1/repos/o/r/pulls/5",
        "body": {"state": "closed"},
    }
    assert "Closed PR #5" in result.output


def test_pr_reopen_patches_state_open(monkeypatch, mock_transport):
    """pr reopen N → PATCH state=open."""
    import json as _json

    import httpx
    from click.testing import CliRunner

    from forge.cli.main import cli

    seen = {}
    def handler(request):
        seen["body"] = _json.loads(request.content) if request.content else None
        return httpx.Response(200, json={"number": 5, "state": "open"})

    mock_transport.handler = handler
    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(cli, ["pr", "reopen", "5", "-R", "o/r"])
    assert result.exit_code == 0, result.output
    assert seen["body"] == {"state": "open"}
    assert "Reopened PR #5" in result.output


def test_pr_close_404_exits_3(monkeypatch, mock_transport):
    import httpx
    from click.testing import CliRunner

    from forge.cli.main import cli

    mock_transport.handler = lambda request: httpx.Response(404, json={"message": "not found"})
    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(cli, ["pr", "close", "9999", "-R", "o/r"])
    assert result.exit_code == 3
    assert "not found" in result.output


def test_pr_edit_base_patches_base_field(monkeypatch, mock_transport):
    """pr edit N --base X → PATCH /pulls/N {base: X}."""
    import json as _json

    import httpx
    from click.testing import CliRunner

    from forge.cli.main import cli

    seen = {}
    def handler(request):
        seen["body"] = _json.loads(request.content)
        return httpx.Response(200, json={"number": 5, "base": {"ref": "test"}})

    mock_transport.handler = handler
    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(
        cli, ["pr", "edit", "5", "-R", "o/r", "--base", "test"])
    assert result.exit_code == 0, result.output
    assert seen["body"] == {"base": "test"}
    assert "Edited PR #5" in result.output


def test_pr_edit_multiple_fields_sends_all(monkeypatch, mock_transport):
    import json as _json

    import httpx
    from click.testing import CliRunner

    from forge.cli.main import cli

    seen = {}
    def handler(request):
        seen["body"] = _json.loads(request.content)
        return httpx.Response(200, json={"number": 5})

    mock_transport.handler = handler
    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(cli, [
        "pr", "edit", "5", "-R", "o/r",
        "--title", "new title", "--body", "new body", "--base", "main",
    ])
    assert result.exit_code == 0, result.output
    assert seen["body"] == {"title": "new title", "body": "new body", "base": "main"}


def test_pr_edit_no_fields_exits_2(monkeypatch):
    from click.testing import CliRunner

    from forge.cli.main import cli
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(cli, ["pr", "edit", "5", "-R", "o/r"])
    assert result.exit_code == 2
    assert "at least one of" in result.output.lower() or "no fields" in result.output.lower()


def test_pr_edit_422_surfaces_validation_error(monkeypatch, mock_transport):
    import httpx
    from click.testing import CliRunner

    from forge.cli.main import cli

    mock_transport.handler = lambda request: httpx.Response(
        422, json={"message": "branch does not exist"})
    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(
        cli, ["pr", "edit", "5", "-R", "o/r", "--base", "nonexistent"])
    assert result.exit_code == 6
    assert "branch does not exist" in result.output


def test_pr_log_fetches_failed_runs_for_head_sha(monkeypatch, mock_transport):
    """pr log N: resolve PR → head_sha; list tasks; keep matching+failed; concat logs."""
    import httpx
    from click.testing import CliRunner

    from forge import logs
    from forge.cli.main import cli

    pr_response = {
        "number": 5, "title": "test", "state": "open", "merged": False,
        "draft": False, "user": {"login": "u"},
        "head": {"ref": "feat", "sha": "deadbeef"}, "base": {"ref": "main"},
        "created_at": "t", "html_url": "u", "labels": [],
    }
    tasks_response = {
        "workflow_runs": [
            {"id": 200, "run_number": 8, "name": "test (3.12)", "display_title": "t",
             "head_branch": "feat", "head_sha": "deadbeef", "status": "failure",
             "event": "push", "url": "u", "created_at": "t",
             "run_started_at": "t", "updated_at": "t", "workflow_id": "test.yml"},
            {"id": 201, "run_number": 8, "name": "test (3.13)", "display_title": "t",
             "head_branch": "feat", "head_sha": "deadbeef", "status": "success",
             "event": "push", "url": "u", "created_at": "t",
             "run_started_at": "t", "updated_at": "t", "workflow_id": "test.yml"},
            {"id": 100, "run_number": 1, "name": "old", "display_title": "old",
             "head_branch": "main", "head_sha": "othersha", "status": "failure",
             "event": "push", "url": "u", "created_at": "t",
             "run_started_at": "t", "updated_at": "t", "workflow_id": "test.yml"},
        ],
        "total_count": 3,
    }

    def handler(request):
        if request.url.path.endswith("/pulls/5"):
            return httpx.Response(200, json=pr_response)
        if "/actions/tasks" in request.url.path:
            return httpx.Response(200, json=tasks_response)
        return httpx.Response(404)
    mock_transport.handler = handler

    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)

    fetched = []
    def fake_fetch_log(*, container, owner, repo, task_id, **kwargs):
        fetched.append(task_id)
        return f"---log for {task_id}---\n"
    monkeypatch.setattr(logs, "fetch_log", fake_fetch_log)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(
        cli, ["pr", "log", "5", "-R", "o/r", "--container", "fj"])
    assert result.exit_code == 0, result.output
    # Default --failed-only=True: only task 200 (failure on matching sha)
    assert fetched == [200]
    assert "===== run #8 \"test (3.12)\" (id=200) status=failure =====" in result.output
    assert "---log for 200---" in result.output
    # Task 201 (success on matching sha) and 100 (different sha) excluded
    assert "201" not in result.output
    assert "100" not in result.output


def test_pr_log_all_includes_success_runs(monkeypatch, mock_transport):
    import httpx
    from click.testing import CliRunner

    from forge import logs
    from forge.cli.main import cli

    pr_response = {
        "number": 5, "title": "x", "state": "open", "merged": False, "draft": False,
        "user": {"login": "u"}, "head": {"ref": "f", "sha": "sha1"}, "base": {"ref": "m"},
        "created_at": "t", "html_url": "u", "labels": [],
    }
    tasks_response = {
        "workflow_runs": [
            {"id": 200, "run_number": 1, "name": "a", "display_title": "a",
             "head_branch": "f", "head_sha": "sha1", "status": "failure",
             "event": "push", "url": "u", "created_at": "t",
             "run_started_at": "t", "updated_at": "t", "workflow_id": "test.yml"},
            {"id": 201, "run_number": 1, "name": "b", "display_title": "a",
             "head_branch": "f", "head_sha": "sha1", "status": "success",
             "event": "push", "url": "u", "created_at": "t",
             "run_started_at": "t", "updated_at": "t", "workflow_id": "test.yml"},
        ],
        "total_count": 2,
    }
    def handler(request):
        if request.url.path.endswith("/pulls/5"):
            return httpx.Response(200, json=pr_response)
        if "/actions/tasks" in request.url.path:
            return httpx.Response(200, json=tasks_response)
        return httpx.Response(404)
    mock_transport.handler = handler

    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)

    fetched = []
    def fake_fetch_log(*, container, owner, repo, task_id, **kwargs):
        from forge.errors import NotFoundError
        fetched.append(task_id)
        if task_id == 201:
            raise NotFoundError(f"no log on disk for run {task_id}")
        return f"---log for {task_id}---\n"
    monkeypatch.setattr(logs, "fetch_log", fake_fetch_log)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    # --no-failed-only flips default
    result = CliRunner().invoke(
        cli, ["pr", "log", "5", "-R", "o/r", "--container", "fj", "--no-failed-only"])
    assert result.exit_code == 0, result.output
    assert fetched == [200, 201]
    assert "===== run #1 \"a\" (id=200) status=failure =====" in result.output
    assert "===== run #1 \"b\" (id=201) status=success =====" in result.output
    assert "no log on disk for run 201" in result.output


def test_pr_log_no_matching_runs_exits_0_with_warning(monkeypatch, mock_transport):
    import httpx
    from click.testing import CliRunner

    from forge.cli.main import cli

    pr_response = {
        "number": 5, "title": "x", "state": "open", "merged": False, "draft": False,
        "user": {"login": "u"}, "head": {"ref": "f", "sha": "needle"}, "base": {"ref": "m"},
        "created_at": "t", "html_url": "u", "labels": [],
    }
    tasks_response = {"workflow_runs": [], "total_count": 0}
    def handler(request):
        if request.url.path.endswith("/pulls/5"):
            return httpx.Response(200, json=pr_response)
        return httpx.Response(200, json=tasks_response)
    mock_transport.handler = handler

    from forge import client as client_mod
    orig = client_mod.ForgejoClient.__init__
    def patched(self, *, host, token, transport=None, timeout=10.0, debug=False):
        orig(self, host=host, token=token,
             transport=mock_transport.transport(), timeout=timeout, debug=debug)
    monkeypatch.setattr(client_mod.ForgejoClient, "__init__", patched)
    monkeypatch.setenv("FORGEJO_TOKEN", "tok")

    result = CliRunner().invoke(
        cli, ["pr", "log", "5", "-R", "o/r", "--container", "fj"])
    assert result.exit_code == 0
    assert "no" in result.output.lower() and "run" in result.output.lower()


def test_pr_comment_and_edit_accept_body_file(mock_transport, monkeypatch):
    from tests.cli.test_issue import _patch_client

    _patch_client(monkeypatch, mock_transport)
    bodies = []
    def handler(r):
        bodies.append(json.loads(r.content)["body"])
        return httpx.Response(201, json={"html_url": "https://x/pulls/7"})
    mock_transport.handler = handler
    runner = CliRunner()
    for args in (["comment", "7"], ["edit", "7"], ["create", "--title", "t",
                                                    "--base", "main", "--head", "f"]):
        result = runner.invoke(cli, ["pr", *args, "-R", "samoore/storyteller",
                                     "--body-file", "-"], input="piped")
        assert result.exit_code == 0, result.output
    assert bodies == ["piped", "piped", "piped"]


# --- #20: paging, --limit, --label, --base, --head -----------------------------

def _paged(request, items, max_page=30):
    size = min(int(request.url.params.get("limit", 30)), max_page)
    page = int(request.url.params.get("page", 1))
    return httpx.Response(200, json=items[(page - 1) * size: page * size])


def _pr(n, base="main", head=None, labels=()):
    raw = json.loads((FIXTURES / "forgejo" / "pr.json").read_text())
    return {**raw, "number": n, "base": {**raw["base"], "ref": base},
            "head": {**raw["head"], "ref": head or f"fix/{n}"},
            "labels": [{"name": name, "color": "fff"} for name in labels]}


def test_pr_list_pages_and_honours_limit(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    items = [_pr(n) for n in range(1, 80)]
    mock_transport.handler = lambda r: _paged(r, items)
    out = CliRunner().invoke(cli, ["pr", "list", "-R", "o/r", "--limit", "65",
                                    "--json", "number"]).output
    assert [row["number"] for row in json.loads(out)] == list(range(1, 66))
    out = CliRunner().invoke(cli, ["pr", "list", "-R", "o/r", "--json", "number"]).output
    assert len(json.loads(out)) == 30


def test_pr_list_filters_by_base_head_and_label(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    items = [_pr(1, base="test"), _pr(2, base="main", head="release/v1"),
             _pr(3, base="main", labels=["release"]), _pr(4, base="test", labels=["release"])]
    mock_transport.handler = lambda r: _paged(r, items)

    def numbers(*args):
        result = CliRunner().invoke(cli, ["pr", "list", "-R", "o/r", "--json", "number", *args])
        assert result.exit_code == 0, result.output
        return [row["number"] for row in json.loads(result.output)]

    assert numbers("--base", "test") == [1, 4]
    assert numbers("--head", "release/v1") == [2]
    assert numbers("--label", "release") == [3, 4]
    assert numbers("--base", "main", "--label", "release") == [3]


# --- #20: pr create --label, pr merge --delete-branch, statusCheckRollup, --jq --

def test_pr_create_with_labels_sends_label_ids(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    posted = {}
    def handler(r):
        if r.url.path.endswith("/labels"):
            return _paged(r, [{"id": 3, "name": "bug"}, {"id": 9, "name": "release"}])
        posted.update(json.loads(r.content))
        return httpx.Response(201, json={"html_url": "https://f.test/o/r/pulls/8"})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "create", "-R", "o/r", "--base", "main",
                                       "--head", "x", "--title", "t",
                                       "--label", "release", "--label", "bug"])
    assert result.exit_code == 0, result.output
    assert posted["labels"] == [9, 3]


def test_pr_create_unknown_label_opens_nothing(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    methods = []
    def handler(r):
        methods.append(r.method)
        return _paged(r, [{"id": 3, "name": "bug"}])
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "create", "-R", "o/r", "--base", "main",
                                       "--head", "x", "--title", "t", "--label", "nope"])
    assert result.exit_code == 2
    assert "nope" in result.output
    assert "POST" not in methods


def test_pr_merge_delete_branch(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    captured = {}
    def handler(r):
        captured["body"] = json.loads(r.content)
        return httpx.Response(200, json={})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "merge", "7", "-R", "o/r", "--delete-branch"])
    assert result.exit_code == 0, result.output
    assert captured["body"] == {"Do": "merge", "delete_branch_after_merge": True}


def test_pr_view_status_check_rollup(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    def handler(r):
        if r.url.path.endswith("/commits/abc1234/status"):
            return httpx.Response(200, json={"state": "failure", "statuses": [
                {"status": "failure", "context": "test", "target_url": "u",
                 "description": "d", "created_at": "t0"}]})
        return httpx.Response(200, json=_pr(7) | {"head": {"ref": "x", "sha": "abc1234"}})
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "view", "7", "-R", "o/r",
                                       "--json", "number,statusCheckRollup"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"number": 7, "statusCheckRollup": [
        {"__typename": "StatusContext", "context": "test", "state": "FAILURE",
         "targetUrl": "u", "description": "d", "startedAt": "t0"}]}


def test_pr_list_status_rollup_only_fetched_when_asked(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    paths = []
    def handler(r):
        paths.append(r.url.path)
        if "/commits/" in r.url.path:
            return httpx.Response(200, json={"state": "success", "statuses": None})
        return _paged(r, [_pr(1), _pr(2)])
    mock_transport.handler = handler
    out = CliRunner().invoke(cli, ["pr", "list", "-R", "o/r", "--json", "number"]).output
    assert not any("/commits/" in p for p in paths)
    out = CliRunner().invoke(cli, ["pr", "list", "-R", "o/r",
                                    "--json", "number,statusCheckRollup"]).output
    assert json.loads(out) == [{"number": 1, "statusCheckRollup": []},
                               {"number": 2, "statusCheckRollup": []}]


def test_jq_on_pr_list(mock_transport, monkeypatch):
    _patch_client(monkeypatch, mock_transport)
    mock_transport.handler = lambda r: _paged(r, [_pr(1), _pr(2)])
    result = CliRunner().invoke(cli, ["pr", "list", "-R", "o/r", "--json", "number",
                                       "--jq", "map(.number) | add"])
    assert result.output == "3\n"


def test_pr_checks_with_no_statuses(mock_transport, monkeypatch):
    # Forgejo sends "statuses": null and state "" for a commit with no checks (#29).
    _patch_client(monkeypatch, mock_transport)
    def handler(r):
        if "/commits/" in r.url.path:
            return httpx.Response(200, json={"state": "", "statuses": None})
        return httpx.Response(200, json=_pr(7))
    mock_transport.handler = handler
    result = CliRunner().invoke(cli, ["pr", "checks", "7", "-R", "o/r"])
    assert result.exit_code == 0, result.output
    assert result.output == "Combined: none (no checks reported)\n"
