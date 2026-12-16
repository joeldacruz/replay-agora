# Replay Agora — checkpoint operacional, ciclo de 15/12/2026

## Natureza deste registro

Registro do histórico de implantação informado pelo operador. Não é uma declaração de que o código desta branch corresponde integralmente aos arquivos publicados. A sincronização dos fontes reais dos servidores permanece necessária. Branch de referência: `feat/replay-duracao-por-quadra-20261129`. Não mesclar automaticamente na main.

## Aplicativo do jogador: navegação dos replays

- Filtros da arena (quadra, data e intervalo de horário) e posição da listagem preservados ao voltar da visualização.
- Navegação por gesto vertical entre os vídeos da lista filtrada, sem textos, setas, contadores ou botões adicionais.
- Direção final solicitada: dedo para cima = próximo vídeo; dedo para baixo = anterior.
- Reprodução automática ao trocar, sujeita às regras do navegador; manter controles de reprodução, duplo toque, som, download, compartilhamento e orientação do vídeo.
- Preservar o layout, CSS, molduras, API, banco de dados e instalação PWA.
- V2 aplicada pelo operador, que aprovou a navegação e solicitou a inversão dos gestos. A inversão foi aplicada com retorno de sucesso; validação prática da direção final ainda não registrada.
- Instaladores executados: `replay-navegacao-videos-v2.py` e `replay-inverter-gestos.py`. Ambos informaram preparação com sintaxe JS validada e aplicação sem reiniciar serviços.
- Arquivos do ajuste final: `apps/usuario/journey.js`, `apps/usuario/app.js`, `apps/usuario/index.html`. Identificador de cache final: `ra-watch-swipe-v3`.

## Instalação PWA

- Botão de instalação somente na tela de login (não apenas no primeiro acesso); oculto quando executado como aplicativo instalado.
- Android: priorizar prompt nativo quando o navegador disponibilizar beforeinstallprompt; fallback para instruções manuais. iOS: instruções para adicionar à tela de início pelo Safari.
- V2 de instalação aplicada conforme saída do operador. Diagnóstico no tablet confirmou HTTPS e Service Worker controlando a página, porém sem evento nativo recebido.
- Remoção da exibição do diagnóstico técnico e correção do Service Worker V25 foram preparadas; aplicação destas duas correções ainda não confirmada no histórico disponível.
- Preservar CSP; aviso de Cloudflare Insights deve ser tratado separadamente, sem afrouxar a política de segurança.

## Captura na arena

- Configuração informada no ciclo: quadras 01 e 02 com 20 segundos, acrescidos de 2 segundos de captura posterior à botoeira, total pretendido de 22 segundos.
- Instalador de captura pós-acionamento aplicado, com serviços ativos segundo retorno do operador. Validação da duração dos clipes reais permanece pendente.
- Alterações operacionais nos motores de borda exigem coleta separada; não copiar arquivos de configuração com credenciais, tokens ou dados de usuários.

## Sincronização e aceitação

- Coletar código publicado e comparar com a branch de referência, incluindo melhorias de horários de funcionamento por quadra e intervalos por minuto.
- Revisar diff, sintaxe e testes antes de commit/push dos fontes. Excluir bancos, mídia, logs, secrets, ambientes e backups de operação.
- Validar gestos finais, filtros/rolagem, reprodução e ações no Android/iOS; confirmar PWA e duração real de clipes.
- Este commit documenta o histórico; não publica nem altera os servidores.
