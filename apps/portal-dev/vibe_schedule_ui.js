// Agenda compacta da Arena Vibe: uma tela para todas as quadras ou uma quadra.
// Salvar altera APENAS os arquivos de agenda na API; nao ativa motor/servicos locais.
const P = '/api/platform';
const EXAMPLES = [
  { start: '2026-12-01', end: '2026-12-25', match: /natal/i },
  { start: '2026-12-31', end: '2027-01-02', match: /ano\s*novo/i },
];
const COURTS = new Set(['QUADRA_01', 'QUADRA_02']);

function dom(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, val] of Object.entries(props)) {
    if (key === 'className') node.className = val;
    else if (key === 'value') node.value = val ?? '';
    else if (key === 'checked') node.checked = !!val;
    else if (key === 'type') node.type = val;
    else if (key === 'style') node.setAttribute('style', val);
    else if (key === 'onClick') node.addEventListener('click', val);
    else if (key === 'onChange') node.addEventListener('change', val);
    else node.setAttribute(key, val);
  }
  for (const child of children) if (child !== null && child !== undefined) node.append(child);
  return node;
}

function choice(options, selected = '', placeholder = '') {
  const node = dom('select', { className: 'p-input', 'aria-label': placeholder || 'Selecionar opção' });
  if (placeholder) node.append(dom('option', { value: '' }, placeholder));
  for (const [value, label] of options) node.append(dom('option', { value }, label));
  node.value = selected ?? '';
  return node;
}
function key(c) { return String(c.localCourtKey || c.local_court_key || '').toUpperCase(); }
const opt = f => [f.id, f.name + ' · v' + f.current.version];
function field(label, input, style='') {
  return dom('label', { className:'p-field', style: 'display:flex;flex-direction:column;gap:4px;'+style },
    dom('span', { className:'p-muted', style:'font-size:12px' }, label), input);
}
function validForCourt(f,c) {
  return f.available && f.orientation === 'vertical' && f.current?.width === 1080 &&
    f.current?.height === 1920 && (f.courtId == null || f.courtId === c.id);
}

export async function vibeScheduleSection(ctx, courts, frames) {
  const scope = courts.filter(c => COURTS.has(key(c)));
  if (!scope.length) return null;
  const schedules = new Map();
  const issues = new Map();
  await Promise.all(scope.map(async court => {
    try { schedules.set(court.id, await ctx.api.get(`${P}/courts/${court.id}/vibe-schedule`)); }
    catch (err) { issues.set(court.id, err.message || 'erro de conexão'); }
  }));
  const root = dom('section', { className:'p-card', id:'agenda-vibe-compacta', style:'padding:14px 16px' });
  root.append(dom('div',{className:'p-row p-row--between',style:'display:flex;align-items:center;gap:8px;flex-wrap:wrap'},
    dom('h2',{style:'margin:0;font-size:16px'},'Agenda automática de molduras'),
    dom('small',{className:'p-muted'}, 'Horário de Brasília · não reinicia serviços')));

  const targetOpts = [ ['all',`Todas as quadras (${scope.length})`], ...scope.map(c => [c.id, c.label || key(c)]) ];
  const target = choice(targetOpts, 'all');
  const enabled = dom('input',{type:'checkbox',checked:false});
  const enabledLabel = dom('label',{style:'display:flex;align-items:center;gap:7px;white-space:nowrap'},enabled,'Troca por datas');
  const defaultSlot = dom('div', {style:'min-width:210px;flex:1'});
  const rowsRoot = dom('div', {style:'display:flex;flex-direction:column;gap:6px'});
  const hint = dom('p', {className:'p-muted',style:'font-size:12px;margin:5px 0 0',role:'status'});
  const feedback = dom('p', {className:'p-muted',style:'font-size:12px;margin:6px 0 0',role:'status'});
  const add = dom('button',{type:'button',className:'p-btn p-btn--outline p-btn--sm'},'Adicionar período');
  const save = dom('button',{type:'button',className:'p-btn p-btn--primary p-btn--sm'},'Salvar para todas');
  let defaultSel;
  let dirty = false;

  function selectionCourts() { return target.value === 'all' ? scope : scope.filter(c => c.id === target.value); }
  function available() { return frames.filter(f => selectionCourts().every(c => validForCourt(f,c))); }
  function addRow(framesAllowed, rec = {}) {
    const card = dom('div',{className:'vibe-sched-row',style:'display:grid;gap:7px;align-items:end'});
    const frameSel = choice(framesAllowed.map(opt), rec.frameId || '', 'Moldura');
    const start = dom('input',{type:'date',className:'p-input',value:rec.start || ''});
    const end = dom('input',{type:'date',className:'p-input',value:rec.end || ''});
    const remove = dom('button',{type:'button',className:'p-btn p-btn--ghost p-btn--sm',title:'Remover período'},'Remover');
    remove.addEventListener('click',()=>{card.remove();dirty=true;});
    for (const input of [frameSel,start,end]) input.addEventListener('change',()=>{dirty=true;});
    card.append(field('Moldura',frameSel),field('Início',start),field('Término',end),remove);
    card.value = () => ({frameId:frameSel.value,start:start.value,end:end.value});
    rowsRoot.append(card);
  }
  function load() {
    const selected = selectionCourts();
    const sources = selected.map(c => schedules.get(c.id));
    const chosen = selected.length === 1 ? sources[0] : (sources.find(s => s?.enabled) || sources.find(s => s?.defaultFrameId) || sources[0]);
    const allowed = available();
    defaultSlot.replaceChildren();
    rowsRoot.replaceChildren();
    defaultSel = choice(allowed.map(opt), chosen?.defaultFrameId || '', 'Escolha a moldura padrão');
    defaultSel.addEventListener('change',()=>{dirty=true;});
    defaultSlot.append(field('Moldura padrão',defaultSel));
    enabled.checked = !!chosen?.enabled;
    let slots = chosen?.slots?.length ? chosen.slots : EXAMPLES.map(example => ({
      start:example.start,end:example.end,
      frameId:allowed.find(f => example.match.test(f.name))?.id || '',
    }));
    for(const slot of slots) addRow(allowed,slot);
    if (!slots.length) addRow(allowed,{});
    const status = selected.map(c => (c.label||key(c)) + ': ' + (issues.has(c.id) ? 'API indisponível' :
      schedules.get(c.id)?.enabled ? 'programada' : 'não ativada')).join(' · ');
    hint.textContent = status;
    feedback.textContent = target.value === 'all'
      ? 'A mesma agenda será salva em cada quadra. O motor de cada uma deve ser ativado separadamente.'
      : 'Alterações valem somente para esta quadra; os outros motores não serão alterados.';
    save.textContent = target.value === 'all' ? 'Salvar para todas' : 'Salvar agenda';
    save.disabled = !!selected.find(c => issues.has(c.id)) || !allowed.length;
    dirty = false;
  }

  enabled.addEventListener('change',()=>{dirty=true;});
  target.addEventListener('change',()=>{
    if (dirty && !window.confirm('Descartar alterações não salvas e trocar de quadra?')) {
      target.value = target.dataset.previous || 'all';return;
    }
    target.dataset.previous = target.value; load();
  });
  target.dataset.previous = target.value;
  add.addEventListener('click',()=>{
    if(rowsRoot.children.length >= 12) return ctx.toast('Máximo de 12 períodos.',true);
    addRow(available(),{});dirty=true;
  });
  save.addEventListener('click',()=>ctx.guard(async()=>{
    const selected = selectionCourts();
    const allowed = new Set(available().map(f=>f.id));
    if (selected.some(c=>!schedules.has(c.id))) throw new Error('Agenda indisponível; atualize a página.');
    const raw = [...rowsRoot.children].map(x=>x.value());
    const slots = [];
    for (const item of raw) {
      if (!item.frameId && !item.start && !item.end) continue;
      if(!item.frameId || !item.start || !item.end) throw new Error('Preencha moldura, início e término em cada período.');
      if(item.start > item.end) throw new Error('O término deve ser posterior ou igual ao início.');
      if(!allowed.has(item.frameId)) throw new Error('Moldura não autorizada para todas as quadras selecionadas.');
      slots.push(item);
    }
    const ordered=slots.slice().sort((a,b)=>a.start.localeCompare(b.start));
    for(let i=1;i<ordered.length;i++) if(ordered[i].start<=ordered[i-1].end) throw new Error('Os períodos se sobrepõem.');
    if(enabled.checked && !defaultSel.value) throw new Error('Selecione a moldura padrão.');
    if(enabled.checked && !slots.length) throw new Error('Adicione pelo menos um período sazonal.');
    if(defaultSel.value && !allowed.has(defaultSel.value)) throw new Error('Moldura padrão indisponível para alguma quadra.');
    if(!window.confirm('Salvar a programação em '+(target.value==='all'?'TODAS AS '+selected.length+' QUADRAS':selected[0].label)+'? Não altera os motores nem os vídeos.')) return;
    save.disabled=true;
    try {
      const data={enabled:enabled.checked,defaultFrameId:defaultSel.value||null,slots};
      if(target.value==='all') {
        await ctx.api.put(`${P}/arenas/${ctx.S.arenaId}/vibe-schedules/bulk`,{
          ...data,expectedRevisions:Object.fromEntries(selected.map(c=>[c.id,schedules.get(c.id).revision])),
        });
      } else {
        await ctx.api.put(`${P}/courts/${selected[0].id}/vibe-schedule`,{
          ...data,expectedRevision:schedules.get(selected[0].id).revision,
        });
      }
      dirty=false;ctx.toast('Agenda salva. Confirme a sincronização e o motor de cada quadra separadamente.');ctx.go();
    } finally {save.disabled=false;}
  })());
  root.append(dom('style',{},`
  #agenda-vibe-compacta .vibe-sched-row { grid-template-columns:minmax(140px,2fr) minmax(125px,1fr) minmax(125px,1fr) auto; }
  #agenda-vibe-compacta .p-field { margin:0; }
  #agenda-vibe-compacta .p-input { min-height:34px; }
  @media(max-width:710px){ #agenda-vibe-compacta .vibe-sched-row { grid-template-columns:1fr 1fr; }
    #agenda-vibe-compacta .vibe-sched-row > label:first-child { grid-column:1/-1; }
  }
  `));
  root.append(
    dom('div',{style:'display:flex;gap:10px;align-items:end;flex-wrap:wrap;margin-top:10px'},
      field('Aplicar em',target,'min-width:195px;flex:1'),
      dom('div',{style:'min-width:155px;flex:0 0 auto;padding-bottom:7px'},enabledLabel),
      defaultSlot),
    dom('div',{className:'p-row p-row--between',style:'display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:8px'},
      dom('strong',{style:'font-size:13px'},'Períodos sazonais'),
      dom('small',{className:'p-muted'},'Somente Black · Natal · Ano Novo')),
    rowsRoot,
    dom('div',{style:'display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px'},add,save),
    hint,feedback);
  load();
  return root;
}
