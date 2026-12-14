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
# Noggin ruling 2026-12-13: the one merge of two m9b heads pushed at the same time
# (gatekeeper 65b26d4 and builder 07be5b9 on 9418d25), classified by its exact sha only.
split_merge=2e6c76240655081599d75d58e442e14b54b73da8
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

# A two-parent merge whose every path, where it differs from the clean merge-tree result of
# its parents, matches one parent (the chore(sync) per-path test without an owner).
check_merge_paths() {
    local commit=$1 first second third rc result path
    read -r first second third <<< "$(git show -s --format=%P "$commit")"
    if [[ -z $second || -n $third ]]; then
        echo "$commit is not a two-parent merge" >&2
        return 1
    fi
    rc=0
    result=$(git merge-tree --write-tree --no-messages "$first" "$second") || rc=$?
    (( rc <= 1 )) || return "$rc"
    result=${result%%$'\n'*}
    git diff --no-renames --ignore-submodules=none --name-only -z "$result" "$commit" > "$tmp/merged"
    while IFS= read -r -d '' path; do
        local own
        own=$(git ls-tree "$commit" -- "$path")
        if [[ $own != "$(git ls-tree "$first" -- "$path")" && $own != "$(git ls-tree "$second" -- "$path")" ]]; then
            printf '%s: %q matches neither parent nor the clean merge of them\n' "$commit" "$path" >&2
            return 1
        fi
    done < "$tmp/merged"
}

classify() {
    subject=$(git show -s --format=%s "$1")
    case "$subject" in
        'test('*|'chore(gate)'*) role=gate ;;
        'feat('*|'fix('*) role=builder ;;
        'docs(release):'*) role=release ;;
        'chore(sync): '*) role=sync ;;
        *)
            if [[ $1 == "$split_merge" ]]; then
                role=merge
            else
                echo "Unclassified commit: $1 $subject" >&2
                return 1
            fi ;;
    esac
}

# Controls: a merge with the same parents and subject but another sha is unclassified, and the
# per-path test refuses a merge whose tree adds a path neither parent has. The control commits
# are written as raw objects with a fixed gate identity, so they need no git identity on the
# runner and are never referenced.
control_commit() {
    printf 'tree %s\nparent %s\nparent %s\nauthor gate <gate@invalid> 0 +0000\ncommitter gate <gate@invalid> 0 +0000\n\n%s\n' \
        "$1" "$2" "$3" "$4" | git hash-object -t commit -w --stdin
}
if git cat-file -e "$split_merge^{commit}" 2>/dev/null; then
    read -r p1 p2 <<< "$(git show -s --format=%P "$split_merge")"
    tree=$(git show -s --format=%T "$split_merge")
    subject=$(git show -s --format=%s "$split_merge")
else
    p1=$(git rev-parse HEAD); p2=$p1; tree=$(git rev-parse "HEAD^{tree}"); subject="Merge branch 'x' into m9b"
fi
other=$(control_commit "$tree" "$p1" "$p2" "$subject")
if [[ $other == "$split_merge" ]] || (classify "$other") 2>/dev/null; then
    echo "Boundaries control failed: an unclassified merge ($other) passes" >&2
    exit 1
fi
if [[ $p1 != "$p2" ]]; then
    check_merge_paths "$split_merge"
    GIT_INDEX_FILE="$tmp/index" git read-tree "$tree"
    blob=$(echo control | git hash-object -w --stdin)
    GIT_INDEX_FILE="$tmp/index" git update-index --add --cacheinfo "100644,$blob,crates/engine-base/src/control.rs"
    extra=$(control_commit "$(GIT_INDEX_FILE="$tmp/index" git write-tree)" "$p1" "$p2" "$subject")
    if check_merge_paths "$extra" 2>/dev/null; then
        echo "Boundaries control failed: a merge adding a path neither parent has ($extra) passes" >&2
        exit 1
    fi
fi

commits=$(git rev-list --reverse "$base..HEAD")
for commit in $commits; do
    classify "$commit" || exit 1
    if [[ $role == merge ]]; then
        check_merge_paths "$commit" || exit 1
        continue
    fi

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
