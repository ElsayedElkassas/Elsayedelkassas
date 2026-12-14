#!/usr/bin/env bash
# Builds deploy/socius-finance-site.zip from website/index.html for upload to any static host.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p socius-finance-site
grep -v 'name="claude:search"' ../website/index.html > socius-finance-site/index.html
rm -f socius-finance-site.zip
zip -qr socius-finance-site.zip socius-finance-site
echo "Built $(pwd)/socius-finance-site.zip"
