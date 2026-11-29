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
            └─ sync_once → PrivilegedHelperTool → `sudo -n python3 -I -S …/replayagora_duration_helper.py --check | --set NN SS` (ver §4B; `ReplayTempoTool` legado só para testes/desenvolvimento)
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
Fase 4: `replay_agent/duration_sync.py`, `deploy/systemd/replayagora-duration-sync.{service,timer}`, `deploy/duration-sync.example.json`, `deploy/sudoers/…example`, migração `0016`, `tests/test_duration_sync_cli.py`, este documento.
Fase 4B (novos): `deploy/libexec/replayagora_duration_helper.py` (auxiliar privilegiado), `deploy/duration-helper.example.json` (política), `deploy/tmpfiles/replayagora-duration-helper.conf`, `tests/helper_env.py`, `tests/test_privileged_duration_helper.py`.
Fase 4B (alterados): `replay_agent/legacy_replay_duration.py` (`PrivilegedHelperTool`, saída estrita do auxiliar), `replay_agent/duration_sync.py` (`tool.kind`, regex com `\Z`), `deploy/systemd/replayagora-duration-sync.service`, `deploy/sudoers/…example` (agora só o auxiliar), `deploy/duration-sync.example.json` (`kind: helper`), `tests/test_duration_sync_cli.py` (+10 casos), este documento.

## 3. Timer proposto (`deploy/systemd/`)
`OnBootSec=60`, `OnUnitInactiveSec=30`, `AccuracySec=5`; serviço `Type=oneshot`, `TimeoutStartSec=45`, `Nice=10`, `CPUQuota=20%`, `MemoryMax=128M`. Sem `Requires/Conflicts/After` de outros serviços da arena. `systemd-analyze verify` aprovou a sintaxe (único aviso: o venv de `/opt/replayagora` não existe neste ambiente).

## 4. Segurança e permissões (revisado na Fase 4B)
Fatos confirmados no `replayagora-srv01`: a ferramenta legada (`replay_tempo_quadras.py`, SHA-256 `d5460753…c651`) exige **root** para `--check` e `--set`; `set_duration` só altera o JSON da quadra com gravação atômica; os diretórios `/srv/replayagora/quadra0{1,2}/app` são de `replayadmin`, modo 0700 — **portanto modificáveis por `replayadmin`**. Copiar o script para `/opt` NÃO resolve: um root que escreve em diretório de outro usuário fica sujeito a troca de arquivo/diretório por link simbólico durante a operação (TOCTOU).

### 4B. Arquitetura final
```
sync (usuário replayagora-duration, SEM privilégios, rede)  ──sudo -n, 9 comandos exatos──►  auxiliar (root, só no início)
   ReplayTempoTool  →  PrivilegedHelperTool                  python3 -I -S /opt/replayagora/libexec/replayagora_duration_helper.py
                                                               1 valida argumentos (antes de abrir qualquer arquivo)
                                                               2 root lê e valida o que é de CONFIANÇA: o próprio auxiliar,
                                                                 /etc/replayagora/duration-helper.json (política) e o manifesto
                                                               3 trava flock em /run/replayagora-duration-helper (root:root 0700)
                                                               4 ABDICA de root (setgroups([]), setresgid/uid → replayadmin, no_new_privs)
                                                               5 opera nos dados SEM poder de root, por descritor de diretório,
                                                                 O_NOFOLLOW, 1 link, dono/permissões, gravação atômica + releitura
```
* **Superfície mínima**: o auxiliar só entende `--check` e `--set {01|02} {10|15|20|30}` (regex ASCII com `\Z`). `--activate`, `--prepare`, `--rollback`, `--policy`, comandos, caminhos, shell e reinício de serviços **não existem**; tudo isso cai em erro de uso (64) antes de qualquer acesso a arquivo. Único subprocesso: `systemctl is-active <unidade da política>` (somente leitura).
* **Imutável para o sincronizador**: arquivo único, só biblioteca padrão (teste de AST), `python -I -S` (sem `PYTHONPATH`, site nem diretório corrente). Instalado em `/opt/replayagora/libexec/` com dono root e sem escrita para grupo/outros, **junto com todos os diretórios acima**; o auxiliar recusa rodar se ele mesmo ou a cadeia de diretórios não for confiável.
* **Política e manifesto** (root, sem escrita g/o, sem symlink, 1 link físico, cadeia de diretórios confiável): a política (`deploy/duration-helper.example.json`) fixa o usuário dono dos dados, o diretório, o **nome do JSON** e o **caminho da chave** de cada quadra (não vêm do sincronizador), a unidade do motor e requisitos do manifesto `/var/backups/replayagora-duration-per-court/manifest.json` (campos exigidos). Os valores `<CONFIRMAR…>` do exemplo são inválidos de propósito: sem preenchê-los, o auxiliar recusa tudo (falha segura).
* **Por que a abdicação de root resolve o risco de `replayadmin` controlar os diretórios**: depois do passo 4 o processo tem as credenciais do próprio `replayadmin`; o núcleo só permite o que ele já poderia fazer. Uma corrida ou symlink **não pode** produzir escrita em arquivo do root (teste real: filho sem root é negado ao escrever no "canary" do root e não recupera `setuid(0)`). `O_NOFOLLOW`, descritores de diretório, dono/links e detecção de troca (inode/mtime/tamanho) são defesa em profundidade (teste de mutação: removendo `O_NOFOLLOW`, o teste de symlink para arquivo do próprio dono falha).
* **O que o auxiliar escreve**: apenas um inteiro 10/15/20/30 na chave declarada, que já deve existir como inteiro (senão recusa, nunca cria). Reserializa o JSON preservando a indentação e a quebra de linha final, mantém modo e dono; nenhum temporário sobra; releitura de verificação restaura o conteúdo original se divergir.
* **Concorrência**: trava exclusiva — o 2º auxiliar recebe 75 (ocupado); troca concorrente do arquivo: relê e repete até 3 vezes, depois 73 sem corromper.
* **Sudoers** (`deploy/sudoers/…example`): 9 linhas exatas, sem curinga; `visudo -cf` aprovado. Unidade: sudo é setuid ⇒ `NoNewPrivileges=false` (troca consciente), com `CapabilityBoundingSet` mínimo, `ProtectSystem=strict` e `ReadWritePaths` só para recibos, trava e os dois diretórios das quadras. `deploy/tmpfiles/…conf` cria a trava no boot.
* **Modo seguro por padrão**: `tool.kind="helper"` no exemplo; a ferramenta legada deixa de ser executada como root.
* **Não depende da ferramenta legada em produção**: o auxiliar lê/grava o mesmo JSON que `set_duration` altera; por isso a política precisa do nome do arquivo e da chave reais (pendência de confirmação, somente leitura).

### Riscos residuais
1. **Nome do JSON e caminho da chave não verificados** (a ferramenta real não está no repositório): preencher a política a partir do código real; um erro vira recusa (66), nunca escrita indevida.
2. **Atualização dentro do manifesto** (`/var/backups/…/manifest.json`): se a ferramenta legada registra hash/estado dos JSONs no manifesto, uma alteração feita pelo auxiliar pode torná-lo defasado (sem efeito no auxiliar; afeta `--rollback`/verificações da ferramenta legada). Confirmar com o código real.
3. **Hardening do systemd com sudo** não validado em systemd real (capacidades/syscalls); ensaiar com `systemd-run` antes de ativar. `NoNewPrivileges=false` é inerente ao sudo.
4. **`replayadmin` comprometido** já controla os motores; o auxiliar não amplia esse poder (apenas grava inteiros permitidos em arquivos dele), mas a duração é, por natureza, controlável por ele.
5. Comprometimento do **usuário do sincronizador** limita-se a mudar 10/15/20/30 das duas quadras (autoridade que já possuía) e a lock/DoS temporário.
6. Janela de leitura→renomeação: uma troca concorrente feita pelo dono dentro dessa janela pode ser sobrescrita pela nossa gravação (é arquivo dele; sem ganho de privilégio).
7. **Se qualquer garantia acima não puder ser mantida** (p.ex. diretórios do auxiliar graváveis por não-root, dono dos dados = root, política ausente): o auxiliar **falha de forma segura**. Alteração de permissões necessária para a instalação (NÃO aplicada): `/opt/replayagora/libexec` e pais `root:root 0755`; `/etc/replayagora` `root:root 0755` e a política `0644`; `/run/replayagora-duration-helper` `root:root 0700` (tmpfiles.d); **nenhuma permissão dos diretórios operacionais precisa mudar**.

## 4.1 Testes (ferramenta simulada, banco descartável)
`test_duration_sync_cli.py` (26 casos): reconciliação inicial Q01=15/Q02=20 **sem escrita**; pedido só da quadra autorizada; aplicação confirmada por leitura do motor; execução duplicada e concorrente (trava); central indisponível/5xx e recuperação; credencial inválida (77, sem vazar token, sem tocar o motor); versão antiga (409 descartado, pedido novo vence); ferramenta indisponível; motor inativo (falha só da quadra afetada); reinício entre aplicar e confirmar (sem 2º `--set`); `pre_s/post_s/row_version/server_id` intactos; identidade fixada (servidor/arena, recibo de outra instalação); quadra fora do mapa local; `--dry-run` somente leitura; prova de vida; isolamento de imports; configurações inválidas (78) e permissões abertas; sudo exige root; logs sem credenciais. Suíte completa: ver relatório da entrega.

## 5. Plano de instalação controlada (NÃO executar sem autorização)
1. **Somente leitura**: `sha256sum` da ferramenta (deve ser `d5460753…c651`); ler (`sudo cat`) `set_duration`/`--check` para obter o **nome do JSON** e o **caminho da chave** de cada quadra; `sudo cat` do manifesto (campos para `require`); `stat` dos diretórios `/srv/replayagora/quadra0N/app` (dono/modo) e do usuário dono; `alembic heads` do stage.
2. Backup do SQLite do stage + ensaio das migrações `0014→0016` em **cópia**; aplicar na janela autorizada; reiniciar **apenas** `replayagora-novo-stage.service`.
3. Instalar o auxiliar (root:root 0755) em `/opt/replayagora/libexec/` (pais root:root 0755) e calcular/registrar seu SHA-256; criar `/etc/replayagora/duration-helper.json` (root:root 0644) preenchendo os `<CONFIRMAR…>`.
4. `install -m 0440` do sudoers em `/etc/sudoers.d/` **após** `visudo -cf`; criar o usuário `replayagora-duration` (sem shell) e a regra tmpfiles; `systemd-tmpfiles --create`.
5. **Ensaio do auxiliar sem o sincronizador**: `sudo -u replayagora-duration sudo -n /usr/bin/python3 -I -S … --check` (somente leitura): conferir `Q01=15`, `Q02=20`, `engine active`. Tentar um comando fora da lista (`--set 01 25`, `--rollback`) e confirmar recusa do sudo.
6. Credencial do agente (0600) + `/etc/replayagora/duration-sync.json` (`tool.kind="helper"`); instalar as unidades **sem habilitar**; `systemd-run`/ensaio das capacidades; `--dry-run` manual (`writes:0`).
7. Execução real manual **sem pedidos** (só reconciliação); depois `enable --now` do timer. Primeiro pedido real: **uma quadra por vez**, com acionamento autorizado e `ffprobe` do MP4.

## 6. Rollback
* `systemctl disable --now replayagora-duration-sync.timer`; remover unidades, sudoers (`rm /etc/sudoers.d/replayagora-duration-sync`), tmpfiles e o auxiliar/política; `daemon-reload`. Nenhum motor, buffer, botoeira ou AgentService é tocado.
* Valor no motor: `--rollback` da ferramenta legada (com o manifesto) ou o procedimento de restauração do backup `/var/backups/replayagora-duration-per-court/`; alternativamente reaplicar `--set 01 15` / `--set 02 20` pela ferramenta legada (vale no próximo acionamento).
* Central: reverter o valor pela Gestão; `alembic downgrade 0015`/`0014`/`0013`. Recibos locais (`/var/lib/replayagora-duration`) podem ser apagados com o timer parado.

## 7. Pendências antes da ativação
1. Confirmar, em leitura, o **nome do JSON** e o **caminho da chave** de cada quadra e os campos do manifesto (preencher a política).
2. Instalar o auxiliar e os diretórios pais com dono root (ação humana sob autorização) e criar o usuário/sudoers/tmpfiles.
3. Ensaiar o hardening do systemd com sudo (`systemd-run`) e a ausência de regressão no `--check` real.
4. Migrações `0014`–`0016` no stage (conferir `alembic heads`; o stage tem alterações não publicadas).
5. Primeira duração comprovada em MP4 real (acionamento autorizado).
6. Decidir sobre o manifesto defasado após `--set` do auxiliar (risco residual 2).
