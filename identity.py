"""Persistent self-signed TLS identity for each local listener."""
import datetime
import json
import secrets
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from common import fingerprint


def setup_identity(directory, label):
    directory.mkdir(mode=0o700, exist_ok=True)
    if sys.platform == "linux":
        directory.chmod(0o700)
    cert, key, config = directory / "cert.pem", directory / "key.pem", directory / "config.json"
    if not cert.exists() or not key.exists():
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(private.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .sign(private, hashes.SHA256())
        )
        key.write_bytes(
            private.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    if not config.exists():
        config.write_text(json.dumps({"secret": secrets.token_urlsafe(24)}), encoding="utf-8")
    secret = json.loads(config.read_text(encoding="utf-8"))["secret"]
    certificate = x509.load_pem_x509_certificate(cert.read_bytes())
    return cert, key, secret, fingerprint(certificate.public_bytes(serialization.Encoding.DER))
