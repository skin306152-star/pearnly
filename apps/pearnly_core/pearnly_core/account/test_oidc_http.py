"""到登录服务的请求与验签：本机真起一个 TLS 服务，证书、连接、Cookie、公钥都走真的；不连库、不出网。"""
import datetime
import http.server
import ipaddress
import json
import os
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import jwt
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from pearnly_core.account import oidc_http

ISSUER = "https://127.0.0.1/realms/test"


def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def certificate(folder, name, address):
    """自签一张证书，返回（证书文件, 私钥文件）。"""
    key, subject = rsa_key(), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
            .add_extension(ski, False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), False)
            .sign(key, hashes.SHA256()))
    paths = [os.path.join(folder, name + end) for end in (".pem", ".key")]
    with open(paths[0], "wb") as handle:
        handle.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(paths[1], "wb") as handle:
        handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return paths


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.server.connections += 1

    def answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.command, self.path, dict(self.headers)))
        body = json.dumps(self.server.keys if self.path.startswith("/certs") else {"ok": True}).encode()
        self.send_response(self.server.status)
        self.send_header("Set-Cookie", "who=first; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_DELETE = answer

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class IdentityService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.trusted, cls.other = certificate(folder.name, "good", "127.0.0.1"), certificate(folder.name, "wrong", "127.0.0.9")
        cls.first, cls.second = rsa_key(), rsa_key()

    def setUp(self):
        oidc_http._forget_after_fork()
        self.addCleanup(oidc_http._forget_after_fork)
        self.trust(self.trusted)
        self.server = self.serve(self.trusted)
        self.url = "https://127.0.0.1:%d" % self.server.server_port
        self.publish(("k1", self.first))

    def trust(self, pair):
        p = patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": pair[0]})
        p.start()
        self.addCleanup(p.stop)

    def serve(self, pair):
        server = Server(("127.0.0.1", 0), Handler)
        server.seen, server.connections, server.status, server.keys = [], 0, 200, {}
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*pair)
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def publish(self, *keys):
        self.server.keys = {"keys": [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": kid,
                                      "use": "sig", "alg": "RS256"} for kid, key in keys]}

    def token(self, key=None, kid="k1", **claims):
        now = int(time.time())
        return jwt.encode({"iss": ISSUER, "aud": "site", "sub": "s", "iat": now, "exp": now + 60, **claims},
                          key or self.first, algorithm="RS256", headers={"kid": kid})

    def decode(self, token, path="/certs"):
        return oidc_http.decode(token, self.url + path, audience="site", issuer=ISSUER,
                                options={"require": ["exp", "iat", "sub", "iss"]})

    def fetched(self):
        return sum(path.startswith("/certs") for _, path, _ in self.server.seen)

    # ── 连接 ──

    def test_requests_share_one_connection_and_one_certificate_load(self):
        with patch.object(oidc_http, "_context", wraps=oidc_http._context) as loaded:
            for call in (oidc_http.get, oidc_http.post, oidc_http.delete):
                self.assertEqual(call(self.url + "/x", timeout=5).json(), {"ok": True})
            loaded.assert_called_once()
        self.assertEqual(self.server.connections, 1)

    def test_an_idle_connection_is_replaced_without_loading_certificates_again(self):
        oidc_http.get(self.url + "/x", timeout=5)
        with patch.object(oidc_http, "_context", side_effect=AssertionError):
            oidc_http._used_at -= oidc_http.IDLE_SECONDS + 1
            oidc_http.post(self.url + "/x", timeout=5)
        self.assertEqual(self.server.connections, 2)

    def test_nothing_of_one_person_goes_with_the_next_request(self):
        oidc_http.get(self.url + "/account", headers={"Authorization": "Bearer one"}, timeout=5)
        oidc_http.get(self.url + "/account", timeout=5)
        sent = {name.lower() for name in self.server.seen[1][2]}
        self.assertFalse(sent & {"cookie", "authorization"}, sent)

    def test_untrusted_or_wrong_host_certificates_are_refused(self):
        with self.assertRaises(requests.exceptions.SSLError):  # 不认识的签发者
            oidc_http.get("https://127.0.0.1:%d/x" % self.serve(self.other).server_port, timeout=5)
        oidc_http._forget_after_fork()
        self.trust(self.other)
        with self.assertRaises(requests.exceptions.SSLError):  # 认识，但不是发给这个地址的
            oidc_http.get("https://127.0.0.1:%d/x" % self.serve(self.other).server_port, timeout=5)
        with self.assertRaises(ValueError):
            oidc_http.get(self.url + "/x", timeout=5, verify=False)

    def test_a_forked_child_starts_its_own_connections(self):
        oidc_http.get(self.url + "/x", timeout=5)
        reader, writer = os.pipe()
        if os.fork() == 0:
            os.write(writer, b"1" if oidc_http._session is None and not oidc_http._clients else b"0")
            os._exit(0)
        os.wait()
        self.assertEqual(os.read(reader, 1), b"1")
        self.assertIsNotNone(oidc_http._session)

    # ── 验签 ──

    def test_keys_are_kept_for_a_while_per_address(self):
        for _ in range(3):
            self.assertEqual(self.decode(self.token())["sub"], "s")
        self.assertEqual(self.fetched(), 1)
        self.decode(self.token(), "/certs/other-pool")
        self.assertEqual(self.fetched(), 2)
        with patch("jwt.jwk_set_cache.time.monotonic", return_value=time.monotonic() + oidc_http.KEYS_SECONDS + 1):
            self.decode(self.token())
        self.assertEqual(self.fetched(), 3)

    def test_a_replaced_key_is_read_again_at_once(self):
        self.decode(self.token())
        self.publish(("k2", self.second))
        self.assertEqual(self.decode(self.token(self.second, "k2"))["sub"], "s")  # 新密钥号
        self.publish(("k2", self.first))
        self.assertEqual(self.decode(self.token(self.first, "k2"))["sub"], "s")  # 同一密钥号换了内容
        self.assertEqual(self.fetched(), 3)

    def test_a_forged_signature_is_refused_after_one_more_read(self):
        self.decode(self.token())
        with self.assertRaises(jwt.InvalidSignatureError):
            self.decode(self.token(self.second))
        self.assertEqual(self.fetched(), 2)

    def test_a_forged_signature_right_after_a_read_is_refused_without_another(self):
        with self.assertRaises(jwt.InvalidSignatureError):
            self.decode(self.token(self.second))
        self.assertEqual(self.fetched(), 1)

    def test_a_key_read_by_someone_else_meanwhile_is_used(self):
        self.publish(("k1", self.second))
        self.decode(self.token(self.second))  # 记着的是旧的
        client = oidc_http._clients[self.url + "/certs"]
        real, taken = client.get_signing_key_from_jwt, []

        def slow(token):  # 拿到旧公钥之后、验签之前，别的线程取到了新的
            key = real(token)
            if not taken:
                taken.append(key)
                self.publish(("k1", self.first))
                client.get_jwk_set(refresh=True)
            return key

        with patch.object(client, "get_signing_key_from_jwt", slow):
            self.assertEqual(self.decode(self.token())["sub"], "s")
        self.assertEqual(self.fetched(), 2)

    def test_the_other_checks_still_refuse(self):
        self.decode(self.token())
        now = int(time.time())
        for token, error in ((self.token(exp=now - 1, iat=now - 60), jwt.ExpiredSignatureError),
                             (self.token(aud="another-site"), jwt.InvalidAudienceError),
                             (self.token(iss="https://127.0.0.1/realms/another"), jwt.InvalidIssuerError),
                             (self.token(sub=None), jwt.PyJWTError),
                             (jwt.encode({"sub": "s", "aud": "site", "iss": ISSUER}, "x" * 32, algorithm="HS256",
                                         headers={"kid": "k1"}), jwt.InvalidAlgorithmError)):
            with self.assertRaises(error):
                self.decode(token)

    def test_a_service_that_does_not_answer_is_an_error_and_keeps_the_known_keys(self):
        self.decode(self.token())
        self.server.status = 503
        self.decode(self.token())  # 记着的还能用
        with self.assertRaises(jwt.PyJWKClientConnectionError):
            self.decode(self.token(self.second, "k9"))
        self.decode(self.token())


if __name__ == "__main__":
    unittest.main()
