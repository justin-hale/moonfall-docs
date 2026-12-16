# Moonfall Sessions - D&D Campaign Documentation Site

## Project Overview
This is a Docusaurus site (v3.9.2) serving as the documentation site for a D&D campaign called "Moonfall Sessions," hosted at moonfallsessions.com.

## Key Directories
- `docs/sessions/` - Session recaps (session-N.md, interlude-N.md)
- `docs/transcripts/` - Cleaned transcripts (.md and .json)
- `docs/npcs/`, `docs/locations/`, `docs/organizations/`, `docs/items/` - Wiki pages. Each ends in a `## Session History` section that the generator appends to after every recap (`scripts/wiki_update.py`); give a page `aliases:` in its frontmatter so recaps that use another name still reach it. A page in `docs/player-characters/` is kept current the same way only if it has a `## Session History` section (the side-arc characters Tex, Shade and Ward do). When a recap gives a real part to someone or something with no page, the generator writes a stub and the workflow opens a draft "Stub wiki pages" PR: fill in or delete each stub before merging
- `data/campaign-kb.md` - Campaign knowledge base (canonical names, errors, plot threads)
- `data/campaign-state.md` - Auto-updating running memory of all sessions (written after each recap by `scripts/campaign_memory.py` from the whole checked recap and the whole file)
- `data/publication-arc.json` - Publication meta-narrative config (writer personas, storyline beats)
- `data/character-sheets.json` - How each character looks, for comic art (only what the table has said; `gaps` lists the rest)
- `data/captions/` - The raw caption file of each session (`YYYY-MM-DD.srt`), kept by the generator so a recap can be regenerated from the same input; never hand-edit
- `data/recap-checks/` - What the checking pass changed in each recap's draft before it was published (`session-N.md`, written by the generator; not on the site; never hand-edit)
- `data/comics/<slug>/` - Comic panel scripts (`script.json`, hand-editable) and raw panel art; lettered pages go to `static/img/comics/`
- `scripts/` - Automation scripts (Python)
- `plugins/` - Transcript processing scripts

## Session Recap Generation
When creating or editing session recaps, always:
- Reference `data/campaign-kb.md` for correct character names, locations, and spelling
- Reference `data/campaign-state.md` for callbacks to previous sessions
- Follow the format and style of existing sessions in `docs/sessions/`
- Use the character roster in `data/campaign-kb.md` to map player names to character names

## Generation Guardrails (automated)
`scripts/recap_postprocess.py` runs after every generation and deterministically
fixes what the model cannot know, because it kept inventing it (wrong dates on
sessions 58 and 59, fabricated podcast URLs, "Brew" for Bru). Details in
`scripts/README.md`.
- The session **date** always comes from the transcript filename — never from the model. The stats extractor joins recaps to transcripts on it.
- **podcastlink** is retired — the campaign no longer publishes a podcast, so the key is stripped from every new recap. Older recaps keep the links they already have, even if regenerated.
- The name rules below are enforced from the tables in `data/campaign-kb.md`, not just requested in the prompt — so a row added by `/fix-notes` protects every future recap.
- Links to pages that do not exist are unwrapped to plain text.
- The layout is fixed in code, not asked of the model: each `Players Present` line is written `- **Player** as **Character** — Class` (linked, with the class from the roster's Notes cell or from `class` in `data/side-arcs.json`), the date line, byline and any italic line under it each get a line of their own, and quotations on adjacent `> ` lines are given a paragraph each.
- A recap missing its frontmatter, its `Players Present`/`Plot Events` sections, or still holding template placeholders **fails the run** instead of publishing.

## What the Recap Model Reads
Meet's caption track comes in 4-second cues that each name everyone speaking, so the published transcript of a caption session alternates half-sentences between speakers. `scripts/speaker_turns.py` rebuilds whole speaker turns from the kept captions, and that is what the recap model is given (the log line `Reading from:` says which). The published transcript and the stats inputs are not affected. Sessions transcribed from Meet's own Transcript document need no rebuilding and are left alone.

To try a change to the generator on an old session, use a dry run (`python scripts/automate_session.py --dry-run --session-number N`, or the **Recap Dry Run** workflow via `data/dry-run-request.json` on a branch other than main). It writes drafts to `dry-runs/` and publishes nothing. Details in `scripts/README.md`.

## The Checking Pass
Every draft is read a second time against the transcript before it is published. `scripts/quote_check.py` (plain code) finds each quotation in the transcript and flags one that is credited to the wrong speaker, stitched from two people's words, paraphrased or missing. `scripts/recap_check.py` then has a second model (`CHECK_MODEL` in `scripts/automate_session.py`) return corrections as exact replacements with transcript evidence; the generator applies them, so unflagged text stays as written, and the frontmatter, date line, byline, headings and signed editorial notes cannot be changed. The guardrails run afterwards, and the campaign memory and wiki are updated from the checked recap.
- The record of what was changed is saved to `data/recap-checks/session-N.md` and shown on the workflow run's summary page. Read it first when a recap looks wrong.
- The pass never blocks a recap: if it fails, the draft is published as written and the record says so.
- The writer's accuracy rules are `WRITING_RULES` in `scripts/recap_check.py` (the checker enforces the same list). Change them there, and try the change with a dry run.
- The recap model is not shown the entries of the Session Correction Log in `data/campaign-kb.md`, only each entry's `**Pattern:**` line. So every `/fix-notes` entry needs a Pattern line written as a general rule ("credit a quotation to the person who said it"), not as an account of one session.
- `python scripts/quote_check.py docs/sessions/session-N.md` runs the quotation check on any recap that has a transcript.
- The checker also listens to the first ten minutes of each recording for remarks about mistakes in earlier notes. They are listed at the top of the record under "Feedback on earlier notes"; nothing is changed automatically, so run `/fix-notes` for each.

## New Names
After each recap the generator lists the names in it that `data/campaign-kb.md` does not hold and adds them to that file under "Names Awaiting Confirmation", marked as unconfirmed spellings (the captions guess at names), and onto the workflow run's summary page. Recaps keep to the spelling in that table. When the DM confirms or corrects one, move its row to the NPC or Locations table with the wrong spellings as aliases, delete it from that section, and rerun `python scripts/extract_session_stats.py --all` (rows in those two tables feed the stats). Do not add a common word or a common first name as an alias: every alias is replaced in every later recap.

## Character Name Rules (CRITICAL)
- Bru is ALWAYS "Bru", NEVER "Brew"
- Elspeth is ALWAYS "Elspeth", NEVER "Ellsworth" or "Elizabeth"
- Leliana is ALWAYS "Leliana", NEVER "Liliana"
- Eldoran is ALWAYS "Eldoran", NEVER "Elderan"
- Greyport is ALWAYS "Greyport", NEVER "Grayport"
- Astro is ALWAYS "Astro", NEVER "Astra"

## Leliana and Helisanna (one player, two personas)
Luke Neverisky plays one woman with two personas. Helisanna Doomfall was his original character. She split apart in Session 34, and the DM ran her as a separate character through Session 56. Since Session 57 Leliana and Helisanna have been "two sides of the same coin": one person who switches between the personas at will. Never describe Helisanna as departed, as an NPC, or as Leliana's patron, and don't call either persona "the original" (since Session 57 she is "both of them"). The full account, and how to write about her, is in the "Leliana and Helisanna" section of `data/campaign-kb.md`.

## Session File Format
```yaml
---
title: "N: Title"
date: YYYY-MM-DD
description: "One paragraph summary"
summary: "One paragraph summary"
author: "Persona Name"        # sessions 58+ only, stamped by the generator
beat: "beat-id"               # sessions 58+ only, stamped by the generator
---

***Date***

*Byline line (sessions 58+, e.g. "Compiled by Vellum, Archival Construct of the Moonfall Chronicle")*

## Players Present
- **Player** as **Character** — Class

## Plot Events
### Section Title
Narrative content...

---
```

## Publication Meta-Narrative (sessions 58+)
The session notes are framed as an in-world publication, *The Moonfall Chronicle*, with fictional staff writers whose storyline unfolds across recaps. `data/publication-arc.json` is the single source of truth for personas, storyline beats, and per-beat voice directives — beats auto-advance by session number, and the generator (`scripts/automate_session.py`) stamps `author:`/`beat:` frontmatter and the byline deterministically.
- Editorial notes are italic blockquotes between narrative sections, signed with the writer's sigil (e.g. `— V.`, `— P.A.`). They comment on the writing, never contradict recorded events.
- Manual edits and `/fix-notes` corrections must preserve bylines and editorial notes.
- NEVER retroactively add personas, bylines, or editorial notes to sessions before 58.
- `data/campaign-state.md` and `data/campaign-kb.md` stay persona-neutral: record only in-world campaign events, never publication-meta content.
- The writers' conflict NEVER resolves on its own — only the DM flipping `finale.active` in `data/publication-arc.json` (after the party resolves it in-game) ends it.

## Correcting Published Notes
Run `/fix-notes <page URL or session number> — <what is wrong>` (`.claude/commands/fix-notes.md`). Paste the link straight from the live site — the last path segment is the filename stem, so `https://moonfallsessions.com/sessions/session-59/` resolves to `docs/sessions/session-59.md`. The workflow is: verify against the transcript (the only source of truth), fix every place the error landed, print a signed correction notice in the recap's own persona voice, and propagate to `data/campaign-state.md` and `data/campaign-kb.md`.
- The transcript decides. Never correct a detail you could not confirm in `docs/transcripts/` — ask instead.
- A session's correction is issued by the persona in ITS `author:` frontmatter, not whoever holds the masthead now. Sessions with no `author:` predate the arc and are corrected silently.
- Correction conventions (heading, placement, per-persona voice) live in the `corrections` block of `data/publication-arc.json`.
- Every correction gets an entry in the Session Correction Log in `data/campaign-kb.md`, plus new rows in the NPC and transcription-error tables where applicable.
- Corrections are never retracted or edited away — the amendment is part of the record.

## Publishing
A new episode reaches readers through three workflows, in this order. Only the
first one starts anything — the other two are useless until it has run.

1. **Process Episode** (`process-episode.yml`, `scripts/ci_process.py`) — the
   intake. Scheduled Saturdays 14:00 UTC, also dispatchable. Pulls the
   recording from Google Drive, extracts the MP3, takes the transcript from
   Meet's "… - Transcript" document when one exists (falling back to the
   caption track embedded in the recording), cuts the release, updates the
   RSS feed, and opens an "Add SRT for Episode N" PR. **This is where a new
   episode begins.** It deliberately stops there: nothing publishes until that
   PR is merged. State lives in `data/episodes.json` (never hand-edit it except
   to repair a lost run); see `scripts/README.md` for the resume rules. A
   failed run goes red in the Actions tab and nowhere else — it sends no
   Discord notice, so nothing pushes a broken intake to anyone.
2. **Generate Session Notes** (`generate-session.yml`) — fires when that PR
   merges and the `.srt` lands in `transcripts_raw/` on main. Generates the
   recap, commits, builds, deploys, and posts to Discord. Dispatching it with
   an empty `transcripts_raw/` is a deliberate no-op: it exits 0, redeploys the
   unchanged site, and skips the Discord job. That is *not* a way to publish a
   new episode — it has nothing to publish.
3. **Deploy to GitHub Pages** (`deploy.yml`) — fires on any push to main, and
   can be dispatched by hand. This is how corrections and manual edits reach
   readers. It always builds the **tip of main**, never the commit that
   triggered it: runs queue on the shared `pages` concurrency group, and
   publishing a stale tree silently un-publishes whatever landed while it
   waited.

A merge to main is therefore live within a few minutes. Nothing needs to be
deployed by hand.

### Starting or retrying a run without dispatch
Claude's GitHub access can push and merge but gets a 403 on workflow dispatch
and re-run. Three request files give it (or anyone) a trigger that is just a
commit (on main for the first two):

- `data/intake-request.json` — a change starts **Process Episode**. Leave the
  fields empty to scan Drive as the Saturday run does, or set `drive_file_id`
  (and optionally `episode_number`, `session_date`) to process one recording.
- `data/notes-request.json` — a change re-runs **Generate Session Notes** for
  whatever transcript is still queued in `transcripts_raw/`. Use it to retry a
  failed generation.
- `data/dry-run-request.json` — a change **on any branch except main** starts
  **Recap Dry Run**, which regenerates the listed sessions into `dry-runs/` on
  that branch and publishes nothing. Each run is a billed model call; keep
  `runs` empty on main.

Edit the `note` field so the commit is not empty. None of these files is state:
the workflows read them only on the push that changed them.


### Claude API credentials
`scripts/claude_client.py` builds the API client for every script. In GitHub Actions it uses workload identity federation when `.github/claude-federation.json` holds the rule's ids (no stored key; billed to the account that owns the rule), and the `ANTHROPIC_API_KEY` secret otherwise. The ids are not secrets and are committed. Setup and troubleshooting: `.github/claude-federation.md`. A workflow that calls Claude needs `permissions: id-token: write`.

## Commands
- `/fix-notes <page URL or session number> — <what is wrong>` - Correct a published recap (see above)
- `python scripts/comic_scene.py <session> [--scene "Heading"]` - Draw a scene as a comic page and embed it under that heading in the recap (local only, with your own `ANTHROPIC_API_KEY` and `GEMINI_API_KEY`: the **Draw Comic** workflow was removed in December 2026 to stop the spend, and can be restored from git history). Comic text is lettered in code, never by the image model
- `npm run build` - Build the Docusaurus site
- `npm run start` - Start dev server
- `python scripts/automate_session.py` - Generate session notes from transcript (also updates session stats)
- `python scripts/automate_session.py --dry-run --session-number N` - Regenerate a session into `dry-runs/` without publishing or updating anything
- `python scripts/extract_session_stats.py --all` - Rebuild `data/session-stats.json` + `static/data/session-stats.csv` (deterministic, no API)
- `python scripts/analyze_session_personality.py --all [--local]` - Score player personalities per session via Claude Haiku (cached in `data/personality-cache/`)

## Session Stats
- `data/session-stats.json`, `data/session-stat-blocks.json` (slim slice for recap-page stat blocks), and `static/data/session-stats.csv` are GENERATED - never hand-edit; rerun the extractor instead
- The stats dashboard lives at `/stats` (`src/pages/stats.tsx`); per-session stat blocks are auto-injected on recap pages via `src/theme/DocItem/Content`
- Side arcs (a guest DM, different characters) are described in `data/side-arcs.json`. The extractor applies an arc to any session whose recap lists one of its characters under Players Present, so a wrong attendance list gives wrong stats: fix the recap, then rerun the extractor. An arc whose cast includes a regular character (Justin guest-DMing Sessions 67–68 while Topher played Scarlet) lists its recaps under `sessions` instead
- The personality rubric in `analyze_session_personality.py` is frozen - changing it requires rescoring all sessions with `--force`
