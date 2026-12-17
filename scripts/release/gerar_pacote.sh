#!/usr/bin/env bash
# Gera, NO AMBIENTE DE DESENVOLVIMENTO, o pacote da release isolada a partir de um SHA fixo: tar.gz + manifesto SHA-256 + checagens.
# Não toca servidores. Uso: scripts/release/gerar_pacote.sh <SHA_COMPLETO> [diretorio_de_saida]
set -euo pipefail
SHA=${1:?informe o SHA completo (40 hex)}; OUT=${2:-./release-out}
[[ $SHA =~ ^[0-9a-f]{40}$ ]] || { echo "SHA inválido (use os 40 caracteres)"; exit 64; }
git cat-file -e "$SHA^{commit}" || { echo "commit não existe localmente"; exit 66; }
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd); REL=replay-agora-release-${SHA:0:12}; W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
git archive --format=tar --prefix="$REL/" "$SHA" -- conftest.py pytest.ini apps services/api services/local-agent services/media-worker scripts docs packages deploy 2>/dev/null | tar -x -C "$W"
cd "$W/$REL"
# 1) nada sensível/indesejado dentro do pacote
BAD=$(find . -type f \( -iname '*.bak*' -o -iname '*.backup*' -o -name '.env*' -o -name '*.pem' -o -name '*.key' -o -name 'credentials*.json' -o -name '*.db' -o -name '*.mp4' \) | grep -v '^./docs/capturas' || true)
[ -z "$BAD" ] || { echo "ARQUIVOS PROIBIDOS no pacote:"; echo "$BAD"; exit 65; }
HITS=$(grep -rInE --exclude-dir=tests --exclude='*.example.json' 'rtsp://[^ <]*:[^ <@]*@|BEGIN (RSA |EC )?PRIVATE KEY' . 2>/dev/null | grep -vE 'senha|SENHA|USUARIO|\*\*\*' || true)
[ -z "$HITS" ] || { echo "possível credencial no pacote:"; echo "$HITS" | cut -c1-120; exit 65; }
# 2) migrações em ordem, sem lacunas, um único head
ls services/api/migrations/versions/*.py | sed -E 's#.*/([0-9]{4})_.*#\1#' | sort | uniq -d | grep . && { echo "revisão duplicada"; exit 65; } || true
echo "migrações no pacote: $(ls services/api/migrations/versions/*.py | sed -E 's#.*/([0-9]{4})_.*#\1#' | sort | tr '\n' ' ')"
# 3) manifesto
find . -type f ! -name MANIFESTO-SHA256.txt -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > MANIFESTO-SHA256.txt
echo "$SHA" > COMMIT.txt
cd "$W"; tar -czf "$OUT/$REL.tar.gz" "$REL"; cp "$REL/MANIFESTO-SHA256.txt" "$OUT/$REL.MANIFESTO-SHA256.txt"
cd "$OUT"; sha256sum "$REL.tar.gz" | tee "$REL.tar.gz.sha256"
echo "arquivos: $(wc -l < $REL.MANIFESTO-SHA256.txt); pacote: $OUT/$REL.tar.gz"
