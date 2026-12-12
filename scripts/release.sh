#!/usr/bin/env bash
set -euo pipefail

# Release script for monarch-cli
# Creates GitHub release with tag and changelog (does NOT publish to PyPI)
#
# Usage: ./scripts/release.sh [--dry-run]
#
DRY_RUN=false
if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=true
    echo "🔍 DRY RUN MODE - no changes will be made"
    echo ""
fi

# Get version from package
VERSION=$(grep -m1 '__version__' src/monarch_cli/__init__.py | cut -d'"' -f2)
TAG="v${VERSION}"

echo "📦 Preparing release for monarch-cli ${VERSION}"
echo ""

# Check if tag already exists
if git rev-parse "$TAG" >/dev/null 2>&1; then
    echo "❌ Tag $TAG already exists!"
    echo "   Either bump the version or delete the existing tag."
    exit 1
fi

# Check for uncommitted changes
if [[ -n $(git status --porcelain) ]]; then
    echo "❌ Uncommitted changes detected. Please commit or stash first."
    git status --short
    exit 1
fi

# Check we're on main
BRANCH=$(git branch --show-current)
if [[ "$BRANCH" != "main" ]]; then
    echo "⚠️  Warning: You're on branch '$BRANCH', not 'main'"
    read -p "   Continue anyway? [y/N] " -n 1 -r
    echo
    [[ $REPLY =~ ^[Yy]$ ]] || exit 1
fi

# Extract changelog for this version
echo "📝 Extracting changelog for ${VERSION}..."
CHANGELOG=$(awk -v key="[$VERSION]" '/^## / {if (found) exit; found=($2==key)} found' CHANGELOG.md)
if [[ -z "$CHANGELOG" ]]; then
    echo "❌ No changelog entry found for version ${VERSION}"
    echo "   Add an entry to CHANGELOG.md first."
    exit 1
fi

echo "─────────────────────────────────────────"
echo "$CHANGELOG"
echo "─────────────────────────────────────────"
echo ""

if [[ "$DRY_RUN" == false ]]; then
    OUT=$(mktemp -d "${TMPDIR:-/tmp}/monarch-release.XXXXXXXX")
    TMPDIR="$OUT" bash scripts/check-package.sh
    OUT=$(echo "$OUT"/monarch-package.*)
else
    echo "   [dry-run] Would build and validate fresh artifacts"
fi
echo ""

# Confirm release
echo "🚀 Ready to create GitHub release (not PyPI):"
echo "   • Create git tag: $TAG"
echo "   • Push tag to origin"
echo "   • Create GitHub release with changelog"
echo "   • Upload fresh wheel and source archive as release assets"
echo ""

if [[ "$DRY_RUN" == false ]]; then
    read -p "Proceed with release? [y/N] " -n 1 -r
    echo
    [[ $REPLY =~ ^[Yy]$ ]] || exit 1
fi

# Create and push tag
echo ""
echo "🏷️  Creating tag ${TAG}..."
if [[ "$DRY_RUN" == false ]]; then
    git tag -a "$TAG" -m "Release ${VERSION}"
    git push origin "$TAG"
else
    echo "   [dry-run] Would run: git tag -a $TAG -m 'Release ${VERSION}'"
    echo "   [dry-run] Would run: git push origin $TAG"
fi

# Create GitHub release
echo "📢 Creating GitHub release..."
if [[ "$DRY_RUN" == false ]]; then
    FLAGS=(--verify-tag)
    if [[ "$VERSION" =~ (a|b|rc)[0-9]+$ ]]; then
        FLAGS+=(--prerelease)
    fi
    gh release create "$TAG" "$OUT"/*.whl "$OUT"/*.tar.gz "${FLAGS[@]}" \
        --title "$TAG" \
        --notes "$CHANGELOG"
else
    echo "   [dry-run] Would run: gh release create $TAG --prerelease --title $TAG --notes <changelog>"
fi

echo ""
if [[ "$DRY_RUN" == false ]]; then
    echo "GitHub prerelease complete. Local artifacts: $OUT"
fi
