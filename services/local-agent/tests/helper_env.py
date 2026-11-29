"""Ambiente isolado para testar o auxiliar privilegiado SEM tocar em sistema real (tudo em /tmp/rag-helper-*)."""
import importlib.util
import json
import os
import pwd
import shutil
import stat
import sys
import tempfile
from io import StringIO
from pathlib import Path

HELPER_SRC = Path(__file__).resolve().parents[3] / "deploy" / "libexec" / "replayagora_duration_helper.py"
IS_ROOT = os.geteuid() == 0
COURT_JSON = {
    "01": ("quadra01.json", ["duracao_segundos"], json.dumps({"quadra": "QUADRA_01", "duracao_segundos": 15, "outro": {"x": 1}}, indent=2) + "\n"),
    "02": ("quadra02.json", ["replay", "duration_s"], json.dumps({"replay": {"duration_s": 20, "modo": "x"}, "quadra": "QUADRA_02"}, indent=4)),
}


class Env:
    pass


def build_env() -> Env:
    e = Env()
    e.base = Path(tempfile.mkdtemp(prefix="rag-helper-", dir="/tmp"))
    os.chmod(e.base, 0o755)
    e.trusted_uid = os.geteuid()
    if IS_ROOT:
        e.owner_name, e.owner_uid, e.owner_gid = "nobody", pwd.getpwnam("nobody").pw_uid, pwd.getpwnam("nobody").pw_gid
    else:
        p = pwd.getpwuid(os.geteuid())
        e.owner_name, e.owner_uid, e.owner_gid = p.pw_name, p.pw_uid, p.pw_gid
    e.sysroot = e.base / "sys"
    for d in ("etc", "var/backups/replayagora-duration-per-court", "libexec", "run"):
        (e.sysroot / d).mkdir(parents=True, mode=0o755, exist_ok=True)
    for d in [e.sysroot, *[x for x in e.sysroot.rglob("*") if x.is_dir()]]:
        os.chmod(d, 0o755)
    e.data_prefix = str(e.base / "srv" / "replayagora") + "/"
    e.dirs, e.files, e.keys = {}, {}, {}
    for nn, (name, key, text) in COURT_JSON.items():
        d = e.base / "srv" / "replayagora" / f"quadra{nn}" / "app"
        d.mkdir(parents=True)
        for anc in (e.base / "srv", e.base / "srv" / "replayagora", d.parent):
            os.chmod(anc, 0o755)
        os.chmod(d, 0o700)
        f = d / name
        f.write_text(text)
        os.chmod(f, 0o600)
        if IS_ROOT:
            os.chown(d.parent, e.owner_uid, e.owner_gid)               # pasta da quadra também do dono (pode renomear `app`)
            os.chown(d, e.owner_uid, e.owner_gid)
            os.chown(f, e.owner_uid, e.owner_gid)
        e.dirs[nn], e.files[nn], e.keys[nn] = d, f, key
    e.scratch = e.base / "scratch"                                     # área do DONO dos dados (marcadores/ganchos de teste)
    e.scratch.mkdir(mode=0o700)
    if IS_ROOT:
        os.chown(e.scratch, e.owner_uid, e.owner_gid)
    e.policy_path = e.sysroot / "etc" / "duration-helper.json"
    e.manifest_path = e.sysroot / "var/backups/replayagora-duration-per-court/manifest.json"
    e.lock_dir = e.sysroot / "run" / "helper-lock"
    e.engine = e.base / "engine-state"
    e.engine.write_text("replayagora-replay01.service=active\nreplayagora-replay02.service=active\n")
    e.systemctl = e.sysroot / "libexec" / "systemctl-stub"
    e.systemctl.write_text('#!/bin/sh\ngrep "^$2=" %s | cut -d= -f2\n' % e.engine)
    os.chmod(e.systemctl, 0o755)
    e.canary = e.sysroot / "canary.txt"
    e.canary.write_text("NAO-ALTERAR\n")
    os.chmod(e.canary, 0o600)
    e.policy = {"version": 1, "owner": e.owner_name, "toolSha256": "d" * 64,
                "manifest": {"path": str(e.manifest_path), "require": {"phase": "active"}},
                "courts": {nn: {"dir": str(e.dirs[nn]), "file": COURT_JSON[nn][0], "keyPath": COURT_JSON[nn][1],
                                "unit": f"replayagora-replay{nn}.service"} for nn in ("01", "02")}}
    e.write_policy()
    e.manifest_path.write_text(json.dumps({"phase": "active", "note": "x"}))
    os.chmod(e.manifest_path, 0o644)
    e.copy = e.sysroot / "libexec" / "replayagora_duration_helper.py"
    shutil.copy(HELPER_SRC, e.copy)
    os.chmod(e.copy, 0o755)
    return e


def _write_policy(self, pol=None, mode=0o644):
    self.policy_path.write_text(json.dumps(pol if pol is not None else self.policy))
    os.chmod(self.policy_path, mode)


Env.write_policy = _write_policy
Env.set_engine = lambda self, nn, state: self.engine.write_text(
    "".join(f"replayagora-replay{n}.service={state if n == nn else 'active'}\n" for n in ("01", "02")))
Env.read = lambda self, nn: json.loads(self.files[nn].read_text())


def destroy(e: Env) -> None:
    shutil.rmtree(e.base, ignore_errors=True)


def load_helper(e: Env):
    spec = importlib.util.spec_from_file_location("rag_duration_helper_under_test", e.copy)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _kwargs(e: Env, **over):
    kw = dict(policy_path=str(e.policy_path), trust_root=str(e.sysroot), trusted_uid=e.trusted_uid,
              resolve_owner=lambda name: (e.owner_uid, e.owner_gid), lock_dir=str(e.lock_dir), lock_timeout=2.0,
              systemctl=str(e.systemctl), data_prefix=e.data_prefix,
              manifest_prefix=str(e.sysroot / "var/backups/replayagora-duration-per-court") + "/", verify_self=True,
              self_path=str(e.copy))
    kw.update(over)
    return kw


def spawn(e: Env, argv, hooks=None, setup=None, **over):
    """Executa helper.run em PROCESSO FILHO (ele abdica de root de forma irreversível). Retorna (pid, fd de leitura)."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        code = 99
        out, err, extra = StringIO(), StringIO(), {}
        try:
            os.close(r)
            H = load_helper(e)
            sys.modules["rag_duration_helper_under_test"] = H
            if setup:
                setup(H)
            code = H.run(argv, out=out, err=err, hooks=hooks, **_kwargs(e, **over))
            extra = {"resuid": list(os.getresuid()), "euid": os.geteuid()}
        except BaseException as exc:            # nunca deixar o filho voltar ao pytest
            err.write(f"CRASH {type(exc).__name__}: {exc}")
        finally:
            try:
                os.write(w, json.dumps({"code": code, "out": out.getvalue(), "err": err.getvalue(), "extra": extra}).encode())
            finally:
                os._exit(0)
    os.close(w)
    return pid, r


def collect(pid, r):
    data = b""
    while chunk := os.read(r, 65536):
        data += chunk
    os.close(r)
    os.waitpid(pid, 0)
    d = json.loads(data.decode())
    return d["code"], d["out"], d["err"], d["extra"]


def call(e: Env, argv, **kw):
    return collect(*spawn(e, argv, **kw))


def cli_copy(e: Env) -> Path:
    """Cópia do auxiliar com as constantes de produção trocadas pelas do ambiente de teste (para executar via CLI/PrivilegedHelperTool)."""
    src = HELPER_SRC.read_text()
    rep = {'POLICY_PATH = "/etc/replayagora/duration-helper.json"': f'POLICY_PATH = {str(e.policy_path)!r}',
           'MANIFEST_PREFIX = "/var/backups/replayagora-duration-per-court/"': f'MANIFEST_PREFIX = {str(e.sysroot / "var/backups/replayagora-duration-per-court") + "/"!r}',
           'DATA_PREFIX = "/srv/replayagora/"': f'DATA_PREFIX = {e.data_prefix!r}',
           'LOCK_DIR = "/run/replayagora-duration-helper"': f'LOCK_DIR = {str(e.lock_dir)!r}',
           'SYSTEMCTL = "/usr/bin/systemctl"': f'SYSTEMCTL = {str(e.systemctl)!r}',
           'TRUSTED_UID = 0': f'TRUSTED_UID = {e.trusted_uid}',
           'trust_root="/", trusted_uid': f'trust_root={str(e.sysroot)!r}, trusted_uid'}
    for a, b in rep.items():
        assert a in src, a
        src = src.replace(a, b)
    p = e.sysroot / "libexec" / "replayagora_duration_helper_cli.py"
    p.write_text(src)
    os.chmod(p, 0o755)
    return p
