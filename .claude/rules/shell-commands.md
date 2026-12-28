# Shell command rules

Applies to every Bash command an assistant or subagent runs. Claude Code prompts for
approval, even in `bypassPermissions` mode, whenever it cannot be sure the shell will
read a command the way it parsed it. No allow rule, `PreToolUse` hook or settings key
approves that prompt, so an unattended run stops until someone answers it, and a
command nobody can read at a glance gets approved without being understood. The
remedy is to write commands the parser can read.

## Must
- Write each command as plain POSIX shell: simple commands, `&&` chains, and pipes,
  including pipes into `xargs`, for example
  `git diff --name-only HEAD~1 -- '*.py' | xargs uvx ruff@0.15.13 check`.
- Put anything longer or more intricate in a script file written with the file-writing
  tool under `scratch/`, and run it as `bash scratch/<name>.sh` or
  `python3 scratch/<name>.py`.
- Pass these rules on, verbatim, in every brief for a subagent that will run shell
  commands.

## Must not
- Use zsh-only syntax: parameter-expansion flags such as `${(f)...}` or `${(u)...}`,
  zsh arrays, `print -l`, or glob qualifiers.
- Use `eval`, a `bash -c` or `sh -c` wrapper, nested command substitution, or a
  here-string that feeds a shell.

## Verify with
- No gate checks this. An approval prompt during a run is the signal that a command
  broke the rule.

## Sources
- [Claude Code permission modes](https://code.claude.com/docs/en/permission-modes.md):
  the "Dangerous rm operation not ruled out" check, and why allow rules and hooks do not
  approve it
- [.claude/skills/work-the-backlog/SKILL.md](../skills/work-the-backlog/SKILL.md): the
  unattended runs this protects
