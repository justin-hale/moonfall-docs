# Checking records

One file per recap the generator has published since the checking pass was
added: `session-N.md` lists every correction the checker made to the writer's
draft before it went out, with the reason and the place in the recording that
settles it, and any quotation the automatic check still could not find in the
transcript.

These are written by `scripts/automate_session.py` and committed with the
recap. They are not part of the site. Read one when a recap looks wrong: it
says what was already changed and what was flagged but left. To correct a
published recap, use `/fix-notes`; do not edit these files.
