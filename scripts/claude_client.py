#!/usr/bin/env python3
"""
The one place that builds the Claude API client.

Two ways to authenticate, chosen here so no script has to care:

1. **Workload identity federation** (preferred in GitHub Actions). The workflow
   proves to Anthropic that it is this repository running on GitHub, and gets a
   short-lived token in return. No long-lived key is stored anywhere. It is used
   when `.github/claude-federation.json` holds the rule's ids AND the job has
   `permissions: id-token: write`.
2. **An API key** in `ANTHROPIC_API_KEY` (a laptop, or a workflow before the
   ids are filled in). This is what `anthropic.Anthropic()` does by itself.

Why the identity token is fetched fresh every time: GitHub's token lives about
five minutes and Anthropic accepts each one once. A recap run lasts longer than
that, and the SDK exchanges again whenever its own short-lived token nears
expiry, so a token saved to a file at the start of the job would be refused on
the second exchange. `fetch_github_oidc_token` asks GitHub for a new one on
every call instead.

Setup is in `.github/claude-federation.md`.
"""

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent.parent / ".github" / "claude-federation.json"
DEFAULT_AUDIENCE = "https://api.anthropic.com"
REQUIRED_IDS = ("federation_rule_id", "organization_id", "service_account_id")


def load_config(path=None):
    """The ids of the federation rule, or {} when the file is missing or unreadable."""
    path = Path(path) if path else CONFIG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    config = {k: v.strip() for k, v in data.items() if isinstance(v, str) and v.strip()}
    events = data.get("events")
    if isinstance(events, list):
        config["events"] = [e for e in events if isinstance(e, str) and e]
    return config


def in_github_actions_with_oidc():
    """True when this job may ask GitHub for an identity token (`id-token: write`)."""
    return bool(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
                and os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN"))


def event_allowed(config):
    """True when the rule admits the event that started this run.

    The rule was created with "Allowed events: Only push", so a run started by
    hand (`workflow_dispatch`, which is how Draw Comic runs) would be refused.
    `events` in the config mirrors the rule; such a run uses the API key instead
    of failing. An empty or missing list means the rule admits any event.
    """
    events = config.get("events") or []
    return not events or os.environ.get("GITHUB_EVENT_NAME", "") in events


def federation_ready(config=None):
    """True when the rule's ids are filled in, GitHub will issue identity tokens,
    and the rule admits this run's event."""
    config = load_config() if config is None else config
    return (all(config.get(k) for k in REQUIRED_IDS)
            and in_github_actions_with_oidc()
            and event_allowed(config))


def credentials_available():
    """True when a script can reach the API at all, by federation or by key."""
    return bool(os.environ.get("ANTHROPIC_API_KEY")) or federation_ready()


def fetch_github_oidc_token(audience=DEFAULT_AUDIENCE):
    """Ask GitHub for a brand-new identity token for this job."""
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    sep = "&" if "?" in url else "?"
    request = urllib.request.Request(
        f"{url}{sep}audience={urllib.parse.quote(audience, safe='')}",
        headers={"Authorization": f"Bearer {os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["value"]


def make_client(config=None, quiet=False, **kwargs):
    """An `anthropic.Anthropic` client, federated when it can be, keyed otherwise.

    With federation the `ANTHROPIC_API_KEY` in the environment is ignored (the
    SDK does not read credential variables when `credentials=` is passed), so
    the old secret can stay in place as the fallback without overriding it.
    """
    import anthropic

    config = load_config() if config is None else config
    if federation_ready(config):
        try:
            from anthropic import WorkloadIdentityCredentials
        except ImportError:
            WorkloadIdentityCredentials = None
            if not quiet:
                print("  Claude auth: this anthropic package is too old for federation; using the API key")
        if WorkloadIdentityCredentials is not None:
            audience = config.get("audience", DEFAULT_AUDIENCE)
            credentials = WorkloadIdentityCredentials(
                identity_token_provider=lambda: fetch_github_oidc_token(audience),
                federation_rule_id=config["federation_rule_id"],
                organization_id=config["organization_id"],
                service_account_id=config["service_account_id"],
                workspace_id=config.get("workspace_id"),
            )
            if not quiet:
                print(f"  Claude auth: workload identity federation (rule {config['federation_rule_id']})")
            return anthropic.Anthropic(credentials=credentials, **kwargs)
    return anthropic.Anthropic(**kwargs)
