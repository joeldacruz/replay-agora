# Interface simplificada de patrocinadores (App da Arena) — PARA APROVAÇÃO

Status: **não commitada, sem migração em produção, sem implantação.** Testada só com dados fictícios, buffer simulado e agente local real (`arena_sync`); **sem câmeras reais**.

- Tela: `apps/arena/publicidade.js`, rota `#/gestao/publicidade` (item "Patrocinadores da moldura" no hub, só `arena_admin`; operador vê aviso e nem o item).
- API: `services/api/app/routers/arena_ads.py` (`/api/arena/{id}/ads/...`, `ArenaGate("arena_admin")`; 404 para quem não é da arena). Reutiliza tabelas `ad_*`, `ad_compose` e `ad_service`; nenhum sistema novo.
- Portal DEV continua dono de mapa de espaços, molduras e enquadramento; a arena não os enxerga.
- "Publicado" só aparece com recibo real do agente (revision + versionId + sha256); antes disso: "Aguardando sincronização". Vencido → volta a "Disponível" (agente retorna à moldura-base).
- Moldura V7 (Aura + UP): a arte não é alterada. Migração 0020 (`ad_frame_fixed_logos`) registra as logos desenhadas na arte; o espaço fica "Fixo na moldura" e a arena não duplica. Portal: `GET/PUT /api/platform/frames/{id}/fixed-logos` e `.../migration-plan?toFrameId=` (somente leitura: troca atômica para moldura nova + logos independentes; rollback = reaplicar V7).
- Rollback da migração: `alembic downgrade 0019` (testado up/down/up).
- Pendência: a tela legada "Patrocínios" (tabelas antigas) segue existindo; sugerido aposentá-la após aprovação.
- Testes: `tests/test_arena_ads.py` (28), suíte da API completa 639 passed. Capturas em `docs/capturas/interface-patrocinadores/`.
