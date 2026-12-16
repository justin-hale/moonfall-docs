# Recap dry runs: 03-federation

One small run to confirm that the workflows can reach the Claude API by workload identity federation. Drafts the campaign-memory update for the published Session 71 recap and writes no recap.

| Session | Label | Recap model | Rebuilt turns | Tight rules | Checking pass | Quotations flagged | Memory update | Tokens in | Tokens out | Est. cost | Writer seconds | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| session-71 | federation | (published recap) | | | | | claude-sonnet-5-5: 13 entries, 4 new names | 42,865 | 2,641 | $0.11 | | ok |

Costs are estimates at list price from the token counts each call reported.
