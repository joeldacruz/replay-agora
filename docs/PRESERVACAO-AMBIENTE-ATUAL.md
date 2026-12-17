# Preservação do ambiente atual (servidores) — o que NÃO pode ser sobrescrito

Estado informado pelo responsável (alterações feitas **diretamente nos servidores** depois do checkpoint `2936e39`). Este repositório **não contém**
estas versões e **nenhuma entrega desta branch pode substituí-las**. Qualquer implantação futura deve primeiro conferir cada item abaixo com
`scripts/auditoria/auditar.sh` e, em caso de divergência, parar e comparar.

| Item | Valor a preservar | Como conferir (somente leitura) |
|---|---|---|
| Moldura | ARENA VIBE NATAL **versão 5** | `auditar.sh central` → seção “Agendas / Natal V5” |
| Frame ID | `caf1b6e3a26b42a6b7354be22e14321c` | idem |
| SHA-256 da V5 | `aac90449648659376d15f8915b8e27a22d6937150f59e3eb313928ee6507daeb` | idem (procura o PNG com esse hash) |
| Espaços publicitários | 4, de tamanho igual; Aura Odontologia no 1.º | Portal → Personalização → Visão geral |
| Enquadramento | `contain`, fundo preto | agenda/versão da moldura |
| Janela original do vídeo | x=14, y=34, w=1046, h=1823 | agenda/versão da moldura |
| Duração do replay | 22 s (20 antes + 2 depois) | `court_settings` (pre_s/post_s) |
| Bloqueio entre acionamentos | 5 s por botoeira, **independente por quadra** | `leitor.py` / `trigger-intervals.json` |
| Agendamentos | Natal e Ano Novo vigentes | `var/vibe-schedule/quadra0{1,2}.json` |
| Leitor das botoeiras | `/srv/replayagora/botoeira/leitor.py` (alterado no servidor) | `auditar.sh arena` → SHA-256 + trechos |
| Motor legado | Q01 = 15 s / Q02 = 20 s do motor legado preservados (não confundir com a janela 22 s do AgentService) | `auditar.sh arena` |

## Regras de preservação adotadas nesta branch
1. Nenhum arquivo versionado aqui substitui `leitor.py`, `replay.py`, `buffer.py` nem as molduras/agendas dos servidores.
2. O módulo `botoeira_lockout.py` é **referência** + patch **proposto** (abaixo); o leitor de produção só muda por decisão humana, em janela sem jogo.
3. Migrações 0017–0019 são **aditivas** (tabelas novas; `arena_open_hours` é criada só se ausente e, se existir, apenas ganha colunas faltantes).
4. A moldura-base é sempre mantida; a derivada com patrocinador é uma camada separada. Se algo falhar, o agente volta à moldura-base **sem reiniciar** motores.
5. Linhagens (central `2936e39` × agente `feat/replay-duracao-por-quadra-20261129`) **não foram mescladas**; ver “Auditoria” em `PERSONALIZACAO-ARENA-PATROCINADORES.md`.

## Auditoria dos servidores (somente leitura) — execução manual
O ambiente de desenvolvimento **não tem acesso** a `cmtb-srv01` nem a `replayagora-srv01`. Execute **você**, em cada servidor, e envie a saída
(não contém senhas nem tokens; ela só informa existência e modo de arquivos sensíveis):

```bash
# em cmtb-srv01 — copie scripts/auditoria/auditar.sh para /tmp e rode (nada é alterado)
bash -n /tmp/auditar.sh && /tmp/auditar.sh central > ~/auditoria-central-$(date +%Y%m%d-%H%M).txt 2>&1; echo "saída: $?"
```

```bash
# em replayagora-srv01
bash -n /tmp/auditar.sh && /tmp/auditar.sh arena > ~/auditoria-arena-$(date +%Y%m%d-%H%M).txt 2>&1; echo "saída: $?"
```

Verificação do que o script faz: `grep -nE 'rm |mv |cp |systemctl (start|stop|restart|reload|enable|disable)|git (fetch|pull|checkout|reset|stash|clean)|>>|tee ' /tmp/auditar.sh`
deve listar apenas comentários/`echo`. Rollback: **não há** — o script não altera nada (apaga-se o arquivo de saída, se desejar).

Depois da auditoria: comparar `HEAD`/diff/SHA-256 com `2936e39`, com a linhagem do agente e com o que está aqui, **antes** de qualquer merge entre linhagens.
