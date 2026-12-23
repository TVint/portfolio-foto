#!/bin/bash
cd "$(dirname "$0")"
echo "=========================================================="
echo " SINCRONIZZAZIONE CARTELLE FOTO/ & PUBBLICAZIONE GITHUB"
echo "=========================================================="
git pull --rebase origin main 2>/dev/null || true
/usr/bin/python3 .github/build_manifest.py

git add -A
if [ -n "$(git status --porcelain)" ]; then
  git commit -m "Auto-sync categorie e foto da cartelle FOTO/"
  git push origin main
  echo ""
  echo "✦ Portfolio aggiornato e pubblicato online su GitHub!"
else
  echo ""
  echo "✦ Tutte le cartelle e le foto sono già allineate."
fi
sleep 2
