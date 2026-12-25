#!/usr/bin/env bash
# Build dist/droidpane-<version>-linux.tar.gz  (generic installer for any distribution)
#   packaging/linux/build-tarball.sh [version]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${1:-$(tr -d '[:space:]' < "$ROOT/VERSION")}"
NAME="droidpane-$VERSION"
STAGE="$ROOT/stage/tar/$NAME"
OUT="$ROOT/dist"

find "$ROOT/stage/tar" -depth -delete 2>/dev/null || true
mkdir -p "$STAGE/daemon/assets" "$STAGE/packaging/linux" "$OUT"

cp "$ROOT"/daemon/*.py "$ROOT"/daemon/*.sh "$ROOT"/daemon/*.c "$ROOT"/daemon/*.rules "$ROOT"/daemon/requirements.txt "$STAGE/daemon/"
cp "$ROOT"/daemon/assets/*.png "$STAGE/daemon/assets/"
cp "$ROOT"/packaging/linux/install.sh "$ROOT"/packaging/linux/uninstall.sh \
   "$ROOT"/packaging/linux/launcher.in "$ROOT"/packaging/linux/droidpane.desktop.in "$STAGE/packaging/linux/"
cp "$ROOT/README.md" "$ROOT/LICENSE" "$ROOT/CHANGELOG.md" "$ROOT/VERSION" "$STAGE/"
printf '%s\n' '#!/bin/sh' 'exec "$(dirname "$0")/packaging/linux/install.sh" "$@"' > "$STAGE/install.sh"
printf '%s\n' '#!/bin/sh' 'exec "$(dirname "$0")/packaging/linux/uninstall.sh" "$@"' > "$STAGE/uninstall.sh"
chmod 0755 "$STAGE/install.sh" "$STAGE/uninstall.sh" "$STAGE"/packaging/linux/*.sh "$STAGE"/daemon/*.sh

tar -C "$ROOT/stage/tar" --owner=0 --group=0 --numeric-owner -czf "$OUT/$NAME-linux.tar.gz" "$NAME"
echo "built $OUT/$NAME-linux.tar.gz"
