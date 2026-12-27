# -*- coding: utf-8 -*-
"""把连接信息封给一部手机：P-256 ECDH + HKDF-SHA256 + AES-256-GCM（浏览器自带 WebCrypto 能解的那一套）。

手机这一次的公钥随请求来，这边也用一次性的密钥；这次连接的编号同时进 HKDF 的盐和附加数据，封给甲的拆不成乙的。"""
from __future__ import annotations

import base64
import json
import os

INFO = b"pearnly-remote-v1"


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _key(secret: bytes, session: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=session.encode("ascii"), info=INFO).derive(secret)


def seal(value: dict, phone_key: str, session: str) -> bytes:
    """公钥不是合法的 P-256 点时抛 ValueError。"""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.b64decode(phone_key, validate=True))
    mine = ec.generate_private_key(ec.SECP256R1())
    nonce = os.urandom(12)
    data = AESGCM(_key(mine.exchange(ec.ECDH(), theirs), session)).encrypt(
        nonce, json.dumps(value, ensure_ascii=False).encode("utf-8"), session.encode("ascii"))
    point = mine.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return json.dumps({"v": 1, "key": _b64(point), "nonce": _b64(nonce), "data": _b64(data)}).encode("ascii")
