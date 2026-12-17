// Intervalo mínimo entre acionamentos da botoeira, por quadra (0–30 s; 0 desativa). Não altera a duração do replay, o buffer, o Arduino nem reinicia o leitor:
// o valor só é dado como "aplicado" quando o agente da arena o lê de volta do arquivo de configuração.
import { el, toast, confirmSheet, fld, input, badge, section } from './kit.js';

const P = '/api/platform';
const STATE = { unverified: ['Não verificado na arena', 'off'], observed: ['Lido na arena (sem pedido do Portal)', ''], pending: ['Aguardando a arena', 'warn'], delivered: ['Enviado à arena, aguardando confirmação', 'warn'],
  applied: ['Aplicado e confirmado pela arena', 'ok'], failed: ['Falha ao aplicar', 'bad'] };
const errMsg = (e) => e?.detail?.message || (typeof e?.detail === 'string' ? e.detail : null) || e?.message || 'Falha inesperada';

function card(ctx, c, reload) {
  const field = input('seconds', { type: 'number', min: c.min, max: c.max, step: 1, inputmode: 'numeric', value: c.seconds ?? '', placeholder: String(c.defaultS), required: true, 'aria-label': `Intervalo mínimo da quadra ${c.label}` });
  const save = el('button', { type: 'submit', class: 'p-btn p-btn--primary', disabled: !c.linked }, 'Salvar intervalo');
  const f = el('form', { class: 'p-list', onsubmit: ctx.guard(async (e) => {
    e.preventDefault();
    const n = Number(field.value);
    if (!Number.isInteger(n) || n < c.min || n > c.max) { toast(`Informe um número inteiro de ${c.min} a ${c.max}.`); return; }
    const msg = n === 0 ? `Desativar o bloqueio de acionamentos repetidos na quadra ${c.label}? Cada toque na botoeira passará a gerar um replay.`
      : `A quadra ${c.label} passará a ignorar novos acionamentos por ${n} s depois de um acionamento aceito. Os descartados não reiniciam a contagem. Não reinicia o leitor e não altera a duração do replay.`;
    if (!(await confirmSheet(msg, 'Confirmar', 'Intervalo entre acionamentos', false))) return;
    save.disabled = true;
    try {
      await ctx.api.put(`${P}/courts/${c.courtId}/trigger-interval`, { seconds: n, expectedVersion: c.version });
      toast('Pedido enviado. Só vale como aplicado quando a arena confirmar.');
    } catch (err) { toast(errMsg(err)); } finally { save.disabled = false; }
    reload();
  }) },
  fld('Intervalo mínimo entre acionamentos (segundos)', field, `0 a ${c.max} s · 0 desativa o bloqueio · valor inicial recomendado: ${c.defaultS} s`),
  el('div', { class: 'p-row' }, badge(...(STATE[c.state] || STATE.unverified)),
    c.appliedS !== null && c.appliedS !== undefined ? el('small', { class: 'p-muted' }, `Em uso na arena: ${c.appliedS} s${c.appliedAt ? ' · ' + new Date(c.appliedAt).toLocaleString('pt-BR') : ''}`) : el('small', { class: 'p-muted' }, c.observedS != null ? `Lido na arena: ${c.observedS} s` : 'Ainda sem leitura da arena'),
    c.drift ? badge('Valor da arena difere do aplicado', 'warn') : ''),
  c.error ? el('p', { class: 'p-banner p-banner--bad' }, c.error) : '',
  !c.linked ? el('p', { class: 'p-muted' }, 'Vincule a quadra a um servidor local para configurar.') : '',
  el('p', { class: 'p-muted' }, c.note), save);
  return section(c.label, f);
}

export async function intervaloSection(ctx) {
  const holder = el('div', { class: 'p-list', id: 'trigger-intervals' });
  const draw = async () => {
    try {
      const rows = await ctx.api.get(`${P}/arenas/${ctx.S.arenaId}/trigger-intervals`);
      holder.replaceChildren(el('h2', {}, 'Intervalo entre acionamentos da botoeira'),
        el('p', { class: 'p-lead' }, 'Evita replays duplicados por toques repetidos. Cada quadra é independente. Aplicado sem reiniciar o leitor nem interromper jogos.'),
        ...(rows.length ? rows.map((c) => card(ctx, c, draw)) : [el('p', { class: 'p-muted' }, 'Nenhuma quadra ativa.')]));
    } catch (e) { holder.replaceChildren(el('p', { class: 'p-err' }, errMsg(e))); }
  };
  await draw();
  return holder;
}
