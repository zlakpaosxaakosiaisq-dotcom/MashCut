from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.error
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import APP_VERSION, DEFAULT_PORT  # noqa: E402
from app.runtime import discover_runtime  # noqa: E402
from app.server import serve_forever  # noqa: E402
from app.service import create_context  # noqa: E402


def _existing_app(host: str, port: int) -> bool:
    url = f"http://{host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=1.2) as response:
            data = json.loads(response.read().decode("utf-8"))
        return data.get("app") == "mashcut"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def _setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "mashcut.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler, console], force=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="MashCut 本地原创混剪工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机 127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本地端口")
    parser.add_argument("--data-dir", default=None, help="自定义数据目录（默认 ./data）")
    parser.add_argument("--workers", type=int, default=None, help="并行任务数（默认根据 CPU 自动选择）")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--check", action="store_true", help="只检查运行环境，不启动服务")
    args = parser.parse_args()

    if args.check:
        env = discover_runtime(ROOT)
        print(f"MashCut {APP_VERSION} 环境检查")
        print(f"  FFmpeg : {env.ffmpeg_version or '未找到'}")
        print(f"  yt-dlp : {env.ytdlp_version or '未找到'}")
        print(f"  编码器 : {env.encoder_label}")
        for error in env.errors:
            print(f"  ! {error}")
        return 0 if env.can_render else 1

    reuse = args.data_dir is None and args.host in ("127.0.0.1", "localhost") and args.port == DEFAULT_PORT
    if reuse and _existing_app("127.0.0.1", DEFAULT_PORT):
        url = f"http://127.0.0.1:{DEFAULT_PORT}"
        print(f"MashCut 已在运行：{url}")
        if not args.no_open:
            webbrowser.open(url)
        return 0

    try:
        ctx = create_context(ROOT, args.data_dir, args.workers)
    except Exception as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1
    _setup_logging(ctx.paths.logs)
    logging.getLogger("mashcut").info("Starting MashCut %s", APP_VERSION)

    env = ctx.env
    print(f"MashCut {APP_VERSION}")
    print(f"  渲染：{'可用' if env.can_render else '不可用'} · {env.encoder_label}")
    print(f"  链接下载：{'可用' if env.can_download else '不可用（本地原片导入仍可使用）'}")
    print(f"  数据目录：{ctx.paths.data}")
    for error in env.errors:
        print(f"  ! {error}")

    try:
        serve_forever(ctx, args.host, args.port, open_browser=not args.no_open)
    except Exception as exc:
        logging.getLogger("mashcut").exception("Server failed")
        print(f"服务启动失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
