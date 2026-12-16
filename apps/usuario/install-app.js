/* Replay Agora: ajuda de instalação, sem interferir na navegação. */
(() => {
  'use strict';
  let deferred = null;
  let installed = false;
  let promptState = 'Ainda não recebido';
  let swState = 'Verificando...';
  let diagnostic = null;
  let nativeButton = null;
  const display = window.matchMedia('(display-mode: standalone)');
  const ua = navigator.userAgent || '';
  const ios = /iPad|iPhone|iPod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const android = /Android/i.test(ua) || navigator.userAgentData?.platform === 'Android';
  const embedded = /Instagram|FBAN|FBAV|WhatsApp|MicroMessenger|; wv\)/i.test(ua);
  const standalone = () => installed || display.matches || navigator.standalone === true;
  function node(tag, text, cls) {
    const x = document.createElement(tag);
    if (text) x.textContent = text;
    if (cls) x.className = cls;
    return x;
  }
  let dialog = null;
  let opener = null;
  function close() {
    if (!dialog) return;
    if (dialog.open && typeof dialog.close === 'function') dialog.close();
    else { dialog.removeAttribute('open'); restore(); }
  }
  function restore() { if (opener && opener.isConnected && !opener.hidden) opener.focus(); }
  function refreshDiagnostic() {
    if (!diagnostic) return;
    diagnostic.textContent = [
      'Instalação direta: ' + promptState,
      'HTTPS seguro: ' + (window.isSecureContext ? 'Sim' : 'Não'),
      'Service Worker: ' + swState,
      'Modo aplicativo: ' + (standalone() ? 'Sim' : 'Não')
    ].join(' • ');
    if (nativeButton) { nativeButton.hidden = !deferred || standalone(); nativeButton.style.display = nativeButton.hidden ? 'none' : ''; }
  }
  function checkWorker() {
    if (!('serviceWorker' in navigator)) { swState = 'Não disponível'; refreshDiagnostic(); return; }
    navigator.serviceWorker.getRegistration().then(reg => {
      swState = !reg ? 'Não registrado' : navigator.serviceWorker.controller ? 'Controlando a página' : reg.active ? 'Ativo, sem controlar esta página' : 'Registrando';
      refreshDiagnostic();
    }).catch(() => { swState = 'Erro ao consultar'; refreshDiagnostic(); });
  }
  function instructions(button) {
    opener = button;
    if (!dialog) {
      dialog = node('dialog', '', 'ra-install-dialog');
      dialog.setAttribute('aria-labelledby', 'ra-install-title');
      dialog.addEventListener('close', restore);
      document.body.append(dialog);
    }
    const title = node('h2', 'Instalar Replay Agora'); title.id = 'ra-install-title';
    const intro = node('p', 'Tenha seus replays na tela inicial, sem precisar baixar pelas lojas.');
    const body = node('div');
    function show(platform) {
      body.replaceChildren();
      const heading = node('h3', platform === 'ios' ? 'iPhone / iPad' : platform === 'android' ? 'Android' : 'Computador');
      const list = node('ol');
      const steps = platform === 'ios' ? [
        'Abra esta página no Safari.', 'Toque em Compartilhar (quadrado com seta para cima). Se necessário, abra o menu do Safari primeiro.',
        'Selecione Adicionar à Tela de Início. Se não aparecer, procure em Mais ou Editar Ações.',
        'Se aparecer Abrir como App da Web, mantenha ativado. Toque em Adicionar.'
      ] : platform === 'android' ? [
        'Abra esta página no Google Chrome.', 'Toque no menu de três pontinhos (⋮).',
        'Escolha Instalar e criar atalho, Instalar aplicativo ou Adicionar à tela inicial.', 'Confirme a instalação.'
      ] : ['Abra este site no Chrome ou Edge.', 'Procure o ícone de instalação na barra de endereço ou a opção de instalar aplicativo no menu.'];
      for (const s of steps) list.append(node('li', s));
      body.append(heading, list);
      if (embedded) body.prepend(node('p', 'Você está em um navegador interno. Use o menu para abrir esta mesma página no Safari ou Chrome antes de instalar.', 'ra-install-note'));
      body.append(node('p', 'Os nomes dos menus podem variar conforme a versão do navegador. Depois, abra o Replay Agora pelo ícone da tela inicial.'));
    }
    const choices = node('div', '', 'ra-install-choices');
    for (const [label, key] of [['Android','android'], ['iPhone / iPad','ios']]) {
      const b = node('button', label, 'ra-install-choice'); b.type = 'button';
      b.addEventListener('click', () => show(key)); choices.append(b);
    }
    const done = node('button', 'Entendi', 'j-btn j-btn--primary'); done.type = 'button'; done.addEventListener('click', close);
    nativeButton = node('button', 'Instalar agora', 'j-btn j-btn--primary'); nativeButton.type = 'button';
    nativeButton.addEventListener('click', () => activate(button));
    const details = node('details');
    const summary = node('summary', 'Diagnóstico da instalação');
    diagnostic = node('p'); details.append(summary, diagnostic);
    dialog.replaceChildren(title, intro, nativeButton, choices, body, done);
    refreshDiagnostic(); checkWorker();
    show(ios ? 'ios' : android ? 'android' : 'desktop');
    if (!dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    }
    done.focus();
  }
  async function activate(button) {
    if (standalone()) return;
    if (deferred) {
      const event = deferred; deferred = null; promptState = 'Solicitação aberta'; refreshDiagnostic();
      try {
        await event.prompt();
        const result = await event.userChoice;
        promptState = result?.outcome === 'accepted' ? 'Solicitação aceita' : 'Solicitação dispensada';
        if (result?.outcome === 'accepted') close();
        sync(); return;
      } catch { promptState = 'Falha ao abrir a confirmação nativa'; }
    }
    instructions(button);
  }
  function sync() {
    refreshDiagnostic();
    const root = document.getElementById('app'); if (!root) return;
    const form = root.classList.contains('j-app--auth') ? root.querySelector('.j-form') : null;
    const host = form && form.querySelector('h2')?.textContent.trim() === 'Entrar' ? form : null;
    for (const old of root.querySelectorAll('[data-ra-install]')) {
      if (old.parentElement !== host || standalone()) old.remove();
    }
    if (!host || standalone()) { if (dialog?.open) close(); return; }
    let button = host.querySelector('[data-ra-install]');
    if (button) return;
    button = node('button', 'Instalar aplicativo', 'j-btn ra-install-button');
    button.type = 'button'; button.dataset.raInstall = '1';
    button.addEventListener('click', () => activate(button)); host.append(button);
  }
  window.addEventListener('beforeinstallprompt', e => { e.preventDefault(); deferred = e; promptState = 'Recebido — instalação direta disponível'; sync(); });
  window.addEventListener('appinstalled', () => { installed = true; deferred = null; promptState = 'Instalação concluída'; close(); sync(); });
  if (display.addEventListener) display.addEventListener('change', sync);
  if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('controllerchange', checkWorker);
  function start() {
    const root = document.getElementById('app'); if (!root) return;
    new MutationObserver(sync).observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] }); sync();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true }); else start();
})();
