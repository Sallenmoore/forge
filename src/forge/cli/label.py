# src/forge/cli/label.py
import click

from forge.cli._common import emit_json, jq_option
from forge.cli._common import resolve as _resolve
from forge.translate import label_to_gh


@click.group()
def label():
    """Label subcommands."""


@label.command("list")
@click.option("-R", "repo", default=None, help="owner/repo override")
@click.option("--json", "json_fields", default=None,
              help="Comma-separated gh-shape fields to emit as JSON")
@jq_option
@click.pass_context
def label_list(ctx, repo, json_fields, jq_expr):
    """List the repo's labels (every page)."""
    client, spec = _resolve(ctx, repo_override=repo)
    try:
        rows = [label_to_gh(lbl)
                for lbl in client.paginate(f"/repos/{spec.owner}/{spec.repo}/labels")]
    finally:
        client.close()
    if emit_json(rows, json_fields, "label", jq_expr):
        return
    for r in rows:
        click.echo("\t".join([r["name"], r["description"] or "", f"#{r['color']}"]))
