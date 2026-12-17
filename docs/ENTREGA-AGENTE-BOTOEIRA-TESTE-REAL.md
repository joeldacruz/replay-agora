# Entrega — consumidor do agente, intervalo das botoeiras, vídeo de teste real (branch `feat/sponsor-management`)

Status: **aprovado para continuidade do desenvolvimento; NÃO autorizado para implantação.** Nada aqui foi implantado, migrado em produção,
reiniciado, commitado, enviado (push) ou aberto como PR. Tudo está no working tree da branch, para aprovação do diff.
Preservação do ambiente atual: ver `PRESERVACAO-AMBIENTE-ATUAL.md`. Auditoria dos servidores (sem acesso daqui): `scripts/auditoria/auditar.sh`.

## 1. Consumidor das molduras derivadas (agente) — `replay_agent/sponsor_frame_sync.py` + CLI `arena_sync.py`
| Requisito | Como é atendido | Prova (teste) |
|---|---|---|
| Validação SHA-256 | todo PNG (base e variante) é conferido por tamanho, SHA-256 e dimensões 1080×1920 antes de entrar no cache; manifesto validado estritamente (arena, quadra, fuso, janela, layout) | `test_download_with_wrong_sha…`, `test_invalid_manifest_is_refused…` (7 variantes) |
| Compatibilidade com versões anteriores | campo `ads` é opcional; manifesto antigo sem `ads` funciona; `ads` malformado degrada à moldura-base | `test_old_manifest_without_ads…` |
| Cache local / sem internet | `frames/<sha>.png` (0600) + snapshot do último manifesto válido por quadra; `current_frame()` é 100 % offline | `test_offline_uses_cached_snapshot…` |
| Expiração automática | `select()` usa a data local (America/Sao_Paulo); variante vencida ou manifesto de publicidade vencido ⇒ moldura-base, sem a central | `test_expiry_without_internet_returns_to_base_frame` |
| Retorno à moldura-base | também quando a variante do cache está corrompida/ausente; sem base válida ⇒ `None` (o motor segue o comportamento legado) | `test_corrupted_cached_variant_falls_back_to_base…` |
| Janela do vídeo preservada | `window`/`layout` vêm da moldura-base; teste ponta a ponta com FFmpeg real (`build_final`) | `test_end_to_end_build_final_uses_derived_frame_keeping_video_window_and_duration` |
| Independência por quadra | cache, trava, snapshot e recibo por `QUADRA_0x`; falha de uma não afeta a outra | `test_quadras_are_independent`, `test_full_cycle_one_court_failing…` |
| Recibo real | `ok:true` só se o arquivo efetivamente em uso tem o SHA do alvo; falha informa revisão/versionId/SHA do alvo + o que segue em uso; reenvio por `syncRequestedAt`; recibo pendente é reenviado | `test_receipt_*`, `test_sync_requested_resends…` |
| Rollback seguro | download/validação falhou ⇒ snapshot anterior permanece (`.prev` guardado) | `test_download_with_wrong_sha…` |
| Sem reiniciar motores | o motor só chama `current_frame()` quando gera cada MP4; o CLI nunca importa AgentService, captura, serial nem toca serviços | `test_arena_sync_cli.py` (12) |

`arena_sync.py` (um ciclo por execução, para timer systemd; `flock`; `--dry-run`; `--only frames|trigger-interval|test-clip`; códigos 0/65/70/77/78;
logs sem segredos). Reaproveita `CentralClient` (Bearer+HMAC+epoch) e `CredentialStore`. **Observação de linhagem:** o `duration_sync.py` vive na linhagem
do agente (`feat/replay-duracao-por-quadra-20261129`) e não existe nesta branch; por isso `arena_sync.py` replica o *padrão* dele (config estrita,
lock, saídas) sem importá-lo. A unificação dos dois CLIs fica para depois da comparação das linhagens.

`legacy_engine_mp4.py` é **cópia de referência** da linhagem do agente (sha256 prefixo `61119b50b7a6d488`); a versão realmente instalada no servidor
**não pôde ser confirmada** (sem acesso) — `auditar.sh arena` imprime o SHA-256 do arquivo instalado para comparação. Se divergir, o teste
`test_legacy_engine_mp4.py` deve ser reexecutado contra a versão instalada antes de qualquer uso.

## 2. Intervalo mínimo entre acionamentos — por quadra
* **Portal**: Botoeiras e Controladores → “Intervalo entre acionamentos da botoeira” (inteiro 0–30; 0 desativa; valor inicial recomendado Arena Vibe Beach = 5 s,
  mostrado como sugestão — o estado real só aparece após leitura da arena, nunca é presumido). Confirmação antes de salvar; concorrência otimista (`expectedVersion`).
* **Estados**: não verificado · lido na arena · aguardando · enviado · **aplicado (somente com valor lido de volta == pedido)** · falha; deriva sinalizada.
* **Central**: tabela própria `court_trigger_intervals` (migração 0019, aditiva). Não toca duração do replay (`court_replay_durations`, `court_settings`).
* **Agente**: `trigger_interval_sync.py` grava `trigger-intervals.json` de forma atômica (flock, `os.replace`, fsync), lê de volta e só então envia `ok`.
* **Leitor** (`botoeira_lockout.py`, **referência**): relógio monotônico, bloqueio independente por quadra, descartes **não** reiniciam a contagem, 0 = desativado,
  recarga a quente do arquivo, arquivo ausente/corrompido/valor inválido ⇒ mantém o último válido (ou 5 s), nunca zera por erro, quadra desconhecida nunca é bloqueada.
  Testes: 18 (agente) + 18 (central).

### Patch PROPOSTO para o leitor compartilhado (NÃO aplicado; `leitor.py` do servidor não foi visto nem alterado)
Integração mínima, no ponto em que o leitor decide disparar o replay de uma botoeira (`REPLAY_01` → `QUADRA_01`, `REPLAY_02` → `QUADRA_02`):
```python
# no topo do leitor.py (copiar botoeira_lockout.py para /srv/replayagora/botoeira/ e importar localmente)
from botoeira_lockout import Lockout
LOCK = Lockout("/srv/replayagora/botoeira/trigger-intervals.json")       # padrão 5 s se o arquivo não existir

# onde hoje chama o disparo da quadra:
COURT = {"REPLAY_01": "QUADRA_01", "REPLAY_02": "QUADRA_02"}
if not LOCK.allow(COURT[evento]):
    log("acionamento descartado (intervalo mínimo)", evento)          # só registra; não dispara; NÃO reinicia a contagem
    continue
```
Se o `leitor.py` do servidor já tem bloqueio de 5 s próprio (informado), **manter o dele** até a janela de troca; o arquivo `trigger-intervals.json` só passa a valer
depois que o leitor passar a ler o arquivo. **Antes de aplicar**: executar `auditar.sh arena`, comparar o trecho de bloqueio existente e preservar quaisquer ajustes feitos no servidor.

### Plano de atualização SEM reinicialização durante jogos
1. Auditoria somente leitura (acima). 2. Em horário **sem jogo**, copiar `botoeira_lockout.py` e salvar backup `leitor.py.bak-AAAAMMDD` (cópia, não mover). 3. Criar
`trigger-intervals.json` com os valores **atuais** (5/5), modo 0644, dono do usuário do leitor. 4. A troca do `leitor.py` exige novo processo do leitor — essa é a **única**
reinicialização, e só ocorre numa janela combinada (fora de jogos); o hot-reload do arquivo evita novas reinicializações depois. 5. Verificar: acionar cada botoeira duas vezes em
menos de 5 s ⇒ 1 replay; depois do intervalo ⇒ novo replay. **Rollback**: restaurar `leitor.py.bak-*` e reiniciar o leitor na mesma janela; apagar `trigger-intervals.json` (o padrão 5 s volta).

## 3. Vídeo de teste privado com captura real
Fluxo: Portal DEV cria tarefa `ad_test_clip` → agente (`arena_sync --only test-clip`) copia **segmentos completos** do buffer (ignora o que ainda está sendo escrito, vazios e
links), escolhe o recorte mais próximo da duração configurada (22 s = pré 20 + pós 2, `court_settings`), e gera o MP4 com **`legacy_engine_mp4.build_final`** (orientação + moldura
derivada + patrocinadores no **mesmo encode**) numa pasta privada 0700 que é apagada ao final → envia ao central (validado: SHA-256, 1080×1920 H.264, ≤ 80 MB) → Portal reproduz e baixa com
autenticação; **expira em 24 h** (404 depois, mesmo antes da limpeza). Não cria `ReplayEvent`/`Video`, não entra em fila/galeria e não escreve no buffer (testes comparam SHA-256 e mtime do buffer).
Só `global_admin`; auditado (pedido, envio, download). A moldura do teste vem da central para **esta tarefa** (SHA-256 validado), então a prévia mostra o que será publicado mesmo antes da sincronização.
Compatibilidade: `GET /remote/tasks/next` **não** entrega `ad_test_clip` a agentes antigos (sem `?kinds=`); um pedido ativo por servidor; pedidos vencem em 10 min.
Pendência de homologação: o **formato real dos segmentos do buffer** (nome/extensão/duração) vem de `buffer.py` no servidor e é configurável (`glob`, `segmentSeconds`); precisa ser conferido com a auditoria. Sem câmeras não há homologação real.

## 4. Pendências técnicas resolvidas
* `arena_open_hours`: migração **0018** idempotente (cria se ausente; se existir, adiciona só colunas faltantes; downgrade não remove dados). Testes com tabela legada criada à mão.
* `vibe_schedule`: 28 testes (regras, concorrência, symlink/permissões, bulk atômico, manifesto, isolamento).
* Falha preexistente da suíte de segurança: a rota `…/replay-window-revisions` contém “play” (de “re*play*”); a exceção agora é uma lista explícita de **uma** rota que só declara respostas JSON — rota nova com video/play/download continua falhando. Nada foi enfraquecido.
* 7 testes de upload: causa raiz era `PYTEST_CURRENT_TEST` com ~400 KB (ids parametrizados embutindo bytes) → `E2BIG` no `ffprobe`; corrigido com `ids=` explícitos. Sem ajustes manuais no ambiente.

## 5. Resultados dos testes (executados nesta sessão)
| Suíte | Resultado |
|---|---|
| API completa (`services/api`, inclui guarda estática anti-SQLi, RBAC, IDOR, upload, migrações, personalização, intervalo, teste real) | **611 passed**, 0 failed |
| Agente local completo (`services/local-agent`) | **276 passed** (inclui consumidor de molduras 21, CLI 12, vídeo real 14, bloqueio/aplicador 18, motor legado 21) |
| Migrações em banco limpo (`alembic upgrade head` até 0019) | ok (usado no ambiente de demonstração) |
| Interface (Playwright, desktop 1280 e celular 390×844) | 21 capturas reais; sem erros de console; sem rolagem horizontal; download do MP4 real = 5,9 MB, 1080×1920, 22,02 s |
| `bash -n scripts/auditoria/auditar.sh` e verificação de comandos de escrita | ok |
| `git diff --check` | limpo |

Ambiente de demonstração isolado (porta 8792, banco/armazenamento temporários, dados fictícios; **o agente real foi executado contra ele**: 2 quadras sincronizadas com recibo, intervalo aplicado e
confirmado, vídeo real com 11 segmentos do buffer simulado). Capturas em `docs/capturas/fase-agente-botoeira/` (d01–d16 desktop, m01–m05 celular).

## 6. Implantação (somente após autorização expressa) e rollback
1. Auditoria (`auditar.sh`) nos dois servidores e comparação de linhagens. 2. **Backup** do banco central e de `var/vibe-schedule`. 3. `alembic upgrade head` (0017 → 0019, aditivas) em janela combinada;
rollback: `alembic downgrade 0016` (testado: remove `ad_*`, `frame_ad_slots` e `court_trigger_intervals`; `arena_open_hours` permanece de propósito — o downgrade da 0018 não apaga dados) ou restaurar o backup. 4. Publicar API e Portal (sem tocar agentes: o manifesto novo é
aditivo). 5. No servidor da arena: instalar `replay_agent` novo **sem** reiniciar motores/leitor; ativar `arena_sync` por timer (`--dry-run` primeiro). 6. Leitor: ver plano da seção 2.
Rollback geral: desativar o timer do `arena_sync` (o agente volta ao cache/arquivos atuais), reverter API/Portal à versão anterior; molduras/agendas continuam intactas.

## 7. Riscos e pendências
* Sem acesso aos servidores: commit implantado, `leitor.py`, `replay.py`/`buffer.py` e versão instalada de `legacy_engine_mp4.py` **não verificados** — executar a auditoria.
* Duas linhagens divergentes (central × agente) **não mescladas**; o merge deve ser feito só depois da auditoria e de revisão de diferenças.
* Câmeras indisponíveis: sem homologação com captura real em produção; o teste real aqui usa buffer **simulado**.
* O bloqueio do leitor é **referência**; só vale na arena depois da troca do `leitor.py` (janela sem jogo).
* Redação de segredos em mensagens de erro do agente cobre URLs com credenciais/Bearer/`rag_*`; formatos arbitrários `chave=valor` não são mascarados pelo `remote_config.redact` da central.
* `test_sql_injection.py` (guarda estática) continua **não commitado** na branch própria `test/sql-injection-guard-20261213`; aqui existe uma cópia no working tree.
