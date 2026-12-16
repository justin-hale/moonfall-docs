# Recap dry runs: 01-turns

Does giving the recap model rebuilt speaker turns reduce errors? Sessions 70 and 71, each written twice from the published transcript and twice from rebuilt turns, same model and prompt, from the campaign context as it stood before each session. Two samples per setup show how much one run differs from the next.

| Session | Label | Recap model | Rebuilt turns | Transcript chars | Tokens in | Tokens out | Est. cost | Seconds | Result |
|---|---|---|---|---|---|---|---|---|---|
| session-70 | baseline-a | claude-sonnet-5 | no | 169,608 | 122,933 | 17,098 | $0.42 | 214.3 | ok |
| session-70 | baseline-b | claude-sonnet-5 | no | 169,608 | 122,933 | 15,483 | $0.40 | 197.4 | ok |
| session-70 | turns-a | claude-sonnet-5 | yes | 133,050 | 102,505 | 9,658 | $0.30 | 118.5 | ok |
| session-70 | turns-b | claude-sonnet-5 | yes | 133,050 | 102,505 | 9,184 | $0.30 | 116.7 | ok |
| session-71 | baseline-a | claude-sonnet-5 | no | 202,891 | 138,687 | 17,079 | $0.45 | 216.4 | ok |
| session-71 | baseline-b | claude-sonnet-5 | no | 202,891 | 138,687 | 16,130 | $0.44 | 215.5 | ok |
| session-71 | turns-a | claude-sonnet-5 | yes | 158,903 | 113,821 | 18,503 | $0.41 | 241.5 | ok |
| session-71 | turns-b | claude-sonnet-5 | yes | 158,903 | 113,821 | 16,705 | $0.39 | 216.5 | failed validation: no YAML frontmatter block at the top of the file |

Costs are estimates at list price from the token counts each call reported.
