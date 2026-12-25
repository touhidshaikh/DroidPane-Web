#!/usr/bin/env bash
# Thin wrapper: removes what install.sh installed. Pass the same --prefix you installed with.
exec bash "$(dirname "$0")/install.sh" --uninstall "$@"
