"""
小红书客户端模块

负责与小红书平台的交互，包括笔记发布、搜索、用户信息获取等功能
"""

import asyncio
import time
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Any, Optional
import requests
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException

from ..core.config import XHSConfig
from ..core.browser import ChromeDriverManager
from ..core.exceptions import PublishError, NetworkError, handle_exception
from ..auth.cookie_manager import CookieManager
from ..utils.text_utils import clean_text_for_browser, truncate_text
from ..utils.logger import get_logger
from .models import XHSNote, XHSSearchResult, XHSUser, XHSPublishResult
from .components.content_filler import XHSContentFiller

logger = get_logger(__name__)


class XHSClient:
    """小红书客户端类"""
    
    def __init__(self, config: XHSConfig):
        """
        初始化小红书客户端
        
        Args:
            config: 配置管理器实例
        """
        self.config = config
        self.browser_manager = ChromeDriverManager(config)
        self.cookie_manager = CookieManager(config)
        self.session = requests.Session()
        self.content_filler = None  # 延迟初始化，需要browser_manager运行时才能创建
        self._setup_session()
    
    def _setup_session(self) -> None:
        """设置requests会话"""
        try:
            cookies = self.cookie_manager.load_cookies()
            if cookies:
                for cookie in cookies:
                    self.session.cookies.set(
                        name=cookie['name'],
                        value=cookie['value'],
                        domain=cookie['domain']
                    )
                logger.debug(f"已设置 {len(cookies)} 个cookies到会话")
        except Exception as e:
            logger.warning(f"设置会话cookies失败: {e}")
    
    @handle_exception
    async def publish_note(self, note: XHSNote) -> XHSPublishResult:
        """
        发布小红书笔记
        
        Args:
            note: 笔记对象
            
        Returns:
            发布结果
            
        Raises:
            PublishError: 当发布过程出错时
        """
        logger.info(f"📝 开始发布小红书笔记: {note.title}")
        
        try:
            # 创建浏览器驱动
            driver = self.browser_manager.create_driver()
            
            # 导航到创作者中心
            self.browser_manager.navigate_to_creator_center()
            
            # 加载cookies
            cookies = self.cookie_manager.load_cookies()
            cookie_result = self.browser_manager.load_cookies(cookies)
            
            logger.info(f"🍪 Cookies加载结果: {cookie_result}")
            
            # 访问发布页面
            return await self._publish_note_process(note)
            
        except Exception as e:
            if isinstance(e, PublishError):
                raise
            else:
                raise PublishError(f"发布笔记过程出错: {str(e)}", publish_step="初始化") from e
        finally:
            # 确保浏览器被关闭
            self.browser_manager.close_driver()
    
    async def _publish_note_process(self, note: XHSNote) -> XHSPublishResult:
        """执行发布笔记的具体流程"""
        driver = self.browser_manager.driver
        
        try:
            logger.info("🌐 直接访问小红书发布页面...")
            driver.get("https://creator.xiaohongshu.com/publish/publish?from=menu")
            await asyncio.sleep(5)  # 等待页面基本加载
            
            if "publish" not in driver.current_url:
                raise PublishError("无法访问发布页面，可能需要重新登录", publish_step="页面访问")
            
            logger.info("⏳ 等待页面元素完全渲染...")
            await asyncio.sleep(3)  # 等待页面元素完全渲染
            
            # 根据内容类型切换发布模式
            await self._switch_publish_mode(note)
            
            # 处理文件上传（图片/视频）
            await self._handle_file_upload(note)
            
            # 填写笔记内容
            await self._fill_note_content(note)
            
            # 发布笔记
            return await self._submit_note(note)
            
        except Exception as e:
            self.browser_manager.take_screenshot("publish_error_screenshot.png")
            if isinstance(e, PublishError):
                raise
            else:
                raise PublishError(f"发布流程执行失败: {str(e)}", publish_step="流程执行") from e

    # ---- 通用交互工具（修复：点击被遮挡 / 文件框非多选 / 标题框只读） ----

    # ---- 通用交互工具（修复：点击被遮挡 / 弹窗遮挡 / 编辑器选择器过期） ----

    def _click_safely(self, element, description: str = "元素") -> bool:
        """优先普通点击；被浮层拦截时退回 JS 点击。"""
        driver = self.browser_manager.driver
        try:
            element.click()
            return True
        except Exception as exc:
            first_line = str(exc).splitlines()[0] if str(exc) else ""
            logger.info(f"🖱️ {description} 普通点击被拦截（{first_line[:80]}），改用 JS 点击")
        try:
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", element)
            driver.execute_script("arguments[0].click();", element)
            return True
        except Exception as exc:
            logger.warning(f"❌ {description} 的 JS 点击也失败: {exc}")
            return False

    def _dismiss_overlays(self) -> int:
        """关掉发布页上的引导浮窗（"我知道了" 之类），它们会挡住编辑器。"""
        driver = self.browser_manager.driver
        wanted = ("我知道了", "知道了", "知道了！", "关闭")
        clicked = 0
        try:
            candidates = driver.find_elements(
                By.XPATH, "//button | //div[@role='button'] | //span"
            )
        except Exception:
            candidates = []
        for candidate in candidates:
            try:
                label = (candidate.text or "").strip()
            except Exception:
                continue
            if not label or len(label) > 8:
                continue
            if label in wanted or "知道了" in label:
                if self._click_safely(candidate, f"浮窗按钮「{label}」"):
                    clicked += 1
                    time.sleep(0.6)
        if clicked:
            logger.info(f"🧹 已关闭 {clicked} 个引导浮窗")
        else:
            # 兜底：ESC 可能关掉弹层
            try:
                from selenium.webdriver.common.keys import Keys

                driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            except Exception:
                pass
        return clicked

    @staticmethod
    def _is_image_mode(driver) -> bool:
        """页面当前是否处于「上传图文」模式（而不是视频模式）。"""
        try:
            for element in driver.find_elements(By.CSS_SELECTOR, "input[type='file']"):
                accept = (element.get_attribute("accept") or "").lower()
                if any(key in accept for key in ("image", ".png", ".jpg", ".jpeg", ".webp")):
                    return True
        except Exception:
            pass
        try:
            body_text = driver.execute_script("return document.body.innerText || ''") or ""
        except Exception:
            return False
        return "拖拽图片" in body_text or "上传图片" in body_text

    def _find_image_input(self, driver):
        """挑出图片上传用的 file input：优先 accept 含图片，排除视频框。"""
        best = None
        best_score = -999
        try:
            candidates = driver.find_elements(By.CSS_SELECTOR, "input[type='file']")
        except Exception:
            return None
        for element in candidates:
            try:
                if not element.is_enabled():
                    continue
                accept = (element.get_attribute("accept") or "").lower()
            except Exception:
                continue
            score = 0
            if any(key in accept for key in ("image", ".png", ".jpg", ".jpeg", ".webp")):
                score += 10
            if any(key in accept for key in ("video", ".mp4", ".mov")):
                score -= 20
            try:
                if element.get_attribute("multiple") is not None:
                    score += 2
            except Exception:
                pass
            if score > best_score:
                best, best_score = element, score
        if best is not None and best_score < 0:
            logger.warning("⚠️ 只找到视频上传框，页面可能仍停在视频模式")
        return best

    @staticmethod
    def _count_thumbnails(driver) -> int:
        """数一下已上传的图片缩略图。"""
        script = """
        const selectors = ['.img-container', '.upload-item', '.preview-item', '.image-item'];
        let count = 0;
        for (const s of selectors) count += document.querySelectorAll(s).length;
        if (count === 0) {
          count = Array.from(document.querySelectorAll('img'))
            .filter(i => (i.src || '').startsWith('blob:')).length;
        }
        return count;
        """
        try:
            return int(driver.execute_script(script) or 0)
        except Exception:
            return 0

    async def _wait_for_thumbnails(self, driver, expected: int, timeout: int = 90) -> int:
        """等缩略图数量达到预期；返回实际数量。"""
        deadline = time.time() + timeout
        count = 0
        while time.time() < deadline:
            count = self._count_thumbnails(driver)
            if count >= expected:
                return count
            await asyncio.sleep(1.5)
        return count

    async def _find_content_editor(self, driver, timeout: int = 25):
        """找正文编辑器：可见的 contenteditable 里取面积最大的那个。

        页面改版后 .ql-editor 之类的类名都不匹配了，所以改用几何特征判断：
        正文编辑器是页面上面积最大的可编辑区域（标题框只有一行，高度很小）。
        """
        script = """
        const pick = (nodes) => {
          const list = Array.from(nodes).map(el => ({el, r: el.getBoundingClientRect()}))
            .filter(x => x.r.width > 180 && x.r.height > 60)
            .filter(x => {
              const s = window.getComputedStyle(x.el);
              return s.display !== 'none' && s.visibility !== 'hidden';
            });
          list.sort((a, b) => (b.r.width * b.r.height) - (a.r.width * a.r.height));
          return list.length ? list[0].el : null;
        };
        let el = pick(document.querySelectorAll("[contenteditable='true']"));
        if (!el) el = pick(document.querySelectorAll('textarea'));
        if (!el) el = pick(document.querySelectorAll("[class*='ql-editor'], [class*='editor']"));
        return el;
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                element = driver.execute_script(script)
            except Exception:
                element = None
            if element is not None:
                return element
            await asyncio.sleep(1)
        return None

    def _fill_text_safely(self, element, value: str) -> None:
        """写标题：先键盘输入，失败退回 JS 写值 + 触发 input 事件。"""
        from selenium.webdriver.common.keys import Keys

        driver = self.browser_manager.driver
        self._click_safely(element, "标题输入框")
        try:
            element.send_keys(Keys.CONTROL, "a")
            element.send_keys(Keys.DELETE)
        except Exception:
            pass
        try:
            element.send_keys(value)
            return
        except Exception as exc:
            first_line = str(exc).splitlines()[0] if str(exc) else ""
            logger.info(f"⌨️ 键盘输入失败（{first_line[:80]}），改用 JS 写值")

        script = """
        const el = arguments[0], val = arguments[1];
        if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
          const proto = el.tagName === 'INPUT'
            ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
          const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
          setter.call(el, val);
        } else {
          el.textContent = val;
        }
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        return true;
        """
        driver.execute_script(script, element, value)

    async def _switch_publish_mode(self, note: XHSNote) -> None:
        """切换到与内容类型匹配的发布模式，并验证切换真的生效。"""
        driver = self.browser_manager.driver
        has_images = bool(note.images)
        has_videos = bool(note.videos)

        if not has_images and not has_videos:
            return

        target = "上传图文" if has_images else "上传视频"
        logger.info(f"🔄 切换到「{target}」发布模式...")

        for attempt in range(1, 4):
            tabs = driver.find_elements(By.CSS_SELECTOR, ".creator-tab")
            tab = None
            for candidate in tabs:
                try:
                    if candidate.is_displayed() and target in (candidate.text or ""):
                        tab = candidate
                        break
                except Exception:
                    continue

            if tab is None:
                logger.warning(f"⚠️ 未找到「{target}」选项卡（第 {attempt} 次）")
                await asyncio.sleep(1)
                continue

            already_active = "active" in (tab.get_attribute("class") or "")
            if already_active and (not has_images or self._is_image_mode(driver)):
                logger.info(f"✅ 已在「{target}」模式")
                return

            if self._click_safely(tab, f"「{target}」选项卡"):
                await asyncio.sleep(1.5)
                if not has_images or self._is_image_mode(driver):
                    logger.info(f"✅ 已切换到「{target}」模式")
                    return

            logger.info(f"↻ 第 {attempt} 次切换未生效，重试...")
            await asyncio.sleep(1)

        if has_images:
            raise PublishError(
                "切换「上传图文」模式失败：选项卡点击被遮挡，JS 点击重试 3 次仍未生效",
                publish_step="切换图文模式",
            )
        logger.warning("⚠️ 视频模式切换未确认，继续尝试上传")
    async def _handle_file_upload(self, note: XHSNote) -> None:
        """上传图片/视频；图片逐张提交并等缩略图出现。"""
        driver = self.browser_manager.driver

        if note.images:
            logger.info(f"📸 准备上传 {len(note.images)} 张图片...")
            upload_input = self._find_image_input(driver)
            if upload_input is None:
                raise PublishError(
                    "找不到图片上传控件（页面可能已改版）", publish_step="图片上传"
                )

            for index, path in enumerate(note.images, 1):
                upload_input.send_keys(path)
                logger.info(f"  · 已提交 {index}/{len(note.images)}：{Path(path).name}")
                await asyncio.sleep(1.0)
                refreshed = self._find_image_input(driver)
                if refreshed is not None:
                    upload_input = refreshed

            uploaded = await self._wait_for_thumbnails(driver, len(note.images))
            if uploaded < len(note.images):
                raise PublishError(
                    f"图片上传未完成：只出现 {uploaded}/{len(note.images)} 张缩略图",
                    publish_step="图片上传",
                )
            logger.info(f"✅ 图片上传完成：{uploaded} 张")
            await asyncio.sleep(2)
            self._dismiss_overlays()
            return

        if note.videos:
            logger.info("🎬 准备上传视频...")
            try:
                video_input = driver.find_element(By.CSS_SELECTOR, "input[type='file']")
                video_input.send_keys(note.videos[0])
                await self._wait_for_video_upload_complete()
            except Exception as exc:
                raise PublishError(f"视频上传失败: {exc}", publish_step="视频上传") from exc
    async def _wait_for_video_upload_complete(self) -> None:
        """等待视频上传完成"""
        try:
            driver = self.browser_manager.driver
            
            logger.info("⏳ 等待视频上传完成...")
            
            # 等待上传成功标识出现 - 使用轮询方式
            success_selectors = [
                "//div[contains(text(), '上传成功')]",
                "//span[contains(text(), '上传成功')]", 
                "//*[contains(text(), '上传成功')]",
                "//div[contains(@class, 'success')]"
            ]
            
            max_wait_time = 120  # 最大等待2分钟，避免MCP超时
            check_interval = 2   # 每2秒检查一次
            elapsed_time = 0
            success_found = False
            
            while elapsed_time < max_wait_time and not success_found:
                # 检查所有可能的成功标识
                for selector in success_selectors:
                    try:
                        elements = driver.find_elements(By.XPATH, selector)
                        for element in elements:
                            if element.is_displayed() and "上传成功" in element.text:
                                logger.info("✅ 视频上传完成！")
                                success_found = True
                                break
                        if success_found:
                            break
                    except Exception:
                        continue
                
                if not success_found:
                    logger.debug(f"⏳ 继续等待上传完成... ({elapsed_time}s/{max_wait_time}s)")
                    await asyncio.sleep(check_interval)
                    elapsed_time += check_interval
            
            if not success_found:
                logger.warning(f"⚠️ 等待{max_wait_time}秒后未检测到上传成功标识，继续流程")
            
            # 尝试获取视频信息
            try:
                video_info_elements = driver.find_elements(
                    By.XPATH, "//div[contains(text(), '视频大小') or contains(text(), '视频时长')]"
                )
                for info in video_info_elements:
                    if info.is_displayed():
                        logger.info(f"📹 {info.text}")
            except:
                pass  # 视频信息获取失败不影响主流程
                
        except Exception as e:
            logger.warning(f"⚠️ 等待视频上传完成时出错: {e}")
            # 即使等待失败，也继续后续流程
    
    async def _fill_note_content(self, note: XHSNote) -> None:
        """填写笔记内容"""
        driver = self.browser_manager.driver
        wait = WebDriverWait(driver, 15)
        
        # 初始化content_filler（如果还没初始化）
        if not self.content_filler:
            self.content_filler = XHSContentFiller(self.browser_manager)
        
        await asyncio.sleep(2)  # 等待上传完成
        
        # 填写标题（图片传完之前，标题框是只读的）
        try:
            logger.info("✏️ 填写标题...")
            title = clean_text_for_browser(truncate_text(note.title, 20))

            title_selectors = [
                "input[placeholder*='标题']",
                ".d-text",
                "[placeholder*='title']",
                "input[type='text']",
                ".title-input",
            ]

            title_input = None
            deadline = time.time() + 40
            while time.time() < deadline:
                for selector in title_selectors:
                    try:
                        for candidate in driver.find_elements(By.CSS_SELECTOR, selector):
                            if candidate.is_displayed() and candidate.is_enabled():
                                title_input = candidate
                                break
                    except Exception:
                        continue
                    if title_input:
                        break
                if title_input:
                    break
                await asyncio.sleep(1)

            if not title_input:
                raise PublishError(
                    "等了 40 秒仍找不到可编辑的标题输入框", publish_step="查找标题输入框"
                )

            self._fill_text_safely(title_input, title)
            logger.info(f"✅ 标题已填写: {title}")

        except PublishError:
            raise
        except Exception as e:
            raise PublishError(f"填写标题失败: {str(e)}", publish_step="填写标题") from e

        # 填写内容（页面可能刚弹过引导浮窗，先清掉）
        try:
            logger.info("📝 填写内容...")
            self._dismiss_overlays()

            content_input = await self._find_content_editor(driver)
            if not content_input:
                raise PublishError(
                    "找不到正文编辑器：可见的 contenteditable / textarea 都没有匹配",
                    publish_step="查找内容输入框",
                )
            logger.info("✅ 找到正文编辑器")

            try:
                content_input.clear()
            except Exception:
                pass  # contenteditable 不支持 clear()

            from selenium.webdriver.common.keys import Keys

            cleaned_content = clean_text_for_browser(note.content)
            self._click_safely(content_input, "正文编辑器")

            lines = cleaned_content.splitlines()
            for i, line in enumerate(lines):
                content_input.send_keys(line)
                if i < len(lines) - 1:
                    content_input.send_keys(Keys.ENTER)
                await asyncio.sleep(0.05)

            logger.info("✅ 内容已填写")

        except PublishError:
            raise
        except Exception as e:
            raise PublishError(f"填写内容失败: {str(e)}", publish_step="填写内容") from e

        # 填写话题
        if note.topics and len(note.topics) > 0:
            try:
                logger.info(f"🏷️ 开始填写话题: {note.topics}")
                success = await self.content_filler.fill_topics(note.topics)
                if success:
                    logger.info("✅ 话题填写成功")
                else:
                    logger.warning("⚠️ 话题填写失败，但继续发布流程")
            except Exception as e:
                logger.warning(f"⚠️ 话题填写出错: {e}，继续发布流程")
        else:
            logger.info("📋 没有话题需要填写")
        
        await asyncio.sleep(2)
    
    async def _submit_note(self, note: XHSNote) -> XHSPublishResult:
        """提交发布笔记"""
        driver = self.browser_manager.driver
        
        try:
            logger.info("🚀 点击发布按钮...")
            
            # 尝试多个发布按钮选择器
            publish_selectors = [
                ".publishBtn",
                "[class*='publish']",
                "button[type='submit']",
                "//button[contains(text(), '发布')]",
                "//button[contains(text(), '提交')]"
            ]
            
            submit_btn = None
            for selector in publish_selectors:
                try:
                    if selector.startswith("//"):
                        submit_btn = driver.find_element(By.XPATH, selector)
                    else:
                        submit_btn = driver.find_element(By.CSS_SELECTOR, selector)
                    
                    if submit_btn.is_displayed() and submit_btn.is_enabled():
                        logger.info(f"✅ 找到发布按钮: {selector}")
                        break
                except:
                    continue
            
            if not submit_btn:
                raise PublishError("无法找到发布按钮", publish_step="查找发布按钮")
            
            submit_btn.click()
            logger.info("✅ 发布按钮已点击")
            await asyncio.sleep(3)
            
            current_url = driver.current_url
            logger.info(f"📍 发布后页面URL: {current_url}")
            
            return XHSPublishResult(
                success=True,
                message=f"笔记发布成功！标题: {note.title}",
                note_title=note.title,
                final_url=current_url
            )
            
        except Exception as e:
            raise PublishError(f"点击发布按钮失败: {str(e)}", publish_step="提交发布") from e

    @handle_exception
    async def upload_files_only(self, note: XHSNote) -> dict:
        """
        仅上传文件，不填写内容和发布
        用于分阶段操作，避免MCP超时
        
        Args:
            note: 笔记对象
            
        Returns:
            上传结果字典
        """
        logger.info(f"📤 开始仅上传文件阶段: {note.title}")
        
        try:
            # 初始化浏览器
            await self._init_browser()
            
            # 访问发布页面
            await self._navigate_to_publish_page()
            
            # 上传文件
            await self._handle_file_upload(note)
            
            # 保持浏览器打开，保存状态供后续使用
            # 不关闭浏览器，让下一个阶段继续使用
            
            return {
                "success": True,
                "message": f"文件上传完成！标题: {note.title}，请调用发布工具完成后续步骤。",
                "note_title": note.title
            }
            
        except Exception as e:
            logger.error(f"❌ 上传文件阶段失败: {e}")
            # 出错时关闭浏览器
            if hasattr(self, 'browser_manager') and self.browser_manager:
                await self.browser_manager.close()
            
            return {
                "success": False,
                "message": f"上传文件失败: {str(e)}",
                "note_title": note.title
            }
    
    @handle_exception
    async def fill_and_publish_existing(self) -> XHSPublishResult:
        """
        填写内容并发布已上传的笔记
        需要先调用upload_files_only
        
        Returns:
            发布结果
        """
        logger.info("📝 开始填写内容并发布阶段")
        
        try:
            # 检查浏览器是否还活着
            if not hasattr(self, 'browser_manager') or not self.browser_manager or not self.browser_manager.driver:
                raise PublishError("浏览器会话已失效，请重新上传文件", publish_step="检查浏览器状态")
            
            # 从当前页面获取之前保存的笔记信息（简化处理）
            # 实际项目中可以通过会话存储等方式传递
            dummy_note = XHSNote(
                title="",  # 将在页面中填写
                content="", # 将在页面中填写
                images=[],
                videos=[]
            )
            
            # 填写内容
            await self._fill_note_content_existing()
            
            # 提交发布
            result = await self._submit_note_existing()
            
            # 关闭浏览器
            await self.browser_manager.close()
            
            return result
            
        except Exception as e:
            logger.error(f"❌ 填写发布阶段失败: {e}")
            # 出错时关闭浏览器
            if hasattr(self, 'browser_manager') and self.browser_manager:
                await self.browser_manager.close()
            
            return XHSPublishResult(
                success=False,
                message=f"填写发布失败: {str(e)}",
                note_title="",
                final_url=""
            )
    
    async def _fill_note_content_existing(self) -> None:
        """填写已上传文件的笔记内容（从用户输入获取）"""
        driver = self.browser_manager.driver
        wait = WebDriverWait(driver, 15)
        
        await asyncio.sleep(2)  # 等待页面稳定
        
        # 由于这是分阶段操作，内容需要从页面现有的输入框获取或提示用户
        # 这里先做基础检查，确保页面状态正常
        try:
            # 检查标题输入框是否存在
            title_selectors = [
                ".d-text",
                "[placeholder*='标题']",
                "[placeholder*='title']",
                "input[type='text']",
                ".title-input",
                ".input"
            ]
            
            title_input = None
            for selector in title_selectors:
                try:
                    title_input = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, selector)))
                    if title_input.is_displayed():
                        logger.info(f"✅ 确认标题输入框可用: {selector}")
                        break
                except:
                    continue
            
            if not title_input:
                raise PublishError("无法找到标题输入框", publish_step="检查标题输入框")
            
            # 检查内容输入框是否存在
            content_selectors = [
                ".ql-editor",
                "[placeholder*='内容']",
                "[placeholder*='content']",
                "textarea",
                ".content-input",
                ".editor"
            ]
            
            content_input = None
            for selector in content_selectors:
                try:
                    content_input = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, selector)))
                    if content_input.is_displayed():
                        logger.info(f"✅ 确认内容输入框可用: {selector}")
                        break
                except:
                    continue
            
            if not content_input:
                raise PublishError("无法找到内容输入框", publish_step="检查内容输入框")
            
            logger.info("✅ 页面状态正常，标题和内容输入框都可用")
            
        except Exception as e:
            raise PublishError(f"页面状态检查失败: {str(e)}", publish_step="检查页面状态") from e
    
    async def _submit_note_existing(self) -> XHSPublishResult:
        """提交发布已准备好的笔记"""
        driver = self.browser_manager.driver
        
        try:
            logger.info("🚀 检查发布按钮状态...")
            
            # 尝试多个发布按钮选择器
            publish_selectors = [
                ".publishBtn",
                "[class*='publish']",
                "button[type='submit']",
                "//button[contains(text(), '发布')]",
                "//button[contains(text(), '提交')]"
            ]
            
            submit_btn = None
            for selector in publish_selectors:
                try:
                    if selector.startswith("//"):
                        submit_btn = driver.find_element(By.XPATH, selector)
                    else:
                        submit_btn = driver.find_element(By.CSS_SELECTOR, selector)
                    
                    if submit_btn.is_displayed() and submit_btn.is_enabled():
                        logger.info(f"✅ 确认发布按钮可用: {selector}")
                        break
                except:
                    continue
            
            if not submit_btn:
                raise PublishError("无法找到可用的发布按钮", publish_step="检查发布按钮")
            
            # 点击发布
            submit_btn.click()
            logger.info("✅ 发布按钮已点击")
            await asyncio.sleep(3)
            
            current_url = driver.current_url
            logger.info(f"📍 发布后页面URL: {current_url}")
            
            return XHSPublishResult(
                success=True,
                message="笔记发布成功！",
                note_title="已发布",
                final_url=current_url
            )
            
        except Exception as e:
            raise PublishError(f"提交发布失败: {str(e)}", publish_step="提交发布") from e


    # ==================== 数据采集功能 ====================
    
    @handle_exception
    async def collect_creator_data(self, date: Optional[str] = None) -> Dict[str, Any]:
        """
        采集创作者数据中心的全部核心数据
        
        Args:
            date: 采集日期，默认当天
            
        Returns:
            结构化数据字典，包含账号概览、内容分析、粉丝数据
        """
        from .data_collector import collect_dashboard_data, collect_content_analysis_data, collect_fans_data
        
        logger.info("📊 开始采集创作者数据中心数据...")
        
        try:
            # 创建浏览器驱动
            driver = self.browser_manager.create_driver()
            
            # 加载cookies
            cookies = self.cookie_manager.load_cookies()
            cookie_result = self.browser_manager.load_cookies(cookies)
            logger.info(f"🍪 Cookies加载结果: {cookie_result}")
            
            # 采集结果
            result = {
                "success": True,
                "collect_time": datetime.now().isoformat(),
                "date": date or datetime.now().strftime("%Y-%m-%d"),
                "data": {}
            }
            
            try:
                # 采集账号概览数据
                logger.info("🏠 开始采集账号概览数据...")
                dashboard_data = collect_dashboard_data(driver, date)
                result["data"]["dashboard"] = dashboard_data
                
                # 等待间隔，遵守采集规范
                await asyncio.sleep(3)
                
                # 采集内容分析数据
                logger.info("📊 开始采集内容分析数据...")
                content_data = collect_content_analysis_data(driver, date)
                result["data"]["content_analysis"] = content_data
                
                # 等待间隔
                await asyncio.sleep(3)
                
                # 采集粉丝数据
                logger.info("👥 开始采集粉丝数据...")
                fans_data = collect_fans_data(driver, date)
                result["data"]["fans"] = fans_data
                
                logger.info("✅ 创作者数据采集完成")
                
            except Exception as e:
                logger.error(f"❌ 数据采集过程出错: {e}")
                result["success"] = False
                result["error"] = str(e)
                
        except Exception as e:
            logger.error(f"❌ 初始化数据采集环境失败: {e}")
            return {"success": False, "error": str(e)}
        finally:
            # 确保浏览器被关闭
            self.browser_manager.close_driver()
        
        return result
    
    @handle_exception
    async def collect_dashboard_data(self, date: Optional[str] = None, save_data: bool = True) -> Dict[str, Any]:
        """
        采集账号概览数据
        
        Args:
            date: 采集日期，默认当天
            save_data: 是否保存数据到存储
            
        Returns:
            账号概览数据字典
        """
        from .data_collector.dashboard import collect_dashboard_data
        
        logger.info("🏠 开始采集账号概览数据...")
        
        try:
            driver = self.browser_manager.create_driver()
            cookies = self.cookie_manager.load_cookies()
            self.browser_manager.load_cookies(cookies)
            
            result = await collect_dashboard_data(driver, date, save_data)
            
        except Exception as e:
            logger.error(f"❌ 采集账号概览数据失败: {e}")
            return {"success": False, "error": str(e)}
        finally:
            self.browser_manager.close_driver()
        
        return result
    
    @handle_exception
    async def collect_content_analysis_data(self, date: Optional[str] = None, 
                                               limit: int = 50, save_data: bool = True) -> Dict[str, Any]:
        """
        采集内容分析数据
        
        Args:
            date: 采集日期，默认当天
            limit: 最大采集笔记数量
            save_data: 是否保存数据到存储
            
        Returns:
            内容分析数据字典
        """
        from .data_collector.content_analysis import collect_content_analysis_data
        
        logger.info("📊 开始采集内容分析数据...")
        
        try:
            driver = self.browser_manager.create_driver()
            cookies = self.cookie_manager.load_cookies()
            self.browser_manager.load_cookies(cookies)
            
            result = await collect_content_analysis_data(driver, date, limit, save_data)
            
        except Exception as e:
            logger.error(f"❌ 采集内容分析数据失败: {e}")
            return {"success": False, "error": str(e)}
        finally:
            self.browser_manager.close_driver()
        
        return result
    
    @handle_exception
    async def collect_fans_data(self, date: Optional[str] = None, save_data: bool = True) -> Dict[str, Any]:
        """
        采集粉丝数据
        
        Args:
            date: 采集日期，默认当天
            save_data: 是否保存数据到存储
            
        Returns:
            粉丝数据字典
        """
        from .data_collector.fans import collect_fans_data
        
        logger.info("👥 开始采集粉丝数据...")
        
        try:
            driver = self.browser_manager.create_driver()
            cookies = self.cookie_manager.load_cookies()
            self.browser_manager.load_cookies(cookies)
            
            result = await collect_fans_data(driver, date, save_data)
            
        except Exception as e:
            logger.error(f"❌ 采集粉丝数据失败: {e}")
            return {"success": False, "error": str(e)}
        finally:
            self.browser_manager.close_driver()
        
        return result
    
    @handle_exception
    async def collect_note_detail_data(self, note_title: str) -> Dict[str, Any]:
        """
        采集单篇笔记的详细数据
        
        Args:
            note_title: 笔记标题（用于定位）
            
        Returns:
            笔记详细数据字典
        """
        from .data_collector.content_analysis import collect_note_detail_data
        
        logger.info(f"📋 开始采集笔记详细数据: {note_title}")
        
        try:
            driver = self.browser_manager.create_driver()
            cookies = self.cookie_manager.load_cookies()
            self.browser_manager.load_cookies(cookies)
            
            # 先访问内容分析页面
            driver.get("https://creator.xiaohongshu.com/statistics/data-analysis")
            await asyncio.sleep(3)
            
            result = collect_note_detail_data(driver, note_title)
            
        except Exception as e:
            logger.error(f"❌ 采集笔记详细数据失败: {e}")
            return {"success": False, "error": str(e)}
        finally:
            self.browser_manager.close_driver()
        
        return result


# 便捷函数
def create_xhs_client(config: XHSConfig) -> XHSClient:
    """
    创建小红书客户端的便捷函数
    
    Args:
        config: 配置管理器实例
        
    Returns:
        小红书客户端实例
    """
    return XHSClient(config) 