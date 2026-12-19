"""Command-line entry point for the DSH-Glide companion."""

import argparse
import json
import os
import signal
import threading

from .server import CompanionServer


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1"])
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--token")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-test-approval", action="store_true", default=None,
                        help="allow HTTP Guardian approval for testing")
    parser.add_argument("--no-hooks", action="store_true", help="disable global physical input hooks")
    parser.add_argument("--takeover", action="store_true",
                        help="also pause execution on physical mouse/keyboard input (default: Double-Esc / Stop only)")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    try:
        server = CompanionServer(args.host, args.port, args.token,
                                 headless=args.headless, dry_run=args.dry_run,
                                 allow_test_approval=args.allow_test_approval,
                                 enable_hooks=not args.no_hooks,
                                 takeover_enabled=args.takeover)
    except ValueError as exc:
        parser.error(str(exc))

    thread = threading.Thread(target=server.serve_forever, name="companion-http")
    interrupted = False

    def handle_signal(signum, frame):
        nonlocal interrupted
        interrupted = True
        server.overlay.close()

    with server:
        previous_handlers = {sig: signal.signal(sig, handle_signal)
                             for sig in (signal.SIGINT, signal.SIGTERM)}
        thread.start()
        try:
            print(json.dumps({"ready": True, "port": server.port,
                              "token": server.token, "pid": os.getpid()}), flush=True)
            if args.headless:
                while not interrupted and not server.shutdown_event.wait(0.2):
                    pass
            else:
                server.overlay.run()
        finally:
            try:
                server.request_shutdown()
            finally:
                thread.join()
                for sig, handler in previous_handlers.items():
                    signal.signal(sig, handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
