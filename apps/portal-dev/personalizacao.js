// Molduras e logos (menu único): Visão geral · Molduras · Patrocinadores · Agenda. Um único modal por ação (selecionar → configurar → visualizar → confirmar).
// A moldura é só a identidade visual; a publicidade é uma camada separada (4 espaços) composta no servidor com o MESMO compositor da produção.
// IDs, versões, revisões e SHA-256 ficam na seção "Detalhes técnicos" (recolhida). Nada aqui altera motores, câmeras ou botoeiras.
import { el, icon, toast, sheet, confirmSheet, fld, input, select, check, empty, badge, section } from './kit.js';
import { imagePicker } from './imagem.js?v=molduras-logos-20261218';
import { vibeScheduleSection } from './vibe_schedule_ui.js?v=agenda-compacta-20261128-211642';

const BASE = '#/molduras-logos';
const fldBox = (label, ctl, hint) => el('div', { class: 'p-field' }, el('span', {}, label), ctl, hint ? el('small', {}, hint) : '');   // sem <label> envolvente (o seletor tem checkbox próprio)

const P = '/api/platform';
const SYNC = { published: ['Publicado no servidor central', 'warn'], waiting: ['Aguardando sincronização', 'warn'], synced: ['Sincronizado na arena', 'ok'],
  failed: ['Falha de sincronização', 'bad'], unconfigured: ['Sem programação de moldura', 'off'] };
const PHASE = { draft: ['Rascunho', ''], scheduled: ['Agendado', 'warn'], active: ['Ativo', 'ok'], suspended: ['Suspenso', 'off'], expired: ['Vencido', 'bad'] };
const SLOTS = [1, 2, 3, 4];
const pad2 = (n) => String(n).padStart(2, '0');
const addDays = (iso, n) => { const d = new Date(iso + 'T12:00:00'); d.setDate(d.getDate() + n); return d.toISOString().slice(0, 10); };
const brDate = (iso) => (iso ? iso.split('-').reverse().join('/') : 'sem prazo');
const brDateTime = (iso) => (iso ? new Date(iso).toLocaleString('pt-BR') : '—');
const sel = { courts: 'all' };                                   // quadras selecionadas (compartilhado entre as abas)

function errMsg(e) { return e?.detail?.message || (typeof e?.detail === 'string' ? e.detail : null) || e?.message || 'Falha inesperada'; }
const syncBadge = (s) => badge(...(SYNC[s?.state] || SYNC.unconfigured));
const phaseBadge = (p) => badge(...(PHASE[p] || [p, '']));

async function imgUrl(ctx, path) {                              // imagens privadas exigem o token: baixa e vira blob local
  try { return URL.createObjectURL(await (await ctx.blob(path)).blob()); } catch { return ''; }
}
function authImg(ctx, path, props = {}) {
  const img = el('img', { alt: props.alt || '', class: props.class || 'pz-img', loading: 'lazy' });
  imgUrl(ctx, path).then((u) => { if (u) img.src = u; });
  return img;
}

// ------------------------------------------------------------------------------------------------ casca com abas
export async function moldurasLogos(ctx, { tab } = {}) {
  const { S } = ctx;
  if (!S.arenaId) return ctx.shell({ title: 'Molduras e logos', content: empty('Cadastre uma arena primeiro.') });
  const current = ['geral', 'molduras', 'patrocinadores', 'agenda'].includes(tab) ? tab : 'geral';
  const ov = await ctx.api.get(`${P}/arenas/${S.arenaId}/personalization/overview`);
  const courts = ov.courts;
  if (sel.courts !== 'all') sel.courts = sel.courts.filter((id) => courts.some((c) => c.id === id)) || 'all';
  if (sel.courts !== 'all' && !sel.courts.length) sel.courts = 'all';
  const chosen = sel.courts === 'all' ? courts : courts.filter((c) => sel.courts.includes(c.id));

  const tabs = el('div', { class: 'p-tabs p-tabs--wrap', role: 'tablist', 'aria-label': 'Molduras e logos' }, [['geral', 'Visão geral'], ['molduras', 'Molduras'], ['patrocinadores', 'Patrocinadores'], ['agenda', 'Agenda']]
    .map(([k, l]) => el('a', { class: 'p-tab' + (k === current ? ' is-on' : ''), href: BASE + '/' + k, role: 'tab', 'aria-selected': k === current ? 'true' : 'false' }, l)));
  const picker = el('div', { class: 'p-tabs p-tabs--wrap', role: 'group', 'aria-label': 'Quadras' },
    el('button', { type: 'button', class: 'p-tab' + (sel.courts === 'all' ? ' is-on' : ''), onclick: () => { sel.courts = 'all'; ctx.go(); } }, 'Todas as quadras'),
    courts.map((c) => el('button', { type: 'button', class: 'p-tab' + (sel.courts !== 'all' && sel.courts.includes(c.id) ? ' is-on' : ''),
      onclick: () => { sel.courts = [c.id]; ctx.go(); } }, c.label)));
  const body = current === 'geral' ? await visaoGeral(ctx, ov, chosen)
    : current === 'molduras' ? await molduras(ctx, ov, chosen) : current === 'agenda' ? await agenda(ctx, ov, chosen) : await patrocinadores(ctx, ov, chosen);
  ctx.shell({ title: 'Molduras e logos', subtitle: `${ov.arena.name} — molduras, logos de patrocinadores e agenda de trocas em um só lugar. Fuso: ${ov.timezone}.`,
    content: el('div', { class: 'pz' }, tabs, courts.length ? picker : '', ov.unsupportedCourts?.length ? el('p', { class: 'p-banner' },
      'Sem programação de moldura (ainda não habilitadas): ' + ov.unsupportedCourts.map((c) => c.label).join(', ')) : '', body) });
}

// ------------------------------------------------------------------------------------------------ visão geral
async function visaoGeral(ctx, ov, chosen) {
  if (!chosen.length) return empty('Nenhuma quadra com programação de moldura nesta arena.');
  const first = chosen[0];
  const cards = await Promise.all(chosen.map(async (c) => {
    const frame = c.effective?.frame;
    const prev = frame ? el('img', { class: 'pz-preview', alt: 'Prévia da composição final' }) : el('div', { class: 'pz-preview pz-preview--empty' }, 'Sem moldura efetiva');
    if (frame) {
      ctx.api.blobUrl(`${P}/arenas/${ctx.S.arenaId}/sponsor-campaigns/preview`, { frameId: frame.id, courtId: c.id }).then((u) => { prev.src = u; })
        .catch(() => imgUrl(ctx, frame.imageUrl).then((u) => { prev.src = u; }));
    }
    const slots = el('div', { class: 'pz-slots' }, c.slots.map((s) => el('button', { type: 'button', class: 'pz-slot' + (s.campaign ? ' is-on' : ''),
      title: s.mapped ? '' : 'A moldura efetiva não tem este espaço mapeado', onclick: () => { location.hash = BASE + '/patrocinadores'; } },
    el('b', {}, 'Espaço ' + pad2(s.slot)), el('span', {}, s.campaign ? s.campaign.sponsor : (s.mapped ? 'Disponível' : 'Sem mapa')))));
    const sync = c.sync || {};
    return section(c.label, el('div', { class: 'pz-court' }, prev, el('div', { class: 'p-list' },
      el('div', { class: 'p-row' }, el('strong', {}, frame ? frame.name : 'Sem moldura'), frame ? badge(c.effective.source === 'seasonal' ? 'Programada' : 'Padrão') : ''),
      c.nextChange ? el('p', { class: 'p-muted' }, `Próxima troca: ${brDate(c.nextChange.date)} → ${c.nextChange.frame?.name || 'moldura padrão'}`) : el('p', { class: 'p-muted' }, 'Nenhuma troca programada.'),
      slots,
      el('div', { class: 'p-row' }, syncBadge(sync), sync.lastSyncAt ? el('small', { class: 'p-muted' }, 'Última sincronização: ' + brDateTime(sync.lastSyncAt)) : el('small', { class: 'p-muted' }, 'Ainda sem confirmação da arena'),
        sync.error ? el('small', { class: 'p-err' }, sync.error) : ''),
      c.scheduleError ? el('p', { class: 'p-banner p-banner--bad' }, 'Não foi possível ler a programação: ' + c.scheduleError) : '',
      el('details', { class: 'pz-tech' }, el('summary', {}, 'Detalhes técnicos'),
        el('small', {}, `Chave da quadra: ${c.key} · Revisão da programação: ${c.revision || '—'} · Último acesso do agente: ${brDateTime(sync.lastFetchAt)}`)))));
  }));
  const actions = el('div', { class: 'p-row' },
    el('a', { class: 'p-btn p-btn--outline', href: BASE + '/molduras' }, 'Alterar moldura'),
    el('a', { class: 'p-btn p-btn--outline', href: BASE + '/patrocinadores' }, 'Patrocinadores'),
    el('button', { type: 'button', class: 'p-btn p-btn--primary', onclick: () => testeVideo(ctx, ov, chosen) }, 'Gerar vídeo de teste privado'),
    el('button', { type: 'button', class: 'p-btn p-btn--outline', onclick: ctx.guard(async () => {
      const r = await ctx.api.post(`${P}/arenas/${ctx.S.arenaId}/personalization/sync-request`, { courtIds: sel.courts === 'all' ? 'all' : sel.courts });
      toast('Nova sincronização solicitada para: ' + r.requested.join(', ') + '. Ela só vale como concluída quando a arena confirmar.'); ctx.go();
    }) }, 'Solicitar sincronização'));
  return el('div', { class: 'p-list' }, actions, el('div', { class: 'p-grid' }, cards));
}

const REAL_STATE = { pending: 'Pedido enviado. Aguardando a arena buscar a tarefa…', delivered: 'A arena está montando o vídeo com segmentos reais do buffer…' };

async function downloadBlob(ctx, path, name) {
  const blob = await (await ctx.blob(path)).blob();
  const u = URL.createObjectURL(blob);
  const a = el('a', { href: u, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(u), 10000);
}

function testeVideo(ctx, ov, chosen) {
  let url = '', stop = false;
  const out = el('div', { class: 'p-list', 'aria-live': 'polite' });
  const kind = select('source', [['synthetic', 'Fonte sintética (rápido, sem câmeras)'], ['real', 'Captura real do buffer da quadra']], 'synthetic');
  const hint = el('p', { class: 'p-muted' }, 'O vídeo sintético usa uma imagem de teste no lugar da câmera.');
  const secs = input('seconds', { type: 'number', min: 4, max: 22, value: 6 });
  const secsField = fld('Duração (segundos)', secs);
  kind.addEventListener('change', () => {
    const real = kind.value === 'real';
    secsField.style.display = real ? 'none' : '';
    hint.textContent = real ? 'Usa segmentos completos do buffer da quadra e o mesmo processamento dos replays reais, com a duração configurada na quadra. Não gera evento, não entra na galeria nem na fila de publicação e não interfere nas capturas. Expira em 24 h; só administradores globais o veem. Registrado em auditoria.'
      : 'O vídeo sintético usa uma imagem de teste no lugar da câmera.';
  });
  const show = (r, label) => {
    url && URL.revokeObjectURL(url);
    return ctx.blob(r.url).then((x) => x.blob()).then((blob) => {
      url = URL.createObjectURL(blob);
      out.replaceChildren(el('video', { src: url, controls: true, class: 'pz-video', playsinline: true }),
        el('p', { class: 'p-muted' }, label),
        el('div', { class: 'p-row' }, el('button', { type: 'button', class: 'p-btn p-btn--outline', onclick: ctx.guard(() => downloadBlob(ctx, r.downloadUrl || r.url + '?download=1', 'teste-privado.mp4')) }, 'Baixar MP4'),
          r.expiresAt ? el('small', { class: 'p-muted' }, 'Disponível até ' + brDateTime(r.expiresAt)) : el('small', { class: 'p-muted' }, 'Expira em 24 h')));
    });
  };
  const s = sheet({ title: 'Vídeo de teste privado', wide: true, submit: 'Gerar vídeo', fields: [
    el('p', { class: 'p-lead' }, 'Gera um MP4 de teste com a mesma moldura e publicidades que vão ao ar. Não é publicado, não entra na fila de upload e expira em 24 h. Só administradores o veem.'),
    fld('Quadra', select('courtId', chosen.map((c) => [c.id, c.label]), chosen[0]?.id)), fld('Fonte do vídeo', kind), hint, secsField, out],
  onSubmit: async (fd) => {
    out.replaceChildren(el('p', { class: 'p-loading' }, 'Gerando…'));
    if (fd.get('source') === 'real') {
      const o = await ctx.api.post(`${P}/arenas/${ctx.S.arenaId}/personalization/real-test`, { courtId: fd.get('courtId') });
      const t0 = Date.now();
      for (;;) {
        if (stop) return;
        const r = await ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/personalization/real-tests/${o.taskId}`);
        if (r.status === 'done') { await show(r, `Captura real · ${r.segments || '?'} segmento(s) · ${r.duration}s · privado`); break; }
        if (r.status === 'failed' || r.status === 'expired') throw new Error(r.status === 'expired' ? 'O pedido expirou antes de a arena responder. Tente novamente.' : (r.error || 'A arena não conseguiu gerar o vídeo.'));
        if (Date.now() - t0 > 180000) throw new Error('A arena ainda não respondeu. O pedido continua válido por alguns minutos; reabra esta janela depois.');
        out.replaceChildren(el('p', { class: 'p-loading' }, REAL_STATE[r.status] || 'Aguardando…'));
        await new Promise((res) => setTimeout(res, 2000));
      }
    } else {
      const r = await ctx.api.post(`${P}/arenas/${ctx.S.arenaId}/personalization/test-render`, { courtId: fd.get('courtId'), seconds: +fd.get('seconds') });
      await show({ url: r.url, downloadUrl: r.url + '?download=1' }, `${r.width}×${r.height} · ${r.duration}s · espaços com publicidade: ${r.occupiedSlots.map(pad2).join(', ') || 'nenhum'} · privado`);
    }
    throw new Error('Vídeo gerado. Confira acima (a janela permanece aberta).');          // mantém o modal aberto sem declarar nova ação
  } });
  s.dlg.addEventListener('close', () => { stop = true; if (url) URL.revokeObjectURL(url); }, { once: true });
}

// ------------------------------------------------------------------------------------------------ molduras: galeria + aplicar
async function molduras(ctx, ov, chosen) {
  const showArchived = sel.archived === true;
  const list = await ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/personalization/frames?archived=${showArchived}`);
  const importar = () => {
    const pick = imagePicker('frame', { name: 'file', onChange: () => { const b = d?.form.querySelector('[type=submit]'); if (b) b.disabled = !pick.ready(); hint.textContent = pick.ready() ? '' : pick.blocker(); } });
    const hint = el('small', { class: 'p-muted', 'aria-live': 'polite' }, 'Escolha o arquivo para verificar.');
    let d = null;
    d = sheet({ title: 'Importar moldura', submit: 'Importar e mapear espaços', wide: true, fields: [
      el('p', { class: 'p-lead' }, 'Envie um PNG vertical 9:16 com a janela do vídeo transparente. Conferimos formato, dimensões e transparência antes de enviar; se a proporção estiver certa mas a resolução não, oferecemos o ajuste para 1080×1920 (o original é guardado).'),
      fldBox('Arquivo PNG', pick), fld('Nome', input('name', { maxlength: 80, required: true })), hint],
    onSubmit: async (fd) => {
      if (!pick.ready()) throw new Error(pick.blocker());
      const v = pick.value(); fd.set('file', v.file); fd.set('fit', v.fit); fd.set('arenaId', ctx.S.arenaId); fd.set('kind', 'event');
      const r = await ctx.api.form('POST', `${P}/frames`, fd);
      toast(v.fit === 'proportional' ? 'Moldura importada e ajustada (original preservado).' : 'Moldura importada.');
      mapaEspacos(ctx, r[0].id, r[0].name, true, async () => {                                    // próximo passo guiado: aplicar ou agendar
        const fresh = (await ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/personalization/frames`)).find((x) => x.id === r[0].id);
        if (fresh?.applicable) proximoPasso(ctx, fresh, chosen);
      });
    } });
    d.form.querySelector('[type=submit]').disabled = true;
  };
  const cards = list.map((f) => el('article', { class: 'pz-frame' + (f.archived ? ' is-archived' : '') },
    authImg(ctx, f.imageUrl, { alt: 'Miniatura de ' + f.name, class: 'pz-thumb' }),
    el('div', { class: 'pz-frame-body' }, el('strong', {}, f.name),
      el('div', { class: 'p-row' }, f.usedBy.length ? badge('Em uso: ' + f.usedBy.join(', '), 'ok') : badge('Sem uso'), f.supportsAds ? badge(`${f.adSlotsMapped} espaço(s) de publicidade`, 'ok') : badge('Sem espaços mapeados', 'warn'),
        !f.applicable ? badge('Formato não aplicável', 'bad') : ''),
      el('div', { class: 'pz-actions' },
        f.archived ? el('button', { class: 'p-btn p-btn--outline p-btn--sm', type: 'button', onclick: ctx.guard(async () => { await ctx.api.post(`${P}/frames/${f.id}/unarchive`); ctx.go(); }) }, 'Restaurar')
          : [el('button', { class: 'p-btn p-btn--primary p-btn--sm', type: 'button', disabled: !f.applicable, onclick: () => aplicar(ctx, f, chosen, 'now') }, 'Aplicar'),
            el('button', { class: 'p-btn p-btn--outline p-btn--sm', type: 'button', disabled: !f.applicable, onclick: () => aplicar(ctx, f, chosen, 'schedule') }, 'Agendar'),
            el('a', { class: 'p-btn p-btn--outline p-btn--sm', href: '#/molduras/' + f.id, title: 'Abre o editor avançado de layout, versões e quadras' }, 'Editor avançado'),
            el('button', { class: 'p-btn p-btn--outline p-btn--sm', type: 'button', onclick: () => mapaEspacos(ctx, f.id, f.name, false) }, 'Espaços'),
            el('button', { class: 'p-btn p-btn--outline p-btn--sm', type: 'button', onclick: ctx.guard(async () => { await ctx.api.post(`${P}/frames/${f.id}/duplicate`, {}); toast('Moldura duplicada.'); ctx.go(); }) }, 'Duplicar'),
            el('button', { class: 'p-btn p-btn--outline p-btn--sm', type: 'button', onclick: () => historico(ctx, f) }, 'Histórico'),
            el('button', { class: 'p-btn p-btn--ghost p-btn--sm', type: 'button', onclick: ctx.guard(async () => {
              if (await confirmSheet(`Arquivar "${f.name}"? Ela some da galeria e pode ser restaurada.`, 'Arquivar', 'Arquivar moldura', false)) { await ctx.api.post(`${P}/frames/${f.id}/archive`); ctx.go(); }
            }) }, 'Arquivar')]))));
  return el('div', { class: 'p-list' }, el('div', { class: 'p-row' },
    el('button', { type: 'button', class: 'p-btn p-btn--primary', onclick: importar }, 'Importar moldura'),
    el('button', { type: 'button', class: 'p-btn p-btn--outline', onclick: () => { sel.archived = !showArchived; ctx.go(); } }, showArchived ? 'Ver ativas' : 'Ver arquivadas'),
    el('a', { class: 'p-btn p-btn--ghost', href: '#/molduras' }, 'Editor avançado e biblioteca completa')),
  list.length ? el('div', { class: 'pz-gallery' }, cards) : empty(showArchived ? 'Nenhuma moldura arquivada.' : 'Nenhuma moldura cadastrada. Importe a primeira.'));
}

function historico(ctx, f) {
  ctx.api.get(`${P}/frames/${f.id}/history`).then((h) => sheet({ title: 'Histórico — ' + f.name, hideSubmit: true, cancel: 'Fechar', fields: [
    el('h3', {}, 'Versões'), el('ul', { class: 'p-steps' }, h.versions.map((v) => el('li', {}, `v${v.version} · ${brDateTime(v.createdAt)} · ${v.note || '—'} · ${v.adSlotsMapped} espaço(s) mapeado(s)`))),
    el('h3', {}, 'Eventos'), h.events.length ? el('ul', { class: 'p-steps' }, h.events.map((e) => el('li', {}, `${brDateTime(e.at)} · ${e.action.replace('platform.', '')}`))) : el('p', { class: 'p-muted' }, 'Sem eventos.')],
  onSubmit: async () => {} })).catch((e) => toast(errMsg(e), true));
}

// Modal ÚNICO de aplicação: escolher modo/quadras → ver resumo e prévia → "Confirmar e aplicar".
function aplicar(ctx, frame, chosen, mode0) {
  const allCourts = chosen.length ? chosen : [];
  const state = { mode: mode0, courts: new Set(allCourts.map((c) => c.id)), start: '', end: '', conflict: null, plan: null, busy: false };
  const summary = el('div', { class: 'p-list', 'aria-live': 'polite' });
  const choiceBox = el('div', { class: 'p-list' });
  const when = el('div', { class: 'p-fields' });
  const ids = () => (state.courts.size === allCourts.length ? 'all' : [...state.courts]);
  const bodyReq = (dryRun) => ({ frameId: frame.id, mode: state.mode, courtIds: ids(), start: state.start || null, end: state.end || null, conflict: state.conflict,
    dryRun, expectedRevisions: dryRun ? {} : Object.fromEntries((state.plan?.courts || []).map((c) => [c.courtId, c.revision])) });
  const refresh = async () => {
    when.replaceChildren(...(state.mode === 'schedule' ? [fld('Início', input('start', { type: 'date', value: state.start, onchange: (e) => { state.start = e.target.value; refresh(); } })),
      fld('Fim (inclusive)', input('end', { type: 'date', value: state.end, onchange: (e) => { state.end = e.target.value; refresh(); } }))] : []));
    if (!state.courts.size) { summary.replaceChildren(el('p', { class: 'p-banner' }, 'Selecione ao menos uma quadra.')); state.plan = null; return; }
    if (state.mode === 'schedule' && (!state.start || !state.end)) { summary.replaceChildren(el('p', { class: 'p-muted' }, 'Informe o período para ver o resumo.')); state.plan = null; return; }
    summary.replaceChildren(el('p', { class: 'p-loading' }, 'Calculando…'));
    try {
      state.plan = await ctx.api.post(`${P}/arenas/${ctx.S.arenaId}/personalization/apply`, bodyReq(true));
    } catch (e) { state.plan = null; summary.replaceChildren(el('p', { class: 'p-banner p-banner--bad' }, errMsg(e))); choiceBox.replaceChildren(); return; }
    renderPlan();
  };
  const renderPlan = () => {
    const p = state.plan;
    const needs = p.courts.filter((c) => c.needsChoice);
    choiceBox.replaceChildren();
    if (needs.length) {
      const opts = needs[0].needsChoice.options;
      choiceBox.append(el('p', { class: 'p-banner' }, needs[0].needsChoice.message + ' Escolha como proceder — nada é alterado sem a sua escolha.'),
        ...opts.map((o) => el('label', { class: 'p-check pz-choice' }, el('input', { type: 'radio', name: 'conflict', value: o.choice, checked: state.conflict === o.choice,
          onchange: () => { state.conflict = o.choice; refresh(); } }), el('span', {}, el('b', {}, o.label), el('small', {}, o.effects.join(' · '))))));
    }
    summary.replaceChildren(el('h3', {}, 'Resumo das alterações'), ...p.courts.map((c) => el('div', { class: 'pz-sum' }, el('b', {}, c.label),
      c.needsChoice ? el('p', { class: 'p-muted' }, 'Aguardando a sua escolha acima.') : el('ul', { class: 'p-steps' }, c.changes.map((x) => el('li', {}, x))),
      c.adsCarryOver && !c.adsCarryOver.ok ? el('p', { class: 'p-banner' }, c.adsCarryOver.message) : '',
      c.effectiveToday !== undefined && !c.needsChoice ? el('small', { class: 'p-muted' }, 'Efeito: a moldura efetiva hoje passa a valer após a sincronização da arena.') : '')));
  };
  const courtChecks = el('div', { class: 'p-list' }, allCourts.map((c) => el('label', { class: 'p-check' },
    el('input', { type: 'checkbox', checked: true, onchange: (e) => { e.target.checked ? state.courts.add(c.id) : state.courts.delete(c.id); state.conflict = null; refresh(); } }), c.label)));
  const modeRadios = el('div', { class: 'p-list' }, [['now', 'Aplicar agora'], ['schedule', 'Agendar período'], ['default', 'Definir como padrão']].map(([k, l]) =>
    el('label', { class: 'p-check' }, el('input', { type: 'radio', name: 'mode', value: k, checked: state.mode === k, onchange: () => { state.mode = k; state.conflict = null; refresh(); } }), l)));
  const dlg = sheet({ title: `Aplicar "${frame.name}"`, wide: true, submit: 'Confirmar e aplicar', fields: [
    el('div', { class: 'pz-apply' }, authImg(ctx, frame.imageUrl, { alt: frame.name, class: 'pz-thumb pz-thumb--lg' }), el('div', { class: 'p-list' },
      el('h3', {}, 'Quando'), modeRadios, when, el('h3', {}, 'Quadras'), courtChecks)),
    choiceBox, summary],
  onSubmit: async () => {
    if (!state.plan) throw new Error('Complete as opções para ver o resumo antes de confirmar.');
    if (state.plan.courts.some((c) => c.needsChoice)) throw new Error('Escolha como tratar a programação vigente antes de confirmar.');
    try {
      const r = await ctx.api.post(`${P}/arenas/${ctx.S.arenaId}/personalization/apply`, bodyReq(false));
      toast(r.applied.length ? `${r.message}` : 'Nada a alterar: as quadras já estavam assim.'); ctx.go();
    } catch (e) {
      if (e.status === 409) { await refresh(); throw new Error(errMsg(e) + ' Revise o resumo atualizado e confirme novamente.'); }
      throw new Error('Não foi possível aplicar: ' + errMsg(e));                            // nunca anuncia sucesso quando falha
    }
  } });
  dlg.dlg.querySelectorAll('input[name=mode]').forEach((r) => { r.checked = r.value === state.mode; });
  refresh();
}

// ------------------------------------------------------------------------------------------------ mapa visual dos 4 espaços
async function mapaEspacos(ctx, frameId, name, firstTime, then) {
  const data = await ctx.api.get(`${P}/frames/${frameId}/ad-slots`);
  const W = data.refWidth, H = data.refHeight;
  const slots = {};
  for (const s of data.slots) slots[s.slot] = { ...s.geometry };
  let source = 'custom'; let templateId = null; let revision = data.revision;
  const stage = el('div', { class: 'pz-stage', style: `aspect-ratio:${W}/${H}` });
  const img = authImg(ctx, `${P}/frames/${frameId}/image`, { alt: 'Moldura', class: 'pz-stage-img' });
  stage.append(img);
  const win = data.window;
  stage.append(el('div', { class: 'pz-window', style: `left:${win.x / W * 100}%;top:${win.y / H * 100}%;width:${win.w / W * 100}%;height:${win.h / H * 100}%`, title: 'Janela do vídeo (não pode ser coberta)' }));
  const boxes = {};
  const fields = el('div', { class: 'p-list' });
  const place = (n) => { const g = slots[n]; const b = boxes[n]; if (!g || !b) return; Object.assign(b.style, { left: g.x / W * 100 + '%', top: g.y / H * 100 + '%', width: g.w / W * 100 + '%', height: g.h / H * 100 + '%' }); };
  const drag = (n, mode) => (ev) => {
    ev.preventDefault(); const r = stage.getBoundingClientRect(); const g0 = { ...slots[n] }; const x0 = ev.clientX, y0 = ev.clientY;
    const mv = (e) => {
      const dx = (e.clientX - x0) / r.width * W, dy = (e.clientY - y0) / r.height * H; const g = slots[n];
      if (mode === 'move') { g.x = Math.round(Math.min(Math.max(0, g0.x + dx), W - g.w)); g.y = Math.round(Math.min(Math.max(0, g0.y + dy), H - g.h)); }
      else { g.w = Math.round(Math.min(Math.max(32, g0.w + dx), W - g.x)); g.h = Math.round(Math.min(Math.max(32, g0.h + dy), H - g.y)); }
      place(n); numbers(n);
    };
    const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); };
    window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
  };
  const numRows = {};
  const numbers = (n) => { const g = slots[n]; if (!g || !numRows[n]) return; for (const k of ['x', 'y', 'w', 'h']) numRows[n][k].value = g[k]; };
  const buildSlot = (n) => {
    if (!slots[n]) {                                                          // padrão: 4 colunas lado a lado, logo abaixo da janela do vídeo (sem sobreposição)
      const gap = Math.round(W * 0.02), w = Math.round((W - gap * 5) / 4), below = win.y + win.h + gap, h = Math.max(32, Math.min(Math.round(H * 0.08), H - below - gap));
      slots[n] = { x: gap + (n - 1) * (w + gap), y: Math.min(below, H - h - gap), w, h, padding: 8, radius: 16 };
    }
    if (!boxes[n]) {
      boxes[n] = el('div', { class: 'pz-box', tabindex: 0, onpointerdown: drag(n, 'move') }, el('span', {}, pad2(n)), el('i', { class: 'pz-handle', onpointerdown: (e) => { e.stopPropagation(); drag(n, 'size')(e); } }));
      stage.append(boxes[n]);
    }
    place(n);
  };
  const rebuildFields = () => {
    fields.replaceChildren(...SLOTS.map((n) => {
      numRows[n] = {}; const row = el('div', { class: 'pz-num' }, el('b', {}, 'Espaço ' + pad2(n)), ...['x', 'y', 'w', 'h'].map((k) => {
        const i = input('n' + n + k, { type: 'number', min: 0, max: k === 'x' || k === 'w' ? W : H, value: slots[n]?.[k] ?? '', 'aria-label': `Espaço ${n} ${k}`,
          onchange: (e) => { slots[n] = slots[n] || {}; slots[n][k] = Math.round(+e.target.value); buildSlot(n); } });
        numRows[n][k] = i; return el('label', {}, el('small', {}, k.toUpperCase()), i);
      })); return row;
    }));
  };
  SLOTS.forEach((n) => { if (slots[n]) buildSlot(n); });
  rebuildFields();
  const tplSel = select('tpl', [['', 'Usar modelo da arena…'], ...data.templates.map((t) => [t.id, t.name])], '');
  const addMissing = () => { SLOTS.forEach((n) => buildSlot(n)); rebuildFields(); };
  const s = sheet({ title: (firstTime ? 'Mapear espaços — ' : 'Espaços de publicidade — ') + name, wide: true, submit: 'Salvar espaços', fields: [
    el('p', { class: 'p-lead' }, 'Arraste e redimensione os quatro retângulos sobre a arte (a área tracejada é a janela do vídeo e não pode ser coberta). Mesmo layout? Reutilize as posições sem refazer.'),
    el('div', { class: 'pz-mapper' }, stage, el('div', { class: 'p-list' },
      el('div', { class: 'p-row' }, el('button', { type: 'button', class: 'p-btn p-btn--outline p-btn--sm', onclick: addMissing }, 'Criar os 4 espaços'),
        data.previousVersionHasMap ? el('button', { type: 'button', class: 'p-btn p-btn--outline p-btn--sm', onclick: () => { source = 'previous'; s.form.requestSubmit(); } }, 'Usar posições da moldura anterior') : ''),
      el('div', { class: 'p-row' }, tplSel, el('button', { type: 'button', class: 'p-btn p-btn--outline p-btn--sm', onclick: () => { templateId = tplSel.value; if (!templateId) return toast('Escolha um modelo.', true); source = 'template'; s.form.requestSubmit(); } }, 'Aplicar modelo')),
      fld('Salvar este conjunto como modelo da arena (opcional)', input('tplname', { maxlength: 80, placeholder: 'ex.: Layout vertical padrão' })), fields))],
  onSubmit: async (fd) => {
    const body = { expectedRevision: revision, source, slots: source === 'custom' ? SLOTS.filter((n) => slots[n]).map((n) => ({ slot: n, geometry: { padding: 8, radius: 16, ...slots[n] }, appearance: { fill: '#FFFFFF' } })) : [] };
    if (source === 'template') body.templateId = templateId;
    if (fd.get('tplname')) body.saveTemplateAs = fd.get('tplname');
    try { await ctx.api.put(`${P}/frames/${frameId}/ad-slots`, body); } catch (e) {
      source = 'custom';
      if (e.status === 409) { const fresh = await ctx.api.get(`${P}/frames/${frameId}/ad-slots`); revision = fresh.revision; throw new Error(errMsg(e)); }
      throw new Error(errMsg(e));
    }
    toast('Espaços salvos.'); ctx.go(); then?.();
  } });
}

// ------------------------------------------------------------------------------------------------ patrocinadores: 4 espaços + modal único
async function patrocinadores(ctx, ov, chosen) {
  const [camps, sponsors, frames] = await Promise.all([ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/sponsor-campaigns`), ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/sponsors`),
    ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/personalization/frames`)]);
  const ids = new Set(chosen.map((c) => c.id));
  const relevant = camps.filter((c) => c.courtIds.some((id) => ids.has(id)) && c.phase !== 'expired');
  const names = Object.fromEntries(ov.courts.map((c) => [c.id, c.label]));
  const tiles = SLOTS.map((n) => {
    const here = relevant.filter((c) => c.slot === n).sort((a, b) => a.start.localeCompare(b.start));
    const now = here.find((c) => c.phase === 'active') || here[0];
    return el('div', { class: 'pz-spot' + (now ? ' is-on' : '') },
      el('button', { type: 'button', class: 'pz-spot-main', onclick: () => campanha(ctx, ov, chosen, sponsors, frames, now || { slot: n }) },
        el('b', {}, 'Espaço ' + pad2(n)), now ? [el('strong', {}, now.sponsor.name), phaseBadge(now.phase), el('small', {}, `${brDate(now.start)} → ${brDate(now.end)}`),
          el('small', { class: 'p-muted' }, now.courtIds.map((i) => names[i]).filter(Boolean).join(', '))] : el('span', { class: 'p-muted' }, 'Disponível — clique para cadastrar')),
      here.length > 1 ? el('small', { class: 'p-muted' }, `+${here.length - 1} programada(s)`) : '', here.slice(1).map((c) => el('button', { type: 'button', class: 'pz-mini', onclick: () => campanha(ctx, ov, chosen, sponsors, frames, c) },
        `${c.sponsor.name} · ${brDate(c.start)}`)));
  });
  const hist = camps.filter((c) => c.phase === 'expired' || c.phase === 'suspended' || c.phase === 'draft');
  return el('div', { class: 'p-list' }, el('p', { class: 'p-lead' }, 'A moldura é só a identidade visual. A publicidade é uma camada separada em quatro espaços; ela acompanha a troca de moldura enquanto houver posições compatíveis.'),
    el('div', { class: 'pz-spots' }, tiles),
    section('Histórico e situação', hist.length ? el('div', { class: 'p-list' }, hist.map((c) => el('div', { class: 'p-item' },
      el('div', { class: 'p-grow' }, el('b', {}, `${c.sponsor.name} · Espaço ${pad2(c.slot)}`), el('div', { class: 'p-muted' }, `${brDate(c.start)} → ${brDate(c.end)}`)), phaseBadge(c.phase),
      el('button', { type: 'button', class: 'p-btn p-btn--outline p-btn--sm', onclick: () => campanha(ctx, ov, chosen, sponsors, frames, c) }, 'Abrir')))) : el('p', { class: 'p-muted' }, 'Nenhuma campanha encerrada, suspensa ou em rascunho.')));
}

function campanha(ctx, ov, chosen, sponsors, frames, c) {
  const editing = !!c.id;
  const today = ov.today;
  const state = { sponsorId: c.sponsor?.id || '', assetId: c.assetId || '', placement: { scale: 1, dx: 0, dy: 0, trim: false, trimTolerance: 8, background: null, ...(c.placement || {}) },
    courts: new Set(editing ? c.courtIds : chosen.map((x) => x.id)), revision: c.revision };
  const frame = (chosen[0]?.effective?.frame) || null;
  const frameInfo = frames.find((f) => f.id === frame?.id);
  const prev = el('img', { class: 'pz-preview pz-preview--slot', alt: 'Prévia da composição', hidden: true });
  const prevNote = el('small', { class: 'p-muted' });
  const summary = el('div', { class: 'pz-sum' });
  let prevTimer = null;
  const spons = el('input', { class: 'p-input', name: 'sponsorName', list: 'pz-sponsors', maxlength: 120, required: true, placeholder: 'Nome do patrocinador', value: c.sponsor?.name || '', autocomplete: 'off' });
  const dl = el('datalist', { id: 'pz-sponsors' }, sponsors.map((s) => el('option', { value: s.name })));
  const logoPick = imagePicker('logo', { name: 'logo', onChange: () => schedulePreview() });
  const chosenLogo = () => (logoPick.ready() ? logoPick.value() : { file: null, fit: 'none' });
  const start = input('start', { type: 'date', required: true, value: c.start || today });
  const end = input('end', { type: 'date', value: editing ? (c.end || '') : addDays(today, 30) });
  const noEnd = el('input', { type: 'checkbox', name: 'noEnd', checked: editing && c.end === null });
  const ctl = (k, label, min, max, step) => { const i = el('input', { type: 'range', min, max, step, value: state.placement[k], 'aria-label': label, oninput: (e) => { state.placement[k] = +e.target.value; schedulePreview(); } }); return fld(label, i); };
  const trim = el('input', { type: 'checkbox', checked: state.placement.trim, onchange: (e) => { state.placement.trim = e.target.checked; schedulePreview(); } });
  const resetBtn = el('button', { type: 'button', class: 'p-btn p-btn--ghost p-btn--sm', onclick: () => { state.placement = { scale: 1, dx: 0, dy: 0, trim: false, trimTolerance: 8, background: null }; dlg.dlg.querySelectorAll('input[type=range]').forEach((r, i) => { r.value = [1, 0, 0][i]; }); trim.checked = false; schedulePreview(); } }, 'Restaurar ajuste original');
  const courtBoxes = el('div', { class: 'p-row' }, ov.courts.map((x) => el('label', { class: 'p-check' }, el('input', { type: 'checkbox', checked: state.courts.has(x.id),
    onchange: (e) => { e.target.checked ? state.courts.add(x.id) : state.courts.delete(x.id); schedulePreview(); } }), x.label)));
  const notes = el('textarea', { class: 'p-input', name: 'notes', maxlength: 500, rows: 2 }, c.notes || '');
  const enabled = el('input', { type: 'checkbox', name: 'enabled', checked: editing ? c.enabled : true });
  const draftBox = el('input', { type: 'checkbox', name: 'draft', checked: !!c.draft });

  async function ensureSponsorAsset() {                                     // biblioteca (não publica): cria patrocinador/logo quando necessário
    const name = spons.value.trim();
    let sp = sponsors.find((s) => s.name.toLowerCase() === name.toLowerCase());
    if (!sp) { sp = await ctx.api.post(`${P}/arenas/${ctx.S.arenaId}/sponsors`, { name }); sponsors.push(sp); }
    state.sponsorId = sp.id;
    if (logoPick.value().file && !logoPick.ready()) throw new Error(logoPick.blocker());
    if (chosenLogo().file) {
      const fd = new FormData(); fd.set('file', chosenLogo().file); fd.set('fit', chosenLogo().fit);
      const a = await ctx.api.form('POST', `${P}/sponsors/${sp.id}/assets`, fd);
      state.assetId = a.id; logoPick.reset();
      if (a.shrunk) toast('Logo reduzida proporcionalmente ao limite; o original foi preservado.');
    } else if (!state.assetId || sp.id !== c.sponsor?.id) {
      state.assetId = sp.currentAsset?.id || '';
    }
    if (!state.assetId) throw new Error('Envie a logo do patrocinador.');
  }
  const refreshPreview = async () => {
    const f = frameInfo;
    if (!f || !f.supportsAds) { prevNote.textContent = 'A moldura efetiva não tem espaços mapeados: use "Espaços" na aba Molduras para habilitar a publicidade.'; return; }
    if (!state.assetId && !chosenLogo().file) { prevNote.textContent = 'Envie a logo para ver a prévia.'; return; }
    try {
      if (chosenLogo().file || !state.assetId) await ensureSponsorAsset();
      prev.src = await ctx.api.blobUrl(`${P}/arenas/${ctx.S.arenaId}/sponsor-campaigns/preview`, { frameId: f.id, courtId: chosen[0].id,
        draft: { slot: c.slot, assetId: state.assetId, placement: state.placement } });
      prev.hidden = false;
      prevNote.textContent = 'Prévia gerada pelo mesmo compositor da produção.';
    } catch (e) { prevNote.textContent = 'Prévia indisponível: ' + errMsg(e); }
  };
  const renderSummary = () => {
    const names = ov.courts.filter((x) => state.courts.has(x.id)).map((x) => x.label).join(', ') || 'nenhuma';
    const s0 = start.value; const when = s0 <= today ? 'A publicidade começa a aparecer nos próximos replays, assim que a arena sincronizar.' : `A publicidade começa a aparecer em ${brDate(s0)} (já programada no servidor).`;
    summary.replaceChildren(el('h3', {}, 'Resumo'), el('ul', { class: 'p-steps' }, el('li', {}, `Patrocinador: ${spons.value || '—'}`), el('li', {}, `Quadras: ${names}`), el('li', {}, `Posição: Espaço ${pad2(c.slot)}`),
      el('li', {}, `Período: ${brDate(s0)} → ${noEnd.checked ? 'sem prazo' : brDate(end.value)}`), el('li', {}, when)));
  };
  const schedulePreview = () => { renderSummary(); clearTimeout(prevTimer); prevTimer = setTimeout(refreshPreview, 350); };
  [spons, start, end, noEnd].forEach((x) => x.addEventListener('input', renderSummary));
  const actionsRow = editing ? el('div', { class: 'p-row' },
    el('button', { type: 'button', class: 'p-btn p-btn--outline p-btn--sm', onclick: ctx.guard(async () => {
      const n = prompt('Novo encerramento (AAAA-MM-DD) — deixe vazio para sem prazo:', c.end || '');
      if (n === null) return; await ctx.api.post(`${P}/sponsor-campaigns/${c.id}/renew`, { expectedRevision: state.revision, end: n || null, noEnd: !n }); toast('Prazo renovado.'); dlg.close(); ctx.go();
    }) }, 'Renovar prazo'),
    el('button', { type: 'button', class: 'p-btn p-btn--outline p-btn--sm', onclick: ctx.guard(async () => {
      await ctx.api.post(`${P}/sponsor-campaigns/${c.id}/${c.enabled ? 'suspend' : 'resume'}`, { expectedRevision: state.revision }); toast(c.enabled ? 'Campanha suspensa.' : 'Campanha retomada.'); dlg.close(); ctx.go();
    }) }, c.enabled ? 'Suspender' : 'Retomar')) : '';
  const dlg = sheet({ title: editing ? `Espaço ${pad2(c.slot)} — ${c.sponsor.name}` : `Nova publicidade — Espaço ${pad2(c.slot)}`, wide: true, submit: 'Confirmar e aplicar', fields: [
    el('div', { class: 'pz-camp' }, el('div', { class: 'p-list' },
      fld('Patrocinador', spons, 'Escolha um já cadastrado ou digite um novo nome.'), dl,
      fldBox('Logo (PNG, JPEG ou WEBP)', logoPick, editing ? 'Envie uma nova imagem para trocar a logo sem criar outra campanha.' : 'Obrigatória para um novo patrocinador.'),
      el('div', { class: 'p-fields' }, fld('Data inicial', start), fld('Data final (inclusiva)', end)), el('label', { class: 'p-check' }, noEnd, 'Sem prazo de encerramento'),
      fld('Quadras', courtBoxes), el('h3', {}, 'Ajuste visual da logo'), el('p', { class: 'p-muted' }, 'Logos quadradas, horizontais ou verticais são ajustadas automaticamente ao espaço, sem deformar e centralizadas. Use os controles só para refinar; a prévia ao lado é gerada pelo mesmo compositor da produção.'), ctl('scale', 'Tamanho (proporcional)', 0.2, 1, 0.05), ctl('dx', 'Posição horizontal', -0.5, 0.5, 0.05), ctl('dy', 'Posição vertical', -0.5, 0.5, 0.05),
      el('label', { class: 'p-check' }, trim, 'Remover margens externas da logo (reversível; só na composição, o original não muda)'), resetBtn, actionsRow,
      el('details', { class: 'pz-tech' }, el('summary', {}, 'Opções avançadas'), fld('Observações administrativas', notes), el('label', { class: 'p-check' }, enabled, 'Campanha ativa (desmarque para suspender)'),
        el('label', { class: 'p-check' }, draftBox, 'Salvar como rascunho (não aparece nos replays)'),
        editing ? el('small', {}, `Revisão: ${c.revision} · Campanha: ${c.id}`) : '')),
    el('div', { class: 'p-list' }, prev, prevNote, summary))],
  onSubmit: async () => {
    if (!state.courts.size) throw new Error('Selecione ao menos uma quadra.');
    try {
      await ensureSponsorAsset();
      const common = { assetId: state.assetId, courtIds: state.courts.size === ov.courts.length ? 'all' : [...state.courts], start: start.value, end: noEnd.checked ? null : (end.value || null),
        noEnd: noEnd.checked, enabled: enabled.checked, draft: draftBox.checked, notes: notes.value, placement: state.placement };
      if (editing) await ctx.api.patch(`${P}/sponsor-campaigns/${c.id}`, { expectedRevision: state.revision, ...common });
      else await ctx.api.post(`${P}/arenas/${ctx.S.arenaId}/sponsor-campaigns`, { sponsorId: state.sponsorId, slot: c.slot, ...common });
      toast('Publicidade salva no servidor central. A arena confirma quando sincronizar.'); ctx.go();
    } catch (e) {
      if (e.status === 409 && e.detail?.code === 'version_conflict' && editing) {
        const fresh = await ctx.api.get(`${P}/sponsor-campaigns/${c.id}`); state.revision = fresh.revision;
        throw new Error(errMsg(e));                                           // dados recarregados; o usuário confirma de novo
      }
      throw new Error(errMsg(e));
    }
  } });
  renderSummary(); schedulePreview();
}

// ------------------------------------------------------------------------------------------------ próximo passo guiado após importar
function proximoPasso(ctx, frame, chosen) {
  sheet({ title: 'Moldura pronta', hideSubmit: true, cancel: 'Agora não', fields: [
    el('p', { class: 'p-lead' }, `"${frame.name}" foi importada e os espaços foram salvos. O que deseja fazer agora?`),
    el('div', { class: 'pz-flow' },
      el('button', { type: 'button', class: 'p-btn p-btn--primary', onclick: () => aplicar(ctx, frame, chosen, 'now') }, 'Aplicar agora'),
      el('button', { type: 'button', class: 'p-btn p-btn--outline', onclick: () => aplicar(ctx, frame, chosen, 'schedule') }, 'Agendar período'),
      el('button', { type: 'button', class: 'p-btn p-btn--outline', onclick: () => aplicar(ctx, frame, chosen, 'default') }, 'Definir como padrão')),
    el('p', { class: 'p-muted' }, 'Nada é enviado às quadras sem a sua confirmação no resumo; a arena confirma quando sincronizar.')],
  onSubmit: async () => {} });
}

// ------------------------------------------------------------------------------------------------ agenda: trocas programadas + agendar + agenda automática
async function agenda(ctx, ov, chosen) {
  const frames = (await ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/personalization/frames`)).filter((f) => f.applicable && !f.archived);
  const agendar = () => {
    if (!frames.length) return toast('Importe uma moldura 1080×1920 primeiro.', true);
    const pick = select('frameId', frames.map((f) => [f.id, f.name]), frames[0].id);
    sheet({ title: 'Agendar período', submit: 'Continuar', fields: [el('p', { class: 'p-lead' }, 'Escolha a moldura; no próximo passo defina as datas e veja o resumo antes de confirmar.'), fld('Moldura', pick)],
      onSubmit: async (fd) => { const f = frames.find((x) => x.id === fd.get('frameId')); setTimeout(() => aplicar(ctx, f, chosen, 'schedule'), 0); } });
  };
  const rows = chosen.map((c) => {
    const f = c.effective?.frame;
    return el('div', { class: 'p-item' }, el('div', { class: 'p-grow' }, el('b', {}, c.label),
      el('div', { class: 'p-muted' }, f ? `Hoje: ${f.name} (${c.effective.source === 'seasonal' ? 'programada' : 'padrão'})` : 'Sem moldura efetiva'),
      el('div', { class: 'p-muted' }, c.nextChange ? `Próxima troca: ${brDate(c.nextChange.date)} → ${c.nextChange.frame?.name || 'moldura padrão'}` : 'Nenhuma troca programada.')), syncBadge(c.sync || {}));
  });
  const legacy = await vibeScheduleSection(ctx, chosen, await ctx.api.get(`${P}/frames?arenaId=${ctx.S.arenaId}`)).catch(() => null);
  return el('div', { class: 'p-list' },
    el('p', { class: 'p-lead' }, 'Troque a moldura por período (ex.: Natal, Ano Novo) e acompanhe o que cada quadra vai exibir. Todas as alterações passam por um resumo e pela sua confirmação.'),
    el('div', { class: 'p-row' }, el('button', { type: 'button', class: 'p-btn p-btn--primary', onclick: agendar }, 'Agendar período'),
      el('a', { class: 'p-btn p-btn--outline', href: BASE + '/molduras' }, 'Escolher moldura na galeria')),
    section('Situação por quadra', rows.length ? el('div', { class: 'pz-agenda-list' }, rows) : empty('Nenhuma quadra selecionada.')),
    legacy ? section('Agenda automática por datas', legacy) : '');
}
export { moldurasLogos as personalizacao };
