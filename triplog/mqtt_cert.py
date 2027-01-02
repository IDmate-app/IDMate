"""The certificate of the MQTT broker, signed by a CA of its own (docker compose run --rm mqtt-cert).

For senders that reach the broker over TLS without a public certificate. Writes into CERT_DIR (volume mosquitto-certs)
ca.crt, ca.key, server.crt (with the CA behind it) and server.key, and the public ca.crt once more to MQTT_CA_FILE, where
IDmate reads the fingerprint for the QR code. Run again before the certificate ends or with a new name: the CA stays, so the
senders need nothing new. A certificate that is not from this CA (Let's Encrypt, for example) is never overwritten."""
import datetime as dt
import ipaddress
import os
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_YEARS, SERVER_DAYS = 20, 825


def _pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _write(path, data, mode):
    part = path + ".new"
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "wb") as f:
        f.write(data)
    os.chmod(part, mode)
    os.replace(part, path)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text[:64])])


def _san(host):
    try:
        return x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        return x509.DNSName(host.encode("idna").decode())


def _build(subject, issuer, public, days, now):
    return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days)))


def _usage(**on):
    off = dict.fromkeys(("digital_signature", "content_commitment", "key_encipherment", "data_encipherment", "key_agreement",
                         "key_cert_sign", "crl_sign", "encipher_only", "decipher_only"), False)
    return x509.KeyUsage(**{**off, **on})


def create(hosts, folder, public_ca=None, now=None):
    """Returns the server certificate. The CA is made once and kept."""
    now = now or dt.datetime.now(dt.timezone.utc)
    path = {n: os.path.join(folder, n) for n in ("ca.crt", "ca.key", "server.crt", "server.key")}
    if os.path.exists(path["ca.key"]) and os.path.exists(path["ca.crt"]):
        ca_key = serialization.load_pem_private_key(_read(path["ca.key"]), None)
        ca = x509.load_pem_x509_certificate(_read(path["ca.crt"]))
    else:
        if os.path.exists(path["server.crt"]):
            raise FileExistsError("server.crt is there already and not from IDmate's own CA, nothing changed")
        ca_key = ec.generate_private_key(ec.SECP256R1())
        name = _name("IDmate MQTT CA")
        ca = (_build(name, name, ca_key.public_key(), CA_YEARS * 365, now)
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(_usage(key_cert_sign=True, crl_sign=True), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
              .sign(ca_key, hashes.SHA256()))
        _write(path["ca.key"], _pem(ca_key), 0o600)
        _write(path["ca.crt"], ca.public_bytes(serialization.Encoding.PEM), 0o644)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (_build(_name(hosts[0]), ca.subject, key.public_key(), SERVER_DAYS, now)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([_san(h) for h in hosts]), critical=False)
            .add_extension(_usage(digital_signature=True), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    _write(path["server.key"], _pem(key), 0o600)
    _write(path["server.crt"], cert.public_bytes(pem) + ca.public_bytes(pem), 0o644)
    if public_ca:
        _write(public_ca, ca.public_bytes(pem), 0o644)
    return cert


def fingerprint(path):
    """SHA-256 of the CA certificate (hex), None without one."""
    try:
        return x509.load_pem_x509_certificate(_read(path)).fingerprint(hashes.SHA256()).hex()
    except (OSError, ValueError):
        return None


def main(args):
    hosts = [h.strip() for h in (args or os.environ.get("MQTT_TLS_HOST", "").split(",")) if h.strip()]
    if not hosts:
        print("No name: set MQTT_TLS_HOST in .env or give it, for example: mqtt-cert mqtt.example.net", file=sys.stderr)
        return 2
    try:
        cert = create(hosts, os.environ.get("CERT_DIR", "/certs"), os.environ.get("MQTT_CA_FILE", "/data/mqtt-ca.crt"))
    except (OSError, ValueError) as e:
        print(f"Certificate not created: {e}", file=sys.stderr)
        return 1
    print(f"Certificate for {', '.join(hosts)} until {cert.not_valid_after_utc:%Y-%m-%d}. Now: docker compose up -d --force-recreate mosquitto")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
