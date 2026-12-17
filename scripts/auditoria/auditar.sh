#!/usr/bin/env bash
# AUDITORIA SOMENTE LEITURA dos servidores do Replay Agora.
#   ./auditar.sh central   # em cmtb-srv01       (/srv/projetos/replay-agora-novo-stage)
#   ./auditar.sh arena     # em replayagora-srv01 (/srv/replayagora/{quadra01,quadra02}/app e /srv/replayagora/botoeira)
#
# Garantias: não escreve em nenhum diretório de produção, não executa `git fetch/checkout/pull/stash`, não reinicia/recarrega/inicia serviços,
# não abre portas, não lê credenciais (só informa existência e modo), não imprime variáveis de ambiente. Saída: stdout (redirecione se quiser).
# Uso recomendado:  ./auditar.sh central > ~/auditoria-central-$(date +%Y%m%d-%H%M).txt
set -u
umask 077
ROLE="${1:-}"
case "$ROLE" in central|arena) ;; *) echo "uso: $0 central|arena" >&2; exit 2;; esac
ro_git() { git -c core.fsmonitor=false -c gc.auto=0 "$@" 2>&1; }          # sem hooks de escrita; só comandos de leitura abaixo
sec() { printf '\n===== %s =====\n' "$*"; }
sha() { if [ -L "$1" ]; then echo "LINK_SIMBOLICO $1 -> $(readlink "$1")"; elif [ -f "$1" ]; then sha256sum -- "$1"; else echo "AUSENTE $1"; fi; }
mode() { if [ -e "$1" ]; then stat -c '%a %U:%G %s bytes mtime=%y %n' -- "$1"; else echo "AUSENTE $1"; fi; }

sec "IDENTIDADE"
echo "host=$(hostname) data=$(date -Is) usuario=$(id -un) kernel=$(uname -r)"
echo "python=$(python3 --version 2>&1) ffmpeg=$(ffmpeg -version 2>/dev/null | head -1)"

audit_repo() {   # $1 = diretório do repositório/aplicação
  local d="$1"
  sec "REPOSITÓRIO $d"
  [ -d "$d" ] || { echo "AUSENTE"; return; }
  if git -C "$d" rev-parse --git-dir >/dev/null 2>&1; then
    echo "HEAD:    $(ro_git -C "$d" rev-parse HEAD)"
    echo "ramo:    $(ro_git -C "$d" rev-parse --abbrev-ref HEAD)"
    echo "remotos: $(ro_git -C "$d" remote -v | tr '\n' ' ' | sed -E 's#(https?://)[^/@ ]+@#\1***@#g')"
    echo "-- últimos commits"; ro_git -C "$d" log -8 --format='%h %ad %an %s' --date=short
    echo "-- ramos locais"; ro_git -C "$d" branch -vv | head -30
    echo "-- tags recentes"; ro_git -C "$d" tag --sort=-creatordate | head -10
    echo "-- status (arquivos alterados/não versionados)"; ro_git -C "$d" status --porcelain | head -80
    echo "-- diff resumido contra HEAD"; ro_git -C "$d" diff --stat | tail -40
    for ref in origin/main origin/feat/sponsor-management origin/checkpoint/codigo-servidor-20261215 origin/checkpoint/atualizacoes-operacionais-20261215 origin/feat/replay-duracao-por-quadra-20261129; do
      if git -C "$d" rev-parse --verify -q "$ref" >/dev/null; then
        echo "-- HEAD vs $ref: à frente/atrás = $(ro_git -C "$d" rev-list --left-right --count "HEAD...$ref" | tr '\t' '/')   (não faz fetch; reflete apenas o que já foi baixado)"
        ro_git -C "$d" diff --stat "HEAD" "$ref" | tail -3
      fi
    done
  else
    echo "(não é repositório git — comparar por SHA-256 abaixo)"
  fi
  echo "-- SHA-256 dos arquivos Python da aplicação (comparar com o repositório)"
  find "$d" -maxdepth 3 -type f \( -name '*.py' -o -name '*.json' -o -name '*.sh' \) -not -path '*/.git/*' -not -path '*/__pycache__/*' -not -path '*/node_modules/*' \
       -not -path '*/venv/*' -not -path '*/.venv/*' -not -name '*.env' -not -name '*secret*' -not -name '*cred*' -print0 2>/dev/null | sort -z | xargs -0 -r sha256sum 2>/dev/null | head -400
}

audit_units() {
  sec "SERVIÇOS (somente leitura; nada é iniciado/reiniciado)"
  systemctl list-units --type=service --type=timer --all --no-pager --no-legend 2>/dev/null | grep -Ei 'replay|agora|botoeira|arena|quadra|cmtb' | head -60
  for u in $(systemctl list-unit-files --no-pager --no-legend 2>/dev/null | awk '{print $1}' | grep -Ei 'replay|agora|botoeira|arena|quadra' | head -40); do
    printf '%s  active=%s enabled=%s since=%s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)" "$(systemctl is-enabled "$u" 2>/dev/null)" "$(systemctl show -p ActiveEnterTimestamp --value "$u" 2>/dev/null)"
  done
  echo "-- processos relacionados (sem argumentos, para não expor segredos)"
  ps -eo pid,etime,comm 2>/dev/null | grep -Ei 'replay|leitor|buffer|ffmpeg|uvicorn|gunicorn' | grep -v grep | head -30
}

audit_frames_and_schedule() {   # $1 = pasta var do central
  sec "AGENDAS DE MOLDURA E MOLDURA NATAL V5"
  local base="$1/vibe-schedule"
  for q in quadra01 quadra02; do
    mode "$base/$q.json"; sha "$base/$q.json"
    [ -f "$base/$q.json" ] && python3 - "$base/$q.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
print("  habilitada:", d.get("enabled"), "| padrão:", d.get("defaultFrameId"))
for s in d.get("slots", []) or []:
    print("  evento:", s)
PY
  done
  echo "-- procurando PNG com SHA-256 da moldura Natal V5 (esperado aac90449648659376d15f8915b8e27a22d6937150f59e3eb313928ee6507daeb)"
  find "$1" /srv/projetos/replay-agora-novo-stage -maxdepth 6 -type f -name '*.png' -size -20M -print0 2>/dev/null | xargs -0 -r sha256sum 2>/dev/null \
    | grep -i 'aac90449648659376d15f8915b8e27a22d6937150f59e3eb313928ee6507daeb' || echo "  NÃO ENCONTRADO nas pastas varridas (pode estar no armazenamento privado: informe o caminho)"
  echo "  esperado: Frame ID caf1b6e3a26b42a6b7354be22e14321c · janela x=14 y=34 w=1046 h=1823 · contain/fundo preto · 4 espaços iguais · Aura Odontologia no espaço 1"
}

audit_camera_installer() {   # instalador de câmeras: NUNCA lê conteúdo de credenciais nem de unit com token; só existência, modo, SHA-256 e estado
  sec "INSTALADOR DE CÂMERAS (preservar; somente leitura)"
  for u in replay-camera-setup.service cloudflared-replayagora-arena-vibe.service; do
    if systemctl list-unit-files --no-pager --no-legend 2>/dev/null | awk '{print $1}' | grep -qx "$u"; then
      printf '%s  active=%s enabled=%s since=%s restarts=%s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)" "$(systemctl is-enabled "$u" 2>/dev/null)" \
        "$(systemctl show -p ActiveEnterTimestamp --value "$u" 2>/dev/null)" "$(systemctl show -p NRestarts --value "$u" 2>/dev/null)"
      f=$(systemctl show -p FragmentPath --value "$u" 2>/dev/null); [ -n "$f" ] && { mode "$f"; sha "$f"; }
      d="/etc/systemd/system/$u.d"; [ -d "$d" ] && { ls -l "$d"; sha256sum "$d"/*.conf 2>/dev/null; }
      echo "  (conteúdo da unit NÃO é impresso: pode conter token do túnel/credenciais)"
    else
      echo "$u: NÃO ENCONTRADO neste servidor"
    fi
  done
  echo "-- porta local esperada 127.0.0.1:8765 (somente escuta; sem conectar)"
  ss -ltnH 2>/dev/null | awk '$4 ~ /:8765$/ {print "  escutando em " $4}' | head -3 || true
  ss -ltnH 2>/dev/null | grep -q ':8765' || echo "  nada escutando na 8765 neste servidor"
  echo "-- exposição externa: o instalador deve escutar SÓ em 127.0.0.1 (linha acima não pode mostrar 0.0.0.0 ou *)"
  echo "-- autenticação do instalador (resposta SEM credenciais deve ser 401/403/302 para login; nenhum dado é enviado)"
  curl -sS -o /dev/null -m 10 -w '  https://cameras.replayagora.com.br -> HTTP %{http_code}\n' https://cameras.replayagora.com.br/ 2>&1 | head -2
  curl -sS -o /dev/null -m 5 -w '  http://127.0.0.1:8765/ -> HTTP %{http_code}\n' http://127.0.0.1:8765/ 2>&1 | head -2
  echo "-- arquivos de credenciais/htpasswd do instalador (apenas existência e modo; esperado 600/640, nunca 644/777)"
  for f in /etc/replayagora/camera-setup* /etc/replay-camera-setup* /srv/replayagora/camera-setup/*.env /srv/replayagora/camera-setup/*htpasswd* /srv/replayagora/camera-setup/*credenc* /etc/cloudflared/*.json; do
    [ -e "$f" ] && mode "$f"
  done 2>/dev/null
  echo "-- diretório do instalador (SHA-256 de .py/.sh/.html; sem arquivos de credencial)"
  for d in /srv/replayagora/camera-setup /opt/replay-camera-setup /srv/replayagora/instalador-cameras; do
    [ -d "$d" ] && { mode "$d"; find "$d" -maxdepth 2 -type f \( -name '*.py' -o -name '*.sh' -o -name '*.html' -o -name '*.js' \) -print0 | sort -z | xargs -0 -r sha256sum | head -80; }
  done
}

if [ "$ROLE" = central ]; then
  APP=/srv/projetos/replay-agora-novo-stage
  audit_repo "$APP"
  sec "BANCO (somente leitura, sem dados pessoais)"
  DB=$(ls "$APP"/var/*.db "$APP"/*.db "$APP"/services/api/*.db 2>/dev/null | head -1)
  if [ -n "${DB:-}" ] && command -v sqlite3 >/dev/null; then
    mode "$DB"
    sqlite3 "file:$DB?mode=ro" "select 'alembic', version_num from alembic_version;" 2>&1
    for t in arena_open_hours court_replay_durations court_settings ad_sponsors ad_campaigns frame_ad_slots ad_derived_frames ad_court_sync court_trigger_intervals; do
      printf '%s: ' "$t"; sqlite3 "file:$DB?mode=ro" "select count(*) from $t;" 2>&1 | head -1
    done
    echo "-- duração/janela por quadra (esperado pré=20 s, pós=2 s => 22 s)"
    sqlite3 -header "file:$DB?mode=ro" "select c.local_court_key, s.pre_s, s.post_s from court_settings s join courts c on c.id=s.court_id;" 2>&1 | head
  else
    echo "sqlite3 ausente ou banco não localizado; informe o caminho do banco (não será alterado)."
  fi
  audit_frames_and_schedule "$APP/var"
  audit_camera_installer
  sec "PRESENÇA DE ARQUIVOS SENSÍVEIS (apenas existência/modo)"
  for f in "$APP"/.env "$APP"/var/*.key "$APP"/var/secrets*; do [ -e "$f" ] && mode "$f"; done
  audit_units
fi

if [ "$ROLE" = arena ]; then
  for q in quadra01 quadra02; do audit_repo "/srv/replayagora/$q/app"; done
  sec "LEITOR DA BOTOEIRA (preservar: foi alterado direto no servidor)"
  mode /srv/replayagora/botoeira/leitor.py; sha /srv/replayagora/botoeira/leitor.py
  echo "-- trechos relevantes (somente leitura): bloqueio/intervalo/cooldown/serial"
  grep -nEi 'cooldown|bloque|intervalo|monotonic|REPLAY_0[12]|BAUD|9600|ttyUSB|ttyACM|trigger-intervals' /srv/replayagora/botoeira/leitor.py 2>/dev/null | sed -E 's/(token|senha|password|secret)[^ ]*/\1=***/Ig' | head -60
  echo "-- esta cópia versionada é só referência; NÃO sobrescreva o leitor do servidor."
  sec "MOTORES (SHA-256 e identificação de funções-chave)"
  for q in quadra01 quadra02; do
    for f in buffer.py replay.py replay_engine.py legacy_engine_mp4.py framing.py; do
      [ -e "/srv/replayagora/$q/app/$f" ] && { sha "/srv/replayagora/$q/app/$f"; }
    done
    grep -nEi 'def build_final|def frame_from_receipt|replay_tempo|REPLAY_SECONDS|PRE_|POST_|vibe-schedule|moldura|frame' "/srv/replayagora/$q/app/replay.py" 2>/dev/null | head -25
  done
  sec "DURAÇÃO DOS REPLAYS (leitura de configuração; esperado 22 s = 20 antes + 2 depois)"
  grep -rnEi 'replay_tempo|REPLAY_SECONDS|PRE_S|POST_S|pre_s|post_s' /srv/replayagora/quadra0{1,2}/app/*.py /srv/replayagora/quadra0{1,2}/*.json 2>/dev/null | sed -E 's/(token|senha|password|secret)[^ ,]*/\1=***/Ig' | head -30
  sec "CACHE DE MOLDURAS DO AGENTE (se já instalado)"
  for d in /var/lib/replayagora/arena-sync /srv/replayagora/arena-sync /var/lib/replayagora/frames; do
    [ -d "$d" ] && { mode "$d"; ls -l "$d" "$d/state" 2>/dev/null | head -30; }
  done
  sec "CONFIGURAÇÃO DO INTERVALO DAS BOTOEIRAS (esperado 5 s por quadra, antes da migração para o Portal)"
  for f in /srv/replayagora/botoeira/trigger-intervals.json; do mode "$f"; [ -f "$f" ] && cat -- "$f"; done
  sec "BUFFER (apenas contagem e idade; nada é copiado)"
  for q in quadra01 quadra02; do
    b=$(ls -d /srv/replayagora/$q/buffer /srv/replayagora/$q/app/buffer 2>/dev/null | head -1)
    [ -n "${b:-}" ] && { echo "$q: $(find "$b" -maxdepth 1 -type f | wc -l) arquivos; mais novo: $(ls -1t "$b" 2>/dev/null | head -1)"; df -h "$b" | tail -1; }
  done
  audit_camera_installer
  audit_units
fi

sec "FIM (nenhuma alteração foi feita)"
