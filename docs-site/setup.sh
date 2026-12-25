#!/bin/bash
# Setup script for GenAIIDP Starlight documentation site
# Creates symlinks from existing docs/ and images/ into the Starlight content structure
# This avoids any content duplication — docs live in their original location

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONTENT_DOCS="$SCRIPT_DIR/src/content/docs"
CONTENT_ROOT="$SCRIPT_DIR/src/content"

echo "📁 Setting up GenAIIDP documentation site..."
echo "   Project root: $PROJECT_ROOT"
echo "   Content docs: $CONTENT_DOCS"

# Ensure content/docs directory exists
mkdir -p "$CONTENT_DOCS"

# Step 1: Symlink all .md files from docs/ into src/content/docs/
# Path: docs-site/src/content/docs/ → 4 levels up to project root
echo ""
echo "🔗 Creating symlinks for documentation files..."
count=0
for md_file in "$PROJECT_ROOT"/docs/*.md; do
    filename=$(basename "$md_file")
    # Skip README.md — we have our own index.mdx landing page
    if [ "$filename" = "README.md" ]; then
        continue
    fi
    target="$CONTENT_DOCS/$filename"
    # Remove existing symlink if present
    [ -L "$target" ] && rm "$target"
    ln -s "../../../../docs/$filename" "$target"
    count=$((count + 1))
done
echo "   ✅ Linked $count documentation files"

# Step 1b: Symlink per-extension docs from docs/extensions/ into
# src/content/docs/extensions/ so they publish under the "extensions/<slug>"
# route (matching the docsUrl slug each OSS feature declares in feature.yaml).
if [ -d "$PROJECT_ROOT/docs/extensions" ]; then
    echo ""
    echo "🔗 Creating symlinks for extension docs..."
    mkdir -p "$CONTENT_DOCS/extensions"
    ext_count=0
    for md_file in "$PROJECT_ROOT"/docs/extensions/*.md; do
        [ -e "$md_file" ] || continue
        filename=$(basename "$md_file")
        target="$CONTENT_DOCS/extensions/$filename"
        # Path: docs-site/src/content/docs/extensions/ → 5 levels up to project root
        [ -L "$target" ] && rm "$target"
        ln -s "../../../../../docs/extensions/$filename" "$target"
        ext_count=$((ext_count + 1))
    done
    echo "   ✅ Linked $ext_count extension docs"
fi

# Step 1c: Symlink the docs/benchmarking/ folder (guide + config-guidance, the
# per-release audit trail under releases/, and the one-off studies under studies/)
# into src/content/docs/benchmarking/.
if [ -d "$PROJECT_ROOT/docs/benchmarking" ]; then
    echo ""
    echo "🔗 Creating symlinks for benchmarking docs..."
    mkdir -p "$CONTENT_DOCS/benchmarking/releases"
    bench_count=0
    for md_file in "$PROJECT_ROOT"/docs/benchmarking/*.md; do
        [ -e "$md_file" ] || continue
        filename=$(basename "$md_file")
        target="$CONTENT_DOCS/benchmarking/$filename"
        # Path: docs-site/src/content/docs/benchmarking/ → 5 levels up to project root
        [ -L "$target" ] && rm "$target"
        ln -s "../../../../../docs/benchmarking/$filename" "$target"
        bench_count=$((bench_count + 1))
    done
    for sub in releases studies; do
        mkdir -p "$CONTENT_DOCS/benchmarking/$sub"
        for md_file in "$PROJECT_ROOT"/docs/benchmarking/$sub/*.md; do
            [ -e "$md_file" ] || continue
            filename=$(basename "$md_file")
            target="$CONTENT_DOCS/benchmarking/$sub/$filename"
            # Path: docs-site/src/content/docs/benchmarking/<sub>/ → 6 levels up
            [ -L "$target" ] && rm "$target"
            ln -s "../../../../../../docs/benchmarking/$sub/$filename" "$target"
            bench_count=$((bench_count + 1))
        done
    done
    echo "   ✅ Linked $bench_count benchmarking docs"
fi

# Step 1d: Symlink the docs/release-validation/ folder (index + the per-release
# validation record) into src/content/docs/release-validation/.
if [ -d "$PROJECT_ROOT/docs/release-validation" ]; then
    echo ""
    echo "🔗 Creating symlinks for release-validation docs..."
    mkdir -p "$CONTENT_DOCS/release-validation"
    relval_count=0
    for md_file in "$PROJECT_ROOT"/docs/release-validation/*.md; do
        [ -e "$md_file" ] || continue
        filename=$(basename "$md_file")
        target="$CONTENT_DOCS/release-validation/$filename"
        # Path: docs-site/src/content/docs/release-validation/ → 5 levels up
        [ -L "$target" ] && rm "$target"
        ln -s "../../../../../docs/release-validation/$filename" "$target"
        relval_count=$((relval_count + 1))
    done
    echo "   ✅ Linked $relval_count release-validation docs"
fi

# Step 1e: Symlink the docs/idp-fundamentals/ folder (the vendor-neutral theory
# section: index.md plus one page per problem set) into
# src/content/docs/idp-fundamentals/. index.md publishes as the folder's own slug.
if [ -d "$PROJECT_ROOT/docs/idp-fundamentals" ]; then
    echo ""
    echo "🔗 Creating symlinks for IDP fundamentals docs..."
    mkdir -p "$CONTENT_DOCS/idp-fundamentals"
    fundamentals_count=0
    for md_file in "$PROJECT_ROOT"/docs/idp-fundamentals/*.md; do
        [ -e "$md_file" ] || continue
        filename=$(basename "$md_file")
        target="$CONTENT_DOCS/idp-fundamentals/$filename"
        # Path: docs-site/src/content/docs/idp-fundamentals/ → 5 levels up
        [ -L "$target" ] && rm "$target"
        ln -s "../../../../../docs/idp-fundamentals/$filename" "$target"
        fundamentals_count=$((fundamentals_count + 1))
    done
    echo "   ✅ Linked $fundamentals_count IDP fundamentals docs"
fi

# Step 1f: Symlink the docs/benchmark-guidance/ folder (measured configuration
# guidance, one page per problem set) into src/content/docs/benchmark-guidance/.
if [ -d "$PROJECT_ROOT/docs/benchmark-guidance" ]; then
    echo ""
    echo "🔗 Creating symlinks for benchmark guidance docs..."
    mkdir -p "$CONTENT_DOCS/benchmark-guidance"
    guidance_count=0
    for md_file in "$PROJECT_ROOT"/docs/benchmark-guidance/*.md; do
        [ -e "$md_file" ] || continue
        filename=$(basename "$md_file")
        target="$CONTENT_DOCS/benchmark-guidance/$filename"
        # Path: docs-site/src/content/docs/benchmark-guidance/ → 5 levels up
        [ -L "$target" ] && rm "$target"
        ln -s "../../../../../docs/benchmark-guidance/$filename" "$target"
        guidance_count=$((guidance_count + 1))
    done
    echo "   ✅ Linked $guidance_count benchmark guidance docs"
fi

# Step 1g: Symlink the docs/emulator-tests/ folder (index.md plus one page per
# reader need) into src/content/docs/emulator-tests/. index.md publishes as the
# folder's own slug.
if [ -d "$PROJECT_ROOT/docs/emulator-tests" ]; then
    echo ""
    echo "🔗 Creating symlinks for emulator tests docs..."
    mkdir -p "$CONTENT_DOCS/emulator-tests"
    emulator_count=0
    for md_file in "$PROJECT_ROOT"/docs/emulator-tests/*.md; do
        [ -e "$md_file" ] || continue
        filename=$(basename "$md_file")
        target="$CONTENT_DOCS/emulator-tests/$filename"
        # Path: docs-site/src/content/docs/emulator-tests/ → 5 levels up
        [ -L "$target" ] && rm "$target"
        ln -s "../../../../../docs/emulator-tests/$filename" "$target"
        emulator_count=$((emulator_count + 1))
    done
    echo "   ✅ Linked $emulator_count emulator tests docs"
fi

# Step 2: Symlink images/ into src/content/images/ (for ../images/ relative paths in docs)
# Path: docs-site/src/content/ → 3 levels up to project root
echo ""
echo "🖼️  Setting up image symlinks..."
[ -L "$CONTENT_ROOT/images" ] && rm "$CONTENT_ROOT/images"
ln -s "../../../images" "$CONTENT_ROOT/images"
echo "   ✅ Linked images directory for relative paths"

# Also put images in public/ for absolute path references
# Path: docs-site/public/ → 2 levels up to project root
mkdir -p "$SCRIPT_DIR/public"
[ -L "$SCRIPT_DIR/public/images" ] && rm "$SCRIPT_DIR/public/images"
ln -s "../../images" "$SCRIPT_DIR/public/images"
echo "   ✅ Linked images directory for public serving"

# Step 3: Symlink docs/analyst-reports/ into public/ so the third-party analyst
# report PDFs are served as static assets at
# <base>/analyst-reports/<file>.pdf — the browser's built-in PDF viewer renders
# them in place. These are NOT pages: the remark link-rewrite plugin only
# rewrites ".md" targets, so a relative link to a PDF from a published page
# resolves in the repository and 404s on the site. docs/references.md therefore
# links them by absolute URL, which works from both renderers.
#
# The directory is linked rather than each file, so a report added to
# docs/analyst-reports/ is served without editing this script. The guard keeps
# the step a no-op in a checkout that has no such directory — including the
# throwaway one scripts/tests/test_markdown_links.py runs this script in.
if [ -d "$PROJECT_ROOT/docs/analyst-reports" ]; then
    echo ""
    echo "📄 Setting up analyst report symlink..."
    [ -L "$SCRIPT_DIR/public/analyst-reports" ] && rm "$SCRIPT_DIR/public/analyst-reports"
    # Path: docs-site/public/ → 2 levels up to project root
    ln -s "../../docs/analyst-reports" "$SCRIPT_DIR/public/analyst-reports"
    echo "   ✅ Linked analyst-reports directory for public serving"
fi

# Step 4: Serve the standalone "IDP in Action" landing page at
# <base>/idp-in-action.html. It is a self-contained HTML page, not Markdown, so
# Starlight would not render it as content; public/ serves it verbatim. Its
# screenshots live in images/idp-in-action/, already served through the
# public/images link above. docs/idp-in-action.md is the sidebar page that
# points to it.
if [ -f "$PROJECT_ROOT/docs/idp-in-action.html" ]; then
    echo ""
    echo "🌐 Linking the IDP in Action page..."
    [ -L "$SCRIPT_DIR/public/idp-in-action.html" ] && rm "$SCRIPT_DIR/public/idp-in-action.html"
    # Path: docs-site/public/ → 2 levels up to project root
    ln -s "../../docs/idp-in-action.html" "$SCRIPT_DIR/public/idp-in-action.html"
    echo "   ✅ Linked idp-in-action.html for public serving"
fi

echo ""
echo "✨ Setup complete! Run 'npm install && npm run dev' to start the dev server."
