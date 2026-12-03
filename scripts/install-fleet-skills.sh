#!/usr/bin/env bash
# Run by the owner, not by the fleet.
#
# Links each fleet skill (skills/<id>/ with a SKILL.md that has a `name:` line) into:
#   <home>/.claude/skills, <home>/.claude-fleet/skills, <home>/.claude-fleet-spare/skills
#       (only for profile directories that already exist; none is created)
#   <home>/.agents/skills (always; created if missing)
# Links are absolute symlinks to this repo's skills/<id>. Existing non-link targets are never
# overwritten. Nothing under ~/lombard is touched.
#
# Usage: install-fleet-skills.sh [--dry-run] [--uninstall] [--home DIR]
set -euo pipefail

dry=0; uninstall=0; home="${HOME:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) dry=1 ;;
    --uninstall) uninstall=1 ;;
    --home) shift; home="${1:?--home needs a directory}" ;;
    *) echo "usage: $0 [--dry-run] [--uninstall] [--home DIR]" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$home" ] || { echo "no home directory" >&2; exit 2; }

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
src="$root/skills"

ids=()
for d in "$src"/*/; do
  if [ -f "${d}SKILL.md" ] && grep -q '^name:' "${d}SKILL.md"; then
    ids+=("$(basename "$d")")
  fi
done

targets=()
for p in .claude .claude-fleet .claude-fleet-spare; do
  if [ -d "$home/$p" ]; then targets+=("$home/$p/skills"); fi
done
targets+=("$home/.agents/skills")

count=0
for t in "${targets[@]}"; do
  for id in "${ids[@]}"; do
    link="$t/$id"; want="$src/$id"
    ours=0
    if [ -L "$link" ]; then
      cur="$(readlink "$link")"
      case "$cur" in "$src"/*) ours=1 ;; esac
    fi
    if [ "$uninstall" -eq 1 ]; then
      if [ "$ours" -eq 1 ]; then
        echo "remove $link"; count=$((count + 1))
        if [ "$dry" -eq 0 ]; then rm "$link"; fi
      fi
      continue
    fi
    if [ "$ours" -eq 1 ] && [ "$(readlink "$link")" = "$want" ]; then
      echo "ok $link"
    elif [ -e "$link" ] || [ -L "$link" ]; then
      echo "skip $link: exists"
    else
      echo "link $link -> $want"; count=$((count + 1))
      if [ "$dry" -eq 0 ]; then mkdir -p "$t"; ln -s "$want" "$link"; fi
    fi
  done
done
suffix=""
if [ "$dry" -eq 1 ]; then suffix=" (dry run)"; fi
echo "done: $count changed$suffix"
