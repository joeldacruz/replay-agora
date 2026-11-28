// Catálogo de referência para troca sazonal de molduras (apenas laboratório).
// Cada hash corresponde a um PNG original fornecido para a Arena Vibe.
// A importação no Portal Dev é necessária; este catálogo não altera a configuração.
export const VIBE_LAB_THEMES = Object.freeze([
  Object.freeze({ id: 'padrao', name: 'Arena Vibe Padrão', description: 'Uso diário',
    sha256: '032183216e36dd8479a7c86cb4f7ba9cbd28236e94f243a9d83eec19a8514e4b' }),
  Object.freeze({ id: 'natal', name: 'Arena Vibe Natal', description: 'Campanha de Natal',
    sha256: 'e3126f0938055dff6fd444cff3c03e6c71adad2daa33b7ab17d951b9658ff77c' }),
  Object.freeze({ id: 'fim-de-ano', name: 'Arena Vibe Fim de Ano', description: 'Encerramento do ano',
    sha256: '0a9c5d8975617d7b71d06db3e849865b790abd54eeade5f5ee79b4f9cbe77237' }),
  Object.freeze({ id: 'ano-novo', name: 'Arena Vibe Ano Novo', description: 'Virada de ano',
    sha256: 'a6af2013158f66e19ee7045cca50d11dcd98e220ee59bfcd1403430638cd255b' }),
]);

export function vibeThemeMatch(frame, id) {
  const theme = VIBE_LAB_THEMES.find((t) => t.id === id);
  if (!theme || !frame || frame.orientation !== 'vertical' ||
      frame.available !== true || !frame.current ||
      frame.current.width !== 1080 || frame.current.height !== 1920) return false;
  // Aceitar somente a arte original por hash exato; nome não é evidência.
  return String(frame.current.sha256 || '').toLowerCase() === theme.sha256;
}

export function vibeCourtMatch(court) {
  return court?.localCourtKey === 'QUADRA_02' || court?.local_court_key === 'QUADRA_02';
}
