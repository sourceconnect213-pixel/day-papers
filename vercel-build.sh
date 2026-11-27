#!/usr/bin/env bash
set -euo pipefail

bash prepare-assets.sh

# New PHY papers (PHY 33+) dropped into sources/phy-auto by the Telegram/Drive
# GitHub Action are cropped, answer-checked and added to the app here.
echo "Cropping automatic PHY papers (PHY 33+) from original PDFs..."
if python3 -c 'import fitz' >/dev/null 2>&1; then
  python3 scripts/crop_phy_auto.py
else
  PYTHONPATH="/tmp/ict-phy-pymupdf${PYTHONPATH:+:$PYTHONPATH}" python3 scripts/crop_phy_auto.py
fi

rm -rf dist
mkdir -p dist
cp index.html styles.css reset.css app.js data.js data-auto.js dist/
cp -R assets dist/assets

echo "Prepared Vercel output: PHY 01-32 (verified pack) + automatic papers listed in phy-auto-report.json."
