---
name: skill-shelf-guard
description: "Lint a folder of agent skills (SKILL.md) with a deterministic script. Use when a skill does not trigger or loads the wrong text, after adding, renaming or syncing skills, before publishing a skill or a plugin, or to set up a session-start check of the skills folder."
---

# Skill shelf guard: lint a folder of agent skills

A skill with a broken header does not raise an error. The agent just skips it, or loads another skill with
the same name, or reads a sync-conflict copy. This skill runs one Python script that finds those defects.
It works the same way in Claude Code, Codex, Cursor and Gemini CLI: plain Python 3.9+, standard library only,
no network, no model calls.

The repository root is the folder that contains `scripts/skill_guard.py`. If this skill was copied without the
repository, clone it first: `git clone https://github.com/tonydzi/skill-shelf-guard`.

## When to use

- "My skill does not trigger" / "the agent ignores my skill" / "the wrong skill runs".
- After adding, renaming, merging or syncing skills between machines.
- Before publishing a skill, a plugin or a skills repository.
- "Check my skills folder on every session start."

Do not use it to judge whether a skill is well written. It checks structure, not quality.

## Steps

1. Pick the roots. A root is a folder of skill folders: `~/.claude/skills`, `~/.agents/skills`, `.claude/skills`,
   a plugin's `skills/` directory, or any path. A single skill folder also works. With no argument the script
   takes the common agent skill folders that exist.
2. Run the full check and read the JSON:
   `python3 scripts/skill_guard.py <root> [<root> ...] --json`
   Exit code 0 = clean, 1 = findings, 2 = usage error (for example a root that is not a folder).
3. Group the findings by `rule` and fix them in this order, because earlier ones hide later ones:
   - `frontmatter.*`: fix the header of that `SKILL.md` (quote a description that contains `: `, remove the
     repeated key, add the closing `---`, make `name` equal to the folder name, write a description that says
     when to use the skill).
   - `collision.*`: decide which folder is the real skill; rename or remove the other one. Ask the user before
     removing anything.
   - `conflict.copy`: open both files, merge what differs into the real file, then ask the user before deleting
     the copy. Never delete a conflict copy unread.
   - `secret.literal`: open the file at the reported line. A real secret must be removed from the file and
     rotated by its owner. A false positive can carry the marker `skill-guard: allow-secret` on the same line.
   - `rename.*`: see the README section "Rename registry".
4. Run the command again until it exits 0, or until every remaining finding is one the user accepted. Accepted
   rules go into `--ignore`, for example `--ignore name.invalid`.
5. If the user wants a check on every session start, add the hook from the README section
   "Session-start hook" to their agent settings and run the hook command once by hand to show its output.

## Checks before you say done

- The last run of `scripts/skill_guard.py` on the same roots exited 0, or you listed every remaining finding
  with the reason it stays. Quote the summary line of that run.
- You re-ran the script after the last edit. A result from before the edit proves nothing.
- You did not delete or overwrite a conflict copy, a duplicate skill or a stub without the user's consent.
- For a hook: the settings file is valid JSON and the hook command, run by hand, exits 0.
- If you report "no secrets": say that this is a regex prefilter and name a real secret scanner as the next gate
  before publishing.

## Failure modes

- **Exit 2, "not a folder":** the path is wrong or the volume is not mounted. Fix the path; do not report "clean".
- **Exit 2, "no skill folder found":** no default root exists. Pass the root explicitly.
- **0 skills scanned:** the root has no sub-folder with a `SKILL.md`. You probably passed the parent folder or
  a plugin root instead of its `skills/` directory. A clean result on 0 skills is not a pass.
- **Different findings on two machines:** one has PyYAML and one does not. The summary line shows
  `yaml=pyyaml` or `yaml=fallback`. PyYAML is stricter; trust the stricter result.
- **Many `secret.literal` findings in docs or examples:** the generic pattern matches `token: <long word>`.
  Check each line; use the allow marker for real false positives, or `--ignore secret` and run a real scanner.
- **A hook run shows nothing:** that is the clean case. Hook mode prints only findings and always exits 0.
- **A fixed skill still does not trigger:** the header is valid now, so the cause is elsewhere (the description
  does not match the request, the agent reads another folder, or the skill is disabled in settings).
