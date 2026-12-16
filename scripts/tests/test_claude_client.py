"""Tests for scripts/claude_client.py (how the workflows authenticate to the Claude API)."""

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claude_client as cc  # noqa: E402

IDS = {"federation_rule_id": "fdrl_x", "organization_id": "org-x", "service_account_id": "svac_x"}
OIDC = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://gh.example/token?api-version=2",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "runner-token"}


def test_committed_config_is_valid_and_empty_ids_mean_api_key(monkeypatch):
    config = cc.load_config()
    assert set(cc.REQUIRED_IDS) | {"note"} >= set(config) - {"workspace_id", "audience", "events"}
    for key, value in OIDC.items():
        monkeypatch.setenv(key, value)
    assert cc.federation_ready({}) is False
    assert cc.federation_ready({**IDS, "service_account_id": ""}) is False


def test_federation_needs_both_the_ids_and_github_oidc(monkeypatch):
    for key in OIDC:
        monkeypatch.delenv(key, raising=False)
    assert cc.federation_ready(IDS) is False
    for key, value in OIDC.items():
        monkeypatch.setenv(key, value)
    assert cc.federation_ready(IDS) is True


def test_a_run_the_rule_would_refuse_uses_the_api_key(monkeypatch):
    for key, value in OIDC.items():
        monkeypatch.setenv(key, value)
    config = {**IDS, "events": ["push"]}
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    assert cc.federation_ready(config) is False
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    assert cc.federation_ready(config) is True
    assert cc.load_config()["events"] == ["push"]


def test_a_fresh_identity_token_is_fetched_on_every_call(monkeypatch):
    for key, value in OIDC.items():
        monkeypatch.setenv(key, value)
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append((request.full_url, request.get_header("Authorization")))
        return io.BytesIO(json.dumps({"value": f"jwt-{len(seen)}"}).encode())

    monkeypatch.setattr(cc.urllib.request, "urlopen", fake_urlopen)
    assert [cc.fetch_github_oidc_token(), cc.fetch_github_oidc_token()] == ["jwt-1", "jwt-2"]
    assert seen[0] == ("https://gh.example/token?api-version=2&audience=https%3A%2F%2Fapi.anthropic.com",
                       "Bearer runner-token")


def test_federated_client_ignores_the_api_key_in_the_environment(monkeypatch):
    for key, value in OIDC.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-leftover")
    client = cc.make_client(config=IDS, quiet=True)
    assert client.api_key is None and client.credentials is not None
    for key in OIDC:
        monkeypatch.delenv(key)
    assert cc.make_client(config=IDS, quiet=True).api_key == "sk-leftover"
