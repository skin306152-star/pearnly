#!/usr/bin/env python3
"""DMS 扫身份证页「改回允许就接着拍」的规矩（frontend/src/lib/camera-back.ts）：与后台扫码同一条，只叫一次、看不见时等、取消了不叫。"""
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ESBUILD = ROOT / "frontend/node_modules/.bin/esbuild"
CHECK = r"""
const assert = require("node:assert/strict");
const flush = () => new Promise((done) => setImmediate(done));
// 去手机设置再切回来
const trip = () => { for (const state of ["hidden", "visible"]) { document.visibilityState = state; document.dispatchEvent(new Event("visibilitychange")); } };
(async () => {
  // [权限接口有没有, 页面看得见, 变成什么, 先取消, 变化后叫几次, 切回来后共几次]
  for (const [api, visible, state, cancel, now, later] of [
    [true, true, "granted", false, 1, 1], [true, true, "denied", false, 0, 1], [true, false, "granted", false, 0, 1],
    [true, true, "granted", true, 0, 0], [false, true, "granted", false, 0, 1],
  ]) {
    const status = Object.assign(new EventTarget(), { state: "denied" });
    globalThis.document = Object.assign(new EventTarget(), { visibilityState: "visible" });
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: api ? { permissions: { query: async () => status } } : {} });
    let calls = 0;
    const stop = onCameraBack(() => calls++);
    await flush();
    if (cancel) stop();
    document.visibilityState = visible ? "visible" : "hidden";
    status.state = state; status.dispatchEvent(new Event("change"));
    assert.equal(calls, now);
    trip(); trip();
    assert.equal(calls, later);
  }
  // 直接关掉授权框的、先重置再允许的也叫一次；LINE 里只靠切回来（D-155）
  for (const [from, states, agent, now] of [["prompt", ["granted", "prompt", "granted"], "", 1], ["denied", ["prompt", "granted"], "", 1], ["denied", ["prompt"], "", 0], ["denied", ["granted"], "Android Line/14.1.0 LIFF", 0]]) {
    const status = Object.assign(new EventTarget(), { state: from });
    globalThis.document = Object.assign(new EventTarget(), { visibilityState: "visible" });
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: { userAgent: agent, permissions: { query: async () => status } } });
    let calls = 0;
    onCameraBack(() => calls++);
    await flush();
    for (const state of states) { status.state = state; status.dispatchEvent(new Event("change")); }
    assert.equal(calls, now);
    document.dispatchEvent(new Event("visibilitychange")); assert.equal(calls, now);   // 系统授权框一收：没离开过，不叫
    trip(); assert.equal(calls, 1);
  }
  // 权限对象没有事件方法的浏览器：切回来照样叫
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: "visible" });
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { permissions: { query: async () => ({ state: "denied" }) } } });
  let calls = 0;
  onCameraBack(() => calls++);
  await flush();
  trip(); assert.equal(calls, 1);
  // 没有权限时去哪里打开：LINE 里说 LINE 的设置，浏览器按手机 / 电脑（同 reader.js 的 text_key）
  for (const [agent, key] of [["Linux; Android 15 Chrome/143", "denied_android"], ["iPhone Safari", "denied_ios"], ["Macintosh Chrome/143", "denied"],
    ["Linux; Android 15 Line/15.2.0 LIFF", "in_line_android"], ["iPhone Line/15.2.0 LIFF", "in_line_ios"]])
    assert.equal(deniedTextKey(agent), "common.scan." + key);
  console.log("OK");
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(shutil.which("node") and ESBUILD.exists(), "要 node 与前端依赖（npm ci --prefix frontend）")
class CameraBack(unittest.TestCase):
    def test_it_carries_on_once_when_the_camera_is_allowed_again(self):
        built = subprocess.run([str(ESBUILD), "--format=cjs", str(ROOT / "frontend/src/lib/camera-back.ts")], capture_output=True, text=True, check=True)
        code = built.stdout + CHECK
        ran = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, timeout=60)
        self.assertEqual((ran.returncode, ran.stdout.strip()), (0, "OK"), ran.stderr)


if __name__ == "__main__":
    unittest.main()
