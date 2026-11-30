"""Auxiliar privilegiado mínimo: política/manifesto confiáveis, abdicação de root, anti-symlink/corrida, gravação atômica.

Tudo em /tmp/rag-helper-* com ferramenta e `systemctl` simulados. Cada chamada roda em PROCESSO FILHO (o auxiliar abdica de root
de forma irreversível). Não toca em sistema real, serviços, câmeras, Arduino, buffers ou motores."""
import ast
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import helper_env as he
from helper_env import call, spawn, collect

ROOT_ONLY = pytest.mark.skipif(not he.IS_ROOT, reason="requer root para chown/abdicação real")


@pytest.fixture
def env():
    e = he.build_env()
    yield e
    he.destroy(e)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def result(out):
    return json.loads(out.strip().splitlines()[-1])


# ------------------------------------------------------------------------------------------------ leitura e gravação
def test_check_reads_both_courts_and_engine_state(env):
    code, out, err, extra = call(env, ["--check"])
    assert code == 0, err
    d = result(out)
    assert d["schema"] == 1 and d["manifest"] == "ok"
    assert d["courts"]["01"] == {"duration": 15, "source": "ok", "engine": "active"}
    assert d["courts"]["02"] == {"duration": 20, "source": "ok", "engine": "active"}
    env.set_engine("02", "inactive")
    d = result(call(env, ["--check"])[1])
    assert d["courts"]["02"]["engine"] == "inactive" and d["courts"]["01"]["engine"] == "active"


def test_check_isolates_a_broken_court_from_the_other(env):
    env.files["02"].write_text("{corrompido")
    code, out, err, _ = call(env, ["--check"])
    d = result(out)
    assert code == 0 and d["courts"]["01"]["duration"] == 15 and d["courts"]["02"]["source"] == "error" and d["courts"]["02"]["duration"] is None


@pytest.mark.parametrize("court", ["01", "02"])
@pytest.mark.parametrize("seconds", [10, 15, 20, 30])
def test_set_changes_only_that_court_and_preserves_everything_else(env, court, seconds):
    other = "02" if court == "01" else "01"
    before_other = sha(env.files[other])
    st0 = env.files[court].stat()
    code, out, err, _ = call(env, ["--set", court, str(seconds)])
    assert code == 0, err
    new = env.read(court)
    holder = new
    for k in env.keys[court][:-1]:
        holder = holder[k]
    assert holder[env.keys[court][-1]] == seconds
    assert sha(env.files[other]) == before_other                       # a outra quadra não é tocada nem reescrita
    st1 = env.files[court].stat()
    assert stat.S_IMODE(st1.st_mode) == 0o600 and st1.st_uid == env.owner_uid       # modo e dono preservados
    assert [p.name for p in env.dirs[court].iterdir()] == [env.files[court].name]    # nenhum temporário sobra
    text = env.files[court].read_text()
    assert text.endswith("\n") == (court == "01")                      # formato (indentação/newline final) preservado
    assert ('    "' in text) == (court == "02") or court == "01"
    assert (new["outro"] == {"x": 1}) if court == "01" else (new["replay"]["modo"] == "x" and new["quadra"] == "QUADRA_02")


def test_set_same_value_is_idempotent_and_does_not_rewrite(env):
    st0 = env.files["01"].stat()
    code, out, _, _ = call(env, ["--set", "01", "15"])
    assert code == 0 and result(out)["courts"]["01"]["changed"] is False
    st1 = env.files["01"].stat()
    assert (st0.st_ino, st0.st_mtime_ns) == (st1.st_ino, st1.st_mtime_ns)


@ROOT_ONLY
def test_helper_really_drops_root_before_touching_data(env):
    code, out, err, extra = call(env, ["--set", "02", "30"])
    assert code == 0, err
    assert extra["resuid"] == [env.owner_uid] * 3 and extra["euid"] == env.owner_uid != 0


@ROOT_ONLY
def test_after_drop_even_a_followed_symlink_could_not_reach_root_files(env):
    """Defesa em profundidade: mesmo SEM O_NOFOLLOW o núcleo negaria a escrita (já sem root) e o root não volta."""
    r_, w_ = os.pipe()
    pid = os.fork()
    if pid == 0:
        res = b"CRASH"
        try:
            H = he.load_helper(env)
            H.drop_privileges(env.owner_uid, env.owner_gid)
            try:
                with open(env.canary, "a") as f:
                    f.write("invadido")
                res = b"WROTE"
            except PermissionError:
                res = b"DENIED"
            try:
                os.setuid(0)
                res += b"+REGAINED"
            except PermissionError:
                pass
        finally:
            os.write(w_, res)
            os._exit(0)
    os.close(w_)
    got = os.read(r_, 100)
    os.waitpid(pid, 0)
    assert got == b"DENIED" and env.canary.read_text() == "NAO-ALTERAR\n"


# ------------------------------------------------------------------------------------------------ argumentos e caminhos
BAD_ARGS = [[], ["--check", "x"], ["--check", "--set", "01", "20"], ["--set"], ["--set", "01"], ["--set", "03", "20"],
            ["--set", "01", "25"], ["--set", "01", "020"], ["--set", "01", "20", "x"], ["--set", "../01", "20"],
            ["--set", "01", "20; reboot"], ["--set", "01", " 20"], ["--set", "１", "20"], ["--set", "01", "２０"],
            ["--activate"], ["--prepare"], ["--rollback"], ["--rollback", "01"], ["--restart"], ["--policy", "/tmp/x"],
            ["--set", "-1", "20"], ["--set", "01", "-20"], ["--SET", "01", "20"], ["--check\n"], ["--help"], ["/bin/sh"],
            ["--set", "01", "20\n"], ["--set", "01\x00", "20"]]


@pytest.mark.parametrize("argv", BAD_ARGS)
def test_unauthorized_arguments_are_refused_before_any_file_access(env, argv):
    env.policy_path.unlink()                                           # prova: nem a política é aberta antes de validar argumentos
    before = {n: sha(env.files[n]) for n in env.files}
    code, out, err, _ = call(env, argv)
    assert code == 64 and out == "", (argv, err)
    assert {n: sha(env.files[n]) for n in env.files} == before and not env.lock_dir.exists()


def test_main_refuses_non_root_and_ignores_policy_overrides(env, monkeypatch):
    H = he.load_helper(env)
    monkeypatch.setattr(H.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(H.sys, "argv", ["h", "--check"])
    assert H.main() == 77
    with pytest.raises(TypeError):
        H.run(["--check"], arquivo_arbitrario="/tmp/x")                # não existe parâmetro para comandos/caminhos livres


# ------------------------------------------------------------------------------------------------ política, manifesto, permissões
def mutate_policy(env, fn, mode=0o644):
    pol = json.loads(json.dumps(env.policy))
    fn(pol)
    env.write_policy(pol, mode)


@pytest.mark.parametrize("fn", [
    lambda p: p["courts"]["01"].update(file="<CONFIRMAR>.json"),                 # valores de exemplo nunca valem
    lambda p: p["courts"]["01"].update(file="../outra.json"),
    lambda p: p["courts"]["01"].update(file="a/b.json"),
    lambda p: p["courts"]["01"].update(dir="relativo/app"),
    lambda p: p["courts"]["01"].update(dir="/etc"),
    lambda p: p["courts"]["01"].update(dir="/srv/replayagora/../etc"),
    lambda p: p["courts"]["01"].update(keyPath=[]),
    lambda p: p["courts"]["01"].update(keyPath=["a b"]),
    lambda p: p["courts"]["01"].update(unit="ssh.service"),
    lambda p: p["courts"]["01"].update(extra="x"),
    lambda p: p["courts"].update({"03": p["courts"]["01"]}),
    lambda p: p["courts"]["02"].update(dir=p["courts"]["01"]["dir"], file=p["courts"]["01"]["file"]),
    lambda p: p.update(owner="root"),
    lambda p: p.update(owner="Nome Inválido"),
    lambda p: p.update(version=2),
    lambda p: p.update(comando="rm -rf /"),
    lambda p: p["manifest"].update(path="/etc/shadow"),
    lambda p: p["manifest"].update(require={"phase": ["active"]}),
    lambda p: p.update(toolSha256="d" * 64),  # campo nao verificado deve ser recusado
])
def test_invalid_or_unsafe_policy_is_refused(env, fn):
    mutate_policy(env, fn)
    before = {n: sha(env.files[n]) for n in env.files}
    code, out, err, _ = call(env, ["--set", "01", "20"])
    assert code == 65 and out == "", err
    assert {n: sha(env.files[n]) for n in env.files} == before


def test_policy_and_manifest_permission_and_type_checks(env):
    for path, label in ((env.policy_path, "política"), (env.manifest_path, "manifesto")):
        orig = path.read_bytes()
        for mode in (0o664, 0o666, 0o646):
            os.chmod(path, mode)
            assert call(env, ["--check"])[0] == 65, (label, oct(mode))
        os.chmod(path, 0o644)
        assert call(env, ["--check"])[0] == 0
        path.unlink()
        assert call(env, ["--check"])[0] == 65                        # ausente
        target = env.sysroot / "alvo.json"
        target.write_bytes(orig)
        os.chmod(target, 0o644)
        path.symlink_to(target)
        assert call(env, ["--check"])[0] == 65                        # symlink
        path.unlink()
        path.write_bytes(orig)
        os.chmod(path, 0o644)
        os.link(path, env.sysroot / "hard.json")
        assert call(env, ["--check"])[0] == 65                        # 2 links físicos
        (env.sysroot / "hard.json").unlink()
        assert call(env, ["--check"])[0] == 0


def test_manifest_content_requirements(env):
    env.manifest_path.write_text(json.dumps({"phase": "prepared"}))
    assert call(env, ["--check"])[0] == 65
    env.manifest_path.write_text("não é json")
    assert call(env, ["--check"])[0] == 65
    env.manifest_path.write_text("[1,2]")
    assert call(env, ["--check"])[0] == 65
    env.manifest_path.write_text(json.dumps({"phase": "active"}))
    assert call(env, ["--check"])[0] == 0


@ROOT_ONLY
def test_untrusted_owner_or_writable_ancestor_of_trusted_files_is_refused(env):
    os.chown(env.policy_path, env.owner_uid, env.owner_gid)            # política de propriedade do usuário comum
    assert call(env, ["--check"])[0] == 65
    os.chown(env.policy_path, 0, 0)
    assert call(env, ["--check"])[0] == 0
    os.chmod(env.sysroot / "etc", 0o775)                               # diretório pai gravável pelo grupo
    assert call(env, ["--check"])[0] == 65
    os.chmod(env.sysroot / "etc", 0o755)
    os.chown(env.sysroot / "libexec", env.owner_uid, env.owner_gid)    # diretório do próprio auxiliar de outro dono
    assert call(env, ["--check"])[0] == 65


def test_helper_file_itself_must_be_trusted(env):
    os.chmod(env.copy, 0o775)
    assert call(env, ["--check"])[0] == 65
    os.chmod(env.copy, 0o755)
    assert call(env, ["--check"])[0] == 0


# ------------------------------------------------------------------------------------------------ symlinks e dados inseguros
def test_target_file_replaced_by_symlink_is_refused_and_canary_untouched(env):
    env.files["01"].unlink()
    env.files["01"].symlink_to(env.canary)
    code, out, err, _ = call(env, ["--set", "01", "30"])
    assert code == 66 and env.canary.read_text() == "NAO-ALTERAR\n"
    assert call(env, ["--check"])[0] == 0 and result(call(env, ["--check"])[1])["courts"]["01"]["source"] == "error"


def test_symlink_to_a_file_the_owner_could_write_is_still_refused_by_nofollow(env):
    """Sem O_NOFOLLOW o alvo seria aceito (é do dono e tem a chave): a recusa vem do próprio código, não só do núcleo."""
    decoy = env.scratch / "decoy.json"
    decoy.write_text(json.dumps({"duracao_segundos": 15}))
    os.chmod(decoy, 0o600)
    if he.IS_ROOT:
        os.chown(decoy, env.owner_uid, env.owner_gid)
    before = sha(decoy)
    env.files["01"].unlink()
    env.files["01"].symlink_to(decoy)
    code, _, _, _ = call(env, ["--set", "01", "30"])
    assert code == 66 and sha(decoy) == before


def test_directory_or_ancestor_replaced_by_symlink_is_refused(env):
    evil = env.base / "evil"
    shutil.copytree(env.dirs["01"], evil)
    if he.IS_ROOT:
        for p in [evil, *evil.iterdir()]:
            os.chown(p, env.owner_uid, env.owner_gid)
    before_evil = sha(evil / env.files["01"].name)
    shutil.move(str(env.dirs["01"]), str(env.base / "orig-app"))
    env.dirs["01"].symlink_to(evil)                                    # app -> evil
    assert call(env, ["--set", "01", "30"])[0] == 66
    env.dirs["01"].unlink()
    shutil.move(str(env.base / "orig-app"), str(env.dirs["01"]))
    quad = env.dirs["01"].parent
    shutil.move(str(quad), str(env.base / "orig-quad"))
    quad.symlink_to(env.base / "orig-quad")                            # componente intermediário vira link
    assert call(env, ["--set", "01", "30"])[0] == 66
    assert sha(evil / env.files["01"].name) == before_evil


def test_hardlink_other_owner_and_open_permissions_are_refused(env):
    other = env.base / "hardlink.json"
    os.link(env.files["01"], other)
    assert call(env, ["--set", "01", "30"])[0] == 66                   # nlink != 1
    other.unlink()
    os.chmod(env.files["01"], 0o664)
    assert call(env, ["--set", "01", "30"])[0] == 66                   # escrita para o grupo
    os.chmod(env.files["01"], 0o600)
    os.chmod(env.dirs["01"], 0o777)
    assert call(env, ["--set", "01", "30"])[0] == 66                   # diretório gravável por todos
    os.chmod(env.dirs["01"], 0o700)
    assert call(env, ["--set", "01", "30"])[0] == 0
    if he.IS_ROOT:
        os.chown(env.files["02"], 0, 0)                                # arquivo do root dentro do diretório do usuário
        assert call(env, ["--set", "02", "30"])[0] == 66
        os.chown(env.dirs["02"], 0, 0)
        assert call(env, ["--set", "02", "30"])[0] == 66               # diretório de dono inesperado


@pytest.mark.parametrize("content", ['{"duracao_segundos": "15"}', '{"duracao_segundos": 15.0}', '{"duracao_segundos": true}',
                                     '{"outra": 15}', '[]', '{"duracao_segundos": null}'])
def test_key_missing_or_wrong_type_is_refused_not_created(env, content):
    env.files["01"].write_text(content)
    code, _, err, _ = call(env, ["--set", "01", "30"])
    assert code == 66 and env.files["01"].read_text() == content


# ------------------------------------------------------------------------------------------------ corridas e falhas
def test_concurrent_modification_is_detected_and_retried(env):
    state = {"n": 0}
    marker = env.scratch / "hooked"

    def hook():
        if not marker.exists():
            marker.write_text("1")
            d = json.loads(env.files["01"].read_text())
            d["outro"] = {"x": 2, "alterado_pelo_dono": True}
            env.files["01"].write_text(json.dumps(d, indent=2) + "\n")     # o dono mexe no arquivo no meio da operação
    code, out, err, _ = call(env, ["--set", "01", "30"], hooks={"before_rename": hook})
    assert code == 0, err
    d = env.read("01")
    assert d["duracao_segundos"] == 30 and d["outro"]["alterado_pelo_dono"] is True      # alteração do dono preservada


def test_persistent_concurrent_modification_gives_conflict_without_corruption(env):
    def hook():
        d = json.loads(env.files["01"].read_text())
        d["tick"] = d.get("tick", 0) + 1
        env.files["01"].write_text(json.dumps(d))
    code, _, err, _ = call(env, ["--set", "01", "30"], hooks={"before_rename": hook})
    assert code == 73
    d = env.read("01")
    assert d["duracao_segundos"] == 15 and d["tick"] >= 1                       # nunca meio-escrito
    assert [p.name for p in env.dirs["01"].iterdir()] == [env.files["01"].name]  # temporários removidos


def test_file_swapped_for_symlink_between_read_and_write_never_reaches_canary(env):
    def hook():
        env.files["01"].unlink()
        env.files["01"].symlink_to(env.canary)
    code, _, _, _ = call(env, ["--set", "01", "30"], hooks={"after_read": hook})
    assert code in (66, 73) and env.canary.read_text() == "NAO-ALTERAR\n"


def test_directory_swapped_after_open_is_written_through_original_descriptor_only(env):
    evil = env.scratch / "evil2"
    evil.mkdir()
    (evil / env.files["01"].name).write_text(json.dumps({"duracao_segundos": 99}))
    evil_sha = sha(evil / env.files["01"].name)
    if he.IS_ROOT:
        os.chown(evil, env.owner_uid, env.owner_gid)
        os.chown(evil / env.files["01"].name, env.owner_uid, env.owner_gid)

    def hook():
        env.dirs["01"].rename(env.dirs["01"].parent / "app-original")
        env.dirs["01"].symlink_to(evil)
    code, _, err, _ = call(env, ["--set", "01", "30"], hooks={"after_read": hook})
    assert code == 0, err
    assert json.loads((env.dirs["01"].parent / "app-original" / env.files["01"].name).read_text())["duracao_segundos"] == 30
    assert sha(evil / env.files["01"].name) == evil_sha                  # o destino trocado jamais foi tocado


def test_atomic_write_failures_leave_original_intact_and_clean_up(env):
    original = env.files["01"].read_bytes()

    def boom_rename():
        def bad(*a, **k):
            raise OSError(28, "No space left on device")
        sys.modules["rag_duration_helper_under_test"].os.rename = bad
    code, _, err, _ = call(env, ["--set", "01", "30"], hooks={"before_rename": boom_rename})
    assert code == 70 and env.files["01"].read_bytes() == original
    assert [p.name for p in env.dirs["01"].iterdir()] == [env.files["01"].name]

    def boom_fsync():
        def bad(*a, **k):
            raise OSError(5, "Input/output error")
        sys.modules["rag_duration_helper_under_test"].os.fsync = bad
    code, _, err, _ = call(env, ["--set", "01", "30"], hooks={"after_read": boom_fsync})
    assert code == 70 and env.files["01"].read_bytes() == original
    assert [p.name for p in env.dirs["01"].iterdir()] == [env.files["01"].name]


def test_post_write_verification_mismatch_restores_original(env):
    original = env.files["01"].read_bytes()

    def corrupt_after_rename():
        mod = sys.modules["rag_duration_helper_under_test"]
        real = os.rename

        def rename_then_corrupt(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
            real(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            fd = os.open(dst, os.O_WRONLY | os.O_TRUNC, dir_fd=dst_dir_fd)
            os.write(fd, json.dumps({"duracao_segundos": 99}).encode())
            os.close(fd)
            mod.os.rename = real                                     # restauração usa o rename verdadeiro
        mod.os.rename = rename_then_corrupt
    code, _, err, _ = call(env, ["--set", "01", "30"], hooks={"before_rename": corrupt_after_rename})
    assert code == 70 and "restaurado" in err
    assert env.files["01"].read_bytes() == original


def test_two_simultaneous_helpers_are_serialized(env):
    gate = env.scratch / "go"
    started = env.scratch / "started"

    def slow():
        started.write_text("1")
        end = time.time() + 8
        while not gate.exists() and time.time() < end:
            time.sleep(0.02)
    pid_a, fd_a = spawn(env, ["--set", "01", "30"], hooks={"after_read": slow})
    end = time.time() + 5
    while not started.exists() and time.time() < end:
        time.sleep(0.02)
    assert started.exists()
    code_b, _, err_b, _ = call(env, ["--set", "02", "10"], lock_timeout=0.3)
    assert code_b == 75 and env.read("02")["replay"]["duration_s"] == 20          # B não opera enquanto A segura a trava
    gate.write_text("go")
    code_a, _, err_a, _ = collect(pid_a, fd_a)
    assert code_a == 0, err_a
    assert call(env, ["--set", "02", "10"])[0] == 0                              # liberada, B funciona
    assert env.read("01")["duracao_segundos"] == 30 and env.read("02")["replay"]["duration_s"] == 10


def test_lock_dir_must_be_private_and_trusted(env):
    env.lock_dir.mkdir(mode=0o755)
    os.chmod(env.lock_dir, 0o755)
    assert call(env, ["--check"])[0] == 65
    os.chmod(env.lock_dir, 0o700)
    assert call(env, ["--check"])[0] == 0


# ------------------------------------------------------------------------------------------------ propriedades estáticas
def test_helper_is_stdlib_only_and_has_no_shell_or_dynamic_execution():
    src = he.HELPER_SRC.read_text()
    tree = ast.parse(src)
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            mods.add((n.module or "").split(".")[0])
    assert mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names)
    assert not any(x in mods for x in ("replay_agent", "app"))
    for bad in ("shell=True", "os.system(", "eval(", "exec(", "os.popen(", "pickle", "importlib", "__import__"):
        assert bad not in src, bad
    for forbidden in ("--activate", "--prepare", "--rollback", "restart", "systemctl\", \"start"):
        assert f'"{forbidden}"' not in src.split("def parse_args")[1].split("def _pwd_owner")[0]
    assert src.count("subprocess.run(") == 1 and '"is-active"' in src                 # único subprocesso: systemctl is-active


def test_sudoers_example_is_valid_and_exact():
    p = Path(__file__).resolve().parents[3] / "deploy" / "sudoers" / "replayagora-duration-sync.example"
    text = p.read_text()
    cmds = [l.strip().rstrip(",\\ ").strip() for l in text.splitlines() if l.strip().startswith("/usr/bin/python3")]
    base = "/usr/bin/python3 -I -S /opt/replayagora/libexec/replayagora_duration_helper.py"
    assert len(cmds) == 9 and all(c.startswith(base + " --") for c in cmds)
    assert cmds.count(base + " --check") == 1
    assert sorted(c for c in cmds if "--set" in c) == sorted(f"{base} --set {n} {s}" for n in ("01", "02") for s in (10, 15, 20, 30))
    rules = [l for l in text.splitlines() if not l.lstrip().startswith("#") and l.strip()]
    assert not any(tok in " ".join(rules) for tok in ("*", "ALL=(ALL)", "SETENV", "replay_tempo_quadras", "--activate", "--prepare", "--rollback"))
    assert any(l.startswith("replayagora-duration ALL=(root) NOPASSWD: REPLAYAGORA_DURATION_HELPER") for l in rules)
    if shutil.which("visudo"):
        r = subprocess.run(["visudo", "-cf", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr


def test_example_policy_is_valid_and_units_are_consistent():
    deploy = Path(__file__).resolve().parents[3] / "deploy"
    sys.path.insert(0, str(he.HELPER_SRC.parent))
    import replayagora_duration_helper as H
    pol = json.loads((deploy / "duration-helper.example.json").read_text())
    assert H.validate_policy(pol, "/srv/replayagora/") == pol
    assert set(pol["courts"]) == {"01", "02"}
    assert pol["courts"]["01"]["unit"] == "replayagora-replay01.service"
    assert pol["courts"]["02"]["unit"] == "replayagora-replay02.service"
    assert pol["manifest"]["require"] == {"phase": "active", "version": 1}
    unit = (deploy / "systemd" / "replayagora-duration-sync.service").read_text()
    assert "/run/replayagora-duration-helper" in unit and "NoNewPrivileges=false" in unit
    assert "/run/replayagora-duration-helper 0700 root root" in (deploy / "tmpfiles" / "replayagora-duration-helper.conf").read_text()
    cfg = json.loads((deploy / "duration-sync.example.json").read_text())
    assert cfg["tool"]["kind"] == "helper" and cfg["tool"]["sudo"] == "/usr/bin/sudo"
