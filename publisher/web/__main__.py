import argparse
import webbrowser

import uvicorn

from publisher import PROJECT_ROOT
from publisher.web.app import create_app


def main():
    parser = argparse.ArgumentParser(description="视频发布 Web 工作台")
    parser.add_argument("--config", default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args()
    app = create_app(args.config)
    if args.open:
        webbrowser.open(f"http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
