"""
外部平台插件模板：复制本文件并去掉文件名开头的下划线（例如 myplatform.py），
在 config.yaml 的 plugin_dirs 中加入 custom_plugins，即可被自动发现。

实现要点：
1. 继承 publisher.plugins.PlatformPlugin
2. 设置唯一的 name（入队任务的 platform 字段对应它）
3. 实现 validate / is_logged_in / publish
4. 在模块末尾实例化为 PLUGIN = MyPlatformPlugin()
5. 在 config.yaml 的 accounts 中加一个 platform: <你的name> 的账号，然后执行 login 扫码
"""
from typing import Any

from playwright.sync_api import BrowserContext, Page

from publisher.models import PublishOptions, PublishResult, PublishTask
from publisher.plugins import PlatformPlugin


class MyPlatformPlugin(PlatformPlugin):
    name = "myplatform"
    display_name = "我的自定义平台"
    home_url = "https://creator.example.com/"
    login_url = "https://creator.example.com/login"
    upload_url = "https://creator.example.com/upload"
    required_login_cookies = ("session_cookie_name",)

    def validate(self, task: PublishTask) -> list[str]:
        if not task.title:
            return ["标题不能为空"]
        return []

    def publish(
        self,
        context: BrowserContext,
        page: Page,
        task: PublishTask,
        account_cfg: dict[str, Any],
        options: PublishOptions,
    ) -> PublishResult:
        page.goto(self.upload_url, wait_until="domcontentloaded")
        page.locator('input[type="file"][accept*="video"]').first.set_input_files(task.video_path)
        # ... 填写封面、标题、标签 ...
        if options.dry_run:
            return PublishResult(success=True, message="dry-run 未发布", url=page.url, data={"dry_run": True})
        # page.locator('button:has-text("发布")').click()
        return PublishResult(success=True, message="已发布", url=page.url)


PLUGIN = MyPlatformPlugin()
