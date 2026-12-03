"""应用版本与产品信息的唯一真源。

版本号只允许出现在这里；``trpg_server.__version__`` 通过重新导出保持兼容，
关于页、更新检查与打包脚本都从本模块读取。

发版规则（改 ``APP_VERSION`` 前先看这里）
----------------------------------------
整体节奏是「攒批」：功能改动先攒着，攒够一批再出小版本，不再一有改动就发。

1. **功能更新** → 攒到下个小版本一起发，例如 ``1.2.3`` → ``1.3.0``。
   （小版本号进位的发布才叫功能发布，用户能在 GitHub Releases 上看到完整说明。）
2. **同一小版本内修小 bug** → 用 hotfix 编号推送，例如 ``1.2.3-hotfix1``、
   ``1.2.3-hotfix2``。hotfix 只修 bug、不加功能；每次修复都要把编号 +1。
3. **同一份 hotfix 编号不能重发新内容。** 更新检查只比版本号字符串
   （见 ``update_service._parse_version`` / ``compare_versions``）：已装
   ``1.2.3-hotfix1`` 的用户再拿到「同样叫 1.2.3-hotfix1」的新包，比较结果是「已是最新」，
   收不到任何提示。改完东西必须换号（改成 hotfix2），否则这批修改只有手动重装的人才会拿到。

版本号后缀的先后顺序（同一数字段内，旧 → 新）::

    1.2.3-beta.1  <  1.2.3  <  1.2.3-hotfix1  <  1.2.3-hotfix2  <  1.2.4-beta.1

- ``-beta`` / ``-rc`` 等是预发布，比同号正式版**旧**，stable 通道会跳过；
- ``-hotfixN`` 是补丁，比同号正式版**新**，stable 通道照常推送；
- 数字段永远优先，所以 ``1.2.4-beta.1`` 仍然比 ``1.2.3-hotfix5`` 新。
"""

APP_VERSION = "1.4.0"
APP_NAME = "The Veil"
APP_NAME_ZH = "帷幕"
APP_DISPLAY_NAME = f"{APP_NAME_ZH} {APP_NAME}"
APP_DESCRIPTION = "自托管 AI 跑团平台"

APP_LICENSE_SPDX = "Apache-2.0"
APP_LICENSE_NAME = "Apache License 2.0"
APP_LICENSE_URL = "https://github.com/Nobook1121/The-Veil/blob/main/LICENSE"

APP_DEFAULT_REPO = "Nobook1121/The-Veil"

__all__ = [
    "APP_DEFAULT_REPO",
    "APP_DESCRIPTION",
    "APP_DISPLAY_NAME",
    "APP_LICENSE_NAME",
    "APP_LICENSE_SPDX",
    "APP_LICENSE_URL",
    "APP_NAME",
    "APP_NAME_ZH",
    "APP_VERSION",
]
