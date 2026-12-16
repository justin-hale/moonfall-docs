# Recap dry runs: 02-check

Does the checking pass catch what the writer gets wrong, and does a newer writer need less correcting? Sessions 70 and 71 written from rebuilt turns with the tighter writing rules, then checked by Claude Opus 5.5 at high effort. Writers: Claude Sonnet 5 (s5), Claude Sonnet 5.5 (s55) and Claude Opus 5.5 (opus). Each run keeps the writer's draft from before the check (.unchecked.md) and the record of what the checker changed (.check.md). From the campaign context as it stood before each session. The first run (session-71 s5-check) was made before the checker was told to leave callbacks to earlier sessions alone.

| Session | Label | Recap model | Rebuilt turns | Tight rules | Checking pass | Quotations flagged | Tokens in | Tokens out | Est. cost | Writer seconds | Result |
|---|---|---|---|---|---|---|---|---|---|---|---|
| session-70 | opus-check | claude-opus-5-5 | yes | yes | claude-opus-5-5: did not run | 0 of 0 | 0 | 0 | $0.00 |  | no recap (the model call failed; see run.log) |
| session-70 | s5-check | claude-sonnet-5 | yes | yes | claude-opus-5-5: did not run | 0 of 0 | 0 | 0 | $0.00 |  | no recap (the model call failed; see run.log) |
| session-70 | s55-check | claude-sonnet-5-5 | yes | yes | claude-opus-5-5: did not run | 0 of 0 | 0 | 0 | $0.00 |  | no recap (the model call failed; see run.log) |
| session-71 | opus-check | claude-opus-5-5 | yes | yes | claude-opus-5-5: did not run | 0 of 0 | 0 | 0 | $0.00 |  | no recap (the model call failed; see run.log) |
| session-71 | s5-check | claude-sonnet-5 | yes | yes | claude-opus-5-5 (high): 16 fixed, 0 not applied | 0 of 10 | 193,485 | 35,505 | $1.16 | 145.7 | ok |
| session-71 | s55-check | claude-sonnet-5-5 | yes | yes | claude-opus-5-5: did not run | 0 of 0 | 0 | 0 | $0.00 |  | no recap (the model call failed; see run.log) |

Costs are estimates at list price from the token counts each call reported.
