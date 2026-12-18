"""端到端自检：不需要大模型 API Key。

用一个桩客户端喂固定的标题/正文/HTML，把除模型以外的整条链路跑通：
    配置 -> 状态库 -> 生成编排 -> 浏览器渲染 3 张 1080x1440 配图 -> 导出 txt

用途：
- 换机器 / 换环境后先确认"链路是通的"，再去花真金白银调模型；
- 排查时能快速区分"是模型的问题"还是"渲染/落库的问题"。

用法（需要真实浏览器）：
    python tools/e2e_stub.py
"""
from __future__ import annotations

import dataclasses
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.creator.config import OutputConfig, load_config  # noqa: E402
from src.creator.generator import Generator  # noqa: E402
from src.creator.logging_setup import setup_logging  # noqa: E402
from src.creator.render import png_size, prepare_browser_env  # noqa: E402
from src.creator.store import Store  # noqa: E402

BODY = """深夜十一点，街角那家面馆才刚支起摊子。

老板只做三样：牛肉面、抄手、凉拌黄瓜。菜单写在纸板上，字被油烟熏黄了。

牛肉面是我每次的必点。汤头熬足六小时，表面浮一层琥珀色的油花，喝起来先是咸香，回口带一点甜。

抄手要现包现下，皮薄到能看见里面的粉红。蘸水是红油加蒜泥，辣得干净不糊嘴。

人均二十块，吃到扶墙。地址在老城客运站后面的巷子里，别开车，没地方停。
#深夜食堂 #面馆探店 #本地美食"""

CARD = """
<div style="width:100%;height:100%;display:flex;flex-direction:column;justify-content:center;
            align-items:center;gap:40px;background:#141414;color:#f2f2f2;padding:110px 96px;">
  <div style="font-size:26px;letter-spacing:.3em;opacity:.6;">第 {index} 张</div>
  <div style="font-size:66px;font-weight:800;line-height:1.3;text-align:center;">深夜食堂<br>10 块钱吃饱</div>
  <div style="font-size:32px;line-height:1.7;opacity:.82;text-align:center;">{segment}</div>
</div>
"""


def segment_from_prompt(prompt: str) -> str:
    """从配图提示词里取出"要配图的文字"那一段。"""
    marker = "要配图的文字："
    tail = prompt.split(marker, 1)[1] if marker in prompt else prompt
    return tail.split("整篇笔记的主题", 1)[0].strip()


class StubClient:
    """假客户端：按提示词类型返回固定内容，并记录调用次数。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def chat(self, prompt: str, **kwargs) -> str:
        self.calls.append(prompt)
        if "爆款标题" in prompt:
            return '```\n"深夜食堂：10 块钱吃到扶墙"\n```'
        if "小红书笔记正文" in prompt:
            return BODY
        image_index = sum(1 for p in self.calls if "小红书配图设计师" in p)
        return CARD.format(
            index=image_index, segment=segment_from_prompt(prompt)[:60]
        )

    def close(self) -> None:  # 兼容 with 用法
        pass

    def __enter__(self) -> "StubClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def main() -> int:
    failures: list[str] = []

    def check(condition: bool, label: str, detail: str = "") -> None:
        if condition:
            print(f"  [ OK ] {label}" + (f"：{detail}" if detail else ""))
        else:
            failures.append(label)
            print(f"  [FAIL] {label}" + (f"：{detail}" if detail else ""))

    config = load_config()
    prepare_browser_env(config.root)
    work = config.output.dir / "_e2e"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    config = dataclasses.replace(
        config,
        output=OutputConfig(
            dir=work,
            state_db=work / "state.db",
            log_file=work / "logs" / "app.log",
        ),
    )
    logger = setup_logging(config.output.log_file, level="INFO", console=False)
    print("端到端自检（桩客户端，不调用任何 API）\n")

    client = StubClient()
    with Store(config.output.state_db) as store:
        generator = Generator(config, client, store, logger=logger)

        # ---- 第一次：正常生成 ----
        summary = generator.run(1)
        check(summary.completed == 1, "生成 1 篇并获得配图", summary.describe())
        check(len(client.calls) == 1 + 1 + 3, "接口调用次数 = 1 标题 + 1 正文 + 3 配图",
              f"实际 {len(client.calls)}")

        note = store.get_note(summary.note_ids[0])
        check(note is not None and note.status == "ready", "笔记状态为 ready",
              note.status if note else "读不到笔记")
        check(note is not None and len(note.image_paths) == 3, "配图数量为 3",
              f"实际 {len(note.image_paths) if note else 0}")
        check(note is not None and "深夜食堂" in note.tags, "话题标签已提取",
              " ".join(note.tags) if note else "")

        for index, rel in enumerate(note.image_paths if note else []):
            path = ROOT / rel
            check(path.is_file(), f"配图 {index} 已落盘", str(path))
            if path.is_file():
                width, height = png_size(path)
                check((width, height) == (1080, 1440), f"配图 {index} 尺寸为 1080x1440",
                      f"{width}x{height}")

        notes_txt = config.output.dir / "notes" / f"note_{summary.note_ids[0]}.txt"
        check(notes_txt.is_file(), "笔记文本已导出", str(notes_txt))
        if notes_txt.is_file():
            content = notes_txt.read_text(encoding="utf-8")
            check("标题:" in content and "文案:" in content and "配图:" in content,
                  "导出的 txt 字段完整")

        # ---- 第二次：断点续跑 ----
        print("\n  模拟中断后重跑……")
        draft_id = store.create_note(
            title="中断的笔记",
            body=BODY,
            tags=["深夜食堂"],
            theme="美食推荐",
            style="专业",
            audience="20-30岁男性",
        )
        calls_before = len(client.calls)
        summary2 = generator.run(1)
        check(summary2.resumed == 1, "第二篇被识别为断点续跑", summary2.describe())
        check(summary2.note_ids == [draft_id], "续跑的是同一篇笔记",
              f"{summary2.note_ids} vs {draft_id}")
        check(len(client.calls) - calls_before == 3, "续跑只补渲染 3 张配图，不重新生成文案",
              f"实际 {len(client.calls) - calls_before} 次调用")
        resumed_note = store.get_note(draft_id)
        check(resumed_note is not None and resumed_note.status == "ready",
              "续跑后状态为 ready", resumed_note.status if resumed_note else "")
        check(not store.find_incomplete(), "没有遗留未完成的笔记")

    print()
    if failures:
        print(f"自检未通过，{len(failures)} 项失败：{', '.join(failures)}")
        return 1
    print("端到端自检全部通过。产物在：", config.output.dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
