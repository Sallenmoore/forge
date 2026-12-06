# src/forge/cli/_common.py
"""Client construction and repo resolution shared by the subcommand modules.

Extracted from cli/issue.py and cli/pr.py, which carried byte-identical
copies. The copies drifted: _build_client consulted FORGEJO_HOST while
_resolve did not, so the API client and the origin-host check could target
different instances. One definition removes the class of bug.

Imports only from the library layer (client/repo/errors/translate), preserving the
dependency direction that keeps that layer extractable.
"""
import itertools
import os

import click

from forge.client import (
    DEFAULT_HOST,
    ForgejoClient,
    discover_token,
    normalize_host,
    read_secrets,
)
from forge.errors import UsageError
from forge.repo import resolve_repo
from forge.translate import JSON_FIELD_NAMES


def resolved_host(host: str | None) -> str:
    """Which Forgejo instance this invocation targets.

    Every caller must agree, so there is exactly one of these. Precedence:
    --host > $FORGEJO_HOST > FORGEJO_HOST in the secrets file (#19) > DEFAULT_HOST.
    """
    return normalize_host(
        host
        or os.environ.get("FORGEJO_HOST")
        or read_secrets().get("FORGEJO_HOST")
        or DEFAULT_HOST
    )


def build_client(token: str | None, host: str | None, debug: bool = False) -> ForgejoClient:
    url = resolved_host(host)
    return ForgejoClient(
        host=url,
        token=discover_token(explicit=token, secrets_path=None,
                             host=url, host_explicit=host is not None),
        debug=debug,
    )


def resolve_spec(ctx, repo_override: str | None = None):
    """Return the RepoSpec for a subcommand's click context, without a client."""
    return resolve_repo(
        r_flag=repo_override or ctx.obj.get("repo"),
        host=resolved_host(ctx.obj.get("host")),
        cwd=os.getcwd(),
        env_default=os.environ.get("FORGEJO_DEFAULT_REPO"),
    )


def resolve(ctx, repo_override: str | None = None):
    """Return (client, RepoSpec) for a subcommand's click context."""
    spec = resolve_spec(ctx, repo_override)
    client = build_client(
        ctx.obj.get("token"), ctx.obj.get("host"), debug=ctx.obj.get("debug", False)
    )
    return client, spec


# `-` means stdin; click.File handles that and closes the file.
body_file_option = click.option(
    "--body-file", type=click.File("r"), default=None,
    help="Read the body from a file (- for stdin)",
)


def read_body(body: str | None, body_file, *, required_by: str | None = None) -> str | None:
    """The body text from --body or --body-file, which are mutually exclusive.

    `required_by` names the command when one of the two must be given.
    """
    if body is not None and body_file is not None:
        raise UsageError("--body and --body-file are mutually exclusive")
    if body_file is not None:
        return body_file.read()
    if body is None and required_by:
        raise UsageError(f"{required_by} requires --body or --body-file")
    return body


limit_option = click.option(
    "-L", "--limit", type=click.IntRange(min=1), default=30, show_default=True,
    help="Maximum number of items to fetch",
)
label_filter_option = click.option(
    "-l", "--label", "labels", multiple=True,
    help="Only items with this label (repeatable; all must match)",
)


def list_rows(client, path: str, params: dict, translate, *, limit: int,
              keep=lambda row: True, page_size: int = 50) -> list[dict]:
    """Up to `limit` translated rows that pass `keep`, paging only as far as needed.

    Filters run client-side, before the limit, so `--limit 5 --label bug` means
    five bug rows rather than the bug rows among the first five.
    """
    # ponytail: client-side filters page through every row in the worst case;
    # push them into Forgejo query params if a repo's backlog makes that slow.
    rows = (translate(raw) for raw in client.paginate(path, params, limit=page_size))
    return list(itertools.islice(filter(keep, rows), limit))


def has_labels(row: dict, labels: tuple[str, ...]) -> bool:
    names = {lbl["name"] for lbl in row.get("labels", [])}
    return all(name in names for name in labels)


def requested_fields(fields_str: str) -> list[str]:
    """Split a `--json a,b,c` argument into field names."""
    return [f.strip() for f in fields_str.split(",") if f.strip()]


def filter_json(rows: list[dict], fields_str: str, registry: str) -> list[dict]:
    """Project gh-shape rows onto the requested `--json` fields.

    `registry` names the JSON_FIELD_NAMES entry that says which fields are legal.
    """
    requested = requested_fields(fields_str)
    known = JSON_FIELD_NAMES[registry]
    for f in requested:
        if f not in known:
            raise UsageError(f"unknown field: {f} — available: {','.join(known)}")
    return [{f: row[f] for f in requested} for row in rows]
