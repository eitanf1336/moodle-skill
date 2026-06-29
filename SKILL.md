---
name: moodle-context
description: Query Moodle via a local read-only CLI for courses, deadlines, assignments, submissions, grades, forums, and attached files.
---

# Moodle Context

Use `scripts/moodle_query.py` (or the `moodle-skill` launcher, if it is on the
PATH) for live Moodle data. Do not guess course IDs, assignment IDs, due dates,
grades, submission status, forum posts, or file contents.

Before answering, read `memory.md` if it exists.

## Setup / not connected

The skill needs a saved token (`config.ini`). If it is missing or expired,
queries fail with a Moodle token error. To check first:

```bash
moodle-skill status        # exit 0 = connected, 1 = not (also: python3 scripts/get_token.py --check)
```

If it is not connected, do BOTH of these:

1. Tell the user the skill isn't connected yet, and that they can set it up
   themselves any time by running `moodle-skill login`.
2. Offer to do it for them. With their OK, run the login — it opens a real
   Chrome window for the user to log in (university SSO works); the token is
   captured automatically and saved:

   ```bash
   moodle-skill login        # interactive: a browser opens; the user logs in
   ```

   This blocks until the user finishes logging in, so allow a generous timeout
   (the command itself waits up to ~240s). Do not ask the user for their Moodle
   password — the browser handles login. After it succeeds, re-run the query.

Treat a token/auth error from any query the same way: stop, explain, and run
`moodle-skill login` (with the user's OK) rather than inventing an answer.

## Defaults

- Ignore hidden Moodle courses unless the user explicitly asks for them.
- Treat visible courses as the current/relevant course set.
- Prefer live Moodle data over memory for deadlines, submissions, grades, forums, and files.
- Use `courses` to find course IDs and `assignments` to find assignment IDs.

## Commands

```bash
python3 scripts/moodle_query.py courses
python3 scripts/moodle_query.py assignments
```

Use course IDs from `courses` with `course-content`, `forum`, and
course-scoped `assignments`. Use assignment IDs from `assignments` with
`submission-status`, `assignment-raw`, `assignment-files`, and `file-text`.
Use `file-text` with a direct Moodle file URL or local PDF path when that is
more convenient.

## Notes

- `file-text` currently supports PDFs through `pdftotext`.
- Add local course aliases in `references/course-aliases.md` only when the user asks.
- Treat Moodle API errors as authoritative; do not invent fallback answers.
