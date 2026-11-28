// Executar: node tests/vibe-lab-catalog.test.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const file = new URL('../apps/portal-dev/vibe-lab-catalog.js', import.meta.url);
const source = readFileSync(file, 'utf8');
const { VIBE_LAB_THEMES, vibeThemeMatch, vibeCourtMatch } =
  await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));

assert.equal(VIBE_LAB_THEMES.length, 4);
assert.equal(new Set(VIBE_LAB_THEMES.map(t => t.sha256)).size, 4);
assert.equal(VIBE_LAB_THEMES[0].id, 'padrao');
for (const theme of VIBE_LAB_THEMES) {
  assert.match(theme.sha256, /^[a-f0-9]{64}$/);
  const frame = {
    orientation: 'vertical', available: true,
    current: { width: 1080, height: 1920, sha256: theme.sha256 },
  };
  assert.equal(vibeThemeMatch(frame, theme.id), true, theme.name);
  assert.equal(vibeThemeMatch({ ...frame, available: false }, theme.id), false);
  assert.equal(vibeThemeMatch({ ...frame, orientation: 'horizontal' }, theme.id), false);
  assert.equal(vibeThemeMatch({ ...frame, current: { ...frame.current, width: 1086 } }, theme.id), false);
  assert.equal(vibeThemeMatch({ ...frame, current: { ...frame.current, sha256: '0'.repeat(64) }, name: theme.name }, theme.id), false);
  for (const other of VIBE_LAB_THEMES.filter(t => t.id !== theme.id)) {
    assert.equal(vibeThemeMatch(frame, other.id), false);
  }
}
assert.equal(vibeCourtMatch({ localCourtKey: 'QUADRA_02' }), true);
assert.equal(vibeCourtMatch({ local_court_key: 'QUADRA_02' }), true);
assert.equal(vibeCourtMatch({ localCourtKey: 'QUADRA_01' }), false);
assert.equal(vibeCourtMatch(null), false);
console.log('Arena Vibe: 4 artes, restrições e isolamento da Quadra 02 — OK');
