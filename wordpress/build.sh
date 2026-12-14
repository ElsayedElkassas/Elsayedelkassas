#!/usr/bin/env bash
# Copies website/index.html into the plugin and builds socius-landing.zip.
set -euo pipefail
cd "$(dirname "$0")"
grep -v 'name="claude:search"' ../website/index.html > socius-landing/site.html
rm -f socius-landing.zip
zip -qr socius-landing.zip socius-landing -x '*.DS_Store'
echo "Built $(pwd)/socius-landing.zip"
