# Sincronizador automático de duração (Fase 4)

> Branch `feat/replay-duracao-por-quadra-20261129` (base `0eb7afc`). **Nada foi instalado, habilitado ou iniciado.** Complementa `docs/DURACAO-REPLAY-POR-QUADRA.md`.

## 1. Arquitetura
```
timer (30 s após o fim do ciclo anterior)
  └─ replayagora-duration-sync.service (oneshot, usuário próprio)
       └─ python -m replay_agent.duration_sync --config /etc/replayagora/duration-sync.json [--dry-run]
            ├─ trava flock não bloqueante  → 2ª execução sai sem fazer nada (exit 0)
            ├─ CentralClient (Bearer + HMAC + nonce + epoch)  ── HTTPS de saída, nenhuma porta aberta
            │    GET  /remote/replay-duration            (pedidos pendentes DESTE servidor; marca entrega + prova de vida)
            │    POST /remote/replay-duration/observed   (leitura do motor, sem pedido)
            │    POST /remote/replay-duration/{key}/result (confirmação: só com valor lido do motor)
            └─ sync_once → ReplayTempoTool → `python3 replay_tempo_quadras.py --set NN SEG` / `--check` (argv fixo, sem shell)
```
* **Exclusivo**: não importa `service`, `engine`, `render`, `relay`, `devices`, captura nem serial (teste de subprocesso garante). Não toca câmeras, Arduino, botoeiras, buffers, FFmpeg ou vídeos.
* **Identidade fixada na instalação**: `serverId` e `arenaId` vêm do arquivo de configuração (não da central). Resposta de outro servidor/arena ⇒ exit 65, sem `--set`, sem relatório. Recibos locais carregam `_identity`; recibo de outra instalação é recusado.
* **Ordem do ciclo**: consulta a central → valida identidade → reenvia relatórios pendentes → aplica pedidos novos (só quadras do mapa local, valor 10/15/20/30, versão ≥ recibo) → informa leituras do motor. `--set` só ocorre se o motor ainda não estiver no valor; sempre relê com `--check` e só então confirma.
* **Prova de vida própria** (`local_servers.duration_sync_at`, migração aditiva `0016`): a Gestão não depende do heartbeat do AgentService (que não roda). `sync`: `online` (≤150 s) | `offline` | `never`; `waitingForAgent` usa isso.
* **`--dry-run`**: GET com `?dryRun=true` (a central não marca entrega nem prova de vida), lê `--check` e **só descreve** (`would_set`, `already_equal_would_confirm`, `engineRead`, `writes:0`). Não faz `--set`, POST, recibo nem altera a central.
* **Códigos de saída**: 0 ok / central indisponível / já em execução; 65 identidade; 70 erro; 77 credencial recusada (401/403/409); 78 configuração (https, caminhos absolutos, `stateDir` 0700, credenciais 0600, mapa `01`/`02` sem repetição).
* **Logs** (JSON no journal): credenciais conhecidas, `Bearer …`, `rag_…` e `proto://usuário:senha@` são mascarados; sem traceback.
* **Falhas de rede**: nunca tocam os motores (nem `--check`); o próximo ciclo recupera. Resposta perdida/queda entre aplicar e confirmar: o recibo local reenvia a confirmação **sem repetir `--set`**.

## 2. Arquivos
Criados: `services/local-agent/replay_agent/duration_sync.py`, `deploy/systemd/replayagora-duration-sync.{service,timer}`, `deploy/duration-sync.example.json`, `deploy/sudoers/replayagora-duration-sync.example`, `services/api/migrations/versions/0016_duration_sync_heartbeat.py`, `services/local-agent/tests/test_duration_sync_cli.py`, este documento.
Alterados: `legacy_replay_duration.py` (ordem do ciclo, identidade nos recibos, `plan_once`, prefixo `sudo` opcional), `agent_remote.py` (`dryRun`, prova de vida), `replay_duration.py` (`sync`), `models.py` (`duration_sync_at`), `apps/arena/gestao.js` (texto), testes de duração.

## 3. Timer proposto (`deploy/systemd/`)
`OnBootSec=60`, `OnUnitInactiveSec=30`, `AccuracySec=5`; serviço `Type=oneshot`, `TimeoutStartSec=45`, `Nice=10`, `CPUQuota=20%`, `MemoryMax=128M`. Sem `Requires/Conflicts/After` de outros serviços da arena. `systemd-analyze verify` aprovou a sintaxe (único aviso: o venv de `/opt/replayagora` não existe neste ambiente).

## 4. Segurança e permissões
* **Usuário dedicado** `replayagora-duration` (sem shell, sem sudo irrestrito, fora de `dialout`/`replayadmin`). Unidade: `NoNewPrivileges`, `CapabilityBoundingSet=` vazio, `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateDevices` (sem serial/Arduino), `PrivateTmp`, `RestrictAddressFamilies`, `SystemCallFilter=@system-service`, `MemoryDenyWriteExecute`. Escrita só em `StateDirectory` (0700) e nos caminhos que a ferramenta grava (**a confirmar**).
* **A ferramenta está em `/home/replayadmin/replay-tempo/`**: com `ProtectHome` e home típica 0750, o usuário dedicado não a alcança, e um script gravável por `replayadmin` executado por outro usuário (ou por root via sudo) é caminho de escalada. **Requisito antes de ativar**: instalar uma cópia root-owned, 0755, em `/opt/replayagora/bin/replay_tempo_quadras.py` (sha256 registrado) — ação humana sob autorização. O código recusa ferramenta gravável por grupo/outros e, com `sudo`, não-root.
* **Variante A (preferida, sem sudo)**: só funciona se `--set` gravar em caminhos que `replayagora-duration` possa escrever (grupo + `ReadWritePaths`). Requer inspecionar (somente leitura) onde o script escreve.
* **Variante B (se exigir root)**: `deploy/sudoers/…example` autoriza **somente** os 9 comandos exatos (`--check` e `--set 0N SS`, 8 combinações), sem curingas; exige drop-in com `NoNewPrivileges=false` (sudo não funciona com `true`) — troca consciente de endurecimento. Validar com `visudo -c`.
* Credenciais do agente: arquivo 0600 próprio (`duration-credentials.json`), do mesmo agente/arena; token em log nunca.

## 4.1 Testes (ferramenta simulada, banco descartável)
`test_duration_sync_cli.py` (26 casos): reconciliação inicial Q01=15/Q02=20 **sem escrita**; pedido só da quadra autorizada; aplicação confirmada por leitura do motor; execução duplicada e concorrente (trava); central indisponível/5xx e recuperação; credencial inválida (77, sem vazar token, sem tocar o motor); versão antiga (409 descartado, pedido novo vence); ferramenta indisponível; motor inativo (falha só da quadra afetada); reinício entre aplicar e confirmar (sem 2º `--set`); `pre_s/post_s/row_version/server_id` intactos; identidade fixada (servidor/arena, recibo de outra instalação); quadra fora do mapa local; `--dry-run` somente leitura; prova de vida; isolamento de imports; configurações inválidas (78) e permissões abertas; sudo exige root; logs sem credenciais. Suíte completa: ver relatório da entrega.

## 5. Plano de instalação controlada (NÃO executar sem autorização)
1. **Pré-requisitos (somente leitura)**: `--check` real; onde `--set` grava (`grep`/`strace -f -e trace=openat,rename` em ensaio sem `--set` não serve — ler o script); dono/permissões do script; `alembic heads` do stage.
2. Backup do SQLite do stage + ensaio das migrações `0014→0016` em **cópia**; só então aplicar na janela autorizada; reiniciar **apenas** `replayagora-novo-stage.service`.
3. Criar usuário `replayagora-duration`; instalar cópia root-owned da ferramenta; criar `/etc/replayagora/duration-sync.json` (IDs reais) e `duration-credentials.json` 0600 (credencial do agente existente).
4. Instalar as duas unidades **sem habilitar**. `systemctl daemon-reload` (não reinicia motores).
5. `python -m replay_agent.duration_sync --config … --dry-run` manual (sem timer): conferir `engineRead` Q01=15/Q02=20 e `writes:0`.
6. Uma execução real manual (sem pedidos): deve apenas reconciliar ("Lida no servidor"); conferir que `--check` segue 15/20 e `argv` sem `--set`.
7. `systemctl enable --now …timer`; acompanhar `journalctl -u replayagora-duration-sync`. Primeiro pedido real: Q02 20→20 (idempotente) ou valor combinado, **uma quadra por vez**, com acionamento autorizado e `ffprobe` do MP4.

## 6. Rollback
* `systemctl disable --now replayagora-duration-sync.timer` (um ciclo em curso termina sozinho); remover as unidades e `daemon-reload`; nenhum motor, buffer, botoeira ou AgentService é tocado.
* Valor no motor: `--rollback` da ferramenta ou `--set 01 15` / `--set 02 20` (vale no próximo acionamento).
* Central: reverter o valor pela Gestão; `alembic downgrade 0015` (remove só `duration_sync_at`), `0014` ou `0013`.
* Recibos locais (`/var/lib/replayagora-duration`) podem ser apagados com o timer parado: a próxima execução reconcilia de novo.

## 7. Pendências antes da ativação
1. Cópia root-owned da ferramenta e decisão Variante A × B (caminhos de escrita do `--set`, necessidade de root).
2. IDs reais de servidor/arena e credencial do agente (arquivo dedicado).
3. Migrações `0014`–`0016` no stage (conferir `alembic heads`; stage tem alterações não publicadas).
4. `--check` real confirmando o formato em produção após a instalação da cópia.
5. Primeira duração comprovada em MP4 real (acionamento autorizado).
