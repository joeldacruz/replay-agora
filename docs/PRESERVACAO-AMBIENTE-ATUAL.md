# Preservação do ambiente atual (servidores) — o que NÃO pode ser sobrescrito

Atualizado com as **auditorias reais de 2026-12-17** (`auditar.sh central` em `cmtb-srv01`, 14:59 −03; `auditar.sh arena` em `replayagora-srv01`, 18:00 UTC).
Este repositório **não contém** o estado dos servidores e **nenhuma entrega desta branch pode substituí-lo**. Divergência ⇒ parar e comparar.

## 1. Fatos confirmados pelas auditorias
| Item | Valor confirmado | Fonte |
|---|---|---|
| Moldura ativa | **ARENA VIBE NATAL V9** (informado pelo responsável em 2026-12-18; substitui a V7). Agendamento **seasonal**. A V9 ainda **não foi auditada** neste repositório: SHA-256, janela e conteúdo (Aura/UP desenhadas ou logos separadas) **a confirmar** com `scripts/auditoria/complementar.sh` | informação do responsável; auditoria pendente |
| Frame ID | `caf1b6e3a26b42a6b7354be22e14321c` | idem |
| SHA-256 da V9 | **a confirmar** (rodar a auditoria complementar com `ATIVA_SHA=<sha da V9>`) | pendente |
| V7 (histórica) — SHA-256 | `8657e64aa706de5af433ab2150126d8a18418e65d4a47d783827491b593fe79c` (integridade **True**, “V7 esperada” **True** em **Q01 e Q02**) | idem |
| Enquadramento | `contain`, fundo `black`, janela x=14, y=34, w=1046, h=1823 | idem (as duas quadras) |
| V7 | **histórica**, não é mais a ativa em produção (última auditada: íntegra nas duas quadras, enquadramento acima). Preservar o arquivo, não apagar | — |
| V5 | histórico (`aac90449648659376d15f8915b8e27a22d6937150f59e3eb313928ee6507daeb`); **não é a ativa** | — |
| Bloqueio das botoeiras | `BLOQUEIO_REPLAY_SEGUNDOS = 5.0`, relógio monotônico (**SIM**) no `leitor.py` instalado | arena |
| `leitor.py` instalado | SHA-256 `7e8238c77929fd7cb16c9946cfcb086f1711508e34be3516afaf9d6201eb66c2`, 664 `replayadmin`, 3183 bytes, mtime 2026-12-17 01:24:56 UTC; `replayagora-botoeira01.service` ativo desde 01:24:56 UTC | arena |
| `trigger-intervals.json` | **ausente** (esperado antes da migração para o Portal): o bloqueio de 5 s é a constante do leitor | arena |
| Buffers | Q01 e Q02 **ativos**, 93 segmentos cada, mais novo `20261217T180003.ts` (formato **`.ts`**, não `.mp4`); `replayagora-buffer01/02` ativos; disco 13% usado (89 GB livres) | arena |
| Duração do replay | **22 s esperado — NÃO confirmado**: a auditoria não imprimiu constantes. Existem `replay-duration.json` (mesmo SHA-256 nas duas quadras: `2a5d543c38a8d27c7dfeb42db12a7285b5b24f8282d6a941b626d30650a7e7de`) e `replayagora-agent-duracao.service` (**inativo/desabilitado**) | arena → conferir com `complementar.sh arena` |
| Instalador de câmeras | `replay-camera-setup.service` **ativo**, `cloudflared-replayagora-arena-vibe.service` **ativo**, escuta **só** `127.0.0.1:8765`; sem credenciais ⇒ **HTTP 401** (local e `https://cameras.replayagora.com.br`); `/etc/replay-camera-setup/password` modo **600** root | arena |
| Units do instalador (SHA-256, conteúdo não impresso) | `replay-camera-setup.service` `22825c348ef7a57274a7d1978d48a7bd876affa010fffc5ffa3646fd2ed19d6a`; `cloudflared-…-vibe.service` `a361f21f33ea3ff16f73ca0cd91138d028b1ad102ccfda478f77a6102c5c61d9` | arena |
| Central | `cmtb-srv01`; serviço `replayagora-novo-stage.service` ativo desde 2026-12-16 14:38 −03; backups por timer (`replayagora-backup-banco` a cada hora, `-diario` às 02h15) ativos; firewalls ativos | central |
| Instalador nesta central | “não encontrado / nada na 8765” é **esperado**: ele vive na arena | — |

## 2. Achados que mudam o plano (importantes)
1. **A árvore da central NÃO está limpa.** `HEAD 357d197c00b5519246733b8d6fd55fe93beb6f2e` no ramo `homolog/quadra01-integracao-20261122`, com **21 arquivos modificados e ~19 não versionados**
   (rotas `vibe_schedule*`, `arena_hours`, `arena_replay_duration`, `replay_duration.py`, migrações **0014, 0015, 0016** **não versionadas**, UI do Portal/usuário, e **três `.bak/.backup`**).
   ⇒ A central em produção roda código que **não equivale a nenhum commit**. **Proibido** `git checkout/pull/reset/clean` nesse repositório. A release é instalada em **diretório novo**.
2. A linhagem do repositório (`2936e39` “checkpoint código-servidor” e esta branch) contém esses mesmos arquivos (inclusive 0014–0016), mas **a igualdade byte a byte não foi provada**: usar
   `scripts/release/comparar_manifesto.sh` (somente leitura) e `scripts/auditoria/complementar.sh central` antes de qualquer decisão.
3. **Banco e agendas não confirmados**: `sqlite3` ausente na central e `var/vibe-schedule/quadra0{1,2}.json` ausentes no caminho padrão (`/srv/projetos/replay-agora-novo-stage/var/vibe-schedule`). Os arquivos de agenda podem estar em outro caminho (`VIBE_BASE`/`BASE` do serviço).
   ⇒ `complementar.sh central` localiza o banco pelo `DATABASE_URL` do serviço e o lê com `python3 sqlite3` em **modo somente leitura**.
4. **Os motores das duas quadras diferem entre si e da referência.** Q01 `legacy_engine_mp4.py` `dde16ba5cd9fb220eb708d2006afa0d814af83515562086f0af53c9b60bac199`; Q02 `300d1a5ef6ea9694392a03e96f05e58a6cfd068393ff3a16280b963d59128937`; referência do repositório prefixo `61119b50…`. Também diferem `buffer.py` (Q01 `de319f98397d3dc662358e089ceabdce2847e727e1b18453cc5a2977116e9ac6`, Q02 `716982481e8807d138e78680ce69f169f3a6dfc3dc71f152d62dc7d92f44f0cf`) e `replay.py` (Q01 `ee1bab6b370291e7572eab77aee194f7e9ff01238186a3dfc8441b9c737dbeb6`, Q02 `cd2595c9955e6e301d0d82f45346e613d6212b90fc20165fd6912a9dd4eed672`); `framing.py` é **idêntico** (`949a1759beacc5e5c5e8c5f3bac81dc6969e3f978e4544923d2da181979fc53f`).
   ⇒ A cópia de referência `legacy_engine_mp4.py` do repositório **não é o motor de produção**; o teste real com o buffer usa o motor do repositório, **não prova o comportamento do motor instalado**. Nenhum arquivo do repositório pode substituí-los.
5. **Já existe mecanismo de agenda de moldura na arena**: `replayagora-vibe-schedule.timer` (Q02) e `replayagora-vibe-schedule-q01.timer`, a cada minuto, gravando `molduras/vibe-schedule-cache/{manifest,current,candidate-receipt}.json`.
   ⇒ `arena_sync --only frames` **não pode** usar esse `vibe-schedule-cache` nem rodar em paralelo no mesmo `stateDir`; em homologação usa `stateDir` próprio e central de homologação. A unificação (um só consumidor) é decisão futura, com recibos de ambos comparados.
6. O buffer real é `.ts` (`YYYYMMDDTHHMMSS.ts`): o vídeo de teste real precisa de `glob: "*.ts"` e `segmentSeconds` medido com `ffprobe` (o `complementar.sh arena` mede). Pasta do buffer: a confirmar.

## 3. Regras de preservação (inalteradas)
1. Nenhum arquivo versionado aqui substitui `leitor.py`, `replay.py`, `buffer.py`, `legacy_engine_mp4.py`, `framing.py`, molduras, agendas, cache sazonal, units ou o instalador de câmeras.
2. `botoeira_lockout.py` é **referência** + patch **proposto** (`ENTREGA-AGENTE-BOTOEIRA-TESTE-REAL.md` §2). O leitor instalado (5 s, monotônico) **só muda** por decisão humana, em janela sem jogo, com `leitor.py.bak-AAAAMMDD`.
3. Migrações **0017–0019 são aditivas**. A **0020** pertence à branch `feat/arena-gestor-patrocinadores` e não entra nesta release.
4. A moldura-base ativa (V9; a V7 fica como histórico) é sempre mantida; a derivada com patrocinador é camada separada. Aura e UP Uniformes continuam **desenhadas na arte vigente (verificar na V9 antes de qualquer migração para logos independentes)**; a migração para logos independentes (sem duplicar) só ocorre numa etapa própria, com autorização.
5. Instalador de câmeras: não sobrescrever, não alterar autenticação, nenhuma credencial em repositório/log.
6. Duração: 22 s só será tratada como confirmada quando `complementar.sh arena` e o banco da central (`court_settings`, `court_replay_durations`) concordarem. Q01/Q02 do motor legado (15 s/20 s citados antes) **não** se confundem com a janela de 22 s do AgentService.

## 4. Auditorias (somente leitura) — execução manual
```bash
# 1) auditoria base (já executada em 2026-12-17; refazer antes da janela de implantação)
bash -n /tmp/auditar.sh && /tmp/auditar.sh central > ~/auditoria-central-$(date +%Y%m%d-%H%M).txt 2>&1   # cmtb-srv01
bash -n /tmp/auditar.sh && /tmp/auditar.sh arena   > ~/auditoria-arena-$(date +%Y%m%d-%H%M).txt 2>&1     # replayagora-srv01
# 2) COMPLEMENTAR (novo): banco, agendas, árvore×commit, duração, motores, buffer, timers existentes
bash -n /tmp/complementar.sh && /tmp/complementar.sh central > ~/complementar-central-$(date +%Y%m%d-%H%M).txt 2>&1
bash -n /tmp/complementar.sh && /tmp/complementar.sh arena   > ~/complementar-arena-$(date +%Y%m%d-%H%M).txt 2>&1
```
Conferência de que os scripts não alteram nada: `grep -nE 'rm |mv |cp |systemctl (start|stop|restart|reload|enable|disable)|git (fetch|pull|checkout|reset|stash|clean)|>>|tee ' /tmp/complementar.sh | grep -v '^[0-9]*:#' | grep -v echo` não deve listar nada.
Rollback: **não há** (somente leitura); apague os arquivos de saída se desejar. As saídas não contêm senhas/tokens (valores de `Environment` só para `DATABASE_URL`, `STORAGE_DIR`, `VIBE_BASE`; RTSP omitido).
