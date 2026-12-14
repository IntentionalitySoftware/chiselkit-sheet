#!/usr/bin/env bash
set -euo pipefail
checker=$(cd "$(dirname "$0")/../scripts" && pwd)/check-boundaries.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
git init -qb main
git config user.name 'Boundary test fixture'
git config user.email 'fixture@example.invalid'
mkdir -p scripts tests crates/engine-core
cp "$checker" scripts/
seq 1 20 > tests/gate
echo base > crates/engine-core/engine
git add .
git commit -qm base
git update-ref refs/remotes/origin/main HEAD

reject() {
    if bash scripts/check-boundaries.sh > "$tmp/result" 2>&1; then
        echo "Expected rejection: $1" >&2
        exit 1
    fi
    grep -Fq -- "$1" "$tmp/result" || { cat "$tmp/result" >&2; exit 1; }
}

git switch -qc m4
echo upstream >> tests/gate
git commit -qam 'test(m4): add upstream gate coverage'
echo upstream > crates/engine-core/engine
git commit -qam 'feat(m4): implement upstream change'
upstream=$(git rev-parse HEAD)
git commit --allow-empty -qm 'test(m4): next milestone checkpoint'
git update-ref refs/remotes/origin/m4 HEAD
git switch -qc m5 main
{ echo downstream; seq 1 20; } > tests/gate
git commit -qam 'test(m5): keep downstream coverage'
first=$(git rev-parse HEAD)
git merge -q --no-ff -m 'feat(m5): sync parent milestone' "$upstream"
merge=$(git rev-parse HEAD)
bash scripts/check-boundaries.sh
git commit --amend -qm 'chore(sync): merge m4 into m5'
bash scripts/check-boundaries.sh
chmod +x tests/gate
git commit -qam 'chore(sync): change imported file mode' --amend
reject 'gate-owned path tests/gate'
git reset -q --hard "$merge"

git restore --source="$upstream" -- tests/gate
git commit -qam 'feat(m5): replace the clean composition' --amend
reject 'gate-owned path tests/gate'
git restore --source="$first" -- tests/gate
git commit -qam 'feat(m5): omit upstream gate change' --amend
reject 'gate-owned path tests/gate'
git reset -q --hard "$merge"
echo manual >> crates/engine-core/engine
git commit -qam 'chore(gate): edit the engine during sync' --amend
reject 'builder-owned path crates/engine-core/engine'

git reset -q --hard "$first"
echo conflicting >> tests/gate
git commit -qam 'test(m5): conflict with upstream gate'
if git merge -q --no-ff --no-commit "$upstream" > "$tmp/result" 2>&1; then exit 1; fi
git restore --source="$upstream" --staged --worktree -- tests/gate
git commit -qm 'feat(m5): resolve gate conflict to upstream'
reject 'gate-owned path tests/gate'
git commit --amend -qm 'chore(gate): resolve conflict on own gate path'
bash scripts/check-boundaries.sh

git reset -q --hard "$first"
echo conflicting >> tests/gate
git commit -qam 'test(m5): conflict with upstream gate'
ours=$(git rev-parse HEAD)
for resolution in upstream ours manual; do
    git reset -q --hard "$ours"
    if git merge -q --no-ff --no-commit "$upstream" > "$tmp/result" 2>&1; then exit 1; fi
    case $resolution in
        upstream) git restore --source="$upstream" --staged --worktree -- tests/gate ;;
        ours) git restore --source="$ours" --staged --worktree -- tests/gate ;;
        manual) git restore --source="$upstream" --staged --worktree -- tests/gate; echo manual >> tests/gate ;;
    esac
    git commit -qam 'chore(sync): merge m4 into m5'
    if [[ $resolution == upstream ]]; then bash scripts/check-boundaries.sh; else reject 'gate-owned path tests/gate'; fi
done

git reset -q --hard "$merge"
git update-ref -d refs/remotes/origin/m4
reject 'gate-owned path tests/gate'
git commit --amend -qm 'chore(sync): merge unrelated branch'
reject 'not a two-parent sync'
git reset -q --hard "$first"
git commit --allow-empty -qm 'chore(sync): not a merge'
reject 'not a two-parent sync'
git switch -q -C m6 main
mkdir -p facade/worker
echo host > facade/worker/index.ts
git add facade/worker
git commit -qm 'feat(m6): add host'
bash scripts/check-boundaries.sh
git commit --amend -qm 'test(m6): own host'
reject 'builder-owned path facade/worker/index.ts'
git switch -q -C m10 main
mkdir -p sheets/worker
echo sessions > sheets/worker/index.ts
git add sheets/worker
git commit -qm 'feat(m10): add hosted sessions'
bash scripts/check-boundaries.sh
git commit --amend -qm 'test(m10): own hosted sessions'
reject 'builder-owned path sheets/worker/index.ts'
git commit --amend -qm 'feat(m10): add hosted sessions'
mkdir -p sheets/other
echo stray > sheets/other/file
git add sheets/other
git commit -qm 'feat(m10): stray sessions file'
reject 'unassigned-owned path sheets/other/file'
git switch -qc m7 main
mkdir -p spec
echo workbook > spec/Workbook.tla
git add spec
git commit -qm 'test(m7): model workbook'
bash scripts/check-boundaries.sh
git commit --amend -qm 'feat(m7): change model'
reject 'gate-owned path spec/Workbook.tla'
git switch -qc release-docs main
touch README.md LICENSE NOTICE
git add README.md LICENSE NOTICE
git commit -qm 'docs(release): add release files'
bash scripts/check-boundaries.sh
echo change >> crates/engine-core/engine
git commit -qam 'docs(release): edit engine'
reject 'builder-owned path crates/engine-core/engine'
git reset -q --hard HEAD^
echo change >> README.md
git commit -qam 'fix(release): edit README'
reject 'release-owned path README.md'
echo 'Boundary checker fixtures OK'
