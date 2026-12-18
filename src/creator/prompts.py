"""提示词模板。

和原版相比：
- 标题要求写死字数上限，并明确"不要带引号/解释"，减少后处理；
- 正文要求模型自己把话题标签放在最后一行，且用 ``#话题`` 形式，便于提取；
- 配图改成"输出一个 1080x1440 画布内的 HTML 片段"，明确禁用 script /
  外链资源，因为渲染层会拦截外网请求。
"""
from __future__ import annotations

PROMPT_VERSION = "v2.1"

TITLE_PROMPT = """请为小红书创作一个关于「{theme}」的爆款标题。

要求：
1. 必须包含至少一个 emoji；
2. 长度不超过 {max_chars} 个字符（中文按字算，emoji 算 1 个）；
3. 文案风格：{style}；
4. 目标受众：{audience}；
5. 有具体信息量或情绪钩子，不要用"分享""推荐"这种空词开头。

只输出标题本身，不要引号、不要"标题："前缀、不要任何解释。"""

BODY_PROMPT = """根据下面的标题，写一篇完整的小红书笔记正文。

标题：{title}
主题：{theme}
风格：{style}
目标受众：{audience}

要求：
1. 开头第一句就要抓住人，不要"大家好"这类铺垫；
2. 分 3~5 个自然段，每段之间空一行，适合手机阅读；
3. 每段 1~3 句话，允许适度使用 emoji，但不要整段都是表情；
4. 提供具体、可执行的信息（步骤、参数、经验），不要空泛抒情；
5. 结尾一句引导互动（提问或邀请评论）；
6. 最后单独一行放 {tags_min}~{tags_max} 个话题标签，格式为 #标签1 #标签2，
   标签要和主题强相关，不要堆砌无关热词。

只输出正文，不要标题、不要解释、不要 Markdown 代码块。"""

IMAGE_HTML_PROMPT = """你是一名小红书配图设计师。请为下面这段内容设计一张竖版配图，
输出一段 HTML 片段。

要配图的文字：
{segment}

整篇笔记的主题：{theme}
配图序号：第 {index} 张 / 共 {total} 张

硬性要求：
1. 只输出 HTML 片段（以 <div 开头、</div> 结尾），不要 <html>/<head>/<body>，
   不要 Markdown 代码块，不要任何说明文字；
2. 这段 HTML 会被放进一个固定 {width}x{height} 像素的容器里，
   所以请用 width:100%;height:100% 的根 div，内部用 flex 居中排版；
3. 不要使用 <script>、<img>、外链字体、外链图片或网络资源，只能用内联 style
   和纯 CSS 装饰（色块、圆角、阴影、渐变、边框都可以）；
4. 配色要有高级感，深色/浅色各选一套；中文字体用系统字体即可；
5. 主标题字号 56~72px，副文案 28~36px，行高 1.5 左右；
6. 第 1 张是封面：要有更强的视觉冲击力，可以加一个大号序号或图标装饰；
7. 文字必须完整留在画布内，不要贴边，留出 80px 左右内边距。"""


def title_prompt(theme: str, style: str, audience: str, max_chars: int) -> str:
    return TITLE_PROMPT.format(
        theme=theme, style=style, audience=audience, max_chars=max_chars
    )


def body_prompt(
    title: str,
    theme: str,
    style: str,
    audience: str,
    tags_min: int,
    tags_max: int,
    extra: str = "",
) -> str:
    prompt = BODY_PROMPT.format(
        title=title,
        theme=theme,
        style=style,
        audience=audience,
        tags_min=tags_min,
        tags_max=tags_max,
    )
    if extra:
        prompt += f"\n\n额外要求（务必满足，优先于上面的通用要求）：\n{extra}"
    return prompt


def image_prompt(
    segment: str,
    theme: str,
    index: int,
    total: int,
    width: int,
    height: int,
) -> str:
    return IMAGE_HTML_PROMPT.format(
        segment=segment,
        theme=theme,
        index=index,
        total=total,
        width=width,
        height=height,
    )
