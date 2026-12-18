// Validação de imagem NO NAVEGADOR antes de confirmar o upload (molduras e logos) + oferta de ajuste proporcional.
// É só conveniência de UX: o servidor revalida tudo (conteúdo real, limites, alfa) e é quem manda. Nada é enviado aqui.
import { el, badge } from './kit.js';

export const RULES = {
  frame: { label: 'Moldura', mimes: ['image/png'], maxBytes: 8 * 1024 * 1024, target: [1080, 1920], needAlpha: true, minSide: 100, maxSide: 3840, maxPixels: 8_300_000, ratioTol: 0.005 },
  logo: { label: 'Logo', mimes: ['image/png', 'image/jpeg', 'image/webp'], maxBytes: 5 * 1024 * 1024, minSide: 16, maxSide: 4096, maxPixels: 8_300_000 },
};
const mb = (n) => (n / 1048576).toFixed(1).replace('.', ',') + ' MB';

function decode(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file); const img = new Image();
    img.onload = () => resolve({ img, url }); img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('Não foi possível ler a imagem.')); }; img.src = url;
  });
}
function hasTransparency(img) {                                     // amostra em ~256×256: basta um pixel com alfa < 255
  const k = Math.min(1, 256 / Math.max(img.naturalWidth, img.naturalHeight));
  const c = document.createElement('canvas'); c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
  const g = c.getContext('2d', { willReadFrequently: true }); g.drawImage(img, 0, 0, c.width, c.height);
  const d = g.getImageData(0, 0, c.width, c.height).data;
  for (let i = 3; i < d.length; i += 4) if (d[i] < 255) return true;
  return false;
}

/** Inspeciona o arquivo e devolve { checks:[{ok,warn,text}], blocking, fixable, fit, size, url }.
 *  fixable = o servidor consegue corrigir com o ajuste proporcional (e o original é preservado). */
export async function inspect(file, kind) {
  const R = RULES[kind]; const checks = []; let blocking = false; let fixable = false; let fitKind = null; let info = {};
  const add = (ok, text, warn = false) => { checks.push({ ok, warn, text }); if (!ok && !warn) blocking = true; };
  if (!R.mimes.includes(file.type)) { add(false, `Formato ${file.type || 'desconhecido'} não aceito. Use ${R.mimes.map((m) => m.split('/')[1].toUpperCase()).join(', ')}.`); return { checks, blocking, fixable, fit: null, info }; }
  add(true, `Formato ${file.type.split('/')[1].toUpperCase()}`);
  add(file.size <= R.maxBytes, file.size <= R.maxBytes ? `Tamanho ${mb(file.size)} (máx. ${mb(R.maxBytes)})` : `Arquivo com ${mb(file.size)} excede o limite de ${mb(R.maxBytes)}.`);
  let dec;
  try { dec = await decode(file); } catch (e) { add(false, e.message); return { checks, blocking: true, fixable: false, fit: null, info }; }
  const { img, url } = dec; const w = img.naturalWidth, h = img.naturalHeight; info = { w, h, url };
  if (kind === 'frame') {
    const [tw, th] = R.target;
    const exact = w === tw && h === th; const ratioOk = Math.abs(w / h - tw / th) <= (tw / th) * R.ratioTol;
    if (exact) add(true, `Dimensões ${w}×${h} (exigido ${tw}×${th})`);
    else if (ratioOk && w >= R.minSide && h >= R.minSide && w <= R.maxSide && h <= R.maxSide && w * h <= R.maxPixels) {
      add(false, `Dimensões ${w}×${h}: a proporção 9:16 está certa, mas a resolução exigida é ${tw}×${th}.`, true); fixable = true; fitKind = 'proportional';
    } else add(false, `Dimensões ${w}×${h} fora do padrão: a moldura precisa ter proporção 9:16 (ex.: ${tw}×${th}). O ajuste automático não distorce nem recorta.`);
    if (hasTransparency(img)) add(true, 'Janela transparente detectada (canal alfa)');
    else add(false, 'A moldura precisa de área transparente (canal alfa) para mostrar o vídeo.');
  } else {
    const tooBig = w > R.maxSide || h > R.maxSide || w * h > R.maxPixels; const tooSmall = w < R.minSide || h < R.minSide;
    if (tooSmall) add(false, `Dimensões ${w}×${h}: o menor lado deve ter ao menos ${R.minSide} px.`);
    else if (tooBig) { add(false, `Dimensões ${w}×${h} acima do limite (${R.maxSide} px por lado / 8,3 Mpx).`, true); fixable = true; fitKind = 'proportional'; }
    else add(true, `Dimensões ${w}×${h}`);
    add(true, hasTransparency(img) ? 'Fundo transparente preservado' : 'Sem transparência (fundo opaco)', false);
  }
  if (!fixable) URL.revokeObjectURL(url), info.url = '';
  return { checks, blocking, fixable, fit: fitKind, info };
}

/** Campo de arquivo com checklist e opção de ajuste proporcional. `picker.value()` → { file, fit:'none'|'proportional' } ; `picker.ready()` → pode enviar. */
export function imagePicker(kind, { name = 'file', onChange } = {}) {
  const R = RULES[kind]; const st = { file: null, res: null, fit: false };
  const input = el('input', { class: 'p-input', type: 'file', name, accept: R.mimes.join(','), 'aria-describedby': 'img-checks-' + kind });
  const list = el('ul', { class: 'pz-checks', id: 'img-checks-' + kind, 'aria-live': 'polite' });
  const fitBox = el('input', { type: 'checkbox', onchange: (e) => { st.fit = e.target.checked; paint(); onChange?.(); } });
  const fitRow = el('label', { class: 'p-check pz-fit', hidden: true }, fitBox, el('span', {}, el('b', {}, kind === 'frame' ? 'Ajustar proporcionalmente para 1080×1920' : 'Reduzir proporcionalmente ao limite'),
    el('small', {}, 'Mantém a proporção e a transparência. O arquivo original fica guardado, sem alterações.')));
  const thumb = el('div', { class: 'pz-checkerboard', hidden: true });
  function paint() {
    const r = st.res; list.replaceChildren();
    if (!r) return;
    r.checks.forEach((c) => list.append(el('li', { class: c.ok ? 'is-ok' : (c.warn ? 'is-warn' : 'is-bad') }, el('span', { 'aria-hidden': 'true' }, c.ok ? '✓' : (c.warn ? '!' : '✕')), el('span', {}, c.text))));
    if (r.fixable && st.fit) list.append(el('li', { class: 'is-ok' }, el('span', { 'aria-hidden': 'true' }, '✓'), el('span', {}, kind === 'frame' ? 'Será ajustada para 1080×1920 ao enviar (original preservado).' : 'Será reduzida ao limite ao enviar (original preservado).')));
    fitRow.hidden = !r.fixable;
  }
  input.addEventListener('change', async () => {
    st.file = input.files[0] || null; st.res = null; st.fit = false; fitBox.checked = false; thumb.hidden = true; thumb.replaceChildren();
    if (!st.file) { paint(); onChange?.(); return; }
    list.replaceChildren(el('li', {}, 'Verificando…'));
    st.res = await inspect(st.file, kind);
    if (st.res.info?.url) { thumb.replaceChildren(el('img', { src: st.res.info.url, alt: 'Pré-visualização do arquivo escolhido', class: 'pz-thumb' })); thumb.hidden = false; }
    paint(); onChange?.();
  });
  const wrap = el('div', { class: 'p-list pz-picker' }, input, list, fitRow, thumb);
  return Object.assign(wrap, {
    input,
    value: () => ({ file: st.file, fit: st.res?.fixable && st.fit ? 'proportional' : 'none' }),
    // pode enviar: arquivo escolhido e sem bloqueio (um problema corrigível só libera com o ajuste marcado)
    ready: () => !!st.file && !!st.res && !st.res.blocking && (!st.res.fixable || st.fit),
    blocker: () => (!st.file ? 'Escolha um arquivo.' : !st.res ? 'Aguarde a verificação do arquivo.' : st.res.blocking ? 'Corrija os itens marcados em vermelho.' : (st.res.fixable && !st.fit ? 'Marque o ajuste proporcional ou envie a arte na resolução exigida.' : '')),
    reset: () => { input.value = ''; st.file = null; st.res = null; st.fit = false; fitBox.checked = false; paint(); },
  });
}
