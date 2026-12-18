# Release isolada, homologação e rollback — Portal DEV, sincronização, intervalo das botoeiras e vídeo de teste real

> **Roteiro para execução humana, sob autorização expressa. Nada daqui foi executado em servidor.** Base: auditorias reais de 2026-12-17 (resumo e hashes em
> [PRESERVACAO-AMBIENTE-ATUAL.md](PRESERVACAO-AMBIENTE-ATUAL.md)). Não substitui `leitor.py`, `replay.py`, `buffer.py`, `legacy_engine_mp4.py`, `framing.py`, molduras,
> agendas, cache sazonal, instalador de câmeras (`replay-camera-setup.service`, `cloudflared-replayagora-arena-vibe.service`, `127.0.0.1:8765`) nem credenciais.
> Migrações desta release: **0017, 0018, 0019** (aditivas). A **0020** é da branch `feat/arena-gestor-patrocinadores` e **não** entra.

## Premissas corrigidas pelas auditorias
| Antes (suposição) | Agora (auditado) | Consequência |
|---|---|---|
| Repositório da central limpo, em `936e2b6`/`2936e39` | `HEAD 357d197c…` em `homolog/quadra01-integracao-20261122`, **21 modificados + ~19 não versionados** (incl. migrações 0014–0016 e `.bak`) | **Nunca** `git checkout/pull/reset/clean` ali. Instalar a release em **diretório novo**; salvar a árvore suja no backup; rollback = voltar o serviço ao diretório antigo |
| Natal V5 ativa | **V9** ativa em produção (informado em 2026-12-18; SHA **a confirmar** na auditoria). A V7 (`8657e64a…fe79c`) é histórica | Verificação de preservação usa a V9 (`ATIVA_SHA`) e mantém a V7 como referência |
| Buffer `.mp4` | Buffer real `.ts` (`YYYYMMDDTHHMMSS.ts`), 93 seg./quadra | `glob: "*.ts"`, `segmentSeconds` medido |
| Motor igual à referência | Motores Q01 ≠ Q02 ≠ referência (`legacy_engine_mp4.py`, `buffer.py`, `replay.py`) | Nada do repositório substitui; teste real **não** prova o motor instalado |
| Sem agenda automática na arena | Timers `replayagora-vibe-schedule*.timer` (1/min) já gravam `vibe-schedule-cache` | `arena_sync frames` usa `stateDir` próprio; **sem paralelo** no mesmo cache |
| Banco/agendas conhecidos | `sqlite3` ausente; `quadra0{1,2}.json` ausentes no caminho padrão | `complementar.sh` (Fase 0b) |
| Duração 22 s | **Não confirmada** diretamente | `complementar.sh arena` + tabelas `court_settings`/`court_replay_durations` |

## Legenda de ensaio
| Rótulo | Significado |
|---|---|
| **[SIMULADO]** | buffer fictício, DB de ensaio, sem câmeras — já executado em desenvolvimento (capturas em `docs/capturas/fase-agente-botoeira/`) |
| **[REAL-BUFFER]** | segmentos `.ts` reais do buffer, central **de homologação**; não prova captura RTSP nova nem o motor instalado |
| **[REAL-CÂMERA]** | câmeras/botoeira físicas, janela sem jogos, autorização escrita (`HOMOLOGACAO-replayagora-srv01.md`). **Não homologado.** |

## Fase 0 — Auditorias (somente leitura)
**0a (concluída em 2026-12-17):** `auditar.sh central|arena`. **0b (pendente — bloqueante):** auditoria complementar, que cobre banco, agendas, árvore×commit, duração, motores, buffer e timers:
```bash
# copie scripts/auditoria/complementar.sh para /tmp em cada servidor
bash -n /tmp/complementar.sh && /tmp/complementar.sh central > ~/complementar-central-$(date +%Y%m%d-%H%M).txt 2>&1   # cmtb-srv01
bash -n /tmp/complementar.sh && /tmp/complementar.sh arena   > ~/complementar-arena-$(date +%Y%m%d-%H%M).txt 2>&1     # replayagora-srv01
```
Critérios para seguir: banco localizado e `alembic_version` conhecido (esperado 0016 pelas migrações 0014–0016 presentes; **não presumir**); V7 presente em `frame_versions`
(`8657e64a…`); caminho real das agendas; duração (22 s?) em `replay-duration.json` e no banco; pasta e duração dos segmentos do buffer; lista de arquivos da árvore suja.
Divergência ⇒ **pare**.

## Fase 1 — Pacote e release isolada (em desenvolvimento; depois cópia para a central)
```bash
# no ambiente de desenvolvimento (não toca servidores): pacote + manifesto SHA-256 a partir de um SHA fixo
scripts/release/gerar_pacote.sh <SHA_COMPLETO_APROVADO> ./release-out        # bloqueia .bak/.env/chaves/.db/.mp4 e credenciais; confere migrações; gera o manifesto
```
Na central (somente leitura sobre a instalação; escreve só em diretório novo):
```bash
export BASE=/srv/projetos/replay-agora-novo-stage; export STAMP=$(date +%Y%m%d-%H%M%S); export BKP=$BASE/backups/$STAMP; export SHA12=<12_primeiros_do_SHA>
export REL=/srv/projetos/replay-agora-release-$SHA12                         # diretório NOVO
mkdir -p $BKP $REL && tar -xzf replay-agora-release-$SHA12.tar.gz -C $REL --strip-components=1
( cd $REL && sha256sum -c --quiet MANIFESTO-SHA256.txt && echo "pacote íntegro" )
# inventário: o que a instalação ATUAL tem de diferente do pacote (somente leitura; esperado: diferenças, 0014–0016 não versionadas etc.)
$REL/scripts/release/comparar_manifesto.sh $REL/MANIFESTO-SHA256.txt $BASE/repo > $BKP/diferencas-instalacao-x-pacote.txt; tail -3 $BKP/diferencas-instalacao-x-pacote.txt
```
Cada `DIFERENTE`/`EXTRA` precisa de decisão humana (código de produção só no servidor? ⇒ **incorporar ao repositório antes**; `.bak` ⇒ ignorar). Rollback: `rm -rf $REL`.

## Fase 2 — Backup obrigatório (inclui a árvore suja, que não está em nenhum commit)
```bash
git -C $BASE/repo rev-parse HEAD > $BKP/commit-anterior.txt
git -C $BASE/repo status --porcelain=v1 > $BKP/status.txt; git -C $BASE/repo diff HEAD > $BKP/arvore-modificada.patch
git -C $BASE/repo ls-files --others --exclude-standard -z | tar --null -T - -C $BASE/repo -czf $BKP/arvore-nao-versionada.tgz
tar -C $BASE -czf $BKP/repo-completo.tgz repo                                # cópia integral do código em produção (rollback autossuficiente)
export DB=<caminho_do_banco_da_complementar>; export STORAGE_DIR=<STORAGE_DIR_do_servico>; export PY=<python_do_ExecStart>
python3 - <<'PY'
import os, sqlite3
s = sqlite3.connect("file:%s?mode=ro" % os.environ["DB"], uri=True); d = sqlite3.connect(os.environ["BKP"] + "/replay.db"); s.backup(d); d.close()
print("backup ok")
PY
python3 -c "import sqlite3,os;print(sqlite3.connect(os.environ['BKP']+'/replay.db').execute('PRAGMA integrity_check').fetchone())"      # esperado ('ok',)
sha256sum $BKP/replay.db > $BKP/replay.db.sha256; tar -C "$STORAGE_DIR" -czf $BKP/storage.tgz . ; cp -a /etc/systemd/system/replayagora-novo-stage.service $BKP/
cp -a $BASE/var/vibe-schedule $BKP/vibe-schedule-antes 2>/dev/null || echo "agendas: usar o caminho achado na auditoria complementar"
( cd $BASE && find var storage -type f \( -name '*.png' -o -name '*.json' \) 2>/dev/null | sort | xargs -r sha256sum ) > $BKP/hashes-molduras-antes.txt
```
Sem backup íntegro, não prossiga.

## Fase 3 — Testes antes de ir ao servidor **[SIMULADO]** (no ambiente de desenvolvimento)
`cd services/api && python -m pytest -q` (referência: 611 com `test_sql_injection.py`, 405 sem) e `cd services/local-agent && python -m pytest -q` (referência: 276).

## Fase 4 — Ensaio das migrações em CÓPIA e central de HOMOLOGAÇÃO isolada **[SIMULADO → REAL-BUFFER]**
`routers/vibe_schedule.py` tem o diretório de agendas de **produção** fixo no código; por isso a homologação **só** sobe com `scripts/release/run_homologacao.py`
(redireciona `VIBE_BASE`, recusa porta 18082 e qualquer caminho dentro da instalação de produção).
```bash
export H=/tmp/homolog; mkdir -p $H/storage $H/vibe; cp $BKP/replay.db $H/replay.db; chmod 700 $H $H/storage $H/vibe
cd $REL/services/api && export DATABASE_URL=sqlite:///$H/replay.db
$PY -m alembic current                                   # estado atual (cópia)
$PY -m alembic upgrade head && $PY -m alembic current    # → 0019
$PY -m alembic downgrade -3 && $PY -m alembic upgrade head     # reversibilidade
python3 -c "import sqlite3;c=sqlite3.connect('$H/replay.db');print(c.execute('PRAGMA integrity_check').fetchone(), c.execute('PRAGMA foreign_key_check').fetchall())"
# contagens (users, arenas, frames, frame_versions) devem ser IGUAIS às do backup
STORAGE_DIR=$H/storage VIBE_BASE=$H/vibe SECRET_KEY=<chave_de_homologacao> APP_ENV=production \
  nohup $PY $REL/scripts/release/run_homologacao.py --port 18099 > $H/api.log 2>&1 & echo $! > $H/api.pid
curl -s http://127.0.0.1:18099/api/health
```
No Portal de homologação (porta 18099, por túnel local/SSH): Personalização (visão geral, quadras, molduras, patrocinadores, agendamento), Botoeiras e Controladores
(intervalo), Vídeo de teste privado, auditoria e MFA. Encerrar: `kill $(cat $H/api.pid); rm -rf $H`.

## Fase 5 — Agente no `replayagora-srv01`: instalar SEM reiniciar nada **[REAL-BUFFER]**
Instala o pacote `replay_agent` em diretório novo e roda `--dry-run`. `botoeira01`, `buffer01/02`, `replay01/02`, timers `vibe-schedule*`, instalador de câmeras e túnel **não são tocados**.
```bash
export AG=/opt/replayagora-release-$SHA12; sudo mkdir -p $AG && sudo chown "$USER" $AG
tar -xzf replay-agora-release-$SHA12.tar.gz -C $AG --strip-components=1 && ( cd $AG && sha256sum -c --quiet MANIFESTO-SHA256.txt && echo "pacote íntegro" )
python3 -m venv $AG/venv && $AG/venv/bin/pip install -q -e $AG/services/local-agent
```
`/etc/replayagora/arena-sync-homolog.json` (modo 0600; **não** versionar): `central.base_url` = **homologação**, credencial própria, `stateDir` **novo e vazio** (`/var/lib/replayagora-homolog`, **nunca**
`molduras/vibe-schedule-cache`), `triggerConfig` = `/var/lib/replayagora-homolog/trigger-intervals.json` (**nunca** `/srv/replayagora/botoeira/` nesta fase) e, para o vídeo de teste real,
`testClip.courts.QUADRA_01 = {"bufferDir": "<pasta do buffer>", "glob": "*.ts", "segmentSeconds": <medido pelo ffprobe>, "angle": 0}` (pasta/duração: ver `complementar.sh arena`).
```bash
$AG/venv/bin/python -m replay_agent.arena_sync --config /etc/replayagora/arena-sync-homolog.json --dry-run; echo "saída: $?"        # esperado 0, nada gravado
systemctl is-active replay-camera-setup.service cloudflared-replayagora-arena-vibe.service replayagora-botoeira01.service; ss -ltn | grep 127.0.0.1:8765
```

## Fase 6 — Verificações funcionais
**6.1 Moldura/patrocinadores [REAL-BUFFER]** — publique na central **de homologação** e rode `… arena_sync --config … --only frames`. “Sincronizado” só após o recibo real (revisão + versionId + SHA-256). Remover/vencer ⇒ volta à moldura-base.
A moldura de produção (V9; V7 histórica) **não** é reaplicada: o cache sazonal real (`vibe-schedule-cache`) não é lido nem escrito.
**6.2 Intervalo das botoeiras** — Portal de homologação define 5 s ⇒ `--only trigger-interval` ⇒ “aplicado” só com leitura de volta == pedido (arquivo em `/var/lib/replayagora-homolog/`). O `leitor.py` instalado (5,0 s, monotônico, SHA `7e8238c7…`) **não é alterado**; patch em `ENTREGA-AGENTE-BOTOEIRA-TESTE-REAL.md` §2, só em janela sem jogos.
**6.3 Vídeo de teste privado com o buffer real [REAL-BUFFER]** — Portal de homologação (origem **real**) e `… --only test-clip`. Critério: MP4 privado (`global_admin`, auditado), segmentos completos `.ts`, moldura aplicada, janela x=14 y=34 w=1046 h=1823, contain/preto. **Ressalva:** usa o motor de **referência** do repositório, não o instalado.

## Fase 7 — Verificação de preservação
```bash
( cd $BASE && find var storage -type f \( -name '*.png' -o -name '*.json' \) 2>/dev/null | sort | xargs -r sha256sum ) > $BKP/hashes-molduras-depois.txt
diff $BKP/hashes-molduras-antes.txt $BKP/hashes-molduras-depois.txt && echo "molduras/agendas idênticas"          # esperado: sem diferença
# arena
sha256sum /srv/replayagora/botoeira/leitor.py                      # 7e8238c77929fd7cb16c9946cfcb086f1711508e34be3516afaf9d6201eb66c2
sha256sum /srv/replayagora/quadra0{1,2}/app/{buffer,replay,legacy_engine_mp4,framing}.py     # iguais à auditoria (PRESERVACAO §2)
systemctl is-active replay-camera-setup.service cloudflared-replayagora-arena-vibe.service replayagora-botoeira01.service replayagora-buffer01.service replayagora-buffer02.service
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/                                                 # 401 (sem credenciais)
```
V9 ativa (SHA a confirmar; antes dela, V7 `8657e64a…fe79c`), contain/preto, x=14 y=34 w=1046 h=1823, 22 s e 5 s permanecem; Aura e UP: conferir se seguem desenhadas na arte da V9 (migração para logos independentes = etapa posterior, outra branch).

## Fase 8 — Implantação em produção (SOMENTE com autorização expressa; janela sem jogos)
Nada de `git` no repositório sujo. O dado (banco, storage, agendas) fica onde está; só o **diretório de código** muda, por drop-in do systemd (reversível):
```bash
# 1) backup refeito com o serviço PARADO (Fase 2) e hashes registrados
sudo systemctl stop replayagora-novo-stage.service
# 2) migração (0017–0019) com o código novo sobre o banco real
cd $REL/services/api && DATABASE_URL=sqlite:///$DB $PY -m alembic upgrade head && DATABASE_URL=sqlite:///$DB $PY -m alembic current      # 0019
# 3) apontar o serviço para a release
sudo mkdir -p /etc/systemd/system/replayagora-novo-stage.service.d
printf '[Service]\nWorkingDirectory=%s/services/api\n' "$REL" | sudo tee /etc/systemd/system/replayagora-novo-stage.service.d/release.conf    # ajustar ExecStart se usar caminho absoluto do repo
sudo systemctl daemon-reload && sudo systemctl start replayagora-novo-stage.service && curl -s http://127.0.0.1:18082/api/health
```
Arena: ativar o timer do `arena_sync` só após `--dry-run` e com `stateDir` definido pela decisão sobre o `vibe-schedule-cache` (Premissa 5). O leitor só conforme o patch proposto.

## Rollback
| O que mudou | Reversão |
|---|---|
| Pacote/release (Fase 1) | `rm -rf $REL` (nada mais foi tocado) |
| Homologação (Fases 4–6) | `kill $(cat /tmp/homolog/api.pid); rm -rf /tmp/homolog /var/lib/replayagora-homolog $AG` |
| Migrações 0017–0019 + código (Fase 8) | `sudo systemctl stop replayagora-novo-stage.service` ⇒ `sudo rm -f /etc/systemd/system/replayagora-novo-stage.service.d/release.conf && sudo systemctl daemon-reload` ⇒ restaurar o banco: `cp $BKP/replay.db $DB` (ou `alembic downgrade 0016` com o código novo) ⇒ `sudo systemctl start replayagora-novo-stage.service` ⇒ `curl http://127.0.0.1:18082/api/health`. O código antigo (árvore suja) **nunca foi alterado**; `$BKP/repo-completo.tgz` é a cópia de segurança |
| `arena_sync` | `systemctl disable --now <timer>`; o agente volta ao cache/arquivos atuais; molduras e agendas permanecem |
| Leitor (se alterado) | restaurar `leitor.py.bak-AAAAMMDD` e reiniciar **na mesma janela**; apagar `trigger-intervals.json` (volta 5,0 s) |
| Moldura | nada a reverter: a V9 (e a V7 histórica) e a moldura-base nunca são alteradas; derivadas são camada separada; falha ⇒ agente usa a base sem reiniciar motores |
| Verificação pós-rollback | `alembic current` (= antes); `/api/health`; `diff` dos hashes da Fase 7; V9 ativa (SHA da auditoria) nas duas quadras |

## Atualização incremental da homologação (porta 18099) — Molduras e logos

Situação confirmada: a homologação isolada no cmtb-srv01 já roda em `127.0.0.1:18099`, com banco de homologação na migração **0019**. Este pacote **não adiciona migração** (0020 continua fora; a 0020 pertence a `feat/arena-gestor-patrocinadores`). A atualização troca **apenas o código** da API de homologação e preserva banco, armazenamento, agendas, usuários, molduras e testes já feitos.

`scripts/release/atualizar_homologacao.sh <pacote.tar.gz>` (simulação por padrão; `--aplicar` para executar):
1. confere o SHA-256 do pacote e que `$H/api.pid` é mesmo o `run_homologacao.py --port 18099` (recusa qualquer outro processo e a porta 18082);
2. faz backup consistente do banco de homologação (`sqlite3 .backup`) e das pastas `storage`/`vibe` em `$H/backups/pre-atualizacao-<data>`;
3. extrai a release em diretório **novo** (nunca sobrescreve) e confere que o `head` do Alembic do pacote = versão atual do banco; se houver migração pendente, **não para nada**;
4. para somente o PID da homologação e sobe a nova release com o **mesmo ambiente** do processo anterior (herdado de `/proc`, sem exibir segredos) e o mesmo Python;
5. checa `/api/health`; se falhar, religa automaticamente a release anterior.

Rollback manual: parar o PID de `$H/api.pid`, iniciar de novo com `run_homologacao.py` do diretório anotado em `$H/backups/pre-atualizacao-*/release-anterior.txt`; para desfazer dados, restaurar `$H/backups/.../replay.db` com a API parada. Produção, serviços systemd, Arduino, câmeras e Cloudflare não são tocados.

Novidades a validar nesta atualização (Portal DEV → **Molduras e logos**): menu único e 4 abas; importação com checklist de formato/dimensões/transparência; ajuste proporcional para 1080×1920 com original preservado (`GET /api/platform/frames/{id}/original`, somente `global_admin` com MFA); logos grandes reduzidas proporcionalmente (original preservado); prévia, centralização automática e opção de remover margens externas; os quatro espaços lado a lado fora da janela do vídeo; editor avançado em `#/molduras/:id`; rotas antigas `#/personalizacao*` funcionando.
