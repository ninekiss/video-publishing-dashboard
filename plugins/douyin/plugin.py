from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, TimeoutError as PWTimeoutError

from publisher.models import NonRetryableError, PublishOptions, PublishResult, PublishTask
from publisher.plugins import PlatformPlugin
from plugins._common import click_first, fill_first, report_progress, save_shot, set_file_first, visible_first, wait_and_set_file


def wait_and_set_file_in_modal(page: Page, cover_path: str, timeout_s: int = 20) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        # 只匹配“点击上传文件或拖拽文件”容器内的 input，避开 AI 参考图 input
        loc = page.locator(
            '.dy-creator-content-modal div[class*="selectArea"] input[type="file"], '
            '.dy-creator-content-modal div.semi-upload:has-text("点击上传文件") input[type="file"]'
        )
        for i in range(min(loc.count(), 4)):
            try:
                loc.nth(i).set_input_files(cover_path, timeout=8000)
                return True
            except Exception:
                continue
        page.wait_for_timeout(500)
    return False

# 抖音创作者中心改版时，优先检查并调整这里的候选选择器
SELECTORS = {
    "video_input": [
        'input[type="file"][accept*="video"]',
        'input[type="file"][accept*=".mp4"]',
    ],
    "upload_done": [
        'text="上传成功"',
        'text="重新上传"',
        'text="更换视频"',
        'button:has-text("重新上传")',
    ],
    "title_input": [
        'input[placeholder*="填写作品标题"]',
        'input[placeholder*="作品标题"]',
        'input[placeholder*="填写标题"]',
        'input[placeholder*="标题"]',
    ],
    "desc_editor": [
        '.zone-container[contenteditable="true"]',
        'div[contenteditable="true"][class*="editor"]',
        'div[contenteditable="true"]',
    ],
    "cover_entry": [
        'text="选择封面"',
        'button:has-text("选择封面")',
        '[class*="cover-control"]',
        '[class*="cover"] [class*="edit"]',
    ],
    # 注意：不要点“上传封面”黑色按钮（会打开系统文件对话框），直接 set_input_files 到对应 input
    "cover_file_input": [
        '.dy-creator-content-modal div[class*="selectArea"] input[type="file"]',
        'div.semi-upload:has-text("点击上传文件或拖拽文件") input[type="file"]',
        '.dy-creator-content-modal input[type="file"][accept*="image"]',
    ],
    "modal_container": [
        '.dy-creator-content-modal',
        '.semi-modal:visible',
        '[role="dialog"]:visible',
    ],
    "modal_confirm": [
        '.dy-creator-content-modal button:has-text("完成")',
        '.dy-creator-content-modal button:has-text("确定")',
        '.semi-modal button:has-text("确定")',
        '[role="dialog"] button:has-text("确定")',
        '[role="dialog"] button:has-text("完成")',
    ],
    "publish_button": [
        'button:has-text("发布")',
    ],
    "publish_success": [
        'text="发布成功"',
        'text="提交成功"',
        'text="已发布"',
        'text="审核中"',
    ],
}


class DouyinPlugin(PlatformPlugin):
    name = "douyin"
    display_name = "抖音（创作者中心）"
    home_url = "https://creator.douyin.com/"
    login_url = "https://creator.douyin.com/"
    upload_url = "https://creator.douyin.com/creator-micro/content/upload"

    DECLARATION_OPTIONS = (
        "内容由AI生成", "内容为个人观点或见解", "内容为转载信息",
        "内容含营销推广信息", "虚构演绎，仅供娱乐", "无需添加自主声明",
    )
    DECLARATION_ALIASES = {
        "ai": "内容由AI生成", "ai生成": "内容由AI生成", "人工智能": "内容由AI生成", "含ai生成内容": "内容由AI生成",
        "个人观点": "内容为个人观点或见解", "观点": "内容为个人观点或见解",
        "转载": "内容为转载信息",
        "营销": "内容含营销推广信息", "推广": "内容含营销推广信息", "广告": "内容含营销推广信息",
        "虚构": "虚构演绎，仅供娱乐", "演绎": "虚构演绎，仅供娱乐", "虚构演绎仅供娱乐": "虚构演绎，仅供娱乐",
        "无需": "无需添加自主声明", "无": "无需添加自主声明", "无需声明": "无需添加自主声明", "不声明": "无需添加自主声明",
    }

    def _normalize_declaration(self, raw: str) -> str:
        s = raw.strip()
        if s in self.DECLARATION_OPTIONS:
            return s
        low = s.lower()
        if low in self.DECLARATION_ALIASES:
            return self.DECLARATION_ALIASES[low]
        matched = [o for o in self.DECLARATION_OPTIONS if s and s in o]
        return matched[0] if len(matched) == 1 else s

    def _open_declaration_modal(self, page: Page):
        entry_candidates = [
            'div[class*="controlWrapper"]:has-text("请选择自主声明")',
            'text="请选择自主声明"',
        ]
        clicked = click_first(page, entry_candidates, timeout=4000)
        if not clicked:
            label = page.get_by_text("自主声明", exact=True)
            for i in range(label.count()):
                try:
                    lb = label.nth(i)
                    if lb.is_visible():
                        sib = lb.locator('xpath=following-sibling::*[1]')
                        if sib.count():
                            sib.first.click(timeout=4000)
                            clicked = True
                            break
                        lb.locator('xpath=..').click(timeout=4000)
                        clicked = True
                        break
                except Exception:
                    continue
        if not clicked:
            return None
        deadline = time.time() + 8
        while time.time() < deadline:
            modals = page.locator('.semi-modal:visible, .dy-creator-content-modal:visible')
            for i in range(modals.count()):
                m = modals.nth(i)
                try:
                    if m.is_visible() and "请选择声明类型" in (m.inner_text() or ""):
                        return m
                except Exception:
                    continue
            page.wait_for_timeout(300)
        return None

    def _select_declaration(self, page: Page, declaration: str | None, options: PublishOptions | None = None) -> None:
        if not declaration or not str(declaration).strip():
            return
        target = self._normalize_declaration(str(declaration))
        shot_dir = Path(options.screenshot_dir) if options is not None else Path("data/screenshots")
        for attempt in range(2):
            try:
                modal = self._open_declaration_modal(page)
                if modal is None:
                    raise RuntimeError("未打开抖音自主声明弹窗")
                radios = modal.locator('label.semi-radio')
                clicked = False
                for i in range(radios.count()):
                    r = radios.nth(i)
                    if r.is_visible() and (r.inner_text() or "").strip() == target:
                        r.click(timeout=5000)
                        clicked = True
                        break
                if not clicked:
                    raise RuntimeError(f"抖音自主声明弹窗中找不到选项 '{target}'")
                page.wait_for_timeout(400)
                ok_btn = modal.locator('button:has-text("确定")').last
                if not ok_btn.is_enabled():
                    raise RuntimeError("抖音自主声明“确定”按钮未启用（选项可能未选中）")
                ok_btn.click(timeout=5000)
                c_deadline = time.time() + 10
                while time.time() < c_deadline:
                    if modal.count() == 0 or not modal.is_visible():
                        print(f"[douyin] 已选择自主声明：{target}")
                        return
                    page.wait_for_timeout(400)
            except Exception as e:
                print(f"[douyin] 选择自主声明第 {attempt + 1} 次尝试失败：{str(e)[:120]}")
                click_first(page, ['.semi-modal:visible button:has-text("取消")'], timeout=1500)
                page.wait_for_timeout(500)
        shot = save_shot(page, shot_dir, "douyin_declaration_failed")
        raise RuntimeError(
            f"抖音未能设置自主声明 '{target}'（可选值: {'、'.join(self.DECLARATION_OPTIONS)}），截图: {shot}"
        )

    def validate(self, task: PublishTask) -> list[str]:
        errors: list[str] = []
        if not task.title.strip():
            errors.append("抖音作品标题不能为空")
        for label, cp in (("cover", task.cover_path), ("cover_43", task.extra.get("cover_43")), ("cover_34", task.extra.get("cover_34"))):
            if cp and Path(str(cp)).suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                errors.append(f"抖音封面 {label} 格式不支持（需 jpg/png/webp/bmp）: {cp}")
        return errors

    def is_logged_in(self, context: BrowserContext, page: Page | None = None) -> bool:
        cookies = context.cookies(["https://www.douyin.com", "https://creator.douyin.com"])
        names = {c["name"] for c in cookies if c.get("value")}
        return ("sessionid" in names) or ("sessionid_ss" in names)

    def _wait_upload_done(self, page: Page, timeout_ms: int, options: PublishOptions | None = None) -> bool:
        import re

        deadline = time.time() + timeout_ms / 1000
        last_report = 0.0
        while time.time() < deadline:
            title_loc = visible_first(page, SELECTORS["title_input"])
            done_loc = visible_first(page, SELECTORS["upload_done"])
            if title_loc is not None and done_loc is not None:
                return True
            if options is not None and time.time() - last_report >= 4:
                last_report = time.time()
                pct = None
                try:
                    text = page.locator("body").inner_text(timeout=3000)
                    m = re.search(r"上传[^\n]{0,12}?(\d{1,3})\s*%", text)
                    if m:
                        pct = min(99, max(0, int(m.group(1))))
                except Exception:
                    pass
                mapped = 5 + int(pct * 0.5) if pct is not None else None
                step = f"抖音视频上传中 {pct}%" if pct is not None else "抖音视频上传中（大文件可能需要几分钟）..."
                report_progress(page, options, step, mapped, tag="live_douyin_up")
            time.sleep(2)
        return False

    def _fill_description_and_tags(self, page: Page, description: str, tags: list[str]) -> None:
        editor = visible_first(page, SELECTORS["desc_editor"])
        if not editor:
            print("[douyin] 未找到简介编辑器，跳过简介与话题填写")
            return
        editor.click()
        page.keyboard.press("Control+End")
        if description:
            page.keyboard.insert_text(description)
            page.keyboard.press("Enter")
        for tag in tags[:5]:
            page.keyboard.type(f"#{tag}", delay=30)
            page.wait_for_timeout(600)
            page.keyboard.press("Space")
            page.wait_for_timeout(200)

    def _dismiss_guides(self, page: Page) -> None:
        for txt in ("我知道了", "知道了"):
            try:
                loc = page.get_by_text(txt, exact=True)
                for i in range(min(loc.count(), 5)):
                    if loc.nth(i).is_visible():
                        loc.nth(i).click(timeout=1500)
            except Exception:
                pass

    def _wait_step_active(self, modal, step_text: str, timeout_s: int = 10) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            active_txt = ""
            try:
                for s in modal.locator('div[class*="step-"]').all():
                    cls = s.get_attribute("class") or ""
                    t = (s.inner_text() or "").strip()
                    if "active" in cls and t in ("设置横封面", "设置竖封面"):
                        active_txt = t
                        break
            except Exception:
                pass
            if active_txt == step_text:
                return True
            modal.page.wait_for_timeout(400)
        return False

    def _upload_cover(
        self,
        page: Page,
        cover_path: str | None,
        options: PublishOptions | None = None,
        cover_43: str | None = None,
        cover_34: str | None = None,
    ) -> None:
        shot_dir = Path(options.screenshot_dir) if options is not None else Path("data/screenshots")
        self._dismiss_guides(page)
        if not click_first(page, SELECTORS["cover_entry"], timeout=5000):
            raise RuntimeError("未找到抖音封面卡片入口（选择封面），无法上传自定义封面")

        deadline = time.time() + 15
        while time.time() < deadline and not visible_first(page, SELECTORS["modal_container"]):
            page.wait_for_timeout(500)

        modal = page.locator('.dy-creator-content-modal:visible').last
        if modal.count() == 0:
            raise RuntimeError("抖音封面编辑弹窗未打开")

        dual = bool(cover_43 or cover_34)
        if dual:
            c43 = str(cover_43 or cover_path or cover_34)
            c34 = str(cover_34 or cover_path or cover_43)
            # 第一步：横封面 4:3
            if not self._wait_step_active(modal, "设置横封面", timeout_s=5):
                modal.locator('div[class*="step-"]', has_text="设置横封面").first.click(timeout=5000)
                if not self._wait_step_active(modal, "设置横封面", timeout_s=8):
                    raise RuntimeError("抖音封面弹窗未能切换到“设置横封面”")
            report_progress(page, options, "正在上传抖音 4:3 横封面", 80, tag="dy_cover_43", take_screenshot=False)
            if not wait_and_set_file_in_modal(page, c43):
                raise RuntimeError("抖音横封面（4:3）未找到本地上传 input")
            page.wait_for_timeout(5000)

            # 切到第二步：竖封面 3:4（点底部主按钮“设置竖封面”，不要点次要的“完成”）
            next_btn = modal.locator('button:has-text("设置竖封面")')
            if next_btn.count() == 0:
                raise RuntimeError("抖音横封面步骤未找到“设置竖封面”下一步按钮")
            next_btn.last.click(timeout=8000)
            if not self._wait_step_active(modal, "设置竖封面", timeout_s=10):
                shot = save_shot(page, shot_dir, "douyin_vertical_tab_stuck")
                raise RuntimeError(f"抖音封面弹窗未切换到竖封面（3:4）步骤，截图: {shot}")

            report_progress(page, options, "正在上传抖音 3:4 竖封面", 85, tag="dy_cover_34", take_screenshot=False)
            if not wait_and_set_file_in_modal(page, c34):
                raise RuntimeError("抖音竖封面（3:4）未找到本地上传 input")
            page.wait_for_timeout(5000)
        else:
            single = str(cover_path or "")
            report_progress(page, options, "正在上传抖音封面", 80, tag="dy_cover_single", take_screenshot=False)
            if not wait_and_set_file_in_modal(page, single):
                raise RuntimeError("抖音封面弹窗中未找到本地上传封面 input")
            page.wait_for_timeout(5000)

        visible_modals = page.locator('.dy-creator-content-modal:visible')
        clicked = False
        for b in visible_modals.last.locator('button:has-text("完成")').all():
            try:
                if b.is_visible() and b.is_enabled():
                    b.click(timeout=5000)
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            shot = save_shot(page, shot_dir, "douyin_cover_no_done_btn")
            raise RuntimeError(f"抖音封面弹窗中“完成”按钮不可点击（封面可能未上传成功），截图: {shot}")

        deadline_close = time.time() + 15
        while time.time() < deadline_close:
            page.wait_for_timeout(1000)
            if page.locator('.dy-creator-content-modal:visible').count() == 0:
                return

        modal = page.locator('.dy-creator-content-modal:visible').last
        modal_text = modal.inner_text()[:300].replace("\n", " | ") if modal.count() else ""
        shot = save_shot(page, shot_dir, "douyin_cover_modal_stuck")
        raise RuntimeError(f"抖音封面弹窗点击完成后未关闭（弹窗内容: {modal_text}），截图: {shot}")

    def publish(
        self,
        context: BrowserContext,
        page: Page,
        task: PublishTask,
        account_cfg: dict[str, Any],
        options: PublishOptions,
    ) -> PublishResult:
        page.set_default_timeout(30_000)
        page.goto(self.upload_url, wait_until="domcontentloaded")
        page.wait_for_timeout(2000)

        if not wait_and_set_file(page, SELECTORS["video_input"], task.video_path, timeout_ms=90_000):
            raise RuntimeError("90 秒内未找到抖音视频上传 input，可能页面未加载完成、需重新登录或被风控拦截")

        report_progress(page, options, "已选择视频文件，开始上传", 3, tag=f"task_{task.id or 0}_douyin_start")
        print("[douyin] 视频上传中，等待上传完成 ...")
        if not self._wait_upload_done(page, options.upload_timeout_ms, options):
            shot = save_shot(page, options.screenshot_dir, "douyin_upload_timeout")
            raise TimeoutError(f"等待抖音视频上传完成超时，截图: {shot}")

        print("[douyin] 视频上传完成，填写标题、简介和标签 ...")
        report_progress(page, options, "视频上传完成，正在填写标题/简介/话题", 68, tag=f"task_{task.id or 0}_douyin_meta")
        title = task.title.strip()
        if len(title) > 30:
            print(f"[douyin] 抖音作品标题上限为 30 字，截断前 30 字（原长度 {len(title)}）")
            title = title[:30]
        if not fill_first(page, SELECTORS["title_input"], title):
            raise RuntimeError("未找到抖音标题输入框")

        self._fill_description_and_tags(page, task.description, task.normalized_tags())

        declaration = task.extra.get("declaration") or account_cfg.get("declaration")
        if declaration:
            self._select_declaration(page, declaration, options)

        cover_43 = task.extra.get("cover_43")
        cover_34 = task.extra.get("cover_34")
        if task.cover_path or cover_43 or cover_34:
            print(f"[douyin] 上传自定义封面: main={task.cover_path}, cover_43={cover_43}, cover_34={cover_34}")
            report_progress(page, options, "正在上传自定义封面", 80, tag=f"task_{task.id or 0}_douyin_cover0", take_screenshot=False)
            self._upload_cover(page, task.cover_path, options, cover_43=cover_43, cover_34=cover_34)

        report_progress(page, options, "信息填写完毕，准备发布" if not options.dry_run else "dry-run 填写完毕（不点击发布）", 95,
                        tag=f"task_{task.id or 0}_douyin_ready")
        pre_shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_douyin_before_publish")

        if options.dry_run:
            if options.hold_seconds > 0:
                print(f"[douyin] dry-run：保留窗口 {options.hold_seconds}s 供检查")
                deadline = time.time() + options.hold_seconds
                while time.time() < deadline:
                    page.wait_for_timeout(min(2000, max(100, int((deadline - time.time()) * 1000))))
                    report_progress(page, None, f"dry-run 窗口保留中（剩余 {max(0, int(deadline - time.time()))}s）", 95, take_screenshot=False)
            return PublishResult(
                success=True,
                message="dry-run 完成：视频/标题/标签/封面已填写，未点击发布",
                url=page.url,
                screenshot=pre_shot,
                data={"dry_run": True},
            )

        self._dismiss_guides(page)
        # 点击“发布”（避免误点“定时发布”）
        clicked = False
        pub_btn = visible_first(page, SELECTORS["publish_button"])
        for btn in page.locator('button:has-text("发布")').all():
            try:
                txt = (btn.inner_text() or "").strip()
                if txt == "发布" and btn.is_visible() and btn.is_enabled():
                    btn.click(timeout=5000)
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked and pub_btn is not None:
            pub_btn.click(timeout=5000)
            clicked = True
        if not clicked:
            raise RuntimeError("未找到可点击的抖音“发布”按钮")

        report_progress(page, options, "已点击发布，等待平台确认...", 97, tag=f"task_{task.id or 0}_douyin_clicked")
        deadline = time.time() + 90
        last_ping = time.time()
        while time.time() < deadline:
            page.wait_for_timeout(2000)
            if time.time() - last_ping > 10:
                last_ping = time.time()
                report_progress(page, options, "等待发布结果确认中...", 98, tag=f"task_{task.id or 0}_douyin_wait")
            if any(k in page.url for k in ("content/manage", "/manage", "success")):
                shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_douyin_published")
                return PublishResult(
                    success=True,
                    message="已提交发布（页面跳转到内容管理）",
                    url=page.url,
                    screenshot=shot,
                )
            if visible_first(page, SELECTORS["publish_success"]) is not None:
                shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_douyin_published")
                return PublishResult(
                    success=True,
                    message="已提交发布（检测到成功提示）",
                    url=page.url,
                    screenshot=shot,
                )
            # 处理可能弹出的确认框
            click_first(page, [
                '.semi-modal button:has-text("确认")',
                '.semi-modal button:has-text("确定")',
            ], timeout=1000)

        shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_douyin_publish_unknown")
        raise NonRetryableError(
            f"点击发布后未确认到成功状态（可能已发布成功，为避免重复发布不自动重试），"
            f"请查看截图人工确认: {shot}"
        )


PLUGIN = DouyinPlugin()
