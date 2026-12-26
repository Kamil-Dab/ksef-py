import base64
import hashlib
import os
from dataclasses import dataclass, field

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

RSA_OAEP_SHA256 = padding.OAEP(
    mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None
)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def sha256_b64(data: bytes) -> str:
    return b64(hashlib.sha256(data).digest())


def encrypt_with_certificate(data: bytes, certificate_der_b64: str) -> str:
    """Encrypt data with the RSA key of a base64 DER certificate (OAEP, SHA-256)."""
    certificate = x509.load_der_x509_certificate(base64.b64decode(certificate_der_b64))
    public_key = certificate.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise TypeError(f"Expected an RSA certificate, got {type(public_key).__name__}")
    return b64(public_key.encrypt(data, RSA_OAEP_SHA256))


@dataclass(frozen=True)
class SymmetricKey:
    """AES-256-CBC key and IV protecting the invoices of one session."""

    key: bytes = field(default_factory=lambda: os.urandom(32), repr=False)
    iv: bytes = field(default_factory=lambda: os.urandom(16), repr=False)

    def encrypt(self, data: bytes) -> bytes:
        padder = PKCS7(128).padder()
        encryptor = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).encryptor()
        padded = padder.update(data) + padder.finalize()
        return encryptor.update(padded) + encryptor.finalize()

    def decrypt(self, data: bytes) -> bytes:
        decryptor = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).decryptor()
        unpadder = PKCS7(128).unpadder()
        padded = decryptor.update(data) + decryptor.finalize()
        return unpadder.update(padded) + unpadder.finalize()
