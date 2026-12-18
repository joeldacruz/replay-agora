#!/usr/bin/env bash
# Atualiza SOMENTE a API de HOMOLOGAÇÃO (porta 18099) para um novo pacote, preservando banco, armazenamento, agendas e testes já feitos.
# Não toca produção (porta 18082), não roda `alembic upgrade`, não reinicia serviços systemd, não lê/imprime segredos.
# Uso:  atualizar_homologacao.sh <pacote.tar.gz> [--aplicar]      (sem --aplicar: só verifica e mostra o que faria)
# Requer: o processo atual da homologação em $H/api.pid (como na Fase 5 do roteiro). O ambiente (DATABASE_URL, STORAGE_DIR, VIBE_BASE, SECRET_KEY,
# APP_ENV, PROD_PATHS) é herdado do próprio processo em execução, sem ser exibido; o interpretador Python também.
set -euo pipefail
PKG=${1:?informe o pacote .tar.gz}; APPLY=${2:-}
H=${H:-/tmp/homolog}; PORT=18099; PARENT=${PARENT:-/srv/projetos}
[ -f "$PKG" ] || { echo "pacote não encontrado"; exit 66; }
[ -f "$PKG.sha256" ] && (cd "$(dirname "$PKG")" && sha256sum -c "$(basename "$PKG").sha256") || echo "AVISO: sem arquivo .sha256 ao lado do pacote (confira o SHA-256 manualmente)"
PID=$(cat "$H/api.pid" 2>/dev/null || true); [ -n "$PID" ] && [ -d "/proc/$PID" ] || { echo "processo da homologação não encontrado em $H/api.pid"; exit 67; }
tr '\0' ' ' < /proc/$PID/cmdline | grep -q "run_homologacao.py --port $PORT" || { echo "o PID de $H/api.pid não é a homologação na porta $PORT — abortando"; exit 67; }
PY=$(readlink -f /proc/$PID/exe); OLDREL=$(tr '\0' '\n' < /proc/$PID/cmdline | grep run_homologacao.py | sed 's#/scripts/release/run_homologacao.py##')
DBURL=$(tr '\0' '\n' < /proc/$PID/environ | sed -n 's/^DATABASE_URL=//p'); DBF=${DBURL#sqlite:///}
case "$DBF" in /srv/projetos/replay-agora-novo-stage*|*replay-agora-novo-stage*) echo "banco dentro da produção — abortando"; exit 68;; esac
NAME=$(tar -tzf "$PKG" | head -1 | cut -d/ -f1); NEW=$PARENT/$NAME
echo "homologação atual: PID $PID · release $OLDREL · banco $DBF"; echo "pacote novo: $NAME → $NEW"
$PY - "$DBF" <<'PY'
import sqlite3,sys; c=sqlite3.connect("file:%s?mode=ro"%sys.argv[1],uri=True); print("alembic_version atual:", c.execute("select version_num from alembic_version").fetchall())
PY
[ "$APPLY" = "--aplicar" ] || { echo "(simulação) nada foi alterado. Rode com --aplicar para atualizar."; exit 0; }
[ ! -e "$NEW" ] || { echo "$NEW já existe — abortando (nunca sobrescrevo)"; exit 69; }
STAMP=$(date +%Y%m%d-%H%M%S); BK=$H/backups/pre-atualizacao-$STAMP; mkdir -p "$BK"; chmod 700 "$BK"
$PY - "$DBF" "$BK/replay.db" <<'PY'
import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); print("backup do banco de homologação:", sys.argv[2])
PY
tar -C "$H" -czf "$BK/storage-vibe.tar.gz" storage vibe 2>/dev/null || true
tar -xzf "$PKG" -C "$PARENT"; [ -f "$NEW/scripts/release/run_homologacao.py" ] || { echo "pacote inesperado"; exit 70; }
echo "$OLDREL" > "$BK/release-anterior.txt"
ENVF=$BK/env.0600; cp /proc/$PID/environ "$ENVF"; chmod 600 "$ENVF"            # ambiente do processo atual (contém SECRET_KEY de homologação; NÃO versionar nem exibir)
# o novo código não traz migração: o banco precisa já estar no head do pacote novo
HEADS=$(cd "$NEW/services/api" && DATABASE_URL="$DBURL" $PY -m alembic heads 2>/dev/null | awk '{print $1}')
CUR=$($PY - "$DBF" <<'PY'
import sqlite3,sys; print(sqlite3.connect("file:%s?mode=ro"%sys.argv[1],uri=True).execute("select version_num from alembic_version").fetchone()[0])
PY
)
[ "$HEADS" = "$CUR" ] || { echo "banco em $CUR mas o pacote novo tem head $HEADS: há migração pendente — NADA foi parado. Veja o roteiro (ensaio em cópia)."; exit 71; }
kill "$PID"; for i in $(seq 1 20); do [ -d /proc/$PID ] || break; sleep 1; done
launch() { # $1=release dir  $2=log
  "$PY" - "$ENVF" "$1" "$2" "$PORT" <<'PY'
import os,sys,subprocess
envf,rel,log,port=sys.argv[1:5]
env=dict(kv.split("=",1) for kv in open(envf,"rb").read().decode().split("\0") if "=" in kv)
p=subprocess.Popen([sys.executable,rel+"/scripts/release/run_homologacao.py","--port",port],env=env,stdout=open(log,"ab"),stderr=subprocess.STDOUT,start_new_session=True)
print(p.pid)
PY
}
NEWPID=$(launch "$NEW" "$H/api.log"); echo "$NEWPID" > "$H/api.pid"
for i in $(seq 1 30); do curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && break || sleep 1; done
if curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null; then echo "OK: homologação atualizada ($NAME), PID $NEWPID, banco preservado ($CUR)."; echo "Rollback: veja docs/RELEASE-HOMOLOGACAO-ROLLBACK.md (Atualização incremental); backup em $BK"; echo "$BK" > "$H/ultima-atualizacao.txt"
else echo "FALHA ao subir a nova release — restaurando a anterior"; kill "$NEWPID" 2>/dev/null || true; OLDPID=$(launch "$OLDREL" "$H/api.log"); echo "$OLDPID" > "$H/api.pid"; sleep 3; curl -sf "http://127.0.0.1:$PORT/api/health" && echo "release anterior restaurada (PID $OLDPID)"; exit 72; fi
