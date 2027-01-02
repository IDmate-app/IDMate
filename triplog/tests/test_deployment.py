"""What is delivered around the app: compose file, container start, broker sign-in, switches from the environment."""
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys

import pytest

APP = pathlib.Path(__file__).resolve().parents[1]
REPO = APP.parent
pytestmark = pytest.mark.skipif(not (REPO / "docker-compose.yml").exists(), reason="only in the full repository")


def _python(code, tmp_path, **env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("MQTT_", "TRUST_", "INFLUX_"))}
    r = subprocess.run([sys.executable, "-c", code], cwd=APP, text=True, capture_output=True, timeout=60,
                       env={**base, "DB_PATH": str(tmp_path / "t.db"), "PYTHONDONTWRITEBYTECODE": "1", **env})
    assert r.returncode == 0, r.stderr
    return r


def test_database_port_is_local_and_the_template_has_no_known_passwords():
    compose = (REPO / "docker-compose.yml").read_text()
    assert '"${INFLUX_BIND:-127.0.0.1}:${INFLUX_PORT:-3001}:8086"' in compose
    assert "${INFLUX_TOKEN:?" in compose
    example = (REPO / ".env.example").read_text()
    for name in ("INFLUX_PASS", "INFLUX_TOKEN", "MQTT_AES_KEY", "SECRET_KEY", "MQTT_USERS"):
        assert re.search(rf"^{name}=$", example, re.M), name


def test_a_placeholder_token_is_reported(tmp_path):
    code = "import config"
    assert "placeholder" in _python(code, tmp_path, INFLUX_TOKEN="change-me-to-a-long-random-token").stderr
    assert "placeholder" not in _python(code, tmp_path, INFLUX_TOKEN="f3a1").stderr


def test_broker_user_of_the_app(tmp_path):
    code = "import config; print(config.MQTT_USER, config.MQTT_PASS)"
    assert _python(code, tmp_path, MQTT_USERS="car1:a:b,car2:c").stdout == "car1 a:b\n"
    assert _python(code, tmp_path, MQTT_USERS="car1:a", MQTT_USER="own", MQTT_PASS="x").stdout == "own x\n"
    assert _python(code, tmp_path).stdout == " \n"


@pytest.mark.parametrize("value,proxy", [("", False), ("1", True), ("0", False), ("off", False)])
def test_forwarded_headers_count_only_behind_a_proxy(tmp_path, value, proxy):
    code = ("import app; print(type(app.app.wsgi_app).__name__ == 'ProxyFix', "
            "app.SERVE_OPTIONS['clear_untrusted_proxy_headers'])")
    assert _python(code, tmp_path, TRUST_PROXY=value).stdout.split("\n")[-2] == f"{proxy} {not proxy}"


def _broker(tmp_path, users, bind="127.0.0.1", tls="", cert=True):
    """entrypoint.sh in a folder of its own, with stand-ins for the broker programs."""
    root, tools = tmp_path / "root", tmp_path / "tools"
    for d in (root / "mosquitto/config", root / "mosquitto/data", root / "tmp", tools):
        d.mkdir(parents=True, exist_ok=True)
    (tools / "mosquitto").write_text("#!/bin/sh\necho started \"$@\"\n")
    (tools / "mosquitto_passwd").write_text("#!/bin/sh\n[ -f \"$2\" ] && printf '%s=%s\\n' \"$3\" \"$4\" >> \"$2\"\n")
    (tools / "chown").write_text("#!/bin/sh\n")
    for t in tools.iterdir():
        t.chmod(0o755)
    if tls and cert:
        (root / "mosquitto/certs").mkdir(exist_ok=True)
        for f in ("server.crt", "server.key"):
            (root / "mosquitto/certs" / f).write_text("x")
    script = (REPO / "mosquitto/entrypoint.sh").read_text()
    script = re.sub(r'"/(mosquitto|tmp)/', rf'"{root}/\1/', script)
    (tmp_path / "entrypoint.sh").write_text(script)
    r = subprocess.run(["sh", str(tmp_path / "entrypoint.sh")], text=True, capture_output=True, timeout=20,
                       env={"PATH": f"{tools}:{os.environ['PATH']}", "MQTT_USERS": users, "MQTT_BIND": bind,
                            "MQTT_TLS_HOST": tls})
    return r, (root / "mosquitto/config/mosquitto.conf"), root / "mosquitto/passwd", root / "tmp/health.args"


def test_broker_is_open_without_users(tmp_path):
    r, conf, passwd, health = _broker(tmp_path, "")
    assert r.returncode == 0 and "started" in r.stdout
    assert conf.read_text() == (REPO / "mosquitto/mosquitto.conf").read_text()
    assert "allow_anonymous true" in conf.read_text() and not passwd.exists() and not health.exists()


def test_broker_asks_for_a_sign_in_with_users(tmp_path):
    r, conf, passwd, health = _broker(tmp_path, "car1:se:cret *,car2:b")
    assert r.returncode == 0, r.stderr
    assert "allow_anonymous false" in conf.read_text() and f"password_file {passwd}" in conf.read_text()
    users = dict(line.split("=", 1) for line in passwd.read_text().splitlines())
    assert users["car1"] == "se:cret *" and users["car2"] == "b"
    assert health.read_text().split() == ["-u", "healthcheck", "-P", users["healthcheck"]] and len(users["healthcheck"]) == 48
    assert passwd.stat().st_mode & 0o077 == 0 and "se:cret" not in r.stdout
    r, conf, passwd, health = _broker(tmp_path, "")                 # switched off again
    assert "allow_anonymous true" in conf.read_text() and not passwd.exists() and not health.exists()


@pytest.mark.parametrize("users", ["car1", "car1:", ":x", "car1:a,,car2:b"])
def test_broker_does_not_start_with_broken_users(tmp_path, users):
    r, *_ = _broker(tmp_path, users)
    assert r.returncode == 1 and "started" not in r.stdout and "MQTT_USERS" in r.stderr


def test_broker_with_tls_leaves_the_plain_listener_as_it_is(tmp_path):
    r, conf, passwd, _ = _broker(tmp_path, "app:a,id7:b,mate:c", tls="mqtt.example.net")
    assert r.returncode == 0, r.stderr
    plain, tls = conf.read_text().split("listener 8883")
    assert "per_listener_settings true" in plain and "acl_file" not in plain and "allow_anonymous false" in plain
    assert "acl_file" in tls and "allow_anonymous false" in tls and "tls_version tlsv1.2" in tls and f"password_file {passwd}" in tls
    acl = (passwd.parent / "acl").read_text()
    assert "user mate\ntopic write tele/mate/data\ntopic read tele/mate/cfg\ntopic read tele/mate/ack\n" in acl
    r, conf, *_ = _broker(tmp_path, "app:a,id7:b,mate:c", bind="192.0.2.1", tls="mqtt.example.net")
    assert conf.read_text().count("acl_file") == 2
    r, conf, *_ = _broker(tmp_path, "app:a,id7:b")                       # switched off again
    assert "8883" not in conf.read_text() and not (passwd.parent / "tls").exists()


@pytest.mark.parametrize("users, cert", [("", True), ("app:a", True), ("app:a,mate:b", False)])
def test_broker_with_tls_does_not_start_half_set_up(tmp_path, users, cert):
    r, *_ = _broker(tmp_path, users, tls="mqtt.example.net", cert=cert)
    assert r.returncode == 1 and "started" not in r.stdout and "MQTT_TLS_HOST" in r.stderr


def _container(tmp_path, user):
    """docker-entrypoint.sh with this user in place of 'app', on data of an earlier version: owned by root, readable by
    nobody else. Prints who runs; the command writes to the database and into a folder."""
    python = shutil.which("python3", path="/usr/local/bin:/usr/bin")
    if os.getuid() != 0 or not shutil.which("setpriv") or not python:
        pytest.skip("needs root, setpriv and a python for everybody")
    data, tools = tmp_path / "data", tmp_path / "tools"
    (data / "media").mkdir(parents=True)
    tools.mkdir()
    db = sqlite3.connect(data / "triplog.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE t (x)")
    db.commit()
    db.close()
    (data / "media/old.png").write_text("x")
    (data / "other.txt").write_text("x")
    for f in (data / "triplog.db", data / "media/old.png"):
        f.chmod(0o600)
    (tools / "python").write_text(f'#!/bin/sh\nexec {python} "$@"\n')
    (tools / "python").chmod(0o755)
    script = (APP / "docker-entrypoint.sh").read_text()
    for old, new in (("=app ", f"={user} "), ("-user app", f"-user {user}"), ("app:app", f"{user}:")):
        assert old in script
        script = script.replace(old, new)
    (tmp_path / "start.sh").write_text(script.replace(f"--regid={user}", f"--regid=$(id -g {user})"))
    for p in (tmp_path, *tmp_path.parents):
        if any(q.name.startswith("pytest-of-") for q in (p, *p.parents)):       # folders of pytest itself
            p.chmod(p.stat().st_mode | 0o055)
        elif not p.stat().st_mode & 0o001:
            pytest.skip("temporary folder closed to other users")
    write = ("import os, sqlite3; d = sqlite3.connect(os.environ['DB_PATH']); d.execute('INSERT INTO t VALUES (1)'); d.commit(); "
             "open(os.path.dirname(os.environ['DB_PATH']) + '/media/new.png', 'w').close()")
    return data, subprocess.run(["sh", str(tmp_path / "start.sh"), "sh", "-c", f'id -un; python -c "{write}"'], text=True, capture_output=True,
                                timeout=30, cwd="/", env={"PATH": f"{tools}:{os.environ['PATH']}", "DB_PATH": str(data / "triplog.db")})


def test_container_hands_over_old_data_and_drops_root(tmp_path):
    data, r = _container(tmp_path, "nobody")
    assert r.returncode == 0 and r.stdout == "nobody\n" and r.stderr == ""
    assert sqlite3.connect(data / "triplog.db").execute("SELECT COUNT(*) FROM t").fetchone() == (1,)
    assert {(data / f).owner() for f in (".", "triplog.db", "media", "media/old.png", "media/new.png")} == {"nobody"}
    assert (data / "other.txt").owner() == "root"                # only what the app writes


def test_container_starts_as_root_with_a_warning_where_the_data_cannot_be_handed_over(tmp_path):
    data, r = _container(tmp_path, "no-such-user")
    assert r.returncode == 0 and r.stdout == "root\n" and "WARN: running as root" in r.stderr
    assert (data / "media/new.png").exists()
    assert sqlite3.connect(data / "triplog.db").execute("SELECT COUNT(*) FROM t").fetchone() == (1,)


@pytest.mark.parametrize("path", ["/triplog.db", "/./triplog.db"])
def test_container_never_hands_over_the_root_folder(path):
    if os.getuid() != 0:
        pytest.skip("needs root")
    owner = os.stat("/").st_uid
    r = subprocess.run(["sh", str(APP / "docker-entrypoint.sh"), "echo", "started"], text=True, capture_output=True,
                       timeout=30, env={**os.environ, "DB_PATH": path})
    assert r.returncode == 0 and r.stdout == "started\n" and "WARN: running as root" in r.stderr
    assert os.stat("/").st_uid == owner


def test_remote_broker_is_opt_in_and_requires_separate_accounts(tmp_path):
    compose = (REPO / "docker-compose.yml").read_text()
    assert '"${MQTT_BIND:-127.0.0.1}:${MQTT_PORT:-3005}:1883"' in compose
    assert 'MQTT_BIND=${MQTT_BIND:-127.0.0.1}' in compose
    for accounts in ("", "driver:abc", "app:abc,app:c", "app:abc,healthcheck:c", "app:a,+:c", "app:a,"):
        result, *_ = _broker(tmp_path, accounts, "0.0.0.0")
        assert result.returncode != 0 and "started" not in result.stdout
    result, conf, *_ = _broker(tmp_path, "app:a,car1:x,car2:y", "192.0.2.1")
    assert result.returncode == 0, result.stderr
    acl = conf.parents[1] / "acl"
    assert "allow_anonymous false" in conf.read_text() and f"acl_file {acl}" in conf.read_text()
    assert acl.read_text().splitlines() == [
        "user app", "topic read #", "topic write tele/+/cfg", "topic write tele/+/ack",
        "user car1", "topic write tele/car1/data", "topic read tele/car1/cfg", "topic read tele/car1/ack",
        "user car2", "topic write tele/car2/data", "topic read tele/car2/cfg", "topic read tele/car2/ack",
        "user healthcheck", "topic read $SYS/broker/uptime"]


def test_invalid_stick_keys_disable_telemetry(tmp_path):
    for key in ("0000", "00 " * 32, "0" * 64, "ab", "z" * 64, "01" * 33):
        r = _python("import config; print(bool(config.MQTT_AES_KEY))", tmp_path, MQTT_AES_KEY=key)
        assert r.stdout.strip() == "False" and "MQTT_AES_KEY" in r.stderr
    assert _python("import config; print(bool(config.MQTT_AES_KEY))", tmp_path, MQTT_AES_KEY="ab"*32).stdout.strip() == "True"
