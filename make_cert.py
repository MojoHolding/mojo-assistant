"""
make_cert.py — self-signed HTTPS certificate for running the chat on this PC.

    python make_cert.py                      # uses this computer's name
    python make_cert.py ahmed-laptop 192.168.1.50

Writes certs/cert.pem and certs/key.pem (git-ignored), valid 1 year.
Microsoft login only accepts https:// redirect addresses (except localhost),
so this is needed for colleagues to sign in.

Browsers will show a "not secure" warning for a self-signed certificate.
Fine for a pilot; for real use ask IT for a certificate from the company CA
(or put it behind the existing reverse proxy) and point uvicorn at that instead.
"""
import datetime
import ipaddress
import socket
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def main(names: list[str]) -> None:
    host = socket.gethostname()
    names = names or [host, f"{host}.local", "localhost"]
    sans = []
    for n in names + ["127.0.0.1"]:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            sans.append(x509.DNSName(n))

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0]),
                         x509.NameAttribute(NameOID.ORGANIZATION_NAME, "MOJO Assistant (pilot)")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    out = Path("certs"); out.mkdir(exist_ok=True)
    (out / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    (out / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    print(f"Wrote certs/cert.pem and certs/key.pem for: {', '.join(names)}")
    print(f"Redirect URI to register in Entra:  https://{names[0]}:8443/auth/callback")


if __name__ == "__main__":
    main(sys.argv[1:])
