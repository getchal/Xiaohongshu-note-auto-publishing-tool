"""配置加载与校验。

设计要点：
- 用标准库 tomllib 解析 TOML（Python 3.11+），不额外引入 PyYAML；
- 所有路径基于配置文件所在目录解析，行为不随"在哪个目录运行"漂移；
- 校验失败时一次性抛出全部问题并带 section.key 定位，
  而不是让 int("abc") 这种裸异常在启动两分钟后才炸。
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_FILE = "config.toml"
ENV_CONFIG = "XHS_CONFIG"
DEFAULT_API_KEY_ENV = "DEEPSEEK_API_KEY"

_REQUIRED = object()


class ConfigError(Exception):
    """配置文件不合法；message 里已经包含全部问题定位。"""


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    model: str
    temperature: float
    timeout: float
    max_retries: int
    backoff: float
    api_key_env: str = DEFAULT_API_KEY_ENV


@dataclass(frozen=True)
class ContentConfig:
    theme: str
    style: str
    target_audience: str
    title_max_chars: int
    tags_min: int
    tags_max: int


@dataclass(frozen=True)
class ImageConfig:
    per_note: int
    width: int
    height: int
    browser_channel: str
    device_scale_factor: int


@dataclass(frozen=True)
class OutputConfig:
    dir: Path
    state_db: Path
    log_file: Path


@dataclass(frozen=True)
class LoggingConfig:
    level: str
    max_bytes: int
    backup_count: int


@dataclass(frozen=True)
class PublishConfig:
    confirm_before_publish: bool
    interval_seconds: int
    login_timeout: int


@dataclass(frozen=True)
class Config:
    root: Path
    source: Path
    llm: LLMConfig
    content: ContentConfig
    images: ImageConfig
    output: OutputConfig
    logging: LoggingConfig
    publish: PublishConfig
    warnings: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# 校验工具
# --------------------------------------------------------------------------

_KNOWN_KEYS: dict[str, set[str]] = {
    "llm": {
        "base_url", "model", "temperature", "timeout", "max_retries",
        "backoff", "api_key_env",
    },
    "content": {
        "theme", "style", "target_audience", "title_max_chars",
        "tags_min", "tags_max",
    },
    "images": {"per_note", "width", "height", "browser_channel", "device_scale_factor"},
    "output": {"dir", "state_db", "log_file"},
    "logging": {"level", "max_bytes", "backup_count"},
    "publish": {"confirm_before_publish", "interval_seconds", "login_timeout"},
}


class _Validator:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def table(self, raw: dict[str, Any], name: str) -> dict[str, Any]:
        value = raw.get(name)
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.errors.append(f"[{name}] 必须是一个表（table），当前是 {type(value).__name__}")
            return {}
        unknown = set(value) - _KNOWN_KEYS.get(name, set())
        for key in sorted(unknown):
            self.warnings.append(f"[{name}] 里有未知配置项 {key}，已忽略（拼写错误？）")
        return value

    def get(
        self,
        table: dict[str, Any],
        section: str,
        key: str,
        default: Any,
        kind: str,
        *,
        minimum: float | None = None,
        maximum: float | None = None,
        choices: tuple[str, ...] | None = None,
    ) -> Any:
        path = f"{section}.{key}"
        if key not in table:
            return default

        value = table[key]
        try:
            if kind == "str":
                if not isinstance(value, str) or not value.strip():
                    raise TypeError("需要非空字符串")
                value = value.strip()
            elif kind == "int":
                if isinstance(value, bool) or not isinstance(value, int):
                    raise TypeError("需要整数")
            elif kind == "float":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise TypeError("需要数字")
                value = float(value)
            elif kind == "bool":
                if not isinstance(value, bool):
                    raise TypeError("需要 true / false")
        except TypeError as exc:
            self.errors.append(f"{path} {exc}，当前值 {value!r}")
            return default

        if minimum is not None and value < minimum:
            self.errors.append(f"{path} 不能小于 {minimum}，当前值 {value!r}")
            return default
        if maximum is not None and value > maximum:
            self.errors.append(f"{path} 不能大于 {maximum}，当前值 {value!r}")
            return default
        if choices is not None and value not in choices:
            allowed = " / ".join(choices)
            self.errors.append(f"{path} 只能是 {allowed} 之一，当前值 {value!r}")
            return default
        return value


def _resolve(base: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def _project_root() -> Path:
    """从当前文件向上找项目根目录。

    不能写死 ``parents[N]``：包一层目录结构变化就失效。
    用 ``config.example.toml`` 当路标 —— 它随仓库一起分发，
    即使用户还没建 config.toml 也能定位到正确的根目录。
    """
    here = Path(__file__).resolve().parent
    for candidate in (here, *here.parents):
        if (candidate / DEFAULT_CONFIG_FILE).is_file() or (
            candidate / "config.example.toml"
        ).is_file():
            return candidate
    return Path(__file__).resolve().parents[2]


def find_config_path(explicit: str | os.PathLike[str] | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get(ENV_CONFIG)
    if env:
        return Path(env).expanduser().resolve()
    return _project_root() / DEFAULT_CONFIG_FILE


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """读取并校验配置；出错抛 ConfigError（含全部问题）。"""
    source = find_config_path(path)
    if not source.is_file():
        raise ConfigError(
            f"找不到配置文件：{source}\n"
            f"请先复制 config.example.toml 为 config.toml，或确认 --config 指向正确。"
        )

    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"配置文件格式错误 {source}：{exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"配置文件不是 UTF-8 编码：{source}（{exc}）") from exc

    root = source.parent
    v = _Validator()

    llm_t = v.table(raw, "llm")
    llm = LLMConfig(
        base_url=v.get(llm_t, "llm", "base_url", "https://api.deepseek.com/v1", "str"),
        model=v.get(llm_t, "llm", "model", "deepseek-chat", "str"),
        temperature=v.get(llm_t, "llm", "temperature", 0.7, "float", minimum=0.0, maximum=2.0),
        timeout=v.get(llm_t, "llm", "timeout", 90.0, "float", minimum=1.0, maximum=600.0),
        max_retries=v.get(llm_t, "llm", "max_retries", 4, "int", minimum=1, maximum=10),
        backoff=v.get(llm_t, "llm", "backoff", 2.0, "float", minimum=0.0, maximum=60.0),
        api_key_env=v.get(llm_t, "llm", "api_key_env", DEFAULT_API_KEY_ENV, "str"),
    )

    content_t = v.table(raw, "content")
    content = ContentConfig(
        theme=v.get(content_t, "content", "theme", "人文摄影", "str"),
        style=v.get(content_t, "content", "style", "专业", "str"),
        target_audience=v.get(content_t, "content", "target_audience", "20-30岁男性", "str"),
        title_max_chars=v.get(content_t, "content", "title_max_chars", 19, "int", minimum=5, maximum=20),
        tags_min=v.get(content_t, "content", "tags_min", 3, "int", minimum=1, maximum=10),
        tags_max=v.get(content_t, "content", "tags_max", 5, "int", minimum=1, maximum=10),
    )

    images_t = v.table(raw, "images")
    images = ImageConfig(
        per_note=v.get(images_t, "images", "per_note", 3, "int", minimum=1, maximum=18),
        width=v.get(images_t, "images", "width", 1080, "int", minimum=320, maximum=4096),
        height=v.get(images_t, "images", "height", 1440, "int", minimum=320, maximum=4096),
        browser_channel=v.get(
            images_t, "images", "browser_channel", "auto", "str",
            choices=("auto", "chrome", "msedge", "chromium"),
        ),
        device_scale_factor=v.get(
            images_t, "images", "device_scale_factor", 1, "int", minimum=1, maximum=3,
        ),
    )

    output_t = v.table(raw, "output")
    output = OutputConfig(
        dir=_resolve(root, v.get(output_t, "output", "dir", "output", "str")),
        state_db=_resolve(root, v.get(output_t, "output", "state_db", "output/state.db", "str")),
        log_file=_resolve(root, v.get(output_t, "output", "log_file", "output/logs/app.log", "str")),
    )

    logging_t = v.table(raw, "logging")
    logging_cfg = LoggingConfig(
        level=v.get(
            logging_t, "logging", "level", "INFO", "str",
            choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        ),
        max_bytes=v.get(logging_t, "logging", "max_bytes", 5 * 1024 * 1024, "int", minimum=0),
        backup_count=v.get(logging_t, "logging", "backup_count", 3, "int", minimum=0, maximum=50),
    )

    publish_t = v.table(raw, "publish")
    publish = PublishConfig(
        confirm_before_publish=v.get(
            publish_t, "publish", "confirm_before_publish", True, "bool"
        ),
        interval_seconds=v.get(
            publish_t, "publish", "interval_seconds", 45, "int", minimum=0, maximum=3600
        ),
        login_timeout=v.get(
            publish_t, "publish", "login_timeout", 300, "int", minimum=30, maximum=1800
        ),
    )

    if content.tags_min > content.tags_max:
        v.errors.append(
            f"content.tags_min（{content.tags_min}）不能大于 content.tags_max（{content.tags_max}）"
        )

    if v.errors:
        detail = "\n".join(f"  - {item}" for item in v.errors)
        raise ConfigError(f"配置校验未通过（{source}）：\n{detail}")

    return Config(
        root=root,
        source=source,
        llm=llm,
        content=content,
        images=images,
        output=output,
        logging=logging_cfg,
        publish=publish,
        warnings=tuple(v.warnings),
    )


# --------------------------------------------------------------------------
# 密钥解析
# --------------------------------------------------------------------------

def _parse_dotenv(path: Path) -> dict[str, str]:
    """极简 .env 解析，python-dotenv 缺失时的兜底。"""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_env(root: Path) -> None:
    """读取项目根目录的 .env 与 .env.local。

    按 dotenv 惯例：``.env.local`` 覆盖 ``.env``（适合放本机密钥、
    或在不方便改 .env 的时候做覆盖）；两者都不覆盖已存在的环境变量优先级之外的部分。
    """
    for filename, override in ((".env", False), (".env.local", True)):
        env_path = root / filename
        if not env_path.is_file():
            continue
        try:
            from dotenv import load_dotenv

            load_dotenv(env_path, override=override)
        except Exception:  # python-dotenv 不可用时的兜底
            for key, value in _parse_dotenv(env_path).items():
                if override or key not in os.environ:
                    os.environ[key] = value


def key_origin(config: Config) -> str:
    """说明密钥是从哪个文件读到的，避免"改了文件却没生效"的困惑。"""
    name = config.llm.api_key_env
    for filename in (".env.local", ".env"):
        path = config.root / filename
        if path.is_file():
            try:
                if name in _parse_dotenv(path):
                    return filename
            except OSError:
                continue
    return "进程环境变量"


def resolve_api_key(config: Config) -> str:
    """按 环境变量 -> .env.local -> .env 的顺序找密钥。"""
    load_env(config.root)
    key = os.environ.get(config.llm.api_key_env, "").strip()
    if not key:
        raise ConfigError(
            f"没有找到 API Key：环境变量 {config.llm.api_key_env} 为空，"
            f"且 {config.root / '.env'} 里也没有。\n"
            f"请在 .env 中写入：{config.llm.api_key_env}=sk-xxxx"
        )
    return key
