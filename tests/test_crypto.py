from ksef.crypto import SymmetricKey, sha256_b64


def test_aes_256_cbc_known_vector():
    # NIST SP 800-38A, F.2.5 (first block); the rest is PKCS#7 padding.
    key = SymmetricKey(
        key=bytes.fromhex(
            "603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4"
        ),
        iv=bytes.fromhex("000102030405060708090a0b0c0d0e0f"),
    )
    encrypted = key.encrypt(bytes.fromhex("6bc1bee22e409f96e93d7e117393172a"))
    assert encrypted[:16].hex() == "f58c4c04d6e5f1ba779eabfb5f7bfbd6"
    assert len(encrypted) == 32


def test_round_trip_and_unique_keys():
    key = SymmetricKey()
    assert key.decrypt(key.encrypt(b"faktura")) == b"faktura"
    assert key.key != SymmetricKey().key


def test_keys_are_not_in_repr():
    assert repr(SymmetricKey()) == "SymmetricKey()"


def test_sha256_b64():
    assert sha256_b64(b"") == "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="
