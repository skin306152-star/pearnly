# -*- coding: utf-8 -*-
"""Redis 键前缀闸门（scripts/check-redis-prefix.py）：已加前缀的键交给会再加前缀的方法就拦。"""
import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_redis_prefix", ROOT / "scripts" / "check-redis-prefix.py")
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


class RedisPrefixGateTest(unittest.TestCase):
    def test_the_12_04_owes_bug_is_caught(self):
        src = "def owes(key):\n    client = store()\n    return client.exists(client.make_key('p:' + key))\n"
        self.assertEqual(gate.scan(src), [(3, "exists")])

    def test_a_variable_assigned_from_make_key_is_followed(self):
        src = "def f(c, t, k):\n    name = c.make_key('t:' + t)\n    c.sadd(name, k)\n    c.expire(name, 70)\n"
        self.assertEqual(gate.scan(src), [(3, "sadd")])

    def test_native_methods_with_full_keys_and_wrapper_methods_with_bare_names_pass(self):
        src = ("def f(c, k):\n    full = c.make_key(k)\n    c.get(full)\n    c.set(full, 1, ex=5)\n    c.delete(full)\n"
               "    c.sadd('t:' + k, 1)\n    c.hgetall('h')\n    c.execute_command('HGETALL', c.make_key('h'))\n")
        self.assertEqual(gate.scan(src), [])

    def test_a_full_key_handed_through_a_helper_parameter_is_caught(self):
        # 12-03 `_join(client, client.make_key(topic), key, life)` 里 `client.sadd(name, key)`：集合双前缀、expire 落在别的键
        src = ("def _join(client, name, key, life):\n    client.sadd(name, key)\n    client.expire(name, life)\n"
               "def start(client, t, k):\n    _join(client, client.make_key('t:' + t), k, 70)\n")
        self.assertEqual(gate.scan(src), [(5, "_join")])

    def test_a_waived_line_passes(self):
        src = "def f(c):\n    c.smembers(c.make_key('old'))  # redis-prefix: reads the old double-prefixed set\n"
        self.assertEqual(gate.scan(src), [])

    def test_the_repository_is_clean(self):
        self.assertEqual(gate.main([]), 0)


if __name__ == "__main__":
    unittest.main()
