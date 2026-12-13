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
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

require_owner() {
    local path=$1 owner
    case "$path" in
        Cargo.toml)
            owner=builder
            if [[ $parent == "$bootstrap" && $subject == 'test(m1): lock milestone 1 verification gate' ]]; then
                owner=gate
            fi ;;
        README.md|LICENSE|NOTICE) owner=release ;;
        tiers.toml|crates/engine-*|facade/worker/*|sheets/worker/*|STATUS.md) owner=builder ;;
        scripts/*|oracle/*|crates/diff-harness/*|tests/*|.github/*|docs/*|spec/*) owner=gate ;;
        *) owner=unassigned ;;
    esac
    if [[ $role != "$owner" ]]; then
        printf '%s (%s) touches %s-owned path %q\n' "$commit" "$subject" "$owner" "$path" >&2
        exit 1
    fi
}

commits=$(git rev-list --reverse "$base..HEAD")
for commit in $commits; do
    subject=$(git show -s --format=%s "$commit")
    case "$subject" in
        'test('*|'chore(gate)'*) role=gate ;;
        'feat('*|'fix('*) role=builder ;;
        'docs(release):'*) role=release ;;
        'chore(sync): '*) role=sync ;;
        *) echo "Unclassified commit: $commit $subject" >&2; exit 1 ;;
    esac

    read -r parent second third <<< "$(git show -s --format=%P "$commit")"
    compare=$parent
    declare -A upstream_resolved=()
    if [[ -n $second && -z $third ]] && {
        git merge-base --is-ancestor "$second" refs/remotes/origin/main ||
        { git show-ref --verify --quiet refs/remotes/origin/m4 &&
          git merge-base --is-ancestor "$second" refs/remotes/origin/m4; } ||
        { git show-ref --verify --quiet refs/remotes/origin/m5 &&
          git merge-base --is-ancestor "$second" refs/remotes/origin/m5; } ||
        { git show-ref --verify --quiet refs/remotes/origin/m6 &&
          git merge-base --is-ancestor "$second" refs/remotes/origin/m6; }
    }; then
        rc=0
        git merge-tree --write-tree -z --name-only --no-messages "$parent" "$second" > "$tmp/merge" || rc=$?
        (( rc <= 1 )) || exit "$rc"
        {
            IFS= read -r -d '' compare
            if (( rc == 1 )); then
                IFS= read -r -d '' path || { echo "Unattributed conflict in $commit" >&2; exit 1; }
                while :; do
                    if [[ $role == sync && $(git ls-tree "$commit" -- "$path") == "$(git ls-tree "$second" -- "$path")" ]]; then
                        upstream_resolved[$path]=1
                    else
                        require_owner "$path"
                    fi
                    IFS= read -r -d '' path || break
                done
            fi
        } < "$tmp/merge"
    elif [[ $role == sync ]]; then
        echo "$commit ($subject) is not a two-parent sync from origin/m6, origin/m5, origin/m4 or origin/main" >&2
        exit 1
    fi
    git diff --no-renames --ignore-submodules=none --name-only -z "$compare" "$commit" > "$tmp/paths"
    while IFS= read -r -d '' path; do
        [[ -n ${upstream_resolved[$path]:-} ]] || require_owner "$path"
    done < "$tmp/paths"
done
echo "Boundaries OK ($base..HEAD)"
