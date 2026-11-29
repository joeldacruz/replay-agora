# Duração do replay por quadra (10 / 15 / 20 / 30 s)

> Branch `feat/replay-duracao-por-quadra-20261129`, base `origin/feat/portal-vibe-troca-rapida-lab-20261128` (`ddd16af`); revisão da modelagem sobre `8f374a9`.
> **Nada foi implantado, reiniciado ou acionado.**

## 0. Correção da modelagem (revisão sobre o commit `8f374a9`)
A versão publicada gravava a duração em `court_settings.pre_s`. Isso foi **desfeito**: no stage a Q01 tem `pre_s=20/post_s=0` e a Q02 `pre_s=15/post_s=5`, enquanto os motores legados rodam em 15 s e 20 s — grandezas diferentes.

**Semântica real (inspeção de consumidores):**
* **Motor legado** (`replay.py`, referência `quadra01-20261122/replay.py`): `DURACAO` = soma dos segmentos do buffer **anteriores** ao acionamento (`mtime <= instante`) até atingir D s. Não existe parte posterior. Equivale a `pre = D`, `post = 0`.
* **`court_settings.pre_s/post_s`**: janela `[t0-pre, t0+post]` do **AgentService** (`config.py`, `assemble.py`, `clipper.py`, `legacy_bridge.py`), do snapshot/revisões (`remote_config.py`, que exige `buffer ≥ pre+post+2·segmento`), do Portal Dev (`portal_config.py`, `views-infra.js`) e da API de ingestão (`pre_seconds/post_seconds`, eventos por replay). Nenhum desses consumidores lê a duração do motor legado.

**Decisão:** `court_replay_durations` é o **único dono** da duração do motor legado. Esta funcionalidade **nunca lê nem grava** `pre_s`, `post_s` ou `row_version` de `court_settings` (apenas lê `server_id`, o vínculo feito no Portal Dev). O Portal Dev continua dono de `pre_s/post_s`; nenhum lado sobrescreve o outro (testes dedicados).

**Valor inicial (sem presumir sincronização):** sem linha, o estado é `unverified` e `seconds=null` (15 s é só "padrão do produto" informativo, não valor atual). O agente lê `--check` e informa `POST /remote/replay-duration/observed`; a central grava `observed_s/observed_at` e o estado `observed` (versão 0), **sem criar pedido nem confirmar**. Assim Q01=15 e Q02=20 aparecem como "Lida no servidor" e só mudam se um gestor pedir. Reenvio da leitura só quando o valor muda ou a cada 6 h. Se o motor divergir depois do que foi confirmado (alguém mexeu localmente), `drift=true` é exibido sem alterar o estado.

## 1. O que já existia (reutilizado)
* Autorização `ArenaGate("arena_admin")` (alterar) / `("arena_admin","arena_operator")` (consultar), `audit.record`, `rc.server_state`, vínculo `court_settings.server_id`.
* O ciclo de revisões (`/remote/pending|result`) **não** foi reutilizado: a ponte legada é deliberadamente "sem consumir `/pending` nem aplicar a v4".

## 2. Arquivos
| Item | Arquivo |
|---|---|
| Tabela `court_replay_durations` (`0014`) e ajuste aditivo (`0015`: `observed_s`, `observed_at`, `requested_s` anulável) | `migrations/versions/0014_…`, `0015_duracao_replay_desacoplada.py`, `app/models.py` |
| Regras (validação, versão/CAS, auditoria, estado, observação) | `services/api/app/replay_duration.py` |
| API da Gestão | `services/api/app/routers/arena_replay_duration.py` |
| Contrato do agente (`replay-duration`, `…/observed`, `…/{courtKey}/result`) | `services/api/app/routers/agent_remote.py` |
| Agente (aplicação, observação, parser `Q01/Q02`) | `services/local-agent/replay_agent/legacy_replay_duration.py` |
| UI em Gestão → Quadras | `apps/arena/gestao.js`, `sw.js` |
| Testes | `services/api/tests/test_replay_duration.py`, `test_migrations.py`, `services/local-agent/tests/test_legacy_replay_duration.py`, `test_replay_duration_e2e.py` |

## 3. Contratos
**Gestão (token `app=arena`, escopo `/api/arena/{arena_id}`)**
* `GET /replay-durations` → `{canEdit, courts:[…]}` (gestor e operador).
* `GET /courts/{id}/replay-duration` → estado de uma quadra.
* `PUT /courts/{id}/replay-duration` `{"seconds": 10|15|20|30, "expectedVersion"?: int}` (**somente `arena_admin`**). Corpo estrito: inteiro (não aceita `"20"`, `20.0`, `true`, nulo) e **campos extras proibidos**.
* Estado por quadra: `unverified | observed | pending | delivered | applied | failed`; `seconds` é `null` até haver leitura ou pedido; `observedS/observedAt/drift`; `appliedS/appliedAt` **somente** com confirmação; `waitingForAgent`, `agent` (online/offline…), `error` (sem credenciais), `linked`.
* Erros estruturados `{"detail":{"code","message"}}`: `invalid_duration` 422, `court_not_linked` 409, `court_inactive` 409, `version_conflict` 409, `court_not_found` 404; 401/403 padrão.
* Token de `global_admin` **não** opera `/api/arena` (fronteira dos apps, conforme `test_rbac_separation`): alteração global ficaria para uma rota `/api/platform` futura, não incluída.

**Agente (`/api/agent/v1/remote`, mesma autenticação/HMAC/nonce/epoch dos demais)**
* `GET /replay-duration` → `{serverId, arenaId, items:[{courtKey, version, seconds}]}` — só pedidos pendentes do PRÓPRIO servidor; reentregue até confirmação. **Sem comando, caminho ou argumento.**
* `POST /replay-duration/{courtKey}/result` `{version, requestedS, ok, observedS?, error?}`: `applied` só com `ok` e `observedS` (lido do motor) = pedido na versão corrente; versão antiga → 409 `stale_version` sem alterar nada; repetição → idempotente; estado final nunca regride.

## 4. Fluxo Portal → API → agente → motor
1. Gestor escolhe 10/15/20/30 → `PUT`; confirmação na tela.
2. API valida, cria/versiona o pedido (`pending`, compare-and-swap) em `court_replay_durations`, audita (`court.replay_duration.set`). **Não toca `court_settings`. Nada é "aplicado".**
3. Agente (conexão de saída; nenhuma porta aberta) faz `GET`, valida servidor/arena/quadra/valor contra lista fechada, e **localmente** monta `python3 replay_tempo_quadras.py --set NN SEG` (sem shell, argv fixo, só `01`/`02`, só 10/15/20/30), seguido de `--check` para **ler de volta**.
4. Agente envia `result` com `observedS`; a central marca `applied` e a tela mostra "Confirmado pelo servidor". O motor passa a usar o valor **no próximo acionamento**; replays antigos não mudam.
5. Falhas: `failed` com motivo sanitizado e botão "Tentar novamente" (nova versão). Agente offline: permanece `pending` com aviso; ao voltar, entrega/aplica/confirma. Resposta perdida: recibo local 0600 reenvia a confirmação **sem repetir `--set`**.

## 5. Premissas / pendências
1. **Parser `--check` (resolvido)**: reconhece o formato real e confirma cada motor **independentemente**:
   ```
   Q01: fonte íntegra | duração 15s | replay active
   Q02: fonte íntegra | duração 20s | replay active
   ```
   Exige exatamente uma linha por quadra (repetida ⇒ ambígua), fonte íntegra, duração em 10/15/20/30 e `replay active`; `FASE:` e as linhas de serviços são ignoradas — `replayagora-botoeira02.service: inactive` é esperado (as duas quadras compartilham o Arduino e `replayagora-botoeira01.service`). Falha numa quadra não impede confirmar a outra. Formatos anteriores (`Q01=15s`, `Quadra 02: 20 segundos`, JSON) continuam aceitos só quando não há linhas no formato real. Qualquer outra saída vira falha, nunca "aplicado".
2. **Chaves locais (confirmadas)**: `QUADRA_01` e `QUADRA_02`, servidor `replayagora-srv01`; o mapa do agente ficou restrito a essas duas (os apelidos `REPLAY_0n` foram removidos).
3. Quadras reais precisam de `court_settings.server_id` (já vinculadas, segundo o diagnóstico).
4. **Disparo periódico**: implementado como sincronizador exclusivo + timer systemd (não instalado); ver `docs/SINCRONIZADOR-DURACAO.md`.
5. **Migrações**: esta linhagem termina em `0013`; branches antigas têm outro `0014` (`mac_address`). Conferir `alembic heads` do stage (que tem alterações não publicadas) antes de aplicar `0014`→`0015`.
6. Nova duração em **MP4 real** não validada.

## 6. Homologação (somente após autorização; nada aplicado automaticamente)
1. Somente leitura no `replayagora-srv01`: `python3 /home/replayadmin/replay-tempo/replay_tempo_quadras.py --check` (saída real já incorporada ao parser; reconfirmar); `stat` do script (dono/permissões: o agente recusa escrita aberta); `systemctl cat replayagora-replay01/02`.
2. Stage: backup do SQLite, ensaio da migração em **cópia**, `alembic upgrade head` (roteiro de `docs/ATUALIZACAO-CMTB-SRV01-0012.md`), reinício **apenas** de `replayagora-novo-stage.service`.
3. Agente de teste (`sync_once` com `--check` real, `--set` **desativado** no primeiro ensaio via ferramenta simulada) e conferir estados na Gestão.
4. Com janela autorizada: alterar a Quadra 02 (20→30) pela Gestão, conferir `--check`, executar **um** acionamento autorizado e medir o MP4 (`ffprobe` ≈ 30 s). Repetir 20 s. A Quadra 01 deve permanecer em 15 s (`--check`).
5. Teste de agente offline (parar apenas o disparo do agente) e recuperação.

## 7. Migração e rollback
* **Ordem**: backup do SQLite do stage → ensaio em **cópia** (`alembic upgrade head`; conferir contagens; `downgrade 0013`) → só então janela autorizada. Nenhuma linha existente é reescrita: `0014` cria a tabela, `0015` adiciona 2 colunas e relaxa `requested_s`. **Nada foi aplicado no stage.**
* **Reconciliação das durações atuais (Q01=15, Q02=20)**: não há carga inicial nem escrita no motor. Após subir a central e rodar o agente em modo leitura, a Gestão passa a mostrar "Lida no servidor" 15/20. Nenhum `--set` ocorre até um gestor pedir.
* **Motor local**: `--rollback` da ferramenta ou `--set 02 20` / `--set 01 15`; vale no próximo acionamento.
* **Central**: reverter o valor pela Gestão; `alembic downgrade 0014` (descarta só linhas de leitura do motor, sem pedido) ou `downgrade 0013` (remove a tabela; `court_settings` intacto); backup só se houver corrupção.
* **UI**: reverter `apps/arena/gestao.js`/`sw.js`; a API é independente.
