#!/usr/bin/python3 -I -S
"""Auxiliar PRIVILEGIADO mínimo da duração dos replays (Replay Agora, Fase 4B).

Instalação: arquivo único, SOMENTE biblioteca padrão, de propriedade do root e sem escrita para grupo/outros, junto com todos
os diretórios acima dele (`/opt/replayagora/libexec/`). É executado por `sudo` com comandos EXATOS (ver
deploy/sudoers/replayagora-duration-sync.example) como `/usr/bin/python3 -I -S <este arquivo> ARGS`.

Interface (nada além disto; qualquer outra coisa => erro de uso, sem tocar em arquivo algum):
    --check                  imprime UMA linha JSON com a duração de Q01/Q02 (leitura)
    --set NN SS              NN em {01,02}; SS em {10,15,20,30}; altera SÓ essa quadra
NÃO existem --activate, --prepare, --rollback, comandos arbitrários, shell nem reinício de serviços.

Modelo de segurança (os diretórios operacionais pertencem ao usuário `replayadmin`, modo 0700 — podem ser trocados por ele):
 1. Tudo o que é de CONFIANÇA (política, manifesto, este arquivo, trava) é lido como root, exigindo dono root, sem escrita para
    grupo/outros, arquivo regular, sem links simbólicos, 1 link físico, e toda a cadeia de diretórios acima com a mesma regra.
 2. Antes de tocar QUALQUER arquivo operacional, o processo ABDICA do root (setgroups([]), setresgid, setresuid para o dono dos
    dados, irreversível) e ainda ativa no_new_privs. Assim, mesmo que uma corrida de arquivos ocorresse, o núcleo só permite o
    que o próprio `replayadmin` já poderia fazer: não há ganho de privilégio possível.
 3. Defesa em profundidade: acesso por descritor de diretório (openat) componente a componente com O_NOFOLLOW; arquivo-alvo
    aberto com O_NOFOLLOW; exige arquivo regular do dono, 1 link, sem escrita para grupo/outros; gravação atômica (arquivo
    temporário O_EXCL|O_NOFOLLOW no MESMO diretório + renameat + fsync); detecção de troca concorrente (inode/mtime/tamanho);
    releitura de verificação com restauração do conteúdo original se divergir.
 4. Escreve apenas um inteiro 10/15/20/30 na chave declarada na política; chave ausente ou de tipo errado => recusa.
 5. Trava exclusiva (flock) em diretório root-only: dois auxiliares nunca operam ao mesmo tempo.
Códigos de saída: 0 ok; 64 uso; 65 política/manifesto/instalação inválidos; 66 caminho/arquivo inseguro; 70 falha; 73 conflito
de escrita concorrente; 75 ocupado; 77 privilégio insuficiente ou recusado.
"""
import errno
import fcntl
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import time

POLICY_PATH = "/etc/replayagora/duration-helper.json"
MANIFEST_PREFIX = "/var/backups/replayagora-duration-per-court/"
DATA_PREFIX = "/srv/replayagora/"
LOCK_DIR = "/run/replayagora-duration-helper"
SYSTEMCTL = "/usr/bin/systemctl"
TRUSTED_UID = 0
OPTIONS = (10, 15, 20, 30)
COURTS = ("01", "02")
MAX_JSON = 1 << 20

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.json\Z")
_COMP = re.compile(r"^[A-Za-z0-9._-]{1,64}\Z")
_KEY = re.compile(r"^[A-Za-z0-9_]{1,40}\Z")
_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\Z")
_UNIT = re.compile(r"^replayagora-[a-z0-9-]{1,40}\.service\Z")
_SET = re.compile(r"^(10|15|20|30)\Z", re.ASCII)
_NN = re.compile(r"^0[12]\Z", re.ASCII)


class Refuse(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


# ----------------------------------------------------------------------------------------------- confiança (root)
def _split(path: str) -> list[str]:
    if (not isinstance(path, str) or not path.startswith("/") or "\x00" in path or os.path.normpath(path) != path
            or path == "/"):
        raise Refuse(65, "caminho não normalizado ou relativo")
    return path.split("/")[1:]


def read_trusted(path: str, *, trust_root: str, trusted_uid: int, what: str) -> bytes:
    """Lê arquivo de configuração de confiança: toda a cadeia a partir de `trust_root` e o arquivo são do `trusted_uid`, sem
    escrita para grupo/outros, sem links simbólicos; arquivo regular com 1 link físico."""
    parts = _split(path)
    root_parts = [] if trust_root == "/" else _split(trust_root)
    if parts[: len(root_parts)] != root_parts:
        raise Refuse(65, f"{what}: fora da árvore de confiança")
    cur = "/" + "/".join(root_parts)
    chain = [cur] if root_parts else ["/"]
    for comp in parts[len(root_parts):-1]:
        cur = cur.rstrip("/") + "/" + comp
        chain.append(cur)
    for d in chain:
        st = os.lstat(d) if os.path.lexists(d) else None
        if st is None or not stat.S_ISDIR(st.st_mode) or st.st_uid != trusted_uid or st.st_mode & 0o022:
            raise Refuse(65, f"{what}: diretório não confiável")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise Refuse(65, f"{what}: não foi possível abrir ({errno.errorcode.get(exc.errno, 'erro')})") from exc
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != trusted_uid or st.st_mode & 0o022 or st.st_nlink != 1
                or st.st_size > MAX_JSON):
            raise Refuse(65, f"{what}: arquivo não confiável (dono, permissões, tipo ou tamanho)")
        data = b""
        while chunk := os.read(fd, 65536):
            data += chunk
        return data
    finally:
        os.close(fd)


def load_json_obj(raw: bytes, what: str) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise Refuse(65, f"{what}: JSON inválido") from exc
    if not isinstance(obj, dict):
        raise Refuse(65, f"{what}: esperado objeto JSON")
    return obj


def validate_policy(pol: dict, data_prefix: str) -> dict:
    allowed = {"version", "owner", "toolSha256", "manifest", "courts", "_doc"}
    if set(pol) - allowed or pol.get("version") != 1:
        raise Refuse(65, "política: versão ou campos desconhecidos")
    owner = pol.get("owner")
    if not isinstance(owner, str) or not _USER.match(owner) or owner == "root":
        raise Refuse(65, "política: dono dos dados inválido")
    man = pol.get("manifest")
    if (not isinstance(man, dict) or set(man) - {"path", "require"} or not isinstance(man.get("path"), str)
            or not isinstance(man.get("require", {}), dict)):
        raise Refuse(65, "política: manifesto inválido")
    for k, v in man.get("require", {}).items():
        if not isinstance(k, str) or not _KEY.match(k) or not isinstance(v, (str, int)) or isinstance(v, bool):
            raise Refuse(65, "política: requisito de manifesto inválido")
    courts = pol.get("courts")
    if not isinstance(courts, dict) or not courts or set(courts) - set(COURTS):
        raise Refuse(65, "política: quadras inválidas")
    seen = set()
    for nn, c in courts.items():
        if not isinstance(c, dict) or set(c) != {"dir", "file", "keyPath", "unit"}:
            raise Refuse(65, f"política: quadra {nn} incompleta")
        parts = _split(c["dir"])
        if not c["dir"].startswith(data_prefix) or any(not _COMP.match(p) or p in (".", "..") for p in parts):
            raise Refuse(65, f"política: diretório da quadra {nn} fora de {data_prefix}")
        if not isinstance(c["file"], str) or not _NAME.match(c["file"]):
            raise Refuse(65, f"política: arquivo da quadra {nn} inválido (substitua os valores de exemplo)")
        kp = c["keyPath"]
        if not isinstance(kp, list) or not 1 <= len(kp) <= 4 or any(not isinstance(k, str) or not _KEY.match(k) for k in kp):
            raise Refuse(65, f"política: keyPath da quadra {nn} inválido")
        if not isinstance(c["unit"], str) or not _UNIT.match(c["unit"]):
            raise Refuse(65, f"política: unidade da quadra {nn} inválida")
        if (c["dir"], c["file"]) in seen:
            raise Refuse(65, "política: quadras apontam para o mesmo arquivo")
        seen.add((c["dir"], c["file"]))
    return pol


def check_manifest(pol: dict, *, trust_root: str, trusted_uid: int, manifest_prefix: str) -> None:
    path = pol["manifest"]["path"]
    if not path.startswith(manifest_prefix):
        raise Refuse(65, "manifesto fora do diretório esperado")
    obj = load_json_obj(read_trusted(path, trust_root=trust_root, trusted_uid=trusted_uid, what="manifesto"), "manifesto")
    for k, v in pol["manifest"].get("require", {}).items():
        if obj.get(k) != v:
            raise Refuse(65, f"manifesto: requisito '{k}' não atendido")


def acquire_lock(lock_dir: str, trusted_uid: int, timeout: float):
    try:
        os.mkdir(lock_dir, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(lock_dir)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != trusted_uid or st.st_mode & 0o077:
        raise Refuse(65, "diretório de trava inseguro")
    fd = os.open(os.path.join(lock_dir, "helper.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    fst = os.fstat(fd)
    if not stat.S_ISREG(fst.st_mode) or fst.st_uid != trusted_uid or fst.st_nlink != 1:
        os.close(fd)
        raise Refuse(65, "arquivo de trava inseguro")
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise Refuse(75, "outro auxiliar está em execução")
            time.sleep(0.05)


def drop_privileges(uid: int, gid: int) -> None:
    """Irreversível. Depois disto nenhuma operação de arquivo tem mais poder que o dono dos dados."""
    if os.geteuid() == 0:
        os.setgroups([])
        os.setresgid(gid, gid, gid)
        os.setresuid(uid, uid, uid)
        if os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid):
            raise Refuse(77, "falha ao abdicar de privilégios")
        try:
            os.setuid(0)
        except PermissionError:
            pass
        else:
            raise Refuse(77, "privilégio root recuperável; abortado")
    elif os.geteuid() != uid:
        raise Refuse(77, "executar como root (sudo) ou como o dono dos dados")
    try:                                                            # no_new_privs: melhor esforço (Linux)
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0)
    except Exception:
        pass
    os.umask(0o077)
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except Exception:
        pass


# ----------------------------------------------------------------------------------------------- dados (sem privilégio)
def open_dir_nofollow(path: str, owner_uid: int) -> int:
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for comp in _split(path):
            try:
                nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            except OSError as exc:
                raise Refuse(66, "caminho com link simbólico, ausente ou trocado") from exc
            os.close(fd)
            fd = nfd
        st = os.fstat(fd)
        if st.st_uid != owner_uid or st.st_mode & 0o022:
            raise Refuse(66, "diretório da quadra com dono ou permissões inesperados")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _walk(obj, key_path):
    cur = obj
    for k in key_path[:-1]:
        cur = cur.get(k) if isinstance(cur, dict) else None
        if not isinstance(cur, dict):
            raise Refuse(66, "chave de duração ausente no arquivo da quadra")
    return cur


def read_value(dirfd: int, name: str, key_path: list, owner_uid: int):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dirfd)
    except OSError as exc:
        raise Refuse(66, "arquivo da quadra ausente ou é link simbólico") from exc
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != owner_uid or st.st_nlink != 1 or st.st_mode & 0o022
                or st.st_size > MAX_JSON):
            raise Refuse(66, "arquivo da quadra inseguro (tipo, dono, links ou permissões)")
        raw = b""
        while chunk := os.read(fd, 65536):
            raw += chunk
    finally:
        os.close(fd)
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise Refuse(66, "JSON da quadra inválido") from exc
    if not isinstance(obj, dict):
        raise Refuse(66, "JSON da quadra inválido")
    holder = _walk(obj, key_path)
    value = holder.get(key_path[-1])
    if type(value) is not int:
        raise Refuse(66, "chave de duração ausente ou não inteira")
    return st, raw, obj, holder, value


def _serialize(obj, raw_original: bytes) -> bytes:
    text = raw_original.decode("utf-8")
    m = re.match(r"^\{\n( +)\S", text)
    out = json.dumps(obj, ensure_ascii=False, indent=len(m.group(1)) if m else None, separators=(",", ": ") if m else (", ", ": "))
    return (out + ("\n" if text.endswith("\n") else "")).encode("utf-8")


def atomic_replace(dirfd: int, name: str, st_before, new_bytes: bytes, hooks: dict) -> None:
    tmp = f".{name}.tmp{os.getpid()}{os.urandom(4).hex()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dirfd)
    try:
        try:
            view = memoryview(new_bytes)
            while view:
                view = view[os.write(fd, view):]
            os.fchmod(fd, stat.S_IMODE(st_before.st_mode))
            os.fsync(fd)
        finally:
            os.close(fd)
        if hooks.get("before_rename"):
            hooks["before_rename"]()
        now = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
        same = (stat.S_ISREG(now.st_mode) and (now.st_ino, now.st_dev, now.st_mtime_ns, now.st_size, now.st_nlink)
                == (st_before.st_ino, st_before.st_dev, st_before.st_mtime_ns, st_before.st_size, st_before.st_nlink))
        if not same:
            raise Refuse(73, "arquivo da quadra mudou durante a operação")
        os.rename(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
        os.fsync(dirfd)
    finally:
        try:
            os.unlink(tmp, dir_fd=dirfd)
        except OSError:
            pass


def set_value(dirfd, name, key_path, owner_uid, seconds: int, hooks: dict) -> dict:
    for _ in range(3):
        st, raw, obj, holder, current = read_value(dirfd, name, key_path, owner_uid)
        if hooks.get("after_read"):
            hooks["after_read"]()
        if current == seconds:
            return {"changed": False, "duration": seconds}
        holder[key_path[-1]] = seconds
        try:
            atomic_replace(dirfd, name, st, _serialize(obj, raw), hooks)
        except Refuse as exc:
            if exc.code == 73:
                continue                                           # troca concorrente: relê e tenta de novo
            raise
        except OSError as exc:
            raise Refuse(70, f"falha na gravação atômica ({errno.errorcode.get(exc.errno, 'erro')})") from exc
        st2, raw2, _, _, after = read_value(dirfd, name, key_path, owner_uid)
        if after != seconds:                                       # releitura divergente: restaura o conteúdo original
            try:
                atomic_replace(dirfd, name, st2, raw, {})
            except Exception:
                pass
            raise Refuse(70, "verificação pós-gravação divergente; conteúdo original restaurado")
        return {"changed": True, "duration": seconds}
    raise Refuse(73, "conflito de escrita concorrente persistente")


def engine_state(systemctl: str, unit: str) -> str:
    try:
        r = subprocess.run([systemctl, "is-active", unit], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL,
                           env={"PATH": "/usr/bin:/bin", "LANG": "C"}, close_fds=True, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    out = (r.stdout or "").strip()
    return "active" if out == "active" else "inactive" if out in ("inactive", "failed", "activating", "deactivating") else "unknown"


# ----------------------------------------------------------------------------------------------- orquestração
def parse_args(argv):
    if argv == ["--check"]:
        return ("check", None, None)
    if len(argv) == 3 and argv[0] == "--set" and _NN.match(argv[1]) and _SET.match(argv[2]):
        return ("set", argv[1], int(argv[2]))
    raise Refuse(64, "uso: --check | --set {01|02} {10|15|20|30}")


def _pwd_owner(name: str):
    try:
        p = pwd.getpwnam(name)
    except KeyError as exc:
        raise Refuse(65, "dono dos dados inexistente") from exc
    return p.pw_uid, p.pw_gid


def run(argv, *, policy_path=POLICY_PATH, trust_root="/", trusted_uid=TRUSTED_UID, resolve_owner=_pwd_owner,
        lock_dir=LOCK_DIR, lock_timeout=10.0, systemctl=SYSTEMCTL, data_prefix=DATA_PREFIX,
        manifest_prefix=MANIFEST_PREFIX, hooks=None, out=None, err=None, verify_self=True, self_path=None) -> int:
    out, err, hooks = out or sys.stdout, err or sys.stderr, hooks or {}
    try:
        mode, nn, seconds = parse_args(list(argv))                 # 1) uso: antes de qualquer acesso a arquivo
        if verify_self:                                            # 2) este próprio arquivo e sua cadeia de diretórios
            read_trusted(self_path or os.path.abspath(__file__), trust_root=trust_root, trusted_uid=trusted_uid, what="auxiliar")
        pol = validate_policy(load_json_obj(read_trusted(policy_path, trust_root=trust_root, trusted_uid=trusted_uid,
                                                         what="política"), "política"), data_prefix)
        check_manifest(pol, trust_root=trust_root, trusted_uid=trusted_uid, manifest_prefix=manifest_prefix)
        courts = pol["courts"]
        if mode == "set" and nn not in courts:
            raise Refuse(64, "quadra não configurada na política")
        uid, gid = resolve_owner(pol["owner"])
        if uid == 0:
            raise Refuse(65, "dono dos dados não pode ser root")
        lock_fd = acquire_lock(lock_dir, trusted_uid, lock_timeout)
        try:
            drop_privileges(uid, gid)                              # 3) a partir daqui, sem poder de root
            result = {"schema": 1, "tool": "duration-helper/1", "manifest": "ok", "courts": {}}
            for n, c in courts.items():
                if mode == "set" and n != nn:
                    continue
                entry = {"duration": None, "source": "error", "engine": "unknown"}
                dirfd = None
                try:
                    dirfd = open_dir_nofollow(c["dir"], uid)
                    if mode == "set":
                        r = set_value(dirfd, c["file"], c["keyPath"], uid, seconds, hooks)
                        entry.update(duration=r["duration"], source="ok", changed=r["changed"])
                    else:
                        _, _, _, _, v = read_value(dirfd, c["file"], c["keyPath"], uid)
                        entry.update(duration=v, source="ok" if v in OPTIONS else "invalid")
                except Refuse as exc:
                    if mode == "set":
                        raise
                    entry["error"] = exc.msg
                finally:
                    if dirfd is not None:
                        os.close(dirfd)
                entry["engine"] = engine_state(systemctl, c["unit"])
                result["courts"][n] = entry
            out.write(json.dumps(result, sort_keys=True) + "\n")
            return 0
        finally:
            os.close(lock_fd)
    except Refuse as exc:
        err.write(json.dumps({"error": exc.msg, "code": exc.code}, ensure_ascii=False) + "\n")
        return exc.code
    except OSError as exc:
        err.write(json.dumps({"error": f"erro de sistema ({errno.errorcode.get(exc.errno, 'erro')})", "code": 70}) + "\n")
        return 70


def main() -> int:
    if os.geteuid() != 0:
        sys.stderr.write(json.dumps({"error": "requer root (via sudo)", "code": 77}) + "\n")
        return 77
    os.closerange(3, 256)
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
