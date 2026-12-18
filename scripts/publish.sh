#!/usr/bin/env bash
#
# Publish one release from a directory `builds.py collect` wrote.
#
#   publish.sh <tag> <directory>
#
# It needs GH_TOKEN, GITHUB_REPOSITORY and GITHUB_SHA, as a workflow has them.
#
# The release is made as a draft, its files are uploaded, downloaded again
# and compared with the ones here, and only then is it published. A run that
# fails on the way leaves a draft nobody downloads from, never a release
# with files missing. A release that is published is never touched.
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

# Download every file of a release and compare each with the one here, by
# name and by content. GitHub renames an uploaded file whose name it does
# not take, and the checksums and the manifests name the files as they are
# here.
same_files() {
    local id=$1 assets have asset name
    assets=$(gh api --paginate "repos/$repo/releases/$id/assets?per_page=100" | jq --raw-output '.[] | "\(.id) \(.name)"') || return 1
    have=$(cut --delimiter=' ' --fields=2- <<<"$assets" | sort)
    if [[ $have != "$want" ]]; then
        echo "the release has the files:" >&2
        echo "$have" >&2
        echo "and this run has:" >&2
        echo "$want" >&2
        return 1
    fi
    while read -r asset name; do
        gh api --header "Accept: application/octet-stream" "repos/$repo/releases/assets/$asset" >"$check/$name" </dev/null || return 1
        if ! cmp --silent "$dir/$name" "$check/$name"; then
            echo "$name of the release differs from the one of this run" >&2
            return 1
        fi
    done <<<"$assets"
}

[[ -f $dir/notes.md && -f $dir/checksums.txt ]] || die "$dir has no notes.md and checksums.txt, so it is not a collected release"

files=()
while IFS= read -r -d '' file; do
    files+=("$file")
done < <(find "$dir" -maxdepth 1 -type f ! -name notes.md -print0 | sort --zero-terminated)
want=$(for file in "${files[@]}"; do basename "$file"; done | sort)

check=$(mktemp --directory)
trap 'rm -rf "$check"' EXIT

found=$(releases)

# A try of this run before may have published this release and failed at a
# later one. Then the release holds these very files and there is nothing
# to do. A published release with any other content is not this run's to
# touch.
published=$(jq --slurp --raw-output '.[] | select(.draft | not) | .id' <<<"$found")
if [[ -n $published ]]; then
    [[ $(wc --lines <<<"$published") -eq 1 ]] || die "the repo has more than one published release tagged $tag"
    same_files "$published" ||
        die "release $tag is published already with other files, and a published release is never replaced: a rebuild is the next number"
    echo "release $tag is published already with the files of this run"
    exit 0
fi

# A draft under this tag is what a run that failed left. Nothing points at a
# draft, so it goes and the release is made again from this run's builds.
while read -r id; do
    [[ -n $id ]] || continue
    echo "removing the draft $id of $tag that a run before left"
    gh api --method DELETE "repos/$repo/releases/$id" </dev/null
done < <(jq --raw-output '.id' <<<"$found")

# Publishing would hang the release on a tag that is there already, and on
# whatever commit it names.
refs=$(gh api --paginate "repos/$repo/git/matching-refs/tags/$tag" | jq --raw-output '.[].ref')
if grep --quiet --line-regexp --fixed-strings "refs/tags/$tag" <<<"$refs"; then
    die "the repo has a tag $tag and no release of that name: remove the tag, or give the entry the next number"
fi

gh release create "$tag" --repo "$repo" --draft --target "$GITHUB_SHA" \
    --title "$tag" --notes-file "$dir/notes.md" "${files[@]}"

draft=$(releases)
[[ $(jq --slurp 'length' <<<"$draft") -eq 1 ]] || die "expected one draft of $tag after making it"
[[ $(jq '.draft' <<<"$draft") == true ]] || die "release $tag is not a draft after making it"
id=$(jq '.id' <<<"$draft")

same_files "$id" || die "the files of draft $tag are not the ones of this run once uploaded. The draft is left for a look"

out=$(gh api --method PATCH "repos/$repo/releases/$id" --field draft=false --jq '"\(.draft) \(.tag_name) \(.html_url)"') ||
    die "could not publish the draft of $tag"
read -r is_draft now url <<<"$out"
[[ $is_draft == false && $now == "$tag" ]] || die "release $tag was not published: GitHub answered '$out'"

echo "published $url"
