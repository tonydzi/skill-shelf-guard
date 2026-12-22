# skill-shelf-guard

Your agent skill does not trigger, and nothing tells you why. A `SKILL.md` with a broken header raises no error:
the agent skips it, loads another skill with the same name, or reads a sync-conflict copy with an old version
of the instructions.

`skill-shelf-guard` is one Python script that lints a folder of agent skills and names every such defect with
the file and the line. No model calls, no network, the same answer on every run.

- Python 3.9+, standard library only. PyYAML is optional: when it is importable the YAML check is stricter.
- Works on any skills folder: `~/.claude/skills`, `~/.agents/skills`, `.claude/skills`, a plugin's `skills/`
  directory, or any path.
- Exit code 0 = clean, 1 = findings, 2 = usage error. `--json` for scripts, `--hook` for a session-start hook.
- Read-only: it never edits, moves or deletes a skill file.

## Quickstart

```sh
git clone https://github.com/tonydzi/skill-shelf-guard
cd skill-shelf-guard
python3 scripts/skill_guard.py ~/.claude/skills
```

With no argument it checks the common skill folders that exist: `~/.claude/skills`, `~/.agents/skills`,
`~/.codex/skills`, `./.claude/skills`, `./.agents/skills`.

Example on a shelf of four skills with four planted defects:

```
$ python3 scripts/skill_guard.py skills
skill-shelf-guard: 4 problem(s) in 4 skill(s), 1 root(s), yaml=fallback
root skills
  [frontmatter.invalid-yaml] colon/SKILL.md:3 - unquoted colon in the value of 'description' (line 3): quote the value, a strict YAML parser rejects it
  [frontmatter.duplicate-key] dup/SKILL.md:5 - duplicate key 'disable-model-invocation' (lines 4 and 5)
  [conflict.copy] good/SKILL.sync-conflict-20260101-000000-ABCDEFG.md - conflict copy 'good/SKILL.sync-conflict-20260101-000000-ABCDEFG.md': merge its content into the real file, then remove it
  [collision.shadow] local-good - 'local-good' and 'good' both exist (skills/local-good and skills/good): one hides the other
$ echo $?
1
```

A single skill folder works too: `python3 scripts/skill_guard.py skills/good`.

## What it checks

| Rule | What is wrong | Why the agent trips on it |
|---|---|---|
| `frontmatter.missing-open`, `frontmatter.missing-close` | `SKILL.md` has no opening or no closing `---` line | No header is found, so the skill has no name and no description |
| `frontmatter.duplicate-key` | A key appears twice in one mapping, at any nesting level | A lenient YAML loader keeps the last value silently, a strict one rejects the file: the skill loads in one agent and vanishes in another |
| `frontmatter.invalid-yaml` | The header is not a valid, non-empty YAML mapping (unquoted `: ` in a value, tab indentation, unclosed quote or bracket) | Strict parsers drop the whole skill |
| `frontmatter.unreadable` | `SKILL.md` is not valid UTF-8 | The file cannot be parsed at all |
| `frontmatter.missing-name`, `frontmatter.name-mismatch` | No string `name`, or `name` differs from the folder name | The skill registers under an unexpected name or not at all |
| `frontmatter.missing-description`, `frontmatter.description-short`, `frontmatter.description-long` | No `description`, or its length is outside the limits (default 20 to 1024 characters) | The description is what the agent reads to decide when to use the skill |
| `name.invalid` | Folder name is not a lowercase slug (`[a-z0-9-]`, at most 64 characters) | Names with capitals, spaces or underscores are not portable between agents |
| `collision.duplicate` | Two different folders resolve to the same skill name (same folder name in two roots, or a header that declares another folder's name) | Only one of them is loaded, and you do not choose which |
| `collision.shadow` | `local-x` and `x` both exist (prefix configurable) | A local override and the shared skill answer to the same intent with different text |
| `conflict.copy` | A file-sync conflict copy or merge leftover: `*.sync-conflict-*`, `*(*conflicted copy*`, `*.orig` | Two versions of the instructions sit side by side; tools that read "all files of the skill" glue them |
| `secret.literal` | A line looks like an API key, token or private key block | Skills are shared and published; a pasted key travels with them |
| `rename.registry-invalid`, `rename.missing-target`, `rename.stub-refilled` | The rename registry is broken, points to a missing skill, or an old name became a full skill again | Two copies of one skill drift apart |

`python3 scripts/skill_guard.py --list-rules` prints the same ids.

## Options

| Flag | Meaning |
|---|---|
| `ROOT ...` | Skill roots (folders of skill folders) or single skill folders. Default: the common agent skill folders that exist |
| `--json` | Print the report as JSON: `version`, `ok`, `roots`, `skills`, `yaml`, `findings[]` with `rule`, `code`, `root`, `skill`, `path`, `line`, `message` |
| `--quiet` | Print nothing, only set the exit code |
| `--hook` | Session-start hook mode: cache clean headers, skip the secret scan, print findings to stdout, always exit 0 |
| `--cache FILE` | Cache file for `--hook` (default `$XDG_CACHE_HOME/skill-shelf-guard/frontmatter_v1.json`, or under `~/.cache`) |
| `--min-description N` | Shortest allowed description in characters (default 20) |
| `--max-description N` | Longest allowed description in characters (default 1024) |
| `--shadow-prefix PREFIX` | `<PREFIX>x` next to `x` is a shadowing collision (default `local-`; empty string turns the rule off) |
| `--ignore RULES` | Comma-separated rule ids or families to skip, for example `secret,name.invalid` |
| `--list-rules` | Print every rule id with its meaning and exit |
| `--version` | Print the version |

Environment: `SKILL_GUARD_NO_YAML=1` forces the standard-library parser even when PyYAML is installed.

## Session-start hook

`--hook` is made for a hook that runs at the start of every agent session. It prints nothing when the shelf is
clean, prints the findings when it is not, and always exits 0 (a Claude Code `SessionStart` hook adds stdout to
the session context only on exit 0, so a failing exit code would hide the report).

Claude Code, in `~/.claude/settings.json` (replace the path with your clone):

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/skill-shelf-guard/scripts/skill_guard.py --hook",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

Add roots after `--hook` if your skills live elsewhere. Hook mode keeps a small cache: a `SKILL.md` whose header
was clean is skipped until its modification time or size changes. Broken files are never cached, so a finding
repeats on every session until it is fixed. The secret scan does not run in hook mode; run the full command
before you publish.

Measured on one shelf of 532 skills (Apple Silicon desktop, Python 3.9, no PyYAML): hook mode 0.12 to 0.18 s per run,
full mode with the secret scan 3.5 s.

## Rename registry

Optional. When you rename a skill but keep the old name as a pointer, list the pair in `_renames.json` in the
root:

```json
{"renames": {"dash": "publish-dashboard"}}
```

The old folder must stay a stub: a `SKILL.md` whose `description` mentions the new name and whose body holds at
most 400 non-whitespace characters, for example:

```markdown
---
name: dash
description: "Renamed to /publish-dashboard."
disable-model-invocation: true
---
```

The guard reports `rename.missing-target` when the new skill is gone, and `rename.stub-refilled` when somebody
"repaired" the stub back into a full skill, which leaves two copies of the instructions. A registered stub is
also exempt from `collision.shadow`. No registry file means the rule is silent.

## How it works

1. Each root is listed once (roots that resolve to the same folder through a symlink are merged). Every direct
   sub-folder with a `SKILL.md` is a skill.
2. Only the header of each `SKILL.md` is read, up to the closing `---`. A column-0 scan finds repeated top-level
   keys and reports both line numbers. Then the header is parsed: with PyYAML through a safe loader that raises on
   a repeated key at any level, otherwise through a small built-in parser for scalars, quoted strings, block
   scalars, flow collections and nested mappings.
3. `name` and `description` are checked against the folder name and the length limits.
4. Names are compared across all roots for duplicates and shadowing; `_renames.json` is checked.
5. The tree is walked for conflict copies; `.git`, `node_modules`, `__pycache__`, `.venv` and `venv` are skipped.
6. In full mode every text file under 1 MiB in every skill is matched line by line against six secret patterns.
   Only the file, the line number and the kind are reported, never the value. A line that carries
   `skill-guard: allow-secret` is skipped.

## Limits

- The secret scan is a cheap regex prefilter. It is **not** a replacement for a real secret scanner (gitleaks,
  trufflehog and the like): it has false positives (`token: some_long_identifier`) and misses anything outside
  its six patterns. Do not publish on its word alone.
- The built-in parser is not a YAML implementation. It covers what skill headers normally contain. Tags,
  multi-document streams, complex keys and multi-line flow collections with unusual layout are not understood;
  install PyYAML for the strict check. The two modes can word a finding differently and, on exotic YAML,
  disagree.
- A repeated top-level key is found by a line scan at column 0. A multi-line quoted string whose continuation
  line starts at column 0 and looks like `key: value` can produce a false duplicate.
- Only one level is scanned: `ROOT/<skill>/SKILL.md`. Skills nested deeper are not seen.
- It checks structure, not quality: a valid header with a vague description still passes.
- It does not know which folders your agent really loads or in which order, so it cannot tell you which of two
  colliding skills wins.
- Nothing is fixed automatically. Deleting a conflict copy or a duplicate is a human decision.
- Hook settings are shown for Claude Code. Other agents can run the same command from their own start hook;
  those setups were not tested here.
- Tested on macOS with Python 3.9. Not verified on Windows or Linux.

## Install as an agent plugin or skill

The skill lives in [`skills/skill-shelf-guard/SKILL.md`](skills/skill-shelf-guard/SKILL.md) in the open Agent Skills
format (YAML frontmatter `name` + `description`). It covers when to use the skill, the steps, the order in which to
fix findings, the checks to run before saying done, and the known failure modes.
The skill calls `scripts/skill_guard.py`, so the agent needs the repository (a plugin install brings it along).

- **Any agent, one command** ([skills CLI](https://github.com/vercel-labs/skills)):
  `npx skills add tonydzi/skill-shelf-guard`
- **Claude Code plugin** (manifest `.claude-plugin/plugin.json`, marketplace `.claude-plugin/marketplace.json`):
  `/plugin install skill-shelf-guard --marketplace tonydzi/skill-shelf-guard`
  (older Claude Code: `/plugin marketplace add tonydzi/skill-shelf-guard`, then `/plugin install skill-shelf-guard@skill-shelf-guard`).
- **Codex plugin** (manifest `.codex-plugin/plugin.json`, icon `assets/icon.png`): add this repository as a plugin
  source in Codex and install `skill-shelf-guard`, or copy `skills/skill-shelf-guard` into `~/.agents/skills/`.
- **Gemini CLI extension** (manifest `gemini-extension.json`):
  `gemini extensions install https://github.com/tonydzi/skill-shelf-guard`
- **Manual:** copy `skills/skill-shelf-guard` to `~/.claude/skills/` (Claude Code) or to the skills folder your agent reads,
  or point the agent at `SKILL.md` ("follow skills/skill-shelf-guard/SKILL.md").

## Other scripts

- `tools/make_icon.py` redraws `assets/icon.png` with the standard library only.

## Security

See [SECURITY.md](SECURITY.md): report through a private GitHub security advisory. The tool makes no network
request, needs no credentials and writes only the hook cache file.

## Tests

```sh
python3 -m pytest -q tests
```

The tests build small synthetic skill folders in a temporary directory, never read your real skills, and run
both with PyYAML and with the import blocked (the PyYAML half is skipped when PyYAML is not installed).

## Who made this

Anton Dziatkovskii, engineer at Palo Alto AI Research Lab - https://github.com/tonydzi

## License

MIT, see [LICENSE.md](LICENSE.md). Copyright 2026 Anton Dziatkovskii ([github.com/tonydzi](https://github.com/tonydzi)),
Palo Alto AI Research Lab.
