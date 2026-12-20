#!/usr/bin/env bash
# Only run from the release job, after the read-only build job passed.
set -euo pipefail
artifacts=${1:?Missing tested artifacts}
[[ $VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
tag="v$VERSION"
bundle="appshelf-$VERSION-x86_64.flatpak"
[[ $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
(cd "$artifacts" && sha256sum --check "$bundle.sha256")

if [[ $GITHUB_REF == refs/heads/main && $GITHUB_EVENT_NAME == workflow_dispatch ]]; then
    if git show-ref --verify --quiet "refs/tags/$tag"; then
        # A retry may find a tag pushed before a GitHub upload failed.
        [[ $(git rev-parse "$tag^") == "$GITHUB_SHA" ]]
        [[ $(git rev-parse "$tag^{tree}") == "$TESTED_TREE" ]]
    else
        git fetch --no-tags origin refs/heads/main
        if [[ $(git rev-parse FETCH_HEAD) != "$GITHUB_SHA" ]]; then
            echo "main changed during the build. Start a new release run." >&2
            exit 1
        fi
        git apply --index "$artifacts/release.patch"
        [[ $(git write-tree) == "$TESTED_TREE" ]]
        git -c user.name='github-actions[bot]' \
            -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
            commit -m "Release AppShelf $VERSION"
        git tag "$tag"
        git push --atomic origin HEAD:refs/heads/main "refs/tags/$tag"
    fi
elif [[ $GITHUB_REF == "refs/tags/$tag" && $GITHUB_EVENT_NAME == push ]]; then
    [[ $(git rev-parse "$tag^{commit}") == "$GITHUB_SHA" ]]
    [[ $(git rev-parse "HEAD^{tree}") == "$TESTED_TREE" ]]
else
    echo "Expected a release from main or a matching version tag." >&2
    exit 1
fi

# The built-in token's tag push does not start a second workflow.
gh release create "$tag" "$artifacts/$bundle" "$artifacts/$bundle.sha256" \
    --repo "$GITHUB_REPOSITORY" --verify-tag --title "AppShelf $VERSION" \
    --prerelease="$PRERELEASE" --notes-file "$artifacts/release-notes.md"
