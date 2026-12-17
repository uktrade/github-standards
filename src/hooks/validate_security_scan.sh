#!/bin/sh
set -eu

# Resolve the commit message path, which may be outside the working tree
# when using Git worktrees.
COMMIT_MSG_FILE="$1"

case "$COMMIT_MSG_FILE" in
    /*) ;;
    *) COMMIT_MSG_FILE="$(pwd)/$COMMIT_MSG_FILE" ;;
esac

# Copy the commit message to a temporary location accessible to Docker.
TEMP_DIR="$(mktemp -d .validate-security-scan.XXXXXX)"

cleanup() {
    rm -rf "$TEMP_DIR"
}
trap cleanup EXIT HUP INT TERM

cp "$COMMIT_MSG_FILE" "$TEMP_DIR/COMMIT_EDITMSG"

TEMP_DIR_ABS="$(cd "$TEMP_DIR" && pwd)"

# Mount the repository for hook configuration validation and the temporary
# commit message for modification. Use the host user's UID/GID for permissions.
docker run --rm \
    --pull always \
    --user "$(id -u):$(id -g)" \
    -v "$(pwd):/src:ro" \
    -v "$TEMP_DIR_ABS:/hook-input" \
    -w /src \
    ghcr.io/uktrade/github-standards:latest \
    validate_scan /hook-input/COMMIT_EDITMSG

# Write the updated message back to Git's original commit message file.
cat "$TEMP_DIR/COMMIT_EDITMSG" > "$COMMIT_MSG_FILE"
