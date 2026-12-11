"""Generate staging credentials on tmpfs; run as a long-lived keeper, as root.

This is a staging deployment component, not a general secret manager. The CA
key is never written. Partial or unsafe state stops startup instead of repair.
"""

import fcntl
import ipaddress
import os
import secrets
import shutil
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path("/run/wa-credentials")
STATE = Path("/run/wa-state")
CONSUMERS = {
    "api": 1000,
    "worker": 1000,
    "private": 1000,
    "bridge": 10001,
    "control-proxy": 99,
    "callback-proxy": 99,
}
FILES = {
    "api": ("ca", "client.crt", "client.key", "control-secret"),
    "worker": ("ca", "client.crt", "client.key", "control-secret"),
    "private": ("control-secret", "callback-secret"),
    "bridge": ("ca", "client.crt", "client.key", "control-secret", "callback-secret"),
    "control-proxy": ("ca", "cert", "key", "haproxy.cfg"),
    "callback-proxy": ("ca", "cert", "key", "haproxy.cfg"),
}


def key_bytes(key):
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def leaf(ca, ca_key, name, server_ip=None):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=90))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.SERVER_AUTH if server_ip else ExtendedKeyUsageOID.CLIENT_AUTH]
            ),
            critical=False,
        )
    )
    if server_ip:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(server_ip))]),
            critical=False,
        )
    return key, builder.sign(ca_key, hashes.SHA256())


def proxy_config(ip, port, upstream, pins):
    permitted = " ".join(pins)
    return f"""global
    maxconn 128
    tune.ssl.cachesize 0
    ssl-default-bind-options ssl-min-ver TLSv1.3 no-tls-tickets
crt-store wa
    crt-base /run/wa
    key-base /run/wa
    load crt cert key key
defaults
    mode http
    timeout connect 3s
    timeout client 30s
    timeout server 30s
    timeout http-request 10s
frontend private_in
    bind {ip}:{port} ssl crt "@wa/cert" ca-file /run/wa/ca verify required
    http-request deny deny_status 403 if {{ ssl_fc_is_resumed }}
    http-request deny deny_status 403 unless {{ ssl_c_used }} {{ ssl_c_verify 0 }} {{ ssl_c_der,sha2(256),hex,lower -m str {permitted} }}
    default_backend local_upstream
backend local_upstream
    server app 127.0.0.1:{upstream} check
""".encode()


def write_new(path, contents, uid, gid):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        os.fchown(stream.fileno(), uid, gid)
        stream.write(contents)


def state_file(name, mode):
    path = STATE / name
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode)
    except FileExistsError:
        info = os.lstat(path)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_gid != 10001
            or stat.S_IMODE(info.st_mode) != mode
            or info.st_nlink != 1
        ):
            raise RuntimeError("unsafe state") from None
    else:
        os.fchown(fd, 0, 10001)
        os.fchmod(fd, mode)
        os.close(fd)


def healthy(*, minimum_days=7, check_restart=True):
    """Check credential files; renewed credentials require a coordinated restart."""
    if check_restart and (
        (STATE / "restart-required").exists() or (STATE / "rotation-in-progress").exists()
    ):
        return False
    for directory, uid in CONSUMERS.items():
        info = os.lstat(ROOT / directory)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != uid
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            return False
        for filename in FILES[directory]:
            info = os.lstat(ROOT / directory / filename)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != uid
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
            ):
                return False
            if filename in {"ca", "client.crt", "cert"}:
                certificate = x509.load_pem_x509_certificate(
                    (ROOT / directory / filename).read_bytes()
                )
                if certificate.not_valid_after_utc <= datetime.now(UTC) + timedelta(
                    days=minimum_days
                ):
                    return False
    return True


def main(*, renew=False):
    if os.geteuid() != 0:
        raise RuntimeError("root required")
    info = os.lstat(STATE)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError("unsafe state directory")
    state_file("lock", 0o640)
    state_file("journal", 0o660)
    if (STATE / "rotation-in-progress").exists():
        raise RuntimeError("interrupted credential rotation")
    expected = [ROOT / directory / name for directory, names in FILES.items() for name in names]
    present = [p.exists() for p in expected]
    if any(present):
        if not all(present) or not healthy(minimum_days=0, check_restart=False):
            raise RuntimeError("unsafe credential set")
        if not renew:
            (STATE / "restart-required").unlink(missing_ok=True)
            return
    elif renew:
        raise RuntimeError("no credential set to renew")
    if renew:
        marker = STATE / "rotation-in-progress"
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "WhatsApp staging CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=90))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    api_key, api = leaf(ca, ca_key, "api-client")
    worker_key, worker = leaf(ca, ca_key, "worker-client")
    bridge_key, bridge = leaf(ca, ca_key, "bridge-client")
    control_key, control = leaf(ca, ca_key, "bridge-proxy", "10.77.19.3")
    callback_key, callback = leaf(ca, ca_key, "backend-proxy", "10.77.19.2")

    def pem(cert):
        return cert.public_bytes(serialization.Encoding.PEM)

    def pin(cert):
        return cert.fingerprint(hashes.SHA256()).hex()

    control_secret = secrets.token_hex(32).encode()
    callback_secret = secrets.token_hex(32).encode()
    values = {
        "api": (pem(ca), pem(api), key_bytes(api_key), control_secret),
        "worker": (pem(ca), pem(worker), key_bytes(worker_key), control_secret),
        "private": (control_secret, callback_secret),
        "bridge": (pem(ca), pem(bridge), key_bytes(bridge_key), control_secret, callback_secret),
        "control-proxy": (
            pem(ca),
            pem(control),
            key_bytes(control_key),
            proxy_config("10.77.19.3", 8443, 8098, [pin(api), pin(worker)]),
        ),
        "callback-proxy": (
            pem(ca),
            pem(callback),
            key_bytes(callback_key),
            proxy_config("10.77.19.2", 8443, 8001, [pin(bridge)]),
        ),
    }
    for directory, uid in CONSUMERS.items():
        base = ROOT / directory
        os.chown(base, uid, uid)
        base.chmod(0o700)
        for filename, contents in zip(FILES[directory], values[directory], strict=True):
            destination = base / filename
            if renew:
                temporary = base / ("." + filename + ".renew-" + secrets.token_hex(8))
                write_new(temporary, contents, uid, uid)
                temporary.replace(destination)
            else:
                write_new(destination, contents, uid, uid)
    if renew:
        (STATE / "rotation-in-progress").replace(STATE / "restart-required")


def check_and_renew():
    """Renew once near expiry; hold unhealthy until a coordinated stack restart."""
    if healthy():
        return True
    marker = STATE / "restart-required"
    if marker.exists() or (STATE / "rotation-in-progress").exists():
        return False
    if not healthy(minimum_days=0):
        return False
    lock_fd = os.open(STATE / "renewal.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if healthy():
            return True
        if marker.exists() or not healthy(minimum_days=0):
            return False
        main(renew=True)
        return False
    finally:
        os.close(lock_fd)


if __name__ == "__main__":

    def _run() -> None:
        if sys.argv[1:] == ["--healthcheck"]:
            sys.exit(0 if check_and_renew() else 1)
        if sys.argv[1:]:
            raise RuntimeError("invalid argument")
        main()
        # The keeper replaces itself with `sleep infinity` to stay resident
        # under its own PID; a child process would not keep the keeper alive.
        sleep = shutil.which("sleep") or "sleep"
        os.execvp(sleep, [sleep, "infinity"])  # noqa: S606 -- intentional exec, fixed argv, no shell

    try:
        _run()
    except Exception:
        sys.stderr.write("WhatsApp staging credential keeper unavailable.\n")
        sys.exit(1)
