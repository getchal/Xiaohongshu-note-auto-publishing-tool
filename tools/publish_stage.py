"""把发布流程跑到「填完内容、停在发布按钮前」，但**不提交**。

用途：验证刚才修的三处（切换图文模式 / 逐张上传图片 / 标题可编辑）是否生效，
并把填好内容的页面截图下来供人工核对。

它不会点「发布」，对账号没有任何影响。

用法：
    python tools/publish_stage.py          # 默认用最早一篇 ready 笔记
    python tools/publish_stage.py --id 1
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.config import XHSConfig  # noqa: E402
from src.core.runtime_env import prepare_runtime_env  # noqa: E402
from src.creator.config import load_config  # noqa: E402
from src.creator.publisher import ToolkitPublisher  # noqa: E402
from src.creator.store import Store  # noqa: E402
from src.xiaohongshu.client import XHSClient  # noqa: E402

PUBLISH_URL = "https://creator.xiaohongshu.com/publish/publish?from=menu"


async def stage(note_id: int | None) -> int:
    creator_config = load_config()
    prepare_runtime_env(ROOT)

    with Store(creator_config.output.state_db) as store:
        note = store.get_note(note_id) if note_id else store.next_ready()
        if note is None:
            print("没有找到可用的笔记（需要 ready 状态）")
            return 2

    publisher = ToolkitPublisher(creator_config)
    xhs_note = publisher.build_note(note)
    print(f"笔记 #{note.id}《{xhs_note.title}》")
    print(f"  {len(xhs_note.images or [])} 张图 / {len(xhs_note.topics or [])} 个话题")
    for image in xhs_note.images or []:
        print(f"    - {image}")

    client = XHSClient(XHSConfig())
    driver = None
    try:
        print("\n[1/5] 启动浏览器并打开创作者中心……")
        driver = client.browser_manager.create_driver()
        client.browser_manager.navigate_to_creator_center()

        print("[2/5] 加载 cookies ……")
        cookies = client.cookie_manager.load_cookies()
        client.browser_manager.load_cookies(cookies)

        print("[3/5] 打开发布页并切换到图文模式 ……")
        driver.get(PUBLISH_URL)
        await asyncio.sleep(5)
        await client._switch_publish_mode(xhs_note)

        print("[4/5] 上传图片（逐张）……")
        await client._handle_file_upload(xhs_note)

        print("[5/5] 填写标题 / 正文 / 话题 ……")
        await client._fill_note_content(xhs_note)

        out = creator_config.output.dir / "preview" / "publish_stage.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        driver.save_screenshot(str(out))
        print(f"\n✅ 已停在发布按钮前（未提交），截图：{out}")
        print(f"   当前页面：{driver.current_url}")
        return 0
    except Exception as exc:
        print(f"\n✗ 流程在中途失败：{type(exc).__name__}: {exc}")
        try:
            if driver is not None:
                bad = creator_config.output.dir / "preview" / "publish_stage_error.png"
                bad.parent.mkdir(parents=True, exist_ok=True)
                driver.save_screenshot(str(bad))
                print(f"   失败截图：{bad}")
        except Exception:
            pass
        return 1
    finally:
        try:
            client.browser_manager.close_driver()
            print("浏览器已关闭")
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="跑到发布按钮前但不提交")
    parser.add_argument("--id", type=int, help="指定笔记 ID")
    args = parser.parse_args()
    return asyncio.run(stage(args.id))


if __name__ == "__main__":
    raise SystemExit(main())
