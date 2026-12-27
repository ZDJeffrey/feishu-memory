"""Local storage utilities: config loading, cache root resolution, locking, and atomic writes."""

import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None


def get_config_path(config_path=None):
    """Resolve the local feishu-memory config.json path."""
    if config_path is not None:
        return Path(config_path).expanduser()
    env_path = os.environ.get("FEISHU_MEMORY_CONFIG", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / ".config/feishu-memory/config.json"


def load_config(config_path=None):
    """Load and parse local feishu-memory config.json."""
    path = get_config_path(config_path)
    if not path.is_file():
        sys.exit(f"缺少配置文件：{path}（请按 references/setup.md 完成初始化，或通过 FEISHU_MEMORY_CONFIG 指定路径）。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        sys.exit(f"配置文件读取失败 ({path})：{exc}")
    if not isinstance(data, dict):
        sys.exit(f"配置文件格式无效 ({path})：顶层必须是 JSON 对象。")
    return data


def default_cache_root(space_id, root=None):
    """Resolve the local cache root directory for a Wiki space."""
    if root is not None:
        return Path(root).expanduser()
    env_root = os.environ.get("FEISHU_MEMORY_MIRROR", "").strip()
    if env_root:
        return Path(env_root).expanduser()
    return Path.home() / ".cache/feishu-memory" / str(space_id)


@contextmanager
def nonblocking_lock(lock_path, max_wait=5.0):
    """Acquire an exclusive non-blocking flock with bounded polling."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        locked = fcntl is None
        if fcntl is not None:
            deadline = time.monotonic() + max_wait
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(0.05, remaining))
        try:
            yield locked
        finally:
            if locked and fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def atomic_write_text(path, content):
    """Atomically write UTF-8 text to path via a sibling temp file and os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.tmp"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)
