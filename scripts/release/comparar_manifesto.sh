#!/usr/bin/env bash
# SOMENTE LEITURA. Compara uma árvore instalada com o manifesto da release: lista iguais (contagem), DIFERENTES, AUSENTES e EXTRAS. Não altera nada.
# Uso: scripts/release/comparar_manifesto.sh <MANIFESTO-SHA256.txt> <raiz_instalada>   (a raiz instalada espelha o pacote: ex. .../repo)
set -u
M=${1:?manifesto}; R=${2:?raiz}; [ -r "$M" ] && [ -d "$R" ] || { echo "manifesto/raiz inválidos"; exit 66; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; ok=0; dif=0; aus=0
while IFS= read -r line; do
  h=${line:0:64}; f=${line:66}; f=${f#./}
  p="$R/$f"
  if [ ! -f "$p" ]; then echo "AUSENTE    $f"; aus=$((aus+1)); continue; fi
  if [ "$(sha256sum "$p" | cut -d' ' -f1)" = "$h" ]; then ok=$((ok+1)); else echo "DIFERENTE  $f"; dif=$((dif+1)); fi
done < "$M"
echo "iguais=$ok diferentes=$dif ausentes=$aus"
echo "-- EXTRAS (existem na instalação e não no pacote; .bak/.backup e logs ignorados da contagem):"
for d in apps services/api/app services/api/migrations/versions services/local-agent/replay_agent; do [ -d "$R/$d" ] && find "$R/$d" -type f ! -path '*/__pycache__/*' ! -path '*/node_modules/*' | sed "s#^$R/##" ; done | sort > "$T/inst"
sed -E 's#^[0-9a-f]{64}  \./?##' "$M" | sort > "$T/pac"; comm -23 "$T/inst" "$T/pac" | head -60
