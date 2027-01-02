"""The broker's own certificate (mqtt_cert.py)."""
import ssl

import mqtt_cert
import pytest
from cryptography import x509


def test_ca_stays_and_the_certificate_is_new(tmp_path):
    public = str(tmp_path / "mqtt-ca.crt")
    one = mqtt_cert.create(["mqtt.example.net", "192.0.2.1"], str(tmp_path), public)
    pin = mqtt_cert.fingerprint(public)
    two = mqtt_cert.create(["other.example.net"], str(tmp_path), public)
    assert mqtt_cert.fingerprint(public) == pin and len(pin) == 64 and one.serial_number != two.serial_number
    names = one.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["mqtt.example.net"] and len(names.get_values_for_type(x509.IPAddress)) == 1
    assert (tmp_path / "server.key").stat().st_mode & 0o077 == 0 and (tmp_path / "ca.key").stat().st_mode & 0o077 == 0
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(tmp_path / "server.crt", tmp_path / "server.key")


def test_a_foreign_certificate_is_never_overwritten(tmp_path):
    (tmp_path / "server.crt").write_text("from elsewhere")
    with pytest.raises(FileExistsError):
        mqtt_cert.create(["mqtt.example.net"], str(tmp_path))
    assert (tmp_path / "server.crt").read_text() == "from elsewhere" and mqtt_cert.fingerprint(str(tmp_path / "ca.crt")) is None


def test_called_without_a_name(monkeypatch, capsys):
    monkeypatch.setenv("MQTT_TLS_HOST", "")
    assert mqtt_cert.main([]) == 2 and "MQTT_TLS_HOST" in capsys.readouterr().err
