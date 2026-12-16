// Opcoes de busca por data no fuso da arena; nao esconde nem apaga replays antigos.
const DOW = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];
const HHMM = /^([01]\d|2[0-3]):([0-5]\d)$/;
const minutes = s => { const m = HHMM.exec(String(s || '')); return m ? +m[1] * 60 + +m[2] : null; };
const dateWeek = localDay => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(localDay || '')) return null;
  const d = new Date(localDay + 'T12:00:00Z');
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === localDay ? d.getUTCDay() : null;
};

function intervals(day) {
  if (!day?.enabled) return [];
  const segments = [{ opens: day.opens, closes: day.closes }, ...(Array.isArray(day.breaks) ? day.breaks : [])];
  return segments.flatMap(segment => {
    const a = minutes(segment.opens), b = minutes(segment.closes);
    return a === null || b === null ? [] : [[a, b <= a ? b + 1440 : b]];
  });
}

function daySections(config, localDay) {
  if (!config?.configured) return null;
  const weekday = dateWeek(localDay);
  if (weekday === null) return null;
  const prev = (weekday + 6) % 7;
  const today = intervals(config.days?.[DOW[weekday]]);
  const previous = intervals(config.days?.[DOW[prev]])
    .filter(([a, b]) => b > 1440)
    .map(([a, b]) => [a - 1440, b - 1440]);
  const ordered = [...today, ...previous]
    .map(([a, b]) => [Math.max(0, a), Math.min(1440, b)])
    .filter(([a, b]) => b > a)
    .sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const [a, b] of ordered) {
    if (merged.length && a <= merged[merged.length - 1][1])
      merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], b);
    else merged.push([a, b]);
  }
  return merged;
}

export function allowedHourSlots(config, localDay) {
  const sections = daySections(config, localDay);
  if (sections === null) return null;
  return Array.from({ length: 24 }, (_, h) => h)
    .filter(h => sections.some(([a, b]) => 60 * h < b && 60 * (h + 1) > a));
}

// Para 15/30 minutos: inclui inicio/fim parcial (ex.: abertura 18:10 -> 18:10-18:15).
// Valores sao minutos no DIA LOCAL escolhido; meia-noite termina em 1440.
export function allowedMinuteSlots(config, localDay) {
  const sections = daySections(config, localDay);
  if (sections === null) return null;
  const step = Number(config?.searchStepMinutes);
  if (step !== 15 && step !== 30) return [];
  const slots = [];
  for (const [a, b] of sections) {
    let current = a;
    while (current < b) {
      const alignedEnd = (Math.floor(current / step) + 1) * step;
      const end = Math.min(alignedEnd, b, 1440);
      if (end <= current) break;
      slots.push({ start: current, end, value: `m:${current}:${end}` });
      current = end;
    }
  }
  return slots;
}

const clock = m => `${String(Math.floor((m % 1440) / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
// Sem quadra especifica, mostrar apenas horas cheias. Para cada quadra, usar o
// intervalo definido no Portal; configuracoes legadas continuam como fallback.
export function courtSearchStep(config, courtId) {
  if (!courtId || !config?.configured) return 60;
  const selected = config.courtSearchSteps?.[courtId];
  const step = Number(selected == null ? config.searchStepMinutes : selected);
  return [15, 30, 60].includes(step) ? step : 60;
}

export function updateHourOptions(select, config, localDay, courtId = '') {
  const prev = select.value;
  const step = courtSearchStep(config, courtId);
  const enabled = !!(config?.configured && [15, 30].includes(step));
  const minuteSlots = enabled ? allowedMinuteSlots({ ...config, searchStepMinutes: step }, localDay) : null;
  const hours = !enabled ? allowedHourSlots(config, localDay) : null;
  select.replaceChildren(new Option(localDay ? 'Todos os horários' : 'Escolha a data primeiro', ''));
  const valid = [];
  if (enabled) {
    for (const s of (minuteSlots || [])) {
      select.add(new Option(`${clock(s.start)} – ${clock(s.end)}`, s.value));
      valid.push(s.value);
    }
  } else {
    for (const h of (hours ?? Array.from({ length: 24 }, (_, n) => n))) {
      select.add(new Option(`${clock(h * 60)} – ${clock((h + 1) * 60)}`, String(h)));
      valid.push(String(h));
    }
  }
  select.disabled = !localDay;
  select.value = localDay && valid.includes(prev) ? prev : '';
  if (select.value !== prev) select.dispatchEvent(new Event('hour-options-reset'));
  return select.value;
}
