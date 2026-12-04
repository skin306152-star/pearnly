# CC 桌面版首装位置（D，pearnly/elated-blackwell）真机记录（12-04）

被测：da05bd514（变基到 main 52ae51330 之后的头）；测试包 companion-build 47223188783（CC-Setup.exe sha256 前 16 位 86bcc0d38bdf97d2）装在测试机1 skin3；testerp / testcowork 挂 D 源码 + D 本地前端构建（PEARNLY_TESTENV_LOCAL_SPA=1）。
12-03 真机（窗口3，b6e7eb1f6）：首装自动连接 + 并发 detect、查找中添加 / 删除位置、重启、重新查找状态、cc.desktop.bridge 均通过（共享笔记「窗口3-D首装位置-测试机1真机-2026-12-03.md」）。


取日志（12-04 08:20，A 层接手3）：测试包 companion-build 47240050519 = da05bd514 只把 VERSION 临时改成 1.12.27（打包分支 pearnly/elated-blackwell-pkg 8f36ce541，测完删，不合入；CC-Setup.exe sha256 前 16 位 af3efeb1dbb29834），装测试机1 skin3。做法同窗口8（cc-remote-logs，8a066f707）。

真机记录 | erp.cc.action.computer-logs | 2026-12-04 | da05bd514 | 测试机1 + testerp 网页（D 源码 + D 本地前端；CC 1.12.27 测试包 47240050519） | 通过 | 管理员在 CC 设置 → 连接 → 测试机1「···」→「取日志 › 最近 6 小时」→ 行内「正在取日志…」约 10 秒变「下载日志」；下载 application/zip 11.7 KB，含 companion.log / activity.log / window.log；CC activity.log 08:20 记一条上传 6 小时日志
真机记录 | cowork.cc.action.computer-logs | 2026-12-04 | da05bd514 | 测试机1 + testcowork 网页（D 源码 + D 本地前端；CC 1.12.27 测试包 47240050519） | 通过 | 管理员取「最近 24 小时」→「正在取日志…」约 20 秒内变「下载日志」；下载 application/zip 47 KB，含 companion.log / activity.log / window.log；CC activity.log 08:21 记一条上传 24 小时日志
真机记录 | cc.desktop.places | 2026-12-04 | da05bd514 | 测试机1 | 没测到：审查修复（删光位置后后台不全机查、用户重新查找仍记位置）只在首装无成员时生效，真机须移走配置并在同台电脑重新配对（会换掉 testerp 成员密钥），由 companion/tests/test_desktop_settings.py 新增用例覆盖；原生选择框添加办公室服务器上的账套文件夹，自动化未能操作原生框 | 有成员时 remove_place 删唯一位置被拒（按设计）、rescan 正常；首装流程 12-03 在 b6e7eb1f6 真机通过
