"""小红书笔记自动生成工具（v2 重构版）。

模块划分：
    config         配置加载与校验
    logging_setup  结构化日志（UTF-8 文件 + 编码安全的控制台）
    text           grapheme 安全截断 / 话题标签 / 配图段落
    llm            带重试退避的 OpenAI 风格客户端
    store          SQLite 状态库（幂等、断点续跑）
    prompts        提示词模板
    render         HTML -> 图片（单例浏览器复用）
    generator      生成流程编排
"""

__version__ = "2.0.0"
