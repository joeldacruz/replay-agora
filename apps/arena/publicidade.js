// Patrocinadores da moldura (App da Arena, somente arena_admin): 4 espaços, formulário único com prévia automática e "Salvar e publicar".
// Tudo é feito pela API da arena (/api/arena/{id}/ads), que reutiliza as tabelas ad_* e o compositor. Mapa de espaços, molduras e enquadramento
// ficam exclusivamente no Portal DEV: esta tela nem os conhece. A confirmação de "Publicado" só aparece com o recibo real do agente.
import { el, icon, pill, toast, sheet, confirmSheet, fld, input } from './kit.js';

const dBR = (iso) => (iso ? iso.split('-').reverse().join('/') : '');
const KIND = { published: 'ok', waiting: 'warn', failed: 'bad', incompatible: 'bad', scheduled: '', available: '', fixed: '', unmapped: '' };
const POLL_MS = 5000, POLL_MAX = 36;                       // acompanha o recibo do agente por até ~3 min após publicar

export async function publicidade(ctx) {
  if (!ctx.isAdmin()) {
    return ctx.page({ title: 'Patrocinadores', back: '/gestao', content: el('div', { class: 'g-card g-empty' }, 'Somente gestores (administradores da arena) podem alterar os patrocinadores da moldura.') });
  }
  const url = ctx.base() + '/ads';
  const logos = new Map();                                  // campaignId:revision → URL do blob (a logo exige o token, não pode ir em <img src>)
  let data = await ctx.api.get(url + '/overview');
  let known = await ctx.api.get(url + '/sponsors');
  let polls = 0, timer = null, watching = new Set();

  async function logoUrl(e) {
    const k = e.id + ':' + e.revision;
    if (!logos.has(k)) logos.set(k, URL.createObjectURL(await (await ctx.api.get(e.logoUrl)).blob()));
    return logos.get(k);
  }
  const alive = () => document.body.contains(host);

  // ---------------------------------------------------------------- cartão de um espaço
  function card(s) {
    const e = s.current;
    const head = el('div', { class: 'ad-head' }, el('strong', {}, `Espaço ${s.slot}`), pill(s.label, KIND[s.state] || ''));
    const body = el('div', { class: 'ad-body' });
    const actions = el('div', { class: 'g-more' });
    if (e) {
      const thumb = el('div', { class: 'ad-logo', role: 'img', 'aria-label': 'Logo de ' + e.sponsor.name });
      logoUrl(e).then((u) => thumb.append(el('img', { src: u, alt: '' }))).catch(() => thumb.append(icon('alert')));
      const validity = e.noEnd ? `Desde ${dBR(e.start)} · sem prazo` : `${dBR(e.start)} a ${dBR(e.end)}`;
      const info = el('div', { class: 'ad-info' }, el('strong', {}, e.sponsor.name), el('small', {}, validity),
        el('small', {}, 'Quadras: ' + (e.courts.length === data.courts.length ? 'todas' : e.courts.map((c) => c.label).join(', '))),
        e.expiringSoon ? pill(e.daysLeft === 0 ? 'Vence hoje' : `Vence em ${e.daysLeft} ${e.daysLeft === 1 ? 'dia' : 'dias'}`, 'warn') : '',
        s.state === 'waiting' ? el('small', { class: 'ad-hint' }, 'Aguardando o agente da quadra confirmar o recebimento. Nada precisa ser reiniciado.') : '',
        s.state === 'failed' ? el('small', { class: 'ad-hint ad-hint--bad' }, 'O agente informou falha ao aplicar. Salve novamente ou fale com o suporte.') : '');
      body.append(thumb, info);
      actions.append(btn('Trocar', () => form(s, e)), btn('Renovar', () => renew(e)), btn('Remover', () => remove(e), 'ghost'));
    } else if (s.state === 'fixed') {
      body.append(el('p', { class: 'g-lead' }, 'Esta moldura já traz ' + [...new Set(Object.values(s.fixed))].map((n) => '“' + n + '”').join(', ') + ' desenhado na arte. Para trocar por uma logo independente, fale com a equipe do Replay Agora.'));
    } else if (s.state === 'unmapped') {
      body.append(el('p', { class: 'g-lead' }, 'Este espaço não existe na moldura atual das quadras.'));
    } else {
      body.append(el('p', { class: 'g-lead' }, s.next ? 'Livre hoje. Há um patrocinador agendado para começar.' : 'Nenhum patrocinador neste espaço. A moldura segue sem logo aqui.'));
      actions.append(el('button', { class: 'g-btn g-btn--primary g-btn--sm', type: 'button', onclick: () => form(s, null) }, icon('plus', { size: 18 }), s.next ? 'Agendar outro período' : 'Cadastrar patrocinador'));
    }
    const nx = s.next;
    if (nx) body.append(el('div', { class: 'ad-next' }, el('span', { class: 'ad-next-txt' }, icon('court', { size: 16 }), `Agendado: ${nx.sponsor.name} · ${dBR(nx.start)}${nx.noEnd ? '' : ' a ' + dBR(nx.end)}`),
      el('span', { class: 'g-more' }, btn('Trocar', () => form(s, nx)), btn('Renovar', () => renew(nx)), btn('Remover', () => remove(nx), 'ghost'))));
    return el('article', { class: 'g-card ad-card', 'data-slot': s.slot, 'data-state': s.state }, head, body, actions.children.length ? actions : '');
  }
  const btn = (t, fn, kind = 'outline') => el('button', { class: `g-btn g-btn--${kind} g-btn--sm`, type: 'button', onclick: fn }, t);

  const host = el('div', { class: 'g-stack' });
  function draw() {
    host.replaceChildren(
      el('p', { class: 'g-card ad-intro' }, 'Até quatro patrocinadores aparecem na moldura dos replays. Salvar publica e sincroniza sozinho, sem reiniciar nada. Ao fim do prazo o espaço volta a ficar disponível.'),
      data.unsupportedCourts.length ? el('div', { class: 'g-alert' }, icon('alert'), el('span', {}, 'Sem patrocínio nesta tela: ' + data.unsupportedCourts.map((c) => c.label).join(', ') + ' (ainda não conectada ao agente de moldura).')) : '',
      el('div', { class: 'ad-grid', 'aria-live': 'polite' }, data.slots.map(card)));
  }

  // ---------------------------------------------------------------- acompanhamento do recibo real do agente
  function watch(slot) {
    watching.add(slot); polls = 0; clearTimeout(timer);
    const tick = async () => {
      if (!alive()) return;
      try {
        data = await ctx.api.get(url + '/overview'); draw();
        for (const n of [...watching]) {
          const st = data.slots.find((x) => x.slot === n)?.state;
          if (st === 'published') { watching.delete(n); toast(`Espaço ${n} publicado — confirmado pelo agente da quadra`); }
          else if (st === 'failed') { watching.delete(n); toast(`Espaço ${n}: o agente informou falha ao aplicar`, true); }
          else if (!['waiting'].includes(st)) watching.delete(n);
        }
      } catch { /* tenta de novo */ }
      if (watching.size && ++polls < POLL_MAX) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, 2500);
  }
  async function refresh() { data = await ctx.api.get(url + '/overview'); known = await ctx.api.get(url + '/sponsors'); draw(); }

  // ---------------------------------------------------------------- formulário único (cadastrar ou trocar)
  function form(s, e) {
    const editing = !!e;
    const avail = new Set(editing ? data.courts.map((c) => c.id) : s.availableCourtIds);
    const picked = new Set(editing ? e.courtIds : [...avail]);
    const today = data.today;
    const dl = el('datalist', { id: 'ad-known' }, known.map((k) => el('option', { value: k.name })));
    const name = input('sponsorName', { required: true, minlength: 2, maxlength: 120, list: 'ad-known', autocomplete: 'off', value: e?.sponsor.name || '', placeholder: 'Ex.: Aura Odontologia' });
    const file = input('file', { type: 'file', accept: 'image/png,image/jpeg,image/webp' });
    const courts = el('div', { class: 'ad-courts' }, data.courts.map((c) => el('label', { class: 'g-check' },
      el('input', { type: 'checkbox', name: 'court', value: c.id, checked: picked.has(c.id) && avail.has(c.id), disabled: !avail.has(c.id) }), c.label + (avail.has(c.id) ? '' : ' (indisponível)'))));
    const start = input('start', { type: 'date', required: true, value: e?.start || today, min: editing ? null : today });
    const end = input('end', { type: 'date', value: e && !e.noEnd ? e.end : '', min: today });
    const noEnd = el('input', { type: 'checkbox', name: 'noEnd', checked: e ? e.noEnd : false });
    const syncEnd = () => { end.disabled = noEnd.checked; end.required = !noEnd.checked; };
    noEnd.addEventListener('change', syncEnd); syncEnd();
    const pv = el('div', { class: 'ad-preview', 'aria-live': 'polite' }, el('small', {}, 'A prévia aparece aqui assim que você escolher a logo.'));
    const pvStatus = el('small', { class: 'ad-pv-status' });

    // prévia automática (sem gravar nada) — recalculada ao mudar nome, logo ou quadra
    let seq = 0, deb = null, pvUrl = null;
    const preview = async (f) => {
      const mine = ++seq;
      const k = known.find((x) => x.name.toLowerCase() === name.value.trim().toLowerCase());
      const upload = file.files[0];
      const court = [...f.querySelectorAll('[name=court]:checked')][0]?.value || data.courts.find((c) => avail.has(c.id))?.id;
      if (!court || (!upload && !k && !editing)) { pv.replaceChildren(el('small', {}, 'A prévia aparece aqui assim que você escolher a logo.')); return; }
      const fd = new FormData(); fd.set('slot', s.slot); fd.set('courtId', court); fd.set('day', start.value || today);
      if (upload) fd.set('file', upload); else if (k) fd.set('sponsorId', k.id);
      else if (editing) { /* sem upload: usa a logo atual */ fd.set('sponsorId', e.sponsor.id); }
      pvStatus.textContent = 'Gerando prévia…';
      try {
        const blob = await (await ctx.api.form('POST', url + '/preview', fd)).blob();
        if (mine !== seq) return;
        if (pvUrl) URL.revokeObjectURL(pvUrl); pvUrl = URL.createObjectURL(blob);
        pv.replaceChildren(el('img', { src: pvUrl, alt: `Prévia da moldura com a logo no espaço ${s.slot}` })); pvStatus.textContent = '';
      } catch (x) { if (mine === seq) { pv.replaceChildren(el('small', { class: 'g-err' }, x.message)); pvStatus.textContent = ''; } }
    };
    const later = (f) => { clearTimeout(deb); deb = setTimeout(() => preview(f), 350); };

    const sh = sheet({
      title: editing ? `Trocar — espaço ${s.slot}` : `Cadastrar — espaço ${s.slot}`, submit: 'Salvar e publicar',
      fields: [dl, fld('Nome do patrocinador', name), fld('Logo', file, editing ? 'Opcional: sem arquivo novo, mantém a logo atual. PNG, JPG ou WebP; o desenho, as cores e a transparência são preservados e a logo é ajustada ao espaço sem distorcer.' : 'PNG, JPG ou WebP. Fundo transparente é preservado e a logo é ajustada ao espaço sem distorcer.'),
        el('fieldset', { class: 'ad-fs' }, el('legend', {}, 'Quadras'), courts),
        el('div', { class: 'g-grid2' }, fld('Início', start), fld('Fim', end)),
        el('label', { class: 'g-check' }, noEnd, 'Prazo indeterminado (sem data final)'),
        el('div', { class: 'ad-pv-wrap' }, el('strong', {}, 'Prévia'), pv, pvStatus)],
      onSubmit: async (fdForm) => {
        const ids = fdForm.getAll('court');
        if (!ids.length) throw new Error('Selecione ao menos uma quadra.');
        if (!editing && !file.files[0] && !known.some((x) => x.name.toLowerCase() === name.value.trim().toLowerCase())) throw new Error('Envie a logo do novo patrocinador.');
        const out = new FormData();
        out.set('sponsorName', name.value.trim()); out.set('courtIds', ids.length === avail.size && !editing ? 'all' : ids.join(','));
        out.set('start', start.value); out.set('noEnd', noEnd.checked ? 'true' : 'false'); if (!noEnd.checked) out.set('end', end.value);
        if (file.files[0]) out.set('file', file.files[0]);
        if (editing) { out.set('expectedRevision', e.revision); await ctx.api.form('PUT', `${url}/campaigns/${e.id}`, out); }
        else await ctx.api.form('POST', `${url}/slots/${s.slot}/publish`, out);
        toast('Salvo. Aguardando o agente da quadra confirmar…');
        await refresh(); watch(s.slot);
      },
    });
    const f = sh.dlg.querySelector('form');
    [name, file, start].forEach((n) => n.addEventListener('change', () => later(f)));
    name.addEventListener('input', () => later(f)); courts.addEventListener('change', () => later(f));
    sh.dlg.addEventListener('close', () => { clearTimeout(deb); seq++; if (pvUrl) URL.revokeObjectURL(pvUrl); }, { once: true });
    if (editing) later(f);
  }

  // ---------------------------------------------------------------- renovar / remover
  function renew(e) {
    const today = data.today;
    const end = input('end', { type: 'date', min: today, value: e.noEnd ? '' : e.end, required: !e.noEnd });
    const noEnd = el('input', { type: 'checkbox', name: 'noEnd', checked: e.noEnd });
    noEnd.addEventListener('change', () => { end.disabled = noEnd.checked; end.required = !noEnd.checked; }); end.disabled = e.noEnd;
    sheet({ title: `Renovar — ${e.sponsor.name}`, submit: 'Renovar e publicar', fields: [el('p', { class: 'g-lead' }, e.noEnd ? 'Hoje este patrocínio não tem data final.' : `Vale até ${dBR(e.end)}.`),
      fld('Nova data final', end), el('label', { class: 'g-check' }, noEnd, 'Prazo indeterminado')],
    onSubmit: async () => {
      await ctx.api.post(`${url}/campaigns/${e.id}/renew`, noEnd.checked ? { expectedRevision: e.revision, noEnd: true } : { expectedRevision: e.revision, end: end.value });
      toast('Renovado. Aguardando o agente da quadra confirmar…'); await refresh(); watch(e.slot);
    } });
  }
  async function remove(e) {
    if (!(await confirmSheet(`Remover ${e.sponsor.name} do espaço ${e.slot}? A logo continua cadastrada para reutilizar.`, 'Remover'))) return;
    try { await ctx.api.del(`${url}/campaigns/${e.id}?expectedRevision=${e.revision}`); toast('Removido. O espaço volta a ficar disponível.'); await refresh(); watch(e.slot); }
    catch (x) { toast(x.message, true); }
  }

  draw();
  ctx.page({ title: 'Patrocinadores da moldura', back: '/gestao', content: host });
  if (data.slots.some((s) => s.state === 'waiting')) data.slots.filter((s) => s.state === 'waiting').forEach((s) => watching.add(s.slot)), watch([...watching][0]);
}
