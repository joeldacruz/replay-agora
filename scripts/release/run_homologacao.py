"""Sobe a API em modo HOMOLOGAÇÃO isolada (porta própria, banco/armazenamento/agendas COPIADOS ou novos). Nunca serve a produção.

`routers/vibe_schedule.py` tem o diretório de agendas fixo em /srv/projetos/replay-agora-novo-stage/var/vibe-schedule; aqui ele é redirecionado
para VIBE_BASE (obrigatório e diferente do de produção). Recusa: porta 18082, banco/armazenamento/agendas dentro da instalação de produção ou em caminhos listados em PROD_PATHS (separados por ':'), e
arquivos de banco/armazenamento/agendas que coincidam entre si ou com o spool do relay. Isola também o que a configuração padrão herdaria da máquina:
spool do relay próprio, e-mail (SMTP) e login Google desligados, URL pública local, NODE_ID de homologação.

    DATABASE_URL=sqlite:////tmp/homolog/replay.db STORAGE_DIR=/tmp/homolog/storage VIBE_BASE=/tmp/homolog/vibe SECRET_KEY=<chave de homologação> \
    python scripts/release/run_homologacao.py --port 18099
"""
import argparse, os, sys
from pathlib import Path

PROD = Path("/srv/projetos/replay-agora-novo-stage")
EXTRA = [Path(x) for x in os.environ.get("PROD_PATHS", "").split(":") if x]      # ex.: PROD_PATHS=/srv/projetos/replay-agora-novo-stage:<DB de produção>:<STORAGE de produção>
ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=18099); a = ap.parse_args()
vb = os.environ.get("VIBE_BASE", ""); db = os.environ.get("DATABASE_URL", ""); st = os.environ.get("STORAGE_DIR", "")
def inside_prod(p: str) -> bool:
    try:
        r = Path(p).resolve()
        return any(x == r or x in r.parents or r in x.parents for x in [PROD.resolve(), *[e.resolve() for e in EXTRA]])     # dentro OU contendo a produção
    except OSError:
        return True
if a.port == 18082: sys.exit("porta 18082 é da produção")
if not (vb and db and st and os.environ.get("SECRET_KEY")): sys.exit("defina DATABASE_URL, STORAGE_DIR, VIBE_BASE e SECRET_KEY (de homologação)")
if inside_prod(vb) or inside_prod(st) or inside_prod(db.replace("sqlite:///", "")): sys.exit("recusado: caminho dentro da instalação de produção (use cópias em /tmp ou pasta de homologação)")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "api"))
sys.path.insert(1, str(Path(__file__).resolve().parents[2] / "services" / "media-worker"))
dbp = db.replace("sqlite:///", "")
if not db.startswith("sqlite:///") or ":memory:" in db: sys.exit("use um arquivo sqlite de homologação (sqlite:////caminho/replay.db)")
if len({str(Path(x).resolve()) for x in (dbp, st, vb)}) != 3: sys.exit("banco, armazenamento e agendas precisam ser caminhos diferentes")
spool = Path(vb).resolve().parent / "relay-spool"
if inside_prod(str(spool)): sys.exit("recusado: spool dentro da produção")
os.environ.update(RELAY_SPOOL_DIR=str(spool), SMTP_HOST="", SMTP_USER="", SMTP_PASSWORD="", GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_SECRET_FILE="",
                  PUBLIC_BASE_URL=f"http://127.0.0.1:{a.port}", NODE_ID="homologacao", NODE_ROLE="primary")
spool.mkdir(parents=True, exist_ok=True); os.chmod(spool, 0o700)
Path(vb).mkdir(parents=True, exist_ok=True); os.chmod(vb, 0o700)
print(f"homologação isolada: porta {a.port} · banco {dbp} · storage {st} · agendas {vb} · spool {spool}", file=sys.stderr)
from app.main import app                      # noqa: E402
from app.routers import vibe_schedule as vs  # noqa: E402
vs.BASE = Path(vb)
import uvicorn                                # noqa: E402
uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")
