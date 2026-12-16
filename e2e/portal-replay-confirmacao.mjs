import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const { chromium } = createRequire(import.meta.url)('playwright');
const base = 'http://portal.test';
const platform = '/api/platform';
const startSettings = {
  version: 1, serverId: 'servidor-teste', preS: 15, postS: 5, closeCountdownS: 2,
  bufferS: 120, segmentS: 2, retentionDays: 30, audioMode: 'original',
  exportFormats: ['horizontal'], priority: 5, reconnectMinS: 1, reconnectMaxS: 30,
  framesEnabled: true, outH: '1920x1080', outV: '1080x1920',
};

test('Replay e Captura confirma aplicação e mantém a versão do último salvamento', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const court = { id: 'quadra-teste', label: 'Quadra Fictícia', settings: startSettings };
    const saveVersions = [];
    const applications = [];
    let failSave = true;
    let releaseFirstApplication;
    const firstApplication = new Promise((resolve) => { releaseFirstApplication = resolve; });

    // Toda requisição é atendida localmente ou bloqueada, inclusive chamadas inesperadas.
    await page.route('**/*', async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== base) return route.abort();
      const path = url.pathname;
      if (path === '/') return route.fulfill({ contentType: 'text/html; charset=utf-8', body: `
        <main></main>
        <script type="module">
          import { replayCaptura } from '/views-infra.js';
          import { toast } from '/kit.js';
          import { createApi } from '/ui.js';
          await replayCaptura({
            S: { arenaId: 'arena-teste', servers: [{ id: 'servidor-teste', name: 'Servidor Fictício' }] },
            arena: () => ({ name: 'Arena Fictícia' }),
            ls: { get: () => null },
            api: createApi('teste'),
            shell: ({ content }) => document.querySelector('main').append(content),
            guard: (fn) => async (e) => { try { await fn(e); } catch (err) { toast(err.message, true); } },
          });
        </script>` });
      const source = {
        '/views-infra.js': '../apps/portal-dev/views-infra.js',
        '/kit.js': '../apps/portal-dev/kit.js',
        '/ui.js': '../packages/ui/ui.js',
      }[path];
      if (source) {
        return route.fulfill({
          contentType: 'text/javascript',
          body: await readFile(new URL(source, import.meta.url), 'utf8'),
        });
      }
      if (path === `${platform}/arenas/arena-teste/courts`) return route.fulfill({ json: [court] });
      if (path === `${platform}/frames`) return route.fulfill({ json: [] });
      if (path === `${platform}/courts/quadra-teste/settings` && req.method() === 'PUT') {
        const { expectedVersion, ...fields } = req.postDataJSON();
        saveVersions.push(expectedVersion);
        if (failSave) {
          failSave = false;
          return route.fulfill({ status: 422, json: { detail: 'Falha simulada ao salvar' } });
        }
        if (expectedVersion !== court.settings.version) {
          return route.fulfill({ status: 409, json: { detail: { message: 'Versão desatualizada' } } });
        }
        // A resposta difere do formulário para verificar a origem dos dados do modal.
        court.settings = { ...fields, postS: expectedVersion + 5, version: expectedVersion + 1 };
        return route.fulfill({ json: court });
      }
      if (path === `${platform}/servers/servidor-teste/config` && req.method() === 'GET') {
        return route.fulfill({ json: { latestVersion: 7, errors: [], diffAgainstApplied: [] } });
      }
      if (path === `${platform}/servers/servidor-teste/replay-window-revisions` && req.method() === 'POST') {
        applications.push(req.postDataJSON());
        if (applications.length === 1) {
          await firstApplication;
          return route.fulfill({ status: 503, json: { detail: 'Falha simulada ao aplicar' } });
        }
        return route.fulfill({ status: 201, json: { version: 8, status: 'pendente' } });
      }
      return route.abort();
    });

    await page.goto(base);
    const submit = page.getByRole('button', { name: 'Salvar configuração', exact: true });
    const dialog = page.locator('dialog[open]');
    const confirm = dialog.getByRole('button', { name: 'Confirmar aplicação', exact: true });
    const cancel = dialog.getByRole('button', { name: 'Cancelar', exact: true });
    await submit.click();
    await page.getByText('Falha simulada ao salvar', { exact: true }).waitFor();
    assert.equal(await dialog.count(), 0);

    await page.locator('[name=preS]').fill('16');
    await submit.click();
    assert.equal(await dialog.count(), 0);
    await page.getByRole('button', { name: 'Revisar e aplicar duração' }).click();
    await dialog.getByText('Replay e Captura · v2', { exact: true }).waitFor();
    const summary = await dialog.innerText();
    for (const value of ['Arena Fictícia', 'Quadra Fictícia', 'Servidor Fictício', '16 s antes / 6 s depois']) {
      assert.ok(summary.includes(value), summary);
    }
    await cancel.click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(applications.length, 0);
    assert.equal(court.settings.version, 2);

    await page.locator('[name=preS]').fill('17');
    await submit.click();
    assert.equal(await dialog.count(), 0);
    await page.getByRole('button', { name: 'Revisar e aplicar duração' }).click();
    await dialog.getByText('Replay e Captura · v3', { exact: true }).waitFor();
    await dialog.getByText('17 s antes / 7 s depois', { exact: true }).waitFor();
    assert.deepEqual(saveVersions, [1, 1, 2]);
    assert.equal(applications.length, 0);

    const request = page.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/replay-window-revisions'));
    await confirm.click();
    await request;
    assert.ok(await confirm.isDisabled());
    assert.ok(await cancel.isDisabled());
    await page.keyboard.press('Escape');
    assert.ok(await dialog.isVisible());
    await dialog.locator('form').evaluate((form) => form.requestSubmit());
    releaseFirstApplication();
    await dialog.locator('[role=alert]:has-text("Falha simulada ao aplicar")').waitFor();
    assert.equal(applications.length, 1);
    assert.ok(await confirm.isEnabled());

    await confirm.click();
    await dialog.waitFor({ state: 'hidden' });
    assert.deepEqual(applications, [
      { expectedVersion: 7, settingsVersions: { 'quadra-teste': 3 } },
      { expectedVersion: 7, settingsVersions: { 'quadra-teste': 3 } },
    ]);
    await page.getByText('Configuração enviada — aguardando o agente', { exact: true }).waitFor();
  } finally {
    await browser.close();
  }
});
