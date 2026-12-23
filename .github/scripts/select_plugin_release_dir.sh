#!/usr/bin/env bash
set -euo pipefail

pkg_file="${1:-}"
plugin_id_lc="${2:-}"

case "$pkg_file" in
  package.v3.json)
    candidate="plugins.v3/${plugin_id_lc}"
    ;;
  package.v2.json)
    candidate="plugins.v2/${plugin_id_lc}"
    ;;
  package.json)
    candidate="plugins/${plugin_id_lc}"
    ;;
  *)
    echo "Unsupported package file: ${pkg_file}" >&2
    exit 1
    ;;
esac

if [ -d "$candidate" ]; then
  echo "$candidate"
  exit 0
fi

exit 1
