#!/usr/bin/env bash
# Auditoria COMPLEMENTAR (somente leitura). Cobre o que auditar.sh não confirmou: banco/agendas da central e duração/buffer/motores da arena.
#   central:  /tmp/complementar.sh central > ~/complementar-central-$(date +%Y%m%d-%H%M).txt 2>&1
#   arena:    /tmp/complementar.sh arena   > ~/complementar-arena-$(date +%Y%m%d-%H%M).txt 2>&1
# Nada é alterado, iniciado, reiniciado ou apagado. Não imprime segredos (valores de Environment só para nomes allow-listados), e-mails nem tokens.
set -u
V7=8657e64aa706de5af433ab2150126d8a18418e65d4a47d783827491b593fe79c   # histórica
ATIVA_SHA=${ATIVA_SHA:-}                                                # SHA-256 da moldura ativa atual (V9), informado por quem audita
export ATIVA_SHA
FRAME=caf1b6e3a26b42a6b7354be22e14321c
BASE=${BASE:-/srv/projetos/replay-agora-novo-stage}
hr() { printf '\n===== %s =====\n' "$1"; }

central() {
  hr "SERVIÇO DA CENTRAL (somente nomes; valores só de DATABASE_URL, STORAGE_DIR, VIBE_BASE)"
  systemctl show replayagora-novo-stage.service -p ExecStart -p WorkingDirectory -p User --no-pager 2>&1 | sed -E 's/(--?[A-Za-z-]*(secret|token|key|pass)[A-Za-z-]*[= ])[^ ;]+/\1<omitido>/Ig' | cut -c1-300
  ENVL=$(systemctl show replayagora-novo-stage.service -p Environment --value --no-pager 2>/dev/null)
  echo "variáveis definidas (nomes):"; for kv in $ENVL; do echo "  ${kv%%=*}"; done
  for k in DATABASE_URL STORAGE_DIR VIBE_BASE; do for kv in $ENVL; do [ "${kv%%=*}" = "$k" ] && echo "  $k=${kv#*=}"; done; done
  systemctl show replayagora-novo-stage.service -p EnvironmentFiles --value --no-pager 2>/dev/null | sed 's/ (ignore_errors=[a-z]*)//' | awk '{print "  EnvironmentFile (só caminho/modo): " $1}'
  DBURL=""; for kv in $ENVL; do [ "${kv%%=*}" = "DATABASE_URL" ] && DBURL="${kv#*=}"; done
  DB=${DBURL#sqlite:///}; [ -z "$DBURL" ] && DB=$(ls -1 "$BASE"/var/*.db 2>/dev/null | head -1)
  echo "banco localizado: ${DB:-NÃO LOCALIZADO (informe o caminho)}"
  [ -n "${DB:-}" ] && ls -l "$DB" 2>&1
  hr "BANCO (python3 sqlite3 em modo somente leitura; sem sqlite3 CLI; sem dados pessoais)"
  if [ -n "${DB:-}" ] && [ -r "$DB" ]; then
    DB="$DB" V7="$V7" FRAME="$FRAME" python3 - <<'PY'
import os, sqlite3
c = sqlite3.connect("file:%s?mode=ro" % os.environ["DB"], uri=True); c.execute("PRAGMA query_only=ON")
def q(sql, a=()):
    try: return c.execute(sql, a).fetchall()
    except Exception as e: return [("erro: %s" % e,)]
print("integridade:", q("PRAGMA quick_check")[0][0])
print("alembic_version:", q("SELECT version_num FROM alembic_version"))
tabs = [r[0] for r in q("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1")]
print("tabelas ad_*:", [t for t in tabs if t.startswith("ad_")] or "nenhuma (0017 ainda não aplicada)")
for t in ("arenas", "courts", "frames", "frame_versions", "court_settings", "court_replay_durations", "court_trigger_intervals", "arena_agents", "local_servers"):
    print("  contagem %-26s" % t, q("SELECT COUNT(*) FROM %s" % t)[0][0] if t in tabs else "tabela ausente")
print("molduras (id, nome, tipo, versão ativa):")
for r in q("SELECT f.id, f.name, f.kind, v.version FROM frames f LEFT JOIN frame_versions v ON v.id=f.current_version_id ORDER BY f.name") if "frames" in tabs else []: print("  ", r)
print("V7 esperada presente em frame_versions:", q("SELECT frame_id, version, bytes, width, height, window_json FROM frame_versions WHERE sha256=?", (os.environ["V7"],)))
if os.environ.get("ATIVA_SHA"): print("moldura ATIVA (V9) presente em frame_versions:", q("SELECT frame_id, version, bytes, width, height FROM frame_versions WHERE sha256=?", (os.environ["ATIVA_SHA"],)) or "NÃO ENCONTRADA")
print("versões do frame %s:" % os.environ["FRAME"][:8])
for r in q("SELECT version, substr(sha256,1,16), bytes, note FROM frame_versions WHERE frame_id=? ORDER BY version", (os.environ["FRAME"],)): print("  ", r)
print("duração por quadra (court_settings pre/post; court_replay_durations):")
for r in q("SELECT court_id, pre_s, post_s FROM court_settings"): print("  ", r)
if "court_replay_durations" in tabs:
    for r in q("SELECT * FROM court_replay_durations"): print("  ", r)
PY
  else echo "banco ilegível/ausente: rode como usuário com leitura ou informe BASE/caminho."; fi
  hr "AGENDAS DE MOLDURA (arquivos; somente listagem e hash)"
  for d in "${VIBE_BASE:-}" "$BASE/var/vibe-schedule" "$BASE/var"; do [ -n "$d" ] && [ -d "$d" ] && { echo "dir: $d"; ls -la "$d" 2>&1 | head -40; }; done
  find "$BASE/var" "$BASE/storage" -maxdepth 4 \( -iname '*vibe*' -o -iname '*schedule*' -o -iname 'quadra0*' \) -type f 2>/dev/null | head -40 | xargs -r sha256sum
  hr "ÁRVORE DA CENTRAL × COMMIT (somente leitura)"
  git -C "$BASE/repo" status --short | wc -l | awk '{print "arquivos modificados/não versionados: " $1}'
  git -C "$BASE/repo" diff --stat HEAD | tail -1
  echo "-- SHA-256 de cada arquivo modificado/novo (para comparar com o manifesto da release):"
  git -C "$BASE/repo" status --short | awk '{print $2}' | while read -r f; do [ -f "$BASE/repo/$f" ] && sha256sum "$BASE/repo/$f"; done
  echo "-- arquivos .bak/.backup no repositório (não devem ir para a release):"; git -C "$BASE/repo" status --short | grep -E '\.(bak|backup)' 
}

arena() {
  hr "DURAÇÃO DO REPLAY (conteúdo de replay-duration.json; sem credenciais)"
  for q in quadra01 quadra02; do f=/srv/replayagora/$q/app/replay-duration.json; echo "$f:"; [ -f "$f" ] && head -c 600 "$f" && echo || echo "  ausente"; done
  echo "-- constantes de duração nos motores (linhas que citam PRE/POS/ANTES/DEPOIS/SEGUNDOS; sem outras linhas):"
  for q in quadra01 quadra02; do echo "[$q]"; grep -nEi '^(PRE|POS|POST|ANTES|DEPOIS|REPLAY_|DURACAO|DURATION|BUFFER_)[A-Z_]*\s*=' /srv/replayagora/$q/app/{replay,buffer,legacy_engine_mp4}.py 2>/dev/null | cut -c1-160; done
  hr "MOTORES: diferenças entre quadras e para a referência do repositório (diff textual, sem imprimir segredos)"
  echo "buffer.py/replay.py/legacy_engine_mp4.py de Q01 × Q02 (apenas número de linhas diferentes):"
  for f in buffer.py replay.py legacy_engine_mp4.py; do printf '  %-24s ' $f; diff <(cat /srv/replayagora/quadra01/app/$f) <(cat /srv/replayagora/quadra02/app/$f) 2>/dev/null | grep -c '^[<>]'; done
  echo "Para comparar com a referência do repositório, copie legacy_engine_mp4.py de services/local-agent/replay_agent/ para /tmp/ref_legacy.py (não para o servidor de produção) e rode:"
  echo "  diff <(cat /tmp/ref_legacy.py) /srv/replayagora/quadra01/app/legacy_engine_mp4.py | head -80"
  hr "BUFFER REAL (somente leitura; nada é copiado)"
  systemctl show replayagora-buffer01.service -p ExecStart -p WorkingDirectory --no-pager 2>&1 | sed -E 's#rtsp://[^ ;]*#rtsp://<omitido>#g' | cut -c1-260
  for q in quadra01 quadra02; do
    D=$(find /srv/replayagora/$q /srv/replayagora-storage -maxdepth 3 -type d -iname '*buffer*' 2>/dev/null | head -1); echo "[$q] pasta do buffer provável: ${D:-não localizada}"
    [ -n "$D" ] && { ls -1t "$D" | head -3; N=$(ls -1t "$D" | sed -n 3p); [ -n "$N" ] && ffprobe -v error -show_entries format=duration,size -of default=nw=1 "$D/$N" 2>&1; echo "  total de arquivos: $(ls -1 "$D" | wc -l); mais antigo: $(ls -1t "$D" | tail -1)"; }
  done
  hr "ENTRADA DOS SERVIÇOS (sem tokens)"
  for u in replayagora-botoeira01 replayagora-replay01 replayagora-replay02 replayagora-vibe-schedule-q01 replayagora-vibe-schedule; do echo "[$u]"; systemctl show $u.service -p ExecStart -p User --no-pager 2>&1 | sed -E 's#rtsp://[^ ;]*#rtsp://<omitido>#g' | cut -c1-260; done
  echo "-- timers que já gravam em molduras/vibe-schedule-cache (mecanismo existente; a release NÃO deve duplicá-lo):"
  systemctl list-timers --all --no-pager 2>/dev/null | grep -E 'vibe|replay' 
  hr "BOTOEIRA (leitor instalado)"
  sha256sum /srv/replayagora/botoeira/leitor.py; ls -l /srv/replayagora/botoeira/ 2>&1 | head -20
  hr "CACHE SAZONAL (recibos): frameId/version/SHA por quadra"
  for q in quadra01 quadra02; do f=/srv/replayagora/$q/app/molduras/vibe-schedule-cache/current.json; echo "[$q]"; python3 - "$f" <<'PY'
import json, sys
try: d = json.load(open(sys.argv[1]))
except Exception as e: print("  ilegível:", e); raise SystemExit
def walk(o, p=""):
    if isinstance(o, dict):
        for k, v in o.items():
            if isinstance(v, (dict, list)): walk(v, p + k + ".")
            elif any(s in k.lower() for s in ("frame", "version", "sha", "revision", "window", "fit", "background", "schedule", "start", "end", "applied")): print("  %s%s = %s" % (p, k, str(v)[:90]))
    elif isinstance(o, list):
        for i, v in enumerate(o[:6]): walk(v, "%s%d." % (p, i))
walk(d)
PY
  done
}

case "${1:-}" in central) central ;; arena) arena ;; *) echo "uso: $0 central|arena"; exit 64 ;; esac
hr "FIM (somente leitura; ausências ou erros de permissão não equivalem a aprovação)"
