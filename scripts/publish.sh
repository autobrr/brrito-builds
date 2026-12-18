#!/usr/bin/env bash
#
# Publish one release from a directory `builds.py collect` wrote.
#
#   publish.sh <tag> <directory>
#
# It needs GH_TOKEN, GITHUB_REPOSITORY and GITHUB_SHA, as a workflow has them.
#
# The release is made as a draft, its files are uploaded and compared with
# the ones here, and only then is it published. A run that fails on the way
# leaves a draft nobody downloads from, never a release with files missing.
# A release that is published is never touched.
set -euo pipefail

if [[ $# -ne 2 ]]; then
    echo "usage: publish.sh <tag> <directory>" >&2
    exit 2
fi

tag=$1
dir=$2
repo=$GITHUB_REPOSITORY

die() {
    echo "Error: $*" >&2
    exit 1
}

# Every release of the repo with this tag, drafts too, one JSON object a line.
releases() {
    gh api --paginate "repos/$repo/releases?per_page=100" |
        jq --compact-output --arg tag "$tag" '.[] | select(.tag_name == $tag)'
}

[[ -f $dir/notes.md && -f $dir/checksums.txt ]] || die "$dir has no notes.md and checksums.txt, so it is not a collected release"

found=$(releases)

if jq --exit-status --slurp 'any(.[]; .draft | not)' <<<"$found" >/dev/null; then
    die "release $tag is published already, and a published release is never replaced: a rebuild is the next number"
fi

# A draft under this tag is what a run that failed left. Nothing points at a
# draft, so it goes and the release is made again from this run's builds.
while read -r id; do
    echo "removing the draft $id of $tag that a run before left"
    gh api --method DELETE "repos/$repo/releases/$id"
done < <(jq --raw-output '.id' <<<"$found")

# Publishing would hang the release on a tag that is there already, and on
# whatever commit it names.
refs=$(gh api --paginate "repos/$repo/git/matching-refs/tags/$tag" | jq --raw-output '.[].ref')
if grep --quiet --line-regexp --fixed-strings "refs/tags/$tag" <<<"$refs"; then
    die "the repo has a tag $tag and no release of that name: remove the tag, or give the entry the next number"
fi

files=()
while IFS= read -r -d '' file; do
    files+=("$file")
done < <(find "$dir" -maxdepth 1 -type f ! -name notes.md -print0 | sort --zero-terminated)

gh release create "$tag" --repo "$repo" --draft --target "$GITHUB_SHA" \
    --title "$tag" --notes-file "$dir/notes.md" "${files[@]}"

draft=$(releases)
[[ $(jq --slurp 'length' <<<"$draft") -eq 1 ]] || die "expected one draft of $tag after making it"
[[ $(jq '.draft' <<<"$draft") == true ]] || die "release $tag is not a draft after making it"
id=$(jq '.id' <<<"$draft")

# GitHub renames an uploaded file whose name it does not take, and the
# checksums and the manifests name the files as they are here.
want=$(for file in "${files[@]}"; do printf '%s %s\n' "$(basename "$file")" "$(stat --format=%s "$file")"; done | sort)
have=$(gh api --paginate "repos/$repo/releases/$id/assets?per_page=100" | jq --raw-output '.[] | "\(.name) \(.size)"' | sort)
if [[ $want != "$have" ]]; then
    echo "expected:" >&2
    echo "$want" >&2
    echo "uploaded:" >&2
    echo "$have" >&2
    die "the files of draft $tag are not the ones uploaded, by name or by size. The draft is left for a look"
fi

# The files as GitHub serves them, against the checksums made here.
check=$(mktemp --directory)
trap 'rm -rf "$check"' EXIT
gh api --paginate "repos/$repo/releases/$id/assets?per_page=100" | jq --raw-output '.[] | "\(.id) \(.name)"' |
    while read -r asset name; do
        gh api --header "Accept: application/octet-stream" "repos/$repo/releases/assets/$asset" >"$check/$name"
    done
cp "$dir/checksums.txt" "$check/checksums.txt.expected"
(cd "$check" && sha256sum --check --strict --quiet checksums.txt.expected) ||
    die "the files of draft $tag do not match checksums.txt once downloaded. The draft is left for a look"
cmp --silent "$dir/checksums.txt" "$check/checksums.txt" || die "checksums.txt of draft $tag differs from the one made here"

out=$(gh api --method PATCH "repos/$repo/releases/$id" --field draft=false --jq '"\(.draft) \(.tag_name) \(.html_url)"') ||
    die "could not publish the draft of $tag"
read -r is_draft published url <<<"$out"
[[ $is_draft == false && $published == "$tag" ]] || die "release $tag was not published: GitHub answered '$out'"

echo "published $url"
