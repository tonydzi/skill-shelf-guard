# Security policy

## Reporting a vulnerability

Please report security issues privately through a GitHub security advisory:
open https://github.com/tonydzi/skill-shelf-guard/security/advisories/new
(repository tab **Security** -> **Report a vulnerability**). Do not open a public issue for a vulnerability.
You should get a first answer within 7 days.

## What this tool touches

- **Network:** none. The tool makes no network request of any kind.
- **Credentials:** none are needed or read on purpose. The secret scan reads the text files inside the skill
  folders you point it at and matches them against regular expressions. A match is reported as file, line
  number and kind of secret. The matched value is never printed, logged or stored.
- **Files read:** the skill roots given on the command line (default: the agent skill folders that exist under
  your home and the current folder), their `SKILL.md` files, `_renames.json`, and for the secret scan every
  text file under 1 MiB inside each skill.
- **Files written:** only the cache of `--hook` mode, one JSON file with paths, mtimes and sizes of clean
  `SKILL.md` files (default `~/.cache/skill-shelf-guard/frontmatter_v1.json`, or `--cache FILE`). No skill
  file is ever modified, moved or deleted.
- **Code execution:** none. Skill content is parsed as text; with PyYAML only the safe loader is used.

Relevant reports include, for example: a crafted `SKILL.md` or `_renames.json` that makes the tool execute
code, write outside the cache file, hang, or print a secret value.

The secret scan is a cheap prefilter. It is not a replacement for a real secret scanner and must not be the
only gate before you publish a skill.

## Supported versions

Only the latest commit on `main` is supported.
