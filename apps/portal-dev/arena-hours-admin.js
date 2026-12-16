// Expediente e opcoes de busca do jogador, sem alterar captura nem acesso historico.
import { el, toast } from './kit.js';
const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
const LABELS = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo'];
const RX = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/;
const t = (name, value = '') => el('input', { type: 'time', 'aria-label': name, value, class: 'p-input', style: 'max-width:135px' });

export async function arenaHoursPanel(ctx, arena) {
  const [data, courts] = await Promise.all([
    ctx.api.get(`/api/platform/arenas/${arena.id}/open-hours`),
    ctx.api.get(`/api/platform/arenas/${arena.id}/courts`)
  ]);
  const activeCourts = courts.filter(c => c.status !== 'inactive');
  const form = el('form', { class: 'p-form', style: 'padding:0' });
  const controls = DAYS.map((key, i) => {
    const d = data.days?.[key] || { enabled: false, opens: '', closes: '', breaks: [] };
    const check = el('input', { type: 'checkbox', checked: d.enabled, 'aria-label': `${LABELS[i]} aberto` });
    const start = t(`Abertura ${LABELS[i]}`, d.opens);
    const end = t(`Fechamento ${LABELS[i]}`, d.closes);
    const second = d.breaks?.[0];
    const secondCheck = el('input', { type: 'checkbox', checked: Boolean(second), 'aria-label': `Segundo período ${LABELS[i]}` });
    const start2 = t(`Segunda abertura ${LABELS[i]}`, second?.opens || '');
    const end2 = t(`Segundo fechamento ${LABELS[i]}`, second?.closes || '');
    const secondHours = el('span', { style: 'gap:8px;flex-wrap:wrap;align-items:center' }, start2, end2);
    const update = () => {
      start.disabled = end.disabled = !check.checked;
      secondCheck.disabled = !check.checked;
      start2.disabled = end2.disabled = !check.checked || !secondCheck.checked;
      secondHours.style.display = check.checked && secondCheck.checked ? 'inline-flex' : 'none';
    };
    check.addEventListener('change', update);
    secondCheck.addEventListener('change', update);
    update();
    form.append(el('div', { class: 'p-row', style: 'display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:7px 0;border-bottom:1px solid #ddd' },
      el('label', { style: 'min-width:115px' }, check, ' ', LABELS[i]),
      start, end,
      el('label', { style: 'white-space:nowrap' }, secondCheck, ' Segundo período'), secondHours));
    return { key, check, start, end, secondCheck, start2, end2, update };
  });
  const startAll = t('Abertura para todos os dias');
  const endAll = t('Fechamento para todos os dias');
  const applyAll = el('button', { type: 'button', class: 'p-btn p-btn--outline p-btn--sm', onclick: () => {
    if (!RX.test(startAll.value) || !RX.test(endAll.value)) { toast('Informe abertura e fechamento para todos os dias.', true); return; }
    for (const c of controls) {
      c.check.checked = true; c.start.value = startAll.value; c.end.value = endAll.value;
      c.secondCheck.checked = false; c.start2.value = ''; c.end2.value = ''; c.update();
    }
    toast('Horário preenchido nos sete dias. Clique em Salvar expediente.');
  } }, 'Usar em todos os dias');
  const courtRows = activeCourts.map(c => {
    const current = Number(data.courtSearchSteps?.[c.id] ?? data.searchStepMinutes) || 60;
    const resolution = el('select', { class: 'p-input', 'aria-label': `Intervalo de busca — ${c.label}`, style: 'max-width:205px' },
      el('option', { value: '60' }, 'Normal — 60 minutos'),
      el('option', { value: '30' }, 'Quebrado — 30 minutos'),
      el('option', { value: '15' }, 'Quebrado — 15 minutos'));
    resolution.value = String([15, 30, 60].includes(current) ? current : 60);
    return { id: c.id, name: c.label, resolution };
  });
  const perCourt = el('div', { class: 'p-list', style: 'display:grid;gap:8px;padding:8px 0' },
    ...courtRows.map(c => el('div', { class: 'p-row', style: 'display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:8px;border:1px solid #ddd;border-radius:8px' },
      el('strong', { style: 'min-width:105px' }, c.name), c.resolution)));

  form.prepend(
    el('p', { class: 'p-muted' }, 'Dias desmarcados = fechado. Para uma pausa, marque Segundo período (ex.: 08:00–12:00 e 14:00–22:00). Fechamento igual ou anterior à abertura indica madrugada seguinte.'),
    el('div', { class: 'p-row', style: 'display:flex;gap:8px;align-items:end;flex-wrap:wrap' },
      el('label', {}, 'Abertura', startAll), el('label', {}, 'Fechamento', endAll), applyAll),
    el('h3', {}, 'Intervalo de busca por quadra'),
    el('p', { class: 'p-muted' }, 'Cada quadra define sua pesquisa: normal (60 min), quebrado (30 min) ou quebrado (15 min). Quando o jogador seleciona Todas, a busca fica em 60 minutos.'),
    perCourt,
    el('p', { class: 'p-muted' }, `Fuso: ${data.timezone}. A configuracao de busca nao altera o horario de funcionamento nem a gravacao.`)
  );
  const save = el('button', { type: 'submit', class: 'p-btn p-btn--primary' }, 'Salvar expediente');
  form.append(el('div', { class: 'p-actions' }, save));
  form.addEventListener('submit', ctx.guard(async (ev) => {
    ev.preventDefault();
    const days = {};
    for (const c of controls) {
      const enabled = c.check.checked;
      if (enabled && (!RX.test(c.start.value) || !RX.test(c.end.value))) throw new Error(`Informe o primeiro período de ${c.key}.`);
      const breaks = [];
      if (enabled && c.secondCheck.checked) {
        if (!RX.test(c.start2.value) || !RX.test(c.end2.value)) throw new Error(`Informe o segundo período de ${c.key}.`);
        const m = s => Number(s.slice(0, 2)) * 60 + Number(s.slice(3));
        const end1 = m(c.end.value) <= m(c.start.value) ? m(c.end.value) + 1440 : m(c.end.value);
        if (end1 > 1440 || m(c.start2.value) < end1) throw new Error(`O segundo período de ${c.key} deve começar depois do primeiro, sem sobreposição.`);
        breaks.push({ opens: c.start2.value, closes: c.end2.value });
      }
      days[c.key] = { enabled, opens: RX.test(c.start.value) ? c.start.value : '00:00',
        closes: RX.test(c.end.value) ? c.end.value : '00:00', breaks };
    }
    save.disabled = true;
    try {
      await ctx.api.put(`/api/platform/arenas/${arena.id}/open-hours`, {
        expectedVersion: data.version, days, searchStepMinutes: 60,
        courtSearchSteps: Object.fromEntries(courtRows.map(c => [c.id, Number(c.resolution.value)]))
      });
      toast('Expediente e intervalo por quadra salvos.'); ctx.go();
    } finally { save.disabled = false; }
  }));
  return el('section', { class: 'p-card' },
    el('h2', {}, 'Horário de funcionamento e busca por quadra'),
    data.configured ? '' : el('p', { class: 'p-muted' }, 'Ainda não cadastrado: o jogador pode selecionar qualquer horário.'),
    form,
    el('p', { class: 'p-muted' }, 'Altera apenas a busca. Replays fora do expediente continuam disponíveis no histórico; câmeras, botoeiras e motores não são alterados.'));
}
