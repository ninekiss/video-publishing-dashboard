from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page

from publisher.models import NonRetryableError, PublishOptions, PublishResult, PublishTask
from publisher.plugins import PlatformPlugin
from plugins._common import click_first, fill_first, report_progress, save_shot, set_file_first, visible_first, wait_and_set_file

# B站创作中心改版时，优先检查并调整这里的候选选择器
SELECTORS = {
    "video_input": [
        'div.bcc-upload.upload input[type="file"]',
        'div.upload-wrp input[type="file"]',
        'input[type="file"][accept*=".mp4"]:not([name="buploader"])',
    ],
    "upload_done": [
        'text="上传完成"',
        'text="更换视频"',
        'button:has-text("更换视频")',
    ],
    "title_input": [
        'input[placeholder*="稿件标题"]',
        'input[placeholder*="标题"]',
        '.input-val[placeholder*="标题"]',
    ],
    "desc_input": [
        'textarea[placeholder*="简介"]',
        '.desc-textarea textarea',
        '.ql-editor[contenteditable="true"]',
        'div[contenteditable="true"][class*="desc"]',
        'textarea',
    ],
    "tag_input": [
        'input[placeholder*="标签"]',
        'input[placeholder*="回车"]',
        '.tag-input-wrp input',
        '[class*="tag"] input[type="text"]',
    ],
    "cover_entry": [
        'span.add-text:has-text("添加封面")',
        'span.add-text',
        '[class*="cover"] span.add-text',
        'button:has-text("添加封面")',
        'button:has-text("更换封面")',
    ],
    "cover_file_input": [
        '.cover-editor:visible input[type="file"][accept*="image"]',
        '.bcc-dialog:visible input[type="file"][accept*="image"]',
        '.cover-editor:visible input[type="file"]',
    ],
    "modal_confirm": [
        '.cover-editor:visible div.button.submit:has-text("完成")',
        '.bcc-dialog:visible div.button.submit:has-text("完成")',
        '.cover-editor:visible div.button:has-text("完成")',
        '.cover-editor:visible button:has-text("完成")',
    ],
    "submit_button": [
        'span.submit-button-anchor',
        'div.submit-actions .submit-add',
        'button:has-text("立即投稿")',
    ],
    "submit_success": [
        'text="投稿成功"',
        'text="稿件投递成功"',
        'text="投递成功"',
        'text="稿件已投递"',
        'text="稿件已提交"',
        'text="恭喜你"',
        'button:has-text("再投一个")',
        'text="稿件管理"',
    ],
}


class BilibiliPlugin(PlatformPlugin):
    name = "bilibili"
    display_name = "哔哩哔哩（创作中心）"
    home_url = "https://member.bilibili.com/"
    login_url = "https://passport.bilibili.com/login"
    upload_url = "https://member.bilibili.com/platform/upload/video/frame"
    required_login_cookies = ("SESSDATA",)

    def validate(self, task: PublishTask) -> list[str]:
        errors: list[str] = []
        title = task.title.strip()
        if not title:
            errors.append("B站稿件标题不能为空")
        if len(title) > 80:
            errors.append(f"B站稿件标题不能超过 80 字（当前 {len(title)} 字）")
        for cp in (task.cover_path, task.extra.get("cover_43"), task.extra.get("cover_169")):
            if cp:
                ext = Path(str(cp)).suffix.lower()
                if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                    errors.append(f"B站封面格式不支持: {ext}（建议 jpg/png）")
        return errors

    def is_logged_in(self, context: BrowserContext, page: Page | None = None) -> bool:
        cookies = context.cookies(["https://www.bilibili.com", "https://member.bilibili.com"])
        return any(c["name"] == "SESSDATA" and c.get("value") for c in cookies)

    def _wait_upload_done(self, page: Page, timeout_ms: int, options: PublishOptions | None = None) -> bool:
        import re

        deadline = time.time() + timeout_ms / 1000
        last_report = 0.0
        while time.time() < deadline:
            if visible_first(page, SELECTORS["upload_done"]) is not None:
                # 再等待几秒让分区智能推荐、封面截帧等后台任务稳定
                page.wait_for_timeout(3000)
                return True
            if options is not None and time.time() - last_report >= 4:
                last_report = time.time()
                pct = None
                try:
                    text = page.locator("body").inner_text(timeout=3000)
                    m = re.search(r"(\d{1,3})\s*%", text)
                    if m:
                        pct = min(99, max(0, int(m.group(1))))
                except Exception:
                    pass
                mapped = 5 + int(pct * 0.5) if pct is not None else None
                step = f"B站视频上传中 {pct}%" if pct is not None else "B站视频上传中（大文件可能需要几分钟）..."
                report_progress(page, options, step, mapped, tag="live_bilibili_up")
            time.sleep(2)
        return False

    def _clear_auto_tags(self, page: Page) -> None:
        """清掉B站上传完成后自动填充/推荐的标签，避免与配置标签混在一起。"""
        removed = 0
        for _ in range(15):
            tags = page.locator('.tag-pre-wrp .label-item-v2-container')
            if tags.count() == 0:
                break
            try:
                tags.first.locator('svg.close, .close').first.click(timeout=2500)
                page.wait_for_timeout(250)
                removed += 1
            except Exception as e:
                print(f"[bilibili] 清除自动标签失败（停止清理）: {str(e)[:100]}")
                break
        if removed:
            print(f"[bilibili] 已清除站点自动填充的 {removed} 个标签")

    def _fill_tags(self, page: Page, tags: list[str]) -> None:
        # 先清掉站点自动填充的标签，再按配置重新填
        self._clear_auto_tags(page)
        if not tags:
            return
        added = 0
        for tag in tags:
            if added >= 10:
                print("[bilibili] B站标签最多 10 个，其余忽略")
                break
            inp = visible_first(page, SELECTORS["tag_input"])
            if not inp:
                print("[bilibili] 未找到标签输入框，停止添加剩余标签")
                break
            try:
                inp.click(timeout=3000)
                inp.fill("")
                page.keyboard.type(tag, delay=30)
                page.wait_for_timeout(500)
                page.keyboard.press("Enter")
                page.wait_for_timeout(500)
                # 若弹出下拉建议且回车未生效，尝试点第一个建议项
                sugg = visible_first(page, ['[class*="suggest"] li', '[class*="tag-suggest"] div'])
                if sugg is not None:
                    try:
                        sugg.click(timeout=1000)
                    except Exception:
                        pass
                added += 1
            except Exception as e:
                print(f"[bilibili] 添加标签 '{tag}' 失败（跳过）: {e}")

    def _select_category_if_needed(self, page: Page, category: str | None) -> None:
        """按配置选择B站分区：打开分区下拉面板，在面板内精确点选目标分区（覆盖站点自动推荐）。"""
        if not category:
            print("[bilibili] 未指定分区，保留站点自动推荐分区")
            return
        target = str(category).strip()
        if not target:
            return
        try:
            cur = page.locator('.video-human-type .select-controller .select-item-cont').first.inner_text().strip()
        except Exception:
            cur = ""
        if cur == target:
            print(f"[bilibili] 分区已为：{target}")
            return
        opened = click_first(page, [
            '.video-human-type .select-controller',
            '.form-item:has-text("分区") .select-controller',
            '.select-controller',
        ], timeout=4000)
        if not opened:
            print(f"[bilibili] 未找到分区下拉入口，无法设置分区 '{target}'")
            return
        page.wait_for_timeout(800)
        panel = page.locator('.drop-list-v2-container.human-type-list:visible').last
        if panel.count() == 0:
            panel = page.locator('.drop-list-v2-container:visible').last
        texts: list[str] = []
        clicked = False
        if panel.count() > 0:
            items = panel.locator('.item-cont-main')
            for i in range(items.count()):
                try:
                    t = (items.nth(i).inner_text() or "").strip()
                except Exception:
                    continue
                if not t:
                    continue
                texts.append(t)
                if t == target:
                    items.nth(i).click(timeout=4000)
                    clicked = True
                    break
            if not clicked:
                # 精确匹配不到时退化为包含匹配（如配置写"科技"命中"科技数码"）
                for i, t in enumerate(texts):
                    if target in t:
                        items.nth(i).click(timeout=4000)
                        clicked = True
                        break
        if not clicked:
            print(f"[bilibili] 分区下拉中未找到 '{target}'（可选: {'、'.join(texts[:40])}）")
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            return
        page.wait_for_timeout(600)
        try:
            got = page.locator('.video-human-type .select-controller .select-item-cont').first.inner_text().strip()
        except Exception:
            got = ""
        if got == target or (got and target in got):
            print(f"[bilibili] 已选择分区：{got}")
        else:
            print(f"[bilibili] 分区选择后回显为 '{got}'（目标 '{target}'），请检查")

    def _ratio_block(self, editor, ratio_idx: int):
        blocks = editor.locator('div.cover-editor-panel-canvas > div')
        if blocks.count() < 2:
            raise RuntimeError("B站封面弹窗中未找到 4:3 / 16:9 双比例编辑区域")
        return blocks.nth(ratio_idx)

    def _upload_to_ratio(self, page: Page, editor, ratio_idx: int, image_path: str, ratio_label: str) -> None:
        p = str(Path(image_path).resolve())
        if not Path(p).is_file():
            raise RuntimeError(f"B站 {ratio_label} 封面文件不存在: {image_path}")
        block = self._ratio_block(editor, ratio_idx)

        # 激活目标比例（点击比例块画布区域，确认 active 类切过来）
        block.click(position={"x": 200, "y": 200}, timeout=6000)
        page.wait_for_timeout(800)
        for _ in range(5):
            if "active" in (block.get_attribute("class") or ""):
                break
            page.wait_for_timeout(500)
        if "active" not in (block.get_attribute("class") or ""):
            raise RuntimeError(f"未能切换到B站 {ratio_label} 封面编辑区域")

        # 关闭当前比例的“双比例同步改动”，避免覆盖另一张封面
        chk = block.locator('label.sync-checkbox').first
        if chk.count() > 0 and "bcc-checkbox-checked" in (chk.get_attribute("class") or ""):
            chk.click(timeout=5000)
            page.wait_for_timeout(600)

        inp = editor.locator('input[type="file"][accept*="image"]').first
        inp.set_input_files(p, timeout=30_000)
        print(f"[bilibili] 已上传 {ratio_label} 封面: {Path(p).name}")
        page.wait_for_timeout(5000)

    def _upload_cover(
        self,
        page: Page,
        cover_path: str | None,
        options: PublishOptions | None = None,
        cover_43: str | None = None,
        cover_169: str | None = None,
    ) -> None:
        if not click_first(page, SELECTORS["cover_entry"], timeout=5000):
            raise RuntimeError("未找到B站封面上传入口（添加封面）")
        page.wait_for_timeout(2000)
        editor = page.locator('.cover-editor:visible').last
        if editor.count() == 0:
            raise RuntimeError("B站封面编辑弹窗未打开")

        dual = bool(cover_43 or (cover_169 and cover_path and Path(cover_169).resolve() != Path(cover_path).resolve()))
        if dual:
            c169 = cover_169 or cover_path
            c43 = cover_43 or cover_path
            report_progress(page, options, "正在上传B站 16:9 封面", 80, tag="bili_cover_169")
            self._upload_to_ratio(page, editor, 1, c169, "16:9（个人空间）")
            report_progress(page, options, "正在上传B站 4:3 封面", 84, tag="bili_cover_43")
            self._upload_to_ratio(page, editor, 0, c43, "4:3（首页推荐）")
        else:
            single = cover_path or cover_169 or cover_43
            if not wait_and_set_file(page, SELECTORS["cover_file_input"], single, timeout_ms=20_000):
                raise RuntimeError("B站封面弹窗中未找到图片上传 input")
            print(f"[bilibili] 已上传封面（双比例同步）: {Path(single).name}")
            page.wait_for_timeout(5000)

        # “完成”与确认弹窗按钮都是 div/span 而非 button
        for attempt in range(4):
            if page.locator('.cover-editor:visible').count() == 0:
                return
            if not click_first(page, SELECTORS["modal_confirm"], timeout=6000):
                break
            print(f"[bilibili] 已点击封面“完成”（第 {attempt + 1} 次）")
            page.wait_for_timeout(2000)
            if dual:
                # 双封面刻意不同图：若仍弹同步提示，选“不同步，手动编辑”保留各自封面
                diff_btns = page.get_by_text("不同步，手动编辑", exact=True)
                keep_diff = False
                for i in range(min(diff_btns.count(), 5)):
                    if diff_btns.nth(i).is_visible():
                        try:
                            diff_btns.nth(i).click(timeout=4000)
                            keep_diff = True
                            print("[bilibili] 已选择“不同步，手动编辑”以保留双封面差异")
                            page.wait_for_timeout(2000)
                        except Exception:
                            pass
                        break
                if keep_diff:
                    continue
            for i in range(min(page.get_by_text("确认同步", exact=True).count(), 5)):
                sync = page.get_by_text("确认同步", exact=True).nth(i)
                try:
                    if sync.is_visible():
                        sync.click(timeout=5000)
                        print("[bilibili] 已点击“确认同步”（4:3 封面同步到 16:9）")
                        page.wait_for_timeout(2000)
                        break
                except Exception:
                    continue

        if page.locator('.cover-editor:visible').count() == 0:
            return
        shot_dir = Path(options.screenshot_dir) if options is not None else Path("data/screenshots")
        shot = save_shot(page, shot_dir, "bilibili_cover_modal_stuck")
        raise RuntimeError(f"B站封面弹窗点击完成后未关闭，截图: {shot}")

    DECLARATION_OPTIONS = (
        "内容无需标注", "含AI生成内容", "含虚构演绎内容", "内容含营销信息", "个人观点，仅供参考", "内容为转载",
    )
    DECLARATION_ALIASES = {
        "无需标注": "内容无需标注", "无需": "内容无需标注", "无": "内容无需标注", "不标注": "内容无需标注",
        "ai": "含AI生成内容", "ai生成": "含AI生成内容", "含ai": "含AI生成内容", "人工智能": "含AI生成内容",
        "虚构": "含虚构演绎内容", "演绎": "含虚构演绎内容",
        "营销": "内容含营销信息", "广告": "内容含营销信息",
        "个人观点": "个人观点，仅供参考", "观点": "个人观点，仅供参考",
        "转载": "内容为转载",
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

    def _select_declaration(self, page: Page, declaration: str | None, options: PublishOptions | None = None) -> None:
        # 创作声明为必填项，默认选“内容无需标注”，可通过 task.extra.declaration 覆盖
        target = self._normalize_declaration(declaration or "内容无需标注")
        inp = visible_first(page, ['input[placeholder*="创作声明"]'])
        if inp is None:
            raise RuntimeError("未找到B站创作声明下拉框，无法设置创作声明")
        for attempt in range(3):
            try:
                cur_val = inp.input_value().strip()
                if cur_val == target:
                    print(f"[bilibili] 创作声明已为：{target}")
                    return
                inp.click(timeout=5000)
                deadline = time.time() + 6
                clicked = False
                while time.time() < deadline:
                    opts = page.get_by_text(target, exact=True)
                    for i in range(min(opts.count(), 10)):
                        opt = opts.nth(i)
                        if opt.is_visible():
                            row = opt.locator("xpath=ancestor::*[contains(@class,'bcc-option')][1]")
                            target_loc = row if row.count() > 0 else opt
                            target_loc.click(timeout=4000)
                            clicked = True
                            break
                    if clicked:
                        break
                    page.wait_for_timeout(300)
                # 确认输入框回显值
                v_deadline = time.time() + 4
                while time.time() < v_deadline:
                    if inp.input_value().strip() == target:
                        print(f"[bilibili] 已选择创作声明：{target}")
                        return
                    page.wait_for_timeout(300)
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
            except Exception as e:
                print(f"[bilibili] 选择创作声明第 {attempt + 1} 次尝试异常（{str(e)[:100]}）")
        shot_dir = Path(options.screenshot_dir) if options is not None else Path("data/screenshots")
        shot = save_shot(page, shot_dir, "bilibili_declaration_failed")
        raise RuntimeError(
            f"未能选择B站创作声明 '{target}'（可选值: {'、'.join(self.DECLARATION_OPTIONS)}），截图: {shot}"
        )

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
        page.wait_for_timeout(3000)

        if "passport.bilibili.com" in page.url:
            raise RuntimeError("B站跳转到登录页，登录态已失效，请重新 login")

        if not wait_and_set_file(page, SELECTORS["video_input"], task.video_path, timeout_ms=min(options.timeout_ms, 90000)):
            raise RuntimeError("90 秒内未找到B站视频上传 input，可能页面未加载完成或登录态已失效")

        report_progress(page, options, "已选择视频文件，开始上传", 3, tag=f"task_{task.id or 0}_bilibili_start")
        print("[bilibili] 视频上传中，等待上传完成 ...")
        if not self._wait_upload_done(page, options.upload_timeout_ms, options):
            shot = save_shot(page, options.screenshot_dir, "bilibili_upload_timeout")
            raise TimeoutError(f"等待B站视频上传完成超时，截图: {shot}")

        print("[bilibili] 视频上传完成，填写标题、简介、标签 ...")
        report_progress(page, options, "视频上传完成，正在填写标题/简介/标签", 68, tag=f"task_{task.id or 0}_bilibili_meta")
        if not fill_first(page, SELECTORS["title_input"], task.title.strip()):
            raise RuntimeError("未找到B站标题输入框")

        desc = task.description.strip() or task.title.strip()
        if not fill_first(page, SELECTORS["desc_input"], desc):
            print("[bilibili] 未找到简介输入框（跳过简介填写）")

        self._fill_tags(page, task.normalized_tags())
        self._select_category_if_needed(page, task.extra.get("category"))

        copyright_type = int(task.extra.get("copyright", account_cfg.get("copyright", 1)) or 1)
        if copyright_type == 2:
            click_first(page, ['label:has-text("转载")', 'text="转载"'], timeout=2000)
            source = task.extra.get("source")
            if source:
                fill_first(page, ['input[placeholder*="转载来源"]', 'input[placeholder*="来源"]'], str(source))
        else:
            click_first(page, ['label:has-text("原创")'], timeout=1500)

        self._select_declaration(page, task.extra.get("declaration") or account_cfg.get("declaration"), options)

        cover_43 = task.extra.get("cover_43")
        cover_169 = task.extra.get("cover_169")
        if task.cover_path or cover_43 or cover_169:
            print(f"[bilibili] 上传自定义封面: main={task.cover_path}, cover_43={cover_43}, cover_169={cover_169}")
            report_progress(page, options, "正在上传自定义封面", 80, tag=f"task_{task.id or 0}_bilibili_cover0", take_screenshot=False)
            self._upload_cover(page, task.cover_path, options, cover_43=cover_43, cover_169=cover_169)
        else:
            print("[bilibili] 未指定封面，使用平台自动截取封面")

        report_progress(page, options, "信息填写完毕，准备投稿" if not options.dry_run else "dry-run 填写完毕（不点击立即投稿）", 95,
                        tag=f"task_{task.id or 0}_bilibili_ready")
        pre_shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_bilibili_before_publish")

        if options.dry_run:
            if options.hold_seconds > 0:
                print(f"[bilibili] dry-run：保留窗口 {options.hold_seconds}s 供检查")
                deadline = time.time() + options.hold_seconds
                while time.time() < deadline:
                    page.wait_for_timeout(min(2000, max(100, int((deadline - time.time()) * 1000))))
                    report_progress(page, None, f"dry-run 窗口保留中（剩余 {max(0, int(deadline - time.time()))}s）", 95, take_screenshot=False)
            return PublishResult(
                success=True,
                message="dry-run 完成：视频/标题/简介/标签/封面已填写，未点击立即投稿",
                url=page.url,
                screenshot=pre_shot,
                data={"dry_run": True},
            )

        clicked = click_first(page, SELECTORS["submit_button"], timeout=5000)
        if not clicked:
            btn = page.get_by_text("立即投稿", exact=True)
            for i in range(min(btn.count(), 5)):
                try:
                    if btn.nth(i).is_visible():
                        btn.nth(i).click(timeout=5000)
                        clicked = True
                        break
                except Exception:
                    continue
        if not clicked:
            shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_bilibili_no_submit")
            raise RuntimeError(f"未找到可点击的B站“立即投稿”按钮，截图: {shot}")

        report_progress(page, options, "已点击立即投稿，等待平台确认...", 97, tag=f"task_{task.id or 0}_bilibili_clicked")
        deadline = time.time() + 120
        last_ping = time.time()
        while time.time() < deadline:
            page.wait_for_timeout(2000)
            if time.time() - last_ping > 10:
                last_ping = time.time()
                report_progress(page, options, "等待投稿结果确认中...", 98, tag=f"task_{task.id or 0}_bilibili_wait")
            if any(k in page.url for k in ("upload-manager", "success", "media/upload")) and "upload/video" not in page.url:
                shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_bilibili_published")
                return PublishResult(
                    success=True,
                    message="投稿成功（已跳转到稿件管理/结果页）",
                    url=page.url,
                    screenshot=shot,
                )
            if visible_first(page, SELECTORS["submit_success"]) is not None:
                shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_bilibili_published")
                return PublishResult(
                    success=True,
                    message="投稿成功（检测到成功提示）",
                    url=page.url,
                    screenshot=shot,
                )
            # 处理协议勾选或确认弹窗
            click_first(page, [
                '.bcc-dialog button:has-text("确定")',
                '.bcc-dialog button:has-text("同意")',
            ], timeout=800)

        shot = save_shot(page, options.screenshot_dir, f"task_{task.id or 0}_bilibili_publish_unknown")
        raise NonRetryableError(
            f"点击立即投稿后未确认到成功状态（可能已投稿成功，为避免重复投稿不自动重试），"
            f"请查看截图人工确认: {shot}"
        )


PLUGIN = BilibiliPlugin()
