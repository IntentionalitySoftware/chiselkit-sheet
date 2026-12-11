#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if git show-ref --verify --quiet refs/remotes/origin/main; then
    base=refs/remotes/origin/main
else
    base=refs/heads/main
fi
git merge-base "$base" HEAD >/dev/null
bootstrap=3c21613c1b65ac743f0dbef227aad8990b0107ec
commits=$(git rev-list --reverse "$base..HEAD")
for commit in $commits; do
    subject=$(git show -s --format=%s "$commit")
    case "$subject" in
        'test('*|'chore(gate)'*) role=gate ;;
        'feat('*|'fix('*) role=builder ;;
        *) echo "Unclassified commit: $commit $subject" >&2; exit 1 ;;
    esac

    parent=$(git rev-parse "$commit^1")
    if [[ $commit == a683b574015b66e203f294bbf3e0e2342432866c ]]; then
        parent=$(git rev-parse "$commit^2")
    fi
    paths=$(mktemp)
    trap 'rm -f "$paths"' EXIT
    git diff --no-renames --name-only -z "$parent" "$commit" > "$paths"
    while IFS= read -r -d '' path; do
        case "$path" in
            Cargo.toml)
                owner=builder
                if [[ $parent == "$bootstrap" && $subject == 'test(m1): lock milestone 1 verification gate' ]]; then
                    owner=gate
                fi ;;
            tiers.toml|crates/engine-*|STATUS.md) owner=builder ;;
            scripts/*|oracle/*|crates/diff-harness/*|tests/*|.github/*|docs/*) owner=gate ;;
            *) owner=unassigned ;;
        esac
        if [[ $role != "$owner" ]]; then
            printf '%s (%s) touches %s-owned path %q\n' "$commit" "$subject" "$owner" "$path" >&2
            exit 1
        fi
    done < "$paths"
    rm -f "$paths"
    trap - EXIT
done
echo "Boundaries OK ($base..HEAD)"
