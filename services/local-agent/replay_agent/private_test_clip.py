"""Vídeo de teste PRIVADO com captura REAL: monta um MP4 a partir de CÓPIAS dos segmentos COMPLETOS do buffer da quadra, com o MESMO
processamento dos replays reais (`legacy_engine_mp4.build_final`: orientação + moldura derivada + patrocinadores, em um só encode).

Isolamento: só LÊ o buffer (cópia); não grava no buffer nem na pasta de replays monitorada; não cria evento, não usa a fila de publicação nem
a galeria; trabalha numa pasta privada 0700 apagada ao final (inclusive em erro). A moldura vem da central para ESTE teste (SHA-256 validado),
logo o teste mostra o que será publicado mesmo antes da sincronização. O MP4 final só sobe para a central (privado, expira em 24 h).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import legacy_engine_mp4 as eng
from .sponsor_frame_sync import COURT_KEYS, FRAME_SIZE, FrameSyncError, verify_png

MAX_SEGMENTS = 40
SECONDS = (4, 60)
_TASK = re.compile(r"^[0-9a-f]{32}\Z")


class ClipError(Exception):
    """Falha segura, com mensagem sem caminhos/segredos para o Portal."""


def validate_task(task: dict) -> dict:
    p = task.get("params") if isinstance(task, dict) else None
    if not isinstance(p, dict) or task.get("kind") != "ad_test_clip" or not isinstance(task.get("id"), str) or not _TASK.match(task["id"]) or p.get("taskId") != task["id"]:
        raise ClipError("tarefa inválida")
    f = p.get("frame")
    if p.get("courtKey") not in COURT_KEYS or type(p.get("seconds")) is not int or not SECONDS[0] <= p["seconds"] <= SECONDS[1] or not isinstance(f, dict):
        raise ClipError("parâmetros do teste inválidos")
    if (f.get("width"), f.get("height")) != FRAME_SIZE or f.get("out") != "1080x1920" or not re.fullmatch(r"[0-9a-f]{64}", str(f.get("sha256"))) or type(f.get("bytes")) is not int:
        raise ClipError("moldura do teste inválida")
    return p


def _dur(path: Path, ffprobe: str) -> float:
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)], capture_output=True, text=True, timeout=30)
    try:
        d = float(json.loads(r.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        raise ClipError("segmento ilegível") from None
    return d


def pick_segments(buffer_dir, pattern: str, segment_seconds: float, now: float | None = None) -> list[Path]:
    """Segmentos COMPLETOS (não link, não vazio, sem escrita nos últimos segment_seconds+2 s), do mais novo ao mais antigo."""
    root = Path(buffer_dir)
    if root.is_symlink() or not root.is_dir():
        raise ClipError("pasta do buffer indisponível")
    now = now or time.time()
    out = []
    for p in root.glob(pattern):
        try:
            st = p.lstat()
        except OSError:
            continue
        if not p.is_symlink() and p.is_file() and st.st_size > 0 and now - st.st_mtime > segment_seconds + 2:
            out.append((st.st_mtime, p))
    return [p for _, p in sorted(out, reverse=True)]


def build_clip(client, task: dict, court_cfg: dict, *, work_root, now: float | None = None, ffmpeg="ffmpeg", ffprobe="ffprobe") -> dict:
    """Gera o MP4 e devolve {path, bytes, sha256, duration, segments} (o arquivo vive em pasta privada; use `run_task` para enviar e limpar)."""
    p = validate_task(task)
    cfg = court_cfg
    seg_s = float(cfg.get("segmentSeconds", 2))
    angle = cfg.get("angle", 0)
    base = Path(work_root)
    if base.is_symlink() or not base.is_dir() or base.stat().st_mode & 0o077:
        raise ClipError("pasta de trabalho deve ser privada (0700)")
    tmp = Path(tempfile.mkdtemp(prefix="clip-", dir=base))
    os.chmod(tmp, 0o700)
    try:
        f = p["frame"]
        data = client.request_raw("GET", f"/remote/test-clips/{task['id']}/frame", timeout=60).content
        try:
            verify_png(data, f["sha256"], f["bytes"], FRAME_SIZE)
        except FrameSyncError as exc:
            raise ClipError(f"moldura recusada: {exc}") from None
        art = tmp / "frame.png"
        art.write_bytes(data)
        os.chmod(art, 0o600)
        cands = pick_segments(cfg["bufferDir"], cfg.get("glob", "*.mp4"), seg_s, now)[:MAX_SEGMENTS]
        if not cands:
            raise ClipError("buffer sem segmentos completos")
        copies, total = [], 0.0
        (tmp / "seg").mkdir(mode=0o700)
        for i, src in enumerate(cands):                                   # copia e mede sobre a CÓPIA (o buffer nunca é aberto para escrita)
            dst = tmp / "seg" / f"{i:03d}{src.suffix}"
            shutil.copyfile(src, dst, follow_symlinks=False)
            d = _dur(dst, ffprobe)
            copies.append((dst, d))
            total += d
            if total >= p["seconds"] + seg_s:                              # já dá para escolher o recorte mais próximo do configurado
                break
        sums, acc = [], 0.0
        for _, d in copies:
            acc += d
            sums.append(acc)
        ok = [n for n, t in enumerate(sums, 1) if t >= p["seconds"] - eng_tol()]
        if not ok:
            raise ClipError(f"buffer tem só {sums[-1]:.1f}s completos (pedido: {p['seconds']}s)")
        n = min(ok, key=lambda k: abs(sums[k - 1] - p["seconds"]))         # recorte mais próximo da duração configurada
        copies = copies[:n]
        ordered = list(reversed(copies))                                   # cronológico
        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{c.as_posix()}'\n" for c, _ in ordered), encoding="utf-8")
        (tmp / "work").mkdir(mode=0o700)
        (tmp / "out").mkdir(mode=0o700)
        final = tmp / "out" / f"replay-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.mp4"
        frame = {"localPath": str(art), "sha256": f["sha256"], "width": f["width"], "height": f["height"], "out": f["out"], "layout": f["layout"], "window": f["window"]}
        try:
            info = eng.build_final(lst, final, angle, work_dir=tmp / "work", expected_duration=sum(d for _, d in ordered), frame=frame, ffmpeg=ffmpeg, ffprobe=ffprobe)
        except eng.PublishError as exc:
            raise ClipError(f"processamento recusado: {exc}") from None
        return {"tmp": tmp, "path": Path(info["path"]), "bytes": info["bytes"], "duration": round(info["duration"], 2), "segments": len(ordered),
                "sha256": hashlib.sha256(Path(info["path"]).read_bytes()).hexdigest(), "plannedSeconds": p["seconds"]}
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def eng_tol() -> float:
    return 1.5


def run_task(client, task: dict, court_cfgs: dict, *, work_root, **kw) -> dict:
    """Executa UMA tarefa: gera, envia e apaga tudo local. Falha => informa a central (sem detalhes sensíveis) e apaga."""
    tid = task.get("id", "")
    try:
        p = validate_task(task)
        cfg = court_cfgs.get(p["courtKey"])
        if not cfg:
            raise ClipError("quadra sem buffer configurado neste servidor")
        built = build_clip(client, task, cfg, work_root=work_root, **kw)
    except ClipError as exc:
        client.call("POST", f"/remote/tasks/{tid}/result", json={"ok": False, "result": {}, "error": str(exc)[:200]})
        return {"ok": False, "error": str(exc)}
    try:
        data = Path(built["path"]).read_bytes()
        client.request_raw("POST", f"/remote/test-clips/{tid}", content=data,
                           headers={"Content-Type": "video/mp4", "X-Clip-Sha256": built["sha256"], "X-Clip-Segments": str(built["segments"])}, timeout=180)
        return {"ok": True, "bytes": built["bytes"], "duration": built["duration"], "segments": built["segments"]}
    finally:
        shutil.rmtree(built["tmp"], ignore_errors=True)
