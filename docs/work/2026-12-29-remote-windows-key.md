# 远程控制里的 Windows 键（D-229，被控组件 1.0.16）

**现象**：Windows 电脑的浏览器全屏控制另一台时按 Windows + 字母，对面收到 Ctrl + 字母。工具栏的「显示桌面」「所有窗口」「移到另一块屏幕」发的是同一位，同样受影响。

**原因**：网页发的是对的（协议里 8 = Windows 键）。上游的主程序 `InputInjector.cs` 把这一位当苹果的 ⌘，换成 Ctrl。

**改法**：按哪几下抽成 `companion/remote-host/key_chord.cs`，`apply.py` 换掉上游那一段；苹果电脑上的 ⌘ 由网页自己换成 Ctrl，不靠组件。上游两处「⌘ + W 关窗口」只认它自己的「关窗口」位。

**同类核对**
| 处 | 结果 |
| --- | --- |
| 实体键盘组合键、工具栏三项、单按 Windows 键 | 前两类本次修好；单按本来就对 |
| 手机屏上的 Ctrl / Alt / Shift，Ctrl + Alt + Delete，粘贴 | 没有 Windows 键位，按键顺序不变 |
| CC 里的控制窗口 | 与浏览器同一页、同一组件，一起好 |
| 上游 `KeyCodeMapper` 的复制粘贴判断、上游客户端窗口 | 我们不用上游客户端，没改 |

**核对**：规矩用例 `companion/remote-host/tests/run.sh`；网页与组件的键位一致由 `companion/tests/test_remote_view.py` 守着。1.0.15 与 1.0.16 套完改动的源码逐文件比过，只差这一处和新文件。真机没测。
