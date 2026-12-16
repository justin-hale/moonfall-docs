# Claude API auth by workload identity federation

The workflows that call the Claude API (**Generate Session Notes**, **Recap Dry
Run**, **Draw Comic**) can authenticate without a stored API key. GitHub gives
each job a short-lived identity token; Anthropic exchanges it for a short-lived
access token if it matches a rule you created. The Anthropic account that owns
the rule is the one that is billed.

`scripts/claude_client.py` does the exchange. It switches to federation when
the three ids below are filled in, and uses the `ANTHROPIC_API_KEY` secret
otherwise, so this can be merged before the rule exists.

## One-time setup (the person whose Anthropic account will pay)

1. In the Claude Console open **Workload identity**
   (<https://platform.claude.com/keys/workload-identity>) and choose
   **Connect workload**, then the **GitHub Actions** tile.
2. Issuer: `https://token.actions.githubusercontent.com` (prefilled).
3. Subject: `repo:justin-hale/moonfall-docs:ref:refs/heads/*`
   This admits any branch of this repository and nothing else. Dry runs happen
   on branches other than main, so `refs/heads/main` alone is too narrow.
4. Audience: `https://api.anthropic.com`
5. Scope: `workspace:developer`. Token lifetime: the default (600 seconds).
6. Finish the wizard. It creates an issuer, a service account and a rule.
7. Put the three ids in `.github/claude-federation.json`:
   - `federation_rule_id` (starts `fdrl_`)
   - `service_account_id` (starts `svac_`)
   - `organization_id` (a UUID, on the Console's organization settings page)
   - `workspace_id` only if the rule covers more than one workspace
8. Make sure that account has credit, and set a spend limit on the workspace.

These ids are not secrets: a token is only issued to a job GitHub vouches for as
this repository. Nothing has to be stored in the repository's settings.

## Runs started by hand

The rule was created with "Allowed events: Only push". A run started with the
Run workflow button (Draw Comic, or Generate Session Notes dispatched by hand)
would be refused, so `"events": ["push"]` in the config makes those runs use the
`ANTHROPIC_API_KEY` secret instead. If the rule is widened to other events, add
them to that list, or empty it to mean any event.

## Going back to a key

Empty the ids in `.github/claude-federation.json`. The `ANTHROPIC_API_KEY`
secret is used again on the next run.

## If a run fails to authenticate

- `invalid_grant` or a subject mismatch: the rule's subject or audience does not
  match. The job's subject is `repo:justin-hale/moonfall-docs:ref:refs/heads/<branch>`.
- No "Claude auth: workload identity federation" line in the log: the ids are
  empty, or the workflow lacks `permissions: id-token: write`.
- `credit balance is too low`: the account that owns the rule needs credit.
