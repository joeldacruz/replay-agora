"""Bloqueio de repique da botoeira — MÓDULO DE REFERÊNCIA para o leitor compartilhado do Arduino (NÃO substitui o `leitor.py` de produção).

Regras (por quadra, independentes entre si):
  · intervalo inteiro 0–30 s; 0 = bloqueio desativado; padrão 5 s quando não há configuração válida;
  · relógio MONOTÔNICO (time.monotonic): ajuste de data/hora ou NTP não abre nem fecha o bloqueio;
  · o 1.º acionamento passa e abre a janela; acionamentos durante a janela são DESCARTADOS e NÃO reiniciam a contagem;
  · só um acionamento ACEITO inicia nova janela; não altera a duração do replay;
  · configuração em `trigger-intervals.json` recarregada a quente (sem reiniciar o leitor/serial); arquivo ausente/corrompido/valor inválido
    => mantém o último valor VÁLIDO daquela quadra (ou o padrão), nunca zera o bloqueio por erro.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

DEFAULT_S = 5
MAX_S = 30
COURTS = ("QUADRA_01", "QUADRA_02")
RELOAD_EVERY_S = 1.0


def valid(v) -> bool:
    return type(v) is int and 0 <= v <= MAX_S


def parse_config(raw) -> dict[str, int]:
    """{'schema':1,'intervals':{'QUADRA_01':5,...}} -> apenas entradas VÁLIDAS (as inválidas são ignoradas individualmente)."""
    if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("intervals"), dict):
        return {}
    return {k: v for k, v in raw["intervals"].items() if k in COURTS and valid(v)}


def read_file(path) -> dict[str, int] | None:
    """None = indisponível/ilegível (mantém o que já vale)."""
    try:
        p = Path(path)
        if p.is_symlink() or p.stat().st_size > 4096:
            return None
        return parse_config(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


class Lockout:
    def __init__(self, config_path=None, clock=time.monotonic, default_s: int = DEFAULT_S):
        self._clock, self._path, self._default = clock, config_path, default_s
        self._interval: dict[str, int] = {}
        self._last_ok: dict[str, float] = {}
        self._mtime: tuple | None = None
        self._next_check = 0.0
        self._lock = threading.Lock()
        self.discarded: dict[str, int] = {k: 0 for k in COURTS}
        self.accepted: dict[str, int] = {k: 0 for k in COURTS}

    def interval(self, court: str) -> int:
        return self._interval.get(court, self._default)

    def _maybe_reload(self, now: float) -> None:
        if not self._path or now < self._next_check:
            return
        self._next_check = now + RELOAD_EVERY_S
        try:
            st = os.stat(self._path)
        except OSError:
            return                                                    # sumiu: mantém o último válido
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        if sig == self._mtime:
            return
        cfg = read_file(self._path)
        if cfg is None:
            return                                                    # corrompido: tenta de novo na próxima alteração
        self._mtime = sig
        self._interval.update(cfg)

    def allow(self, court: str) -> bool:
        """True = acionar replay; False = descartar (não reinicia a contagem)."""
        if court not in COURTS:
            return True                                               # nunca bloqueia quadra desconhecida (comportamento legado)
        with self._lock:
            now = self._clock()
            self._maybe_reload(now)
            sec = self.interval(court)
            last = self._last_ok.get(court)
            if sec > 0 and last is not None and now - last < sec:
                self.discarded[court] += 1
                return False
            self._last_ok[court] = now
            self.accepted[court] += 1
            return True
