"""命令行入口（内容流水线）。

生成走本层（``src/creator``），发布交给工具包（``src/xiaohongshu``，Selenium）。

用法：
    python cli.py doctor                          检查配置/密钥/依赖/浏览器/发布前置
    python cli.py login                           扫码登录并保存 cookies
    python cli.py gen --count 3                   生成 3 篇（含配图）
    python cli.py gen --count 1 --dry-run         只跑文案，打印预览，不落库
    python cli.py gen --count 1 --no-images       只生成文案（笔记留 draft，下次续跑补图）
    python cli.py gen --count 1 --publish         生成完立刻发布
    python cli.py publish                         发布最早一篇 ready 的笔记
    python cli.py publish --id 3                  发布指定笔记
    python cli.py publish --all-ready             把 ready 的笔记依次发完
    python cli.py status                          查看状态库里最近 20 条
    python cli.py render-test                     用内置样例验证渲染链路

工具包原生命令仍在 ``python xhs_toolkit.py ...``（MCP 服务器、数据采集等）。
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from src.creator import __version__
from src.creator.config import Config, ConfigError, key_origin, load_config, resolve_api_key
from src.creator.generator import Generator
from src.creator.llm import ChatClient, LLMError
from src.creator.logging_setup import setup_logging
from src.creator.store import NoteRecord, Store

#: render-test 用的样例片段，不依赖任何模型输出
_SAMPLE_CARD = """
<div style="width:100%;height:100%;display:flex;flex-direction:column;
            justify-content:center;align-items:center;gap:48px;
            background:linear-gradient(160deg,#1d1d1f 0%,#3a3a3c 100%);
            color:#f5f5f7;padding:120px 96px;">
  <div style="font-size:28px;letter-spacing:.35em;opacity:.65;">RENDER · TEST</div>
  <div style="font-size:76px;font-weight:800;line-height:1.25;text-align:center;">
    渲染链路<br>自检通过
  </div>
  <div style="font-size:34px;line-height:1.6;opacity:.8;text-align:center;">
    1080 × 1440 · 中文字体 · 渐变背景
  </div>
</div>
"""


# --------------------------------------------------------------------------
# 输出小工具
# --------------------------------------------------------------------------
def _mask(key: str) -> str:
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:6]}…{key[-4:]}（{len(key)} 字符）"


def _print_header(config_path: Path | None = None) -> None:
    print(f"\n小红书笔记自动化工具 v{__version__}")
    if config_path:
        print(f"配置文件：{config_path}")
    print()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python cli.py",
        description="小红书笔记自动生成工具（v2 重构版）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--config", help="配置文件路径，默认项目根目录的 config.toml")
    parser.add_argument("--version", action="version", version=f"v{__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="检查配置、密钥、依赖与浏览器")

    gen = sub.add_parser("gen", help="生成笔记")
    gen.add_argument("--count", type=int, default=1, help="生成多少篇，默认 1")
    gen.add_argument("--theme", help="覆盖配置里的主题")
    gen.add_argument("--style", help="覆盖配置里的文案风格")
    gen.add_argument("--audience", help="覆盖配置里的目标受众")
    gen.add_argument("--no-images", action="store_true", help="只生成文案，不渲染配图")
    gen.add_argument("--dry-run", action="store_true", help="只跑文案并打印，不写库、不出图")
    gen.add_argument("--publish", action="store_true", help="生成完成后立即发布这些笔记")
    gen.add_argument("--yes", action="store_true", help="发布时跳过人工确认")

    login = sub.add_parser("login", help="扫码登录并保存 cookies（工具包的登录流程）")
    login.add_argument("--timeout", type=int, help="等待登录的秒数，默认取 config.toml")

    publish = sub.add_parser("publish", help="发布已生成好的笔记")
    publish.add_argument("--id", type=int, help="指定笔记 ID")
    publish.add_argument("--all-ready", action="store_true", help="依次发布所有 ready 的笔记")
    publish.add_argument("--yes", action="store_true", help="跳过人工确认（半自动闸门）")
    publish.add_argument("--force", action="store_true", help="允许重复发布已发布的笔记")
    publish.add_argument("--dry-run", action="store_true", help="只做前置检查，不真的发布")

    status = sub.add_parser("status", help="查看状态库")
    status.add_argument("--limit", type=int, default=20, help="列出多少条，默认 20")

    render_test = sub.add_parser("render-test", help="用内置样例验证渲染链路")
    render_test.add_argument("--out", help="输出图片路径")

    return parser


# --------------------------------------------------------------------------
# doctor
# --------------------------------------------------------------------------
def cmd_doctor(args) -> int:
    _print_header()
    problems = 0

    def report(label: str, check, hint: str = "") -> None:
        nonlocal problems
        try:
            detail = check()
            print(f"  [ OK ] {label}" + (f"：{detail}" if detail else ""))
        except Exception as exc:  # noqa: BLE001 - doctor 就是来收集错误的
            problems += 1
            print(f"  [FAIL] {label}：{exc}")
            if hint:
                print(f"         -> {hint}")

    # 1. 配置
    config = None

    def load_check():
        nonlocal config
        config = load_config(args.config)
        return str(config.source)

    print("配置")
    report("加载 config.toml", load_check, "复制 config.example.toml 为 config.toml")
    if config is not None:
        for warning in config.warnings:
            print(f"         ! {warning}")
        print(
            f"         主题={config.content.theme} 风格={config.content.style} "
            f"受众={config.content.target_audience}"
        )
        print(
            f"         配图={config.images.per_note} 张 "
            f"{config.images.width}x{config.images.height} "
            f"渠道={config.images.browser_channel}"
        )

    # 2. 密钥
    print("\n密钥")

    def key_check():
        if config is None:
            raise RuntimeError("配置未加载")
        key = resolve_api_key(config)
        return f"{_mask(key)}（来自 {key_origin(config)}）"

    report("API Key 可读取", key_check, "在 .env 里写 DEEPSEEK_API_KEY=sk-xxxx")

    # 3. 依赖
    print("\n依赖")

    def dep_check(name: str, module: str):
        def _inner():
            mod = __import__(module)
            return getattr(mod, "__version__", "已安装")
        return lambda: _inner()

    report("requests", dep_check("requests", "requests"))
    report("playwright", dep_check("playwright", "playwright"),
           "pip install -r requirements.txt")

    # 4. 浏览器
    print("\n浏览器")
    if config is not None:
        def browser_check():
            from src.creator.render import probe_browser

            channel = probe_browser(config.images)
            return f"可用（{channel}）"

        report("启动无头浏览器", browser_check,
               "安装 Chrome/Edge，或执行 playwright install chromium")

    # 5. 输出目录
    print("\n输出目录")
    if config is not None:
        def write_check():
            config.output.dir.mkdir(parents=True, exist_ok=True)
            probe = config.output.dir / ".write-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return str(config.output.dir)

        report("可写", write_check, "检查目录权限，或改 config.toml 的 output.dir")

        def db_check():
            with Store(config.output.state_db) as store:
                counts = store.counts()
            if not counts:
                return f"{config.output.state_db.name}（空）"
            detail = "，".join(f"{k}={v}" for k, v in sorted(counts.items()))
            return f"{config.output.state_db.name}（{detail}）"

        report("状态库", db_check)

    # 6. 发布层（工具包：selenium + Chrome + cookies）
    print("\n发布层")
    if config is not None:
        def publish_check():
            from src.creator.publisher import ToolkitPublisher

            issues = ToolkitPublisher(
                config, logger=logging.getLogger("xhs.publish")
            ).preflight()
            if issues:
                raise RuntimeError("；".join(issue.describe() for issue in issues))
            return "selenium / Chrome / cookies 就绪"

        report("发布前置检查", publish_check, "先运行 python cli.py login")

    print()
    if problems:
        print(f"发现 {problems} 个问题，先按上面提示处理后重试。\n")
        return 1
    print("全部检查通过，可以运行 python cli.py gen --count 1 --dry-run 试一下文案。\n")
    return 0


# --------------------------------------------------------------------------
# gen
# --------------------------------------------------------------------------
def cmd_gen(args) -> int:
    _print_header()
    if args.count < 1:
        print("--count 至少为 1")
        return 2

    config = load_config(args.config)
    logger = setup_logging(
        config.output.log_file,
        level=config.logging.level,
        max_bytes=config.logging.max_bytes,
        backup_count=config.logging.backup_count,
    )
    logger.info("日志文件：%s", config.output.log_file)

    for warning in config.warnings:
        logger.warning(warning)

    try:
        api_key = resolve_api_key(config)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    try:
        client = ChatClient(config.llm, api_key, logger=logger.getChild("llm"))
    except Exception as exc:  # noqa: BLE001
        logger.error("初始化接口客户端失败：%s", exc)
        return 2

    from src.creator.render import prepare_browser_env

    prepare_browser_env(config.root)

    with client, Store(config.output.state_db) as store:
        generator = Generator(config, client, store, logger=logger.getChild("gen"))
        try:
            summary = generator.run(
                args.count,
                theme=args.theme,
                style=args.style,
                audience=args.audience,
                with_images=not args.no_images,
                dry_run=args.dry_run,
            )
        except LLMError as exc:
            logger.error("接口调用失败：%s", exc)
            return 1

    if args.dry_run:
        return 0

    if summary.failed and not summary.completed:
        print(f"\n全部失败：{'; '.join(summary.errors)}")
        return 1
    print(f"\n完成：{summary.describe()}")
    print(f"状态库：{config.output.state_db}")
    print(f"笔记文本：{config.output.dir / 'notes'}")
    print(f"配图目录：{config.output.dir / 'images'}")
    print(f"日志：{config.output.log_file}")

    if getattr(args, "publish", False):
        if not summary.completed:
            print("\n没有生成出可发布的笔记（需要状态 ready），跳过发布")
            return 0
        with Store(config.output.state_db) as store:
            notes = [store.get_note(note_id) for note_id in summary.note_ids]
            ready = [note for note in notes if note is not None and note.status == "ready"]
        return _publish_notes(config, logger, ready, assume_yes=args.yes, interval=False)

    return 0


# --------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------
def cmd_status(args) -> int:
    config = load_config(args.config)
    with Store(config.output.state_db) as store:
        notes = store.list_notes(limit=max(1, args.limit))
        counts = store.counts()

    if not notes:
        print("状态库还是空的，先跑：python cli.py gen --count 1")
        return 0

    print(f"\n共 {sum(counts.values())} 条：" +
          "，".join(f"{k}={v}" for k, v in sorted(counts.items())) + "\n")
    print(f"{'ID':>4}  {'状态':<10} {'图':>2}  {'标题':<32} 创建时间")
    print("-" * 88)
    for note in reversed(notes):
        title = note.title if len(note.title) <= 30 else note.title[:30] + "…"
        created = note.created_at.replace("T", " ")[:19]
        print(f"{note.id:>4}  {note.status:<10} {note.image_count:>2}  {title:<32} {created}")
        if note.fail_reason:
            print(f"      └ 失败原因：{note.fail_reason[:70]}")
        if note.note_url:
            print(f"      └ 已发布：{note.note_url}")
    print()
    return 0


# --------------------------------------------------------------------------
# login / publish
# --------------------------------------------------------------------------
def cmd_login(args) -> int:
    _print_header()
    config = load_config(args.config)
    logger = setup_logging(
        config.output.log_file,
        level=config.logging.level,
        max_bytes=config.logging.max_bytes,
        backup_count=config.logging.backup_count,
    )
    from src.creator.publisher import PublishError, login

    timeout = args.timeout or config.publish.login_timeout
    try:
        ok = login(timeout, logger=logger.getChild("login"))
    except PublishError as exc:
        print(f"\n登录失败：{exc}")
        return 2
    except Exception as exc:  # noqa: BLE001
        logger.error("登录过程出错：%s", exc)
        print(f"\n登录过程出错：{exc}")
        if "Unable to obtain driver" in str(exc) or "driver" in str(exc).lower():
            print("\n提示：chromedriver 没拿到。两个办法——")
            print("  1) 联网让 Selenium 自动下载（需要能写 .selenium-cache/）")
            print("  2) 手动下载 chromedriver，然后在 .env.local 里设：")
            print("     WEBDRIVER_CHROME_DRIVER=D:\\path\\to\\chromedriver.exe")
        return 1

    if ok:
        print("\n登录成功，cookies 已保存，可以发布笔记了。")
        return 0
    print("\n登录未完成（超时或未检测到登录状态）。")
    return 1


def _publish_notes(
    config: Config,
    logger: logging.Logger,
    notes: list[NoteRecord],
    *,
    assume_yes: bool,
    interval: bool = True,
    dry_run: bool = False,
) -> int:
    """统一发布流程：前置检查 → 人工确认 → 发布 → 回写状态库。"""
    from src.creator.publisher import ToolkitPublisher

    if not notes:
        print("\n没有待发布的笔记。先用 python cli.py gen --count 1 生成一篇。")
        return 0

    publisher = ToolkitPublisher(config, logger=logger.getChild("publish"))
    issues = publisher.preflight()
    if issues:
        print("\n发布前置检查未通过：")
        for issue in issues:
            print(f"  ✗ {issue.describe()}")
        print("\n先运行 python cli.py login 扫码登录，或检查 Chrome 路径。")
        return 2

    if dry_run:
        print(f"\n前置检查通过，共 {len(notes)} 篇可以发布（--dry-run 不实际发布）：")
        for note in notes:
            print(f"  #{note.id}《{note.title}》{note.image_count} 图 / {len(note.tags)} 话题")
        return 0

    succeeded = 0
    failed = 0
    with Store(config.output.state_db) as store:
        for index, note in enumerate(notes, 1):
            print(f"\n[{index}/{len(notes)}] #{note.id}《{note.title}》")
            print(
                f"  {note.image_count} 张配图 / {len(note.tags)} 个话题 / "
                f"正文 {len(note.body)} 字"
            )

            if config.publish.confirm_before_publish and not assume_yes:
                try:
                    answer = input("  回车开始发布，输入 n 跳过：").strip().lower()
                except EOFError:
                    answer = "n"
                if answer in {"n", "no", "q"}:
                    print("  已跳过")
                    continue

            outcome = publisher.publish(note)
            if outcome.success:
                succeeded += 1
                store.mark_published(note.id, outcome.url)
                print(f"  ✓ 发布成功{('：' + outcome.url) if outcome.url else ''}")
            else:
                failed += 1
                store.set_status(note.id, "ready", fail_reason=outcome.message)
                print(f"  ✗ 发布失败：{outcome.message}")

            if (
                interval
                and config.publish.interval_seconds > 0
                and index < len(notes)
                and (succeeded + failed) > 0
            ):
                wait = config.publish.interval_seconds
                print(f"  等待 {wait} 秒后继续……")
                time.sleep(wait)

    print(f"\n发布结束：成功 {succeeded}，失败 {failed}，跳过 {len(notes) - succeeded - failed}")
    return 0 if failed == 0 else 1


def cmd_publish(args) -> int:
    _print_header()
    config = load_config(args.config)
    logger = setup_logging(
        config.output.log_file,
        level=config.logging.level,
        max_bytes=config.logging.max_bytes,
        backup_count=config.logging.backup_count,
    )

    with Store(config.output.state_db) as store:
        if args.id is not None:
            note = store.get_note(args.id)
            if note is None:
                print(f"找不到笔记 #{args.id}")
                return 2
            if note.status == "published" and not args.force:
                print(
                    f"笔记 #{note.id} 已经发布过"
                    f"{('：' + note.note_url) if note.note_url else ''}\n"
                    f"确实要再发一次请加 --force"
                )
                return 1
            notes = [note]
        elif args.all_ready:
            notes = [n for n in reversed(store.list_notes(limit=200)) if n.status == "ready"]
        else:
            note = store.next_ready()
            if note is None:
                print("没有 ready 状态的笔记。先 python cli.py gen --count 1")
                return 0
            notes = [note]

        return _publish_notes(
            config,
            logger,
            notes,
            assume_yes=args.yes,
            interval=bool(args.all_ready),
            dry_run=args.dry_run,
        )


# --------------------------------------------------------------------------
# render-test
# --------------------------------------------------------------------------
def cmd_render_test(args) -> int:
    _print_header()
    config = load_config(args.config)
    logger = setup_logging(
        config.output.log_file,
        level=config.logging.level,
        max_bytes=config.logging.max_bytes,
        backup_count=config.logging.backup_count,
    )
    from src.creator.render import Renderer, RenderError, prepare_browser_env

    prepare_browser_env(config.root)
    out = Path(args.out) if args.out else config.output.dir / "preview" / "render_test.png"
    try:
        with Renderer(config.images, logger=logger.getChild("render")) as renderer:
            result = renderer.render(_SAMPLE_CARD, out)
    except RenderError as exc:
        print(f"渲染失败：{exc}")
        return 1

    print(f"渲染成功：{out}")
    print(f"尺寸 {result.width}x{result.height}，{result.size / 1024:.1f} KB")
    if result.clipped:
        print("注意：样例内容有溢出，已按画布裁切")
    return 0


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    handlers = {
        "doctor": cmd_doctor,
        "gen": cmd_gen,
        "login": cmd_login,
        "publish": cmd_publish,
        "status": cmd_status,
        "render-test": cmd_render_test,
    }
    try:
        return handlers[args.command](args)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已中断")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
