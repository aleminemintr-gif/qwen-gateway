"""Entry point: python3 -m gateway --config config.json (or --demo)."""
import argparse
import os
import secrets
import signal
import sys
import threading

from .app import serve
from .config import Config, ConfigError, Limits, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qwen4-standalone", description="OpenAI-compatible Qwen gateway")
    parser.add_argument("--config", help="path to config.json (default: $GATEWAY_CONFIG)")
    parser.add_argument("--demo", action="store_true", help="start with the built-in demo model and a generated admin token")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    args = parser.parse_args(argv)

    if args.demo:
        config = Config(
            host=args.host or "127.0.0.1",
            port=args.port or 8080,
            admin_token=secrets.token_hex(24),
            db_path=os.path.join(os.getcwd(), "state", "gateway.db"),
            limits=Limits(),
        )
    else:
        try:
            config = load_config(args.config)
        except ConfigError as exc:
            print("config error: %s" % exc, file=sys.stderr)
            return 2
        if args.host:
            config.host = args.host
        if args.port:
            config.port = args.port

    httpd, gateway = serve(config)
    print("admin token: %s" % config.admin_token if args.demo else "admin token: from config")
    print("create a user key:  curl -s -X POST localhost:%d/admin/users -H 'authorization: Bearer <admin>' "
          "-H 'content-type: application/json' -d '{\"name\":\"me\"}'" % config.port)

    def shutdown(*_):
        print("\nshutting down")
        # shutdown() blocks until serve_forever returns, so it cannot run on the
        # same thread that is inside serve_forever: hand it to a short-lived thread.
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        gateway.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
