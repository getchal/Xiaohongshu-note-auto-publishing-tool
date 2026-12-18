"""文本处理：grapheme 安全截断、话题标签、配图段落切分。

对应原版的三个缺陷：
1. ``title[:19]`` 按码点切，会把 emoji 的 ZWJ 组合（👨‍👩‍👧）或肤色修饰符切断；
2. 话题标签只是正文里的普通文字，没有提取出来，发布时只能当纯文本敲进去，
   小红书不会把它变成可点击的话题（损失主要流量入口）；
3. 配图描述用 ``random.randint`` 随机切片，可能从半句话中间开始 ——
   改成按句子边界切，且相邻配图不重复。
"""
from __future__ import annotations

import re
import unicodedata

# --------------------------------------------------------------------------
# grapheme（用户可见字符）切分
# --------------------------------------------------------------------------

_UNIT_CATEGORIES = {"Mn", "Mc", "Me"}
_ZWJ = "\u200d"

#: 允许在截断时作为收尾边界的标点
PUNCTUATION = "，。！？；、,.!?;…—"


def graphemes(text: str) -> list[str]:
    """把字符串切成"用户可见字符"列表。

    纯标准库近似实现，覆盖中文/emoji 场景里真正会出问题的几类：
    组合音标、变体选择符、ZWJ 组合 emoji、肤色修饰符、国别旗帜、tag 序列。
    """
    clusters: list[str] = []
    i, n = 0, len(text)
    while i < n:
        start = i
        ch = text[i]
        i += 1

        # 国别旗帜：两个 regional indicator 才算一个字符
        if 0x1F1E6 <= ord(ch) <= 0x1F1FF and i < n and 0x1F1E6 <= ord(text[i]) <= 0x1F1FF:
            i += 1

        while i < n:
            c = text[i]
            cp = ord(c)
            if c == _ZWJ:  # ZWJ 把前后两段粘成一个字符
                i += 1
                if i < n:
                    i += 1
                continue
            if (
                unicodedata.category(c) in _UNIT_CATEGORIES
                or 0xFE00 <= cp <= 0xFE0F  # variation selector
                or 0x1F3FB <= cp <= 0x1F3FF  # 肤色修饰符
                or 0xE0020 <= cp <= 0xE007F  # tag 序列
            ):
                i += 1
                continue
            break
        clusters.append(text[start:i])
    return clusters


def count_graphemes(text: str) -> int:
    return len(graphemes(text))


def truncate_graphemes(
    text: str,
    limit: int,
    *,
    ellipsis: str = "",
    prefer_punctuation: bool = True,
) -> str:
    """按用户可见字符数截断，不会切碎 emoji 组合。"""
    if limit <= 0:
        return ""
    clusters = graphemes(text)
    if len(clusters) <= limit:
        return text

    budget = limit - len(graphemes(ellipsis))
    if budget <= 0:
        return ellipsis

    out = "".join(clusters[:budget])
    if prefer_punctuation:
        cut = max((out.rfind(ch) for ch in PUNCTUATION), default=-1)
        # 只在后半段找到标点时才用它收尾，否则宁可不切
        if cut != -1 and cut >= len(out) * 0.5:
            out = out[: cut + 1]
    return out.rstrip() + ellipsis


# --------------------------------------------------------------------------
# 标题清洗
# --------------------------------------------------------------------------

_FENCE = re.compile(r"^\s*```[\w]*\s*|\s*```\s*$", re.MULTILINE)
_QUOTES = "\"'“”‘’「」『』"


def clean_title(text: str) -> str:
    """去掉模型爱加的代码块、包裹引号、序号前缀和多余空行。"""
    text = _FENCE.sub("", text or "").strip()
    text = text.strip(_QUOTES).strip()
    # 只取第一行：模型有时会附带"标题：xxx"之外的说明
    first = text.splitlines()[0].strip() if text else ""
    first = re.sub(r"^(标题|标题[:：]|Title)\s*[:：]\s*", "", first, flags=re.IGNORECASE)
    return first.strip(_QUOTES).strip()


def normalize_for_dedupe(text: str) -> str:
    """用于判重的归一化：去掉 emoji、标点、空白与大小写差异。"""
    kept = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat.startswith("S") or cat.startswith("P") or cat.startswith("Z"):
            continue
        kept.append(ch)
    return "".join(kept).lower()


# --------------------------------------------------------------------------
# 话题标签
# --------------------------------------------------------------------------

# 三种写法都要吃：#话题[话题]#、#话题#、#话题
_HASHTAG = re.compile(r"#([^#\s\[\]()（）]{1,30})(?:\[话题\])?#?")


def extract_hashtags(text: str) -> list[str]:
    """提取正文里的话题标签，去重并保持出现顺序。"""
    seen: set[str] = set()
    tags: list[str] = []
    for raw in _HASHTAG.findall(text or ""):
        tag = raw.strip().strip("#").strip()
        tag = tag.strip("，。！？；、,.!?;:：")
        if not tag or tag in seen:
            continue
        seen.add(tag)
        tags.append(tag)
    return tags


def strip_hashtags(text: str) -> str:
    """去掉话题标签，避免配图文案里出现一堆 #。"""
    cleaned = _HASHTAG.sub("", text or "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def format_hashtags(tags: list[str]) -> str:
    return " ".join(f"#{tag}" for tag in tags)


# --------------------------------------------------------------------------
# 句子与配图段落
# --------------------------------------------------------------------------

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;…])\s*")


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENTENCE_SPLIT.split(text or "")]
    return [p for p in parts if p]


def pick_image_segments(
    text: str,
    count: int,
    *,
    min_chars: int = 20,
    max_chars: int = 160,
) -> list[str]:
    """从正文里挑 ``count`` 段适合做配图的文字。

    规则（全部确定性，不用 random，方便复现）：
    - 先去掉话题标签和空行；
    - 按句子聚合成不超过 ``max_chars`` 的块，不会从半句话中间切开；
    - 块数足够时按均匀间隔取，保证几张图分别对应文章不同位置。
    """
    if count <= 0:
        return []

    body = strip_hashtags(text)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", body) if p.strip()]
    if not paragraphs:
        return []

    # 以自然段为单位切块（配图应该对应"某一段的意思"），
    # 只有超过 max_chars 的段落才继续按句子拆。
    chunks: list[str] = []
    for para in paragraphs:
        if len(para) <= max_chars:
            chunks.append(para)
            continue
        current = ""
        for sentence in split_sentences(para):
            if not current:
                current = sentence
            elif len(current) + len(sentence) <= max_chars:
                current += sentence
            else:
                chunks.append(current)
                current = sentence
        if current:
            chunks.append(current)

    # 把过短的块和前一块合并，避免出现"只有半句话"的配图
    if min_chars > 0:
        merged: list[str] = []
        for chunk in chunks:
            if merged and len(chunk) < min_chars:
                merged[-1] = merged[-1] + chunk
            else:
                merged.append(chunk)
        chunks = merged

    if not chunks:
        return []
    if len(chunks) <= count:
        return chunks

    # 均匀取样，保证覆盖开头、中段、结尾
    step = (len(chunks) - 1) / (count - 1) if count > 1 else 0
    indices = [round(i * step) for i in range(count)]
    picked: list[str] = []
    for index in indices:
        segment = chunks[index]
        if segment not in picked:
            picked.append(segment)
    # 去重后可能不足，用后面的块补齐
    for chunk in chunks:
        if len(picked) >= count:
            break
        if chunk not in picked:
            picked.append(chunk)
    return picked[:count]
