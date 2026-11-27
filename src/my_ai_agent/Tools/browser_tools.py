"""Session-isolated Playwright backends for the six browser tools."""

from concurrent.futures import ThreadPoolExecutor
from typing import Literal
from uuid import uuid4

from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import thread_key
from ._common import check_limit, clip, resolve_path, tool_errors
from .web_tools import _fetch_payload
from .workspace import atomic_write, mutation_lock


class BrowserSessions:
    def __init__(self, *, channel=None, allow_local=False):
        self.channel = channel
        self.allow_local = allow_local
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent-browser")
        self.playwright = None
        self.browser = None
        self.contexts = {}

    def _route(self, route):
        if not self.allow_local:
            try:
                _fetch_payload(route.request.url)
            except ValueError:
                route.abort()
                return
        route.continue_()

    def _context(self, key):
        if key not in self.contexts:
            if len(self.contexts) >= 12:
                raise ValueError("活跃浏览器会话已达上限。")
            if self.browser is None:
                try:
                    from playwright.sync_api import sync_playwright
                except ImportError as error:
                    raise ValueError("浏览器工具需要安装 browser 可选依赖。") from error
                self.playwright = sync_playwright().start()
                try:
                    self.browser = self.playwright.chromium.launch(channel=self.channel, headless=True)
                except BaseException:
                    self.playwright.stop()
                    self.playwright = None
                    raise
            context = self.browser.new_context(accept_downloads=False, service_workers="block")
            context.set_default_timeout(7000)
            context.route("**/*", self._route)
            pages = {}
            context.on("page", lambda page: pages.setdefault(uuid4().hex[:12], page))
            self.contexts[key] = (context, pages)
        return self.contexts[key]

    def submit(self, function, *args):
        try:
            return self.executor.submit(function, *args).result()
        except (OSError, ValueError) as error:
            return {"ok": False, "error": str(error)[:2000]}
        except Exception as error:
            if type(error).__module__.startswith("playwright"):
                return {"ok": False, "error": str(error)[:2000]}
            raise

    def page(self, key, tab_id="", *, open_if_empty=False):
        context, pages = self._context(key)
        current = {item: page for item, page in pages.items() if not page.is_closed()}
        if not current and not tab_id and open_if_empty:
            context.new_page()
            current = dict(pages)
        item = tab_id or next(reversed(current), "")
        if item not in current:
            raise ValueError("当前会话找不到浏览器标签页。")
        return item, current[item]

    def close(self, owner=None):
        self.executor.submit(self._close, owner).result()
        if owner is None:
            self.executor.shutdown()

    def _close(self, owner):
        matches = [key for key in self.contexts if owner is None or key == owner or key.startswith(owner + ":agent-")]
        for key in matches:
            self.contexts.pop(key)[0].close()
        if owner is None and self.browser is not None:
            self.browser.close()
            self.playwright.stop()


def browser_tools(browsers):
    @tool
    def stagehand_navigate(url: str, runtime: ToolRuntime, tab_id: str = "") -> dict:
        """在当前会话的独立浏览器打开 HTTP(S) 页面。"""
        def navigate():
            if not browsers.allow_local:
                _fetch_payload(url)
            elif not url.startswith(("https://", "http://")):
                raise ValueError("地址必须是 HTTP(S)。")
            identifier, page = browsers.page(thread_key(runtime), tab_id, open_if_empty=True)
            response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
            return {"ok": True, "tab_id": identifier, "url": page.url, "title": page.title(), "status": response.status if response else None}
        return browsers.submit(navigate)

    @tool
    def stagehand_observe(runtime: ToolRuntime, tab_id: str = "", selector: str = "body") -> dict:
        """读取页面或指定选择器的无障碍树，用于确定后续操作目标。"""
        def observe():
            identifier, page = browsers.page(thread_key(runtime), tab_id)
            snapshot, truncated = clip(page.locator(selector).first.aria_snapshot(), 12000)
            return {"ok": True, "tab_id": identifier, "url": page.url, "snapshot": snapshot, "truncated": truncated}
        return browsers.submit(observe)

    @tool
    def stagehand_extract(
        selector: str, runtime: ToolRuntime, tab_id: str = "", attribute: str | None = None, limit: int = 20,
    ) -> dict:
        """按 CSS 选择器提取匹配节点的文本或属性，每次最多 50 项。"""
        def extract():
            check_limit(limit, "limit", 50)
            identifier, page = browsers.page(thread_key(runtime), tab_id)
            nodes = page.locator(selector)
            count = nodes.count()
            values = []
            for index in range(min(limit, count)):
                item = nodes.nth(index)
                value = item.get_attribute(attribute) if attribute else item.inner_text()
                values.append(value[:1500] if value is not None else None)
            return {"ok": True, "tab_id": identifier, "values": values, "truncated": count > limit}
        return browsers.submit(extract)

    @tool
    def stagehand_act(
        selector: str, action: Literal["click", "fill", "press", "select", "check", "uncheck"],
        runtime: ToolRuntime, value: str = "", tab_id: str = "",
    ) -> dict:
        """对页面中唯一匹配的节点执行点击、输入、按键或选择。"""
        def act():
            identifier, page = browsers.page(thread_key(runtime), tab_id)
            node = page.locator(selector)
            if action == "select":
                node.select_option(value)
            elif action in {"fill", "press"}:
                getattr(node, action)(value)
            else:
                getattr(node, action)()
            return {"ok": True, "tab_id": identifier, "url": page.url}
        return browsers.submit(act)

    @tool
    @tool_errors
    def stagehand_screenshot(path: str, runtime: ToolRuntime, tab_id: str = "", full_page: bool = False) -> dict:
        """截图并保存为 PNG。可以通过 read_image 分析，或用 present 交付。"""
        target = resolve_path(path)
        if target.suffix.lower() != ".png":
            raise ValueError("截图路径必须以 .png 结尾。")
        def capture():
            identifier, page = browsers.page(thread_key(runtime), tab_id)
            data = page.screenshot(full_page=full_page, timeout=12000)
            with mutation_lock(target):
                atomic_write(target, data, overwrite=False)
            return {"ok": True, "tab_id": identifier, "path": str(target)}
        return browsers.submit(capture)

    @tool
    def stagehand_tabs(runtime: ToolRuntime, action: Literal["list", "open", "close"] = "list", tab_id: str = "") -> dict:
        """列出、打开或关闭当前会话的浏览器标签页。"""
        def tabs():
            key = thread_key(runtime)
            context, pages = browsers._context(key)
            if action == "open":
                if len(context.pages) >= 10:
                    raise ValueError("一个会话最多十个浏览器标签页。")
                context.new_page()
            elif action == "close":
                browsers.page(key, tab_id)[1].close()
            return {"ok": True, "tabs": [{"id": identifier, "url": page.url} for identifier, page in pages.items() if not page.is_closed()]}
        return browsers.submit(tabs)

    return [stagehand_navigate, stagehand_observe, stagehand_extract, stagehand_act, stagehand_screenshot, stagehand_tabs]
