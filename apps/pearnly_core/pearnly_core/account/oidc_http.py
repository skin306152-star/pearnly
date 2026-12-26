"""到登录服务（Keycloak）的请求与 ID token 验签：各登录入口共用这一份（2026-12-26 登录慢）。

线上实测：每请求一趟都重新解析域名、装系统证书（88–333 毫秒）、握手，一次登录要 2–6 趟。这里每个进程留一份装好
证书的连接池，同一次登录里的几趟接着用；公钥记 300 秒。

- 证书始终校验，不提供关掉的口子。
- 池里只有连接，没有谁的状态：不收 Cookie，令牌由调用方放在单次请求里。
- 只能用一次的请求（换票）中途断了不自动重发，照旧报错；所以空闲过久、对面可能已经关掉的连接先扔掉再用。
- 验签用记着的公钥没过，立刻重取一次再验：换密钥时不会把人挡在外面。其余校验（签发方、受众、过期……）全由调用方的
  参数决定，这里不改也不放宽。

不依赖 Frappe。
"""
import http.cookiejar
import os
import ssl
import threading
import time

import jwt
import requests
from requests.adapters import DEFAULT_CA_BUNDLE_PATH, HTTPAdapter

KEYS_SECONDS = 300
IDLE_SECONDS = 30  # 登录服务前面的 nginx 默认 75 秒关空闲连接，留足余量

_lock = threading.Lock()
_session = None
_used_at = 0.0
_clients: dict = {}


def _context() -> ssl.SSLContext:
    """requests 平时用的那份根证书（同样认 REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE），只装一次。"""
    bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or DEFAULT_CA_BUNDLE_PATH
    if os.path.isdir(bundle):
        return ssl.create_default_context(capath=bundle)
    return ssl.create_default_context(cafile=bundle)


class _Adapter(HTTPAdapter):
    """用装好证书的那份上下文建连接。requests 默认会给每条新连接重装一遍证书。"""

    def __init__(self):
        self._ssl = _context()
        super().__init__(pool_maxsize=16)

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **{**kwargs, "ssl_context": self._ssl})

    def proxy_manager_for(self, proxy, **kwargs):
        return super().proxy_manager_for(proxy, **{**kwargs, "ssl_context": self._ssl})

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host, pool = super().build_connection_pool_key_attributes(request, True, cert)
        for key in ("ca_certs", "ca_cert_dir"):
            pool.pop(key, None)
        return host, {**pool, "cert_reqs": "CERT_REQUIRED"}

    def cert_verify(self, conn, url, verify, cert):
        """证书已在上下文里，不再给连接指定证书文件。"""

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        if verify is False:
            raise ValueError("the identity service certificate is always verified")
        return super().send(request, stream=stream, timeout=timeout, verify=verify, cert=cert, proxies=proxies)


def _pool() -> requests.Session:
    global _session, _used_at
    with _lock:
        now = time.monotonic()
        if _session is None:
            _session = requests.Session()
            _session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
            _session.mount("https://", _Adapter())
        elif now - _used_at > IDLE_SECONDS:
            _session.close()  # 只关池里空闲的，正在用的不受影响；之后照常新建
        _used_at = now
        return _session


def _forget_after_fork() -> None:
    """子进程不能接着用父进程的连接。"""
    global _session, _lock
    _session, _lock = None, threading.Lock()
    _clients.clear()


os.register_at_fork(after_in_child=_forget_after_fork)


def get(url, **kwargs):
    return _pool().get(url, **kwargs)


def post(url, **kwargs):
    return _pool().post(url, **kwargs)


def delete(url, **kwargs):
    return _pool().delete(url, **kwargs)


class _Keys(jwt.PyJWKClient):
    """公钥经同一个连接池取；`fetched` 记着上次取到的时刻。"""

    fetched = 0.0

    def fetch_data(self):
        try:
            response = get(self.uri, timeout=10)
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError) as error:
            raise jwt.PyJWKClientConnectionError("could not read the signing keys: %s" % type(error).__name__) from error
        self.jwk_set_cache.put(data)
        self.fetched = time.monotonic()
        return data


def decode(token, jwks_uri: str, **checks) -> dict:
    """验签并取声明；`checks` 原样交给 `jwt.decode`。公钥按完整地址分开记，两个账号池不混。"""
    client = _clients.get(jwks_uri) or _clients.setdefault(jwks_uri, _Keys(jwks_uri, lifespan=KEYS_SECONDS))
    fetched = client.fetched
    key = client.get_signing_key_from_jwt(token)  # 不认得的密钥号，它自己会重取一次
    try:
        return jwt.decode(token, key.key, algorithms=["RS256"], **checks)
    except jwt.InvalidSignatureError:
        if client.fetched == fetched:
            client.get_jwk_set(refresh=True)
        # 本次或别的线程刚取过：手里这把可能是取之前拿的，用现在记着的再验一次；真是伪造的，这次照样拒绝
        return jwt.decode(token, client.get_signing_key_from_jwt(token).key, algorithms=["RS256"], **checks)
