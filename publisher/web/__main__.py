import argparse
import webbrowser

import uvicorn

from publisher.config import load_config, resolve_web_bind, web_browse_url
from publisher.web.app import create_app, ensure_stdio_redirect


def main():
    parser = argparse.ArgumentParser(description="视频发布 Web 工作台")
    parser.add_argument("--config", default=None)
    parser.add_argument("--host", default=None, help="监听地址，默认取 config.yaml 的 web.host（缺省 0.0.0.0）")
    parser.add_argument("--port", type=int, default=None, help="监听端口，默认取 config.yaml 的 web.port（缺省 8766）")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args()
    cfg = load_config(args.config)
    ensure_stdio_redirect(cfg)
    host, port = resolve_web_bind(cfg, args.host, args.port)
    url = web_browse_url(host, port)
    app = create_app(args.config)
    if args.open:
        webbrowser.open(url)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
