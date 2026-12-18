#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "Usage: $0 <runtime-dir> <commit-message>" >&2
  exit 2
fi

runtime_dir="$1"
commit_msg="$2"
branch="${DATA_PAGES_BRANCH:-data-pages}"
max_attempts="${DATA_PAGES_PUSH_RETRIES:-3}"

git -C "$runtime_dir" config user.name "github-actions[bot]"
git -C "$runtime_dir" config user.email "41898282+github-actions[bot]@users.noreply.github.com"

if git -C "$runtime_dir" diff --cached --quiet; then
  echo "no changes to commit"
  exit 0
fi

base_commit="$(git -C "$runtime_dir" rev-parse HEAD)"
git -C "$runtime_dir" commit -m "$commit_msg"
local_commit="$(git -C "$runtime_dir" rev-parse HEAD)"

backup_dir="$(mktemp -d)"
trap 'rm -rf "$backup_dir"' EXIT

manifest="$backup_dir/manifest.tsv"
git -C "$runtime_dir" -c core.quotePath=false diff --name-status "$base_commit" "$local_commit" > "$manifest"
while IFS=$'\t' read -r status path1 path2; do
  case "$status" in
    D)
      ;;
    R*)
      mkdir -p "$backup_dir/files/$(dirname "$path2")"
      git -C "$runtime_dir" show "${local_commit}:${path2}" > "$backup_dir/files/$path2"
      ;;
    *)
      mkdir -p "$backup_dir/files/$(dirname "$path1")"
      git -C "$runtime_dir" show "${local_commit}:${path1}" > "$backup_dir/files/$path1"
      ;;
  esac
done < "$manifest"

replay_onto_remote() {
  git -C "$runtime_dir" reset --hard "origin/${branch}"
  while IFS=$'\t' read -r status path1 path2; do
    case "$status" in
      D)
        rm -f "$runtime_dir/$path1"
        git -C "$runtime_dir" rm -f --ignore-unmatch -- "$path1" >/dev/null 2>&1 || true
        ;;
      R*)
        rm -f "$runtime_dir/$path1"
        git -C "$runtime_dir" rm -f --ignore-unmatch -- "$path1" >/dev/null 2>&1 || true
        mkdir -p "$runtime_dir/$(dirname "$path2")"
        cp "$backup_dir/files/$path2" "$runtime_dir/$path2"
        git -C "$runtime_dir" add -- "$path2"
        ;;
      *)
        mkdir -p "$runtime_dir/$(dirname "$path1")"
        cp "$backup_dir/files/$path1" "$runtime_dir/$path1"
        git -C "$runtime_dir" add -- "$path1"
        ;;
    esac
  done < "$manifest"
  if ! git -C "$runtime_dir" diff --cached --quiet; then
    git -C "$runtime_dir" commit -m "$commit_msg"
  fi
}

for attempt in $(seq 1 "$max_attempts"); do
  git -C "$runtime_dir" fetch origin "$branch"
  if git -C "$runtime_dir" merge-base HEAD "origin/${branch}" >/dev/null 2>&1; then
    if ! git -C "$runtime_dir" pull --rebase --autostash origin "$branch"; then
      echo "Rebase failed (attempt ${attempt}/${max_attempts}); replaying snapshot onto origin/${branch}."
      git -C "$runtime_dir" rebase --abort >/dev/null 2>&1 || true
      replay_onto_remote
    fi
  else
    echo "No common ancestor with origin/${branch} (likely compacted by archive-weekly); replaying snapshot."
    replay_onto_remote
  fi

  if git -C "$runtime_dir" push origin "HEAD:${branch}"; then
    exit 0
  fi

  if [ "$attempt" -lt "$max_attempts" ]; then
    sleep_seconds=$((attempt * 2))
    echo "Push to ${branch} failed (attempt ${attempt}/${max_attempts}); retrying in ${sleep_seconds}s..."
    sleep "$sleep_seconds"
  fi
done

echo "Failed to push to origin/${branch} after ${max_attempts} attempts." >&2
exit 1
