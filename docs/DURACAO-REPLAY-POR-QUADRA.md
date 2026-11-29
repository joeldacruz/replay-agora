# Duração do replay por quadra (10 / 15 / 20 / 30 s)

> Branch `feat/replay-duracao-por-quadra-20261129`, base `origin/feat/portal-vibe-troca-rapida-lab-20261128` (`ddd16af`).
> **Nada foi implantado, reiniciado ou acionado.** Sem commit/publicação até autorização.

## 1. O que já existia (reutilizado, não duplicado)
* `court_settings.pre_s` (padrão 15 s) já é o "tempo anterior ao acionamento" no snapshot de configuração remota (`replay.preS`). **É a fonte única do valor**: a Gestão grava aqui, então o snapshot do Portal Dev continua coerente.
* Ciclo "desejado → agente confirma → aplicado" já existe para revisões (`/remote/pending|result`). **Não foi reutilizado** porque a ponte da Quadra 02 é deliberadamente "sem consumir `/pending` nem aplicar a v4" (`MP4-UNICO-QUADRA02.md`); aplicar uma revisão inteira só para mudar 1 número arrastaria câmera/controladores. Seguiu-se o padrão das pontes legadas (`/remote/rotation`, `/remote/frames`): rota própria, estreita, autenticada como agente.
* Autorização `ArenaGate("arena_admin")` (alterar) e `("arena_admin","arena_operator")` (consultar); auditoria `audit.record`; `rc.server_state` para online/offline.

## 2. Novo
| Item | Arquivo |
|---|---|
| Tabela `court_replay_durations` (versão, pedido, estado, confirmação) — migração aditiva `0014` | `services/api/migrations/versions/0014_duracao_replay_quadra.py`, `app/models.py` |
| Regras (validação, versão, CAS, auditoria, estado exibido) | `services/api/app/replay_duration.py` |
| API da Gestão | `services/api/app/routers/arena_replay_duration.py` (+ registro em `main.py`) |
| Contrato do agente | `services/api/app/routers/agent_remote.py` |
| Módulo do agente | `services/local-agent/replay_agent/legacy_replay_duration.py` |
| UI na página **Gestão → Quadras** (layout preservado) | `apps/arena/gestao.js`, `apps/arena/sw.js` (cache v8) |
| Testes | `services/api/tests/test_replay_duration.py` (11), `services/local-agent/tests/test_legacy_replay_duration.py` (19), `test_replay_duration_e2e.py` (3) |

## 3. Contratos
**Gestão (token `app=arena`, escopo `/api/arena/{arena_id}`)**
* `GET /replay-durations` → `{canEdit, courts:[…]}` (gestor e operador).
* `GET /courts/{id}/replay-duration` → estado de uma quadra.
* `PUT /courts/{id}/replay-duration` `{"seconds": 10|15|20|30, "expectedVersion"?: int}` (**somente `arena_admin`**). Corpo estrito: inteiro (não aceita `"20"`, `20.0`, `true`, nulo) e **campos extras proibidos**.
* Estado por quadra: `default | pending | delivered | applied | failed`; `appliedS/appliedAt` **somente** com confirmação; `waitingForAgent`, `agent` (online/offline…), `error` (sem credenciais), `linked`.
* Erros estruturados `{"detail":{"code","message"}}`: `invalid_duration` 422, `court_not_linked` 409, `court_inactive` 409, `version_conflict` 409, `court_not_found` 404; 401/403 padrão.
* Token de `global_admin` **não** opera `/api/arena` (fronteira dos apps, conforme `test_rbac_separation`): alteração global ficaria para uma rota `/api/platform` futura, não incluída.

**Agente (`/api/agent/v1/remote`, mesma autenticação/HMAC/nonce/epoch dos demais)**
* `GET /replay-duration` → `{serverId, arenaId, items:[{courtKey, version, seconds}]}` — só pedidos pendentes do PRÓPRIO servidor; reentregue até confirmação. **Sem comando, caminho ou argumento.**
* `POST /replay-duration/{courtKey}/result` `{version, requestedS, ok, observedS?, error?}`: `applied` só com `ok` e `observedS` (lido do motor) = pedido na versão corrente; versão antiga → 409 `stale_version` sem alterar nada; repetição → idempotente; estado final nunca regride.

## 4. Fluxo Portal → API → agente → motor
1. Gestor escolhe 10/15/20/30 → `PUT`; confirmação na tela.
2. API valida, grava `pre_s`, cria/versiona o pedido (`pending`), audita (`court.replay_duration.set`). **Nada é "aplicado".**
3. Agente (conexão de saída; nenhuma porta aberta) faz `GET`, valida servidor/arena/quadra/valor contra lista fechada, e **localmente** monta `python3 replay_tempo_quadras.py --set NN SEG` (sem shell, argv fixo, só `01`/`02`, só 10/15/20/30), seguido de `--check` para **ler de volta**.
4. Agente envia `result` com `observedS`; a central marca `applied` e a tela mostra "Confirmado pelo servidor". O motor passa a usar o valor **no próximo acionamento**; replays antigos não mudam.
5. Falhas: `failed` com motivo sanitizado e botão "Tentar novamente" (nova versão). Agente offline: permanece `pending` com aviso; ao voltar, entrega/aplica/confirma. Resposta perdida: recibo local 0600 reenvia a confirmação **sem repetir `--set`**.

## 5. Premissas NÃO verificadas (pendentes de homologação)
1. **Formato da saída de `--check`** (`replay_tempo_quadras.py` não está no repositório). `parse_check` aceita JSON ou linhas "Quadra 0N: SS segundos" e **recusa qualquer ambiguidade** (vira falha, nunca "aplicado"). Capturar a saída real e ajustar o parser.
2. **Chave local das quadras na central** (`courts.local_court_key`): mapeadas `QUADRA_01/02` e `REPLAY_01/02`. Confirmar o valor real cadastrado; o mapa é injetável.
3. Quadras reais precisam de `court_settings.server_id` (vínculo feito no Portal Dev); sem isso a Gestão responde `court_not_linked`.
4. O agente roda hoje? `AgentService` não deve ser iniciado; o módulo é biblioteca (`sync_once`). Falta o **disparo periódico** (timer/serviço dedicado) — não criado.
5. Migração `0014`: branches antigas têm outro `0014` (`mac_address`); linhagem usada aqui termina em `0013`. Confirmar `alembic heads` do stage.
6. Comprovação da nova duração em **MP4 real** (20 s ≈ 20 s de vídeo): não realizada.

## 6. Homologação (somente após autorização; nada aplicado automaticamente)
1. Somente leitura no `replayagora-srv01`: `python3 /home/replayadmin/replay-tempo/replay_tempo_quadras.py --check` e anexar a saída; `stat` do script (dono/permissões: o agente recusa escrita aberta); `systemctl cat replayagora-replay01/02`.
2. Stage: backup do SQLite, ensaio da migração em **cópia**, `alembic upgrade head` (roteiro de `docs/ATUALIZACAO-CMTB-SRV01-0012.md`), reinício **apenas** de `replayagora-novo-stage.service`.
3. Agente de teste (`sync_once` com `--check` real, `--set` **desativado** no primeiro ensaio via ferramenta simulada) e conferir estados na Gestão.
4. Com janela autorizada: alterar a Quadra 02 (20→30) pela Gestão, conferir `--check`, executar **um** acionamento autorizado e medir o MP4 (`ffprobe` ≈ 30 s). Repetir 20 s. A Quadra 01 deve permanecer em 15 s (`--check`).
5. Teste de agente offline (parar apenas o disparo do agente) e recuperação.

## 7. Rollback
* **Aplicação local**: `python3 …/replay_tempo_quadras.py --rollback` (já existente) ou `--set 02 20` / `--set 01 15`; vale no próximo acionamento. Nenhum MP4/serviço é tocado.
* **Central**: reverter o valor pela própria Gestão (novo pedido) ou, se preciso, `alembic downgrade 0013` (remove só `court_replay_durations`; `pre_s` permanece) e voltar o commit anterior; restaurar backup do SQLite só se houver corrupção.
* **UI**: reverter `apps/arena/gestao.js`/`sw.js` (o app continua funcional sem a seção; a API é independente).
