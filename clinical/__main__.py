import argparse
import json
import os

from .pipeline import PipelineError, run


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("run")
    ingest.add_argument("--data", required=True)
    ingest.add_argument("--out", required=True)
    ingest.add_argument("--salt", default=os.getenv("CLINICAL_SALT"))
    ingest.add_argument("--shift-dates", action="store_true")
    serve = commands.add_parser("serve")
    source = serve.add_mutually_exclusive_group(required=True)
    source.add_argument("--db")
    source.add_argument("--out")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(args.db or os.path.join(args.out, "clinical.duckdb")), host=args.host, port=args.port, access_log=False)
    else:
        if not args.salt or not args.salt.strip():
            parser.error("Provide CLINICAL_SALT or --salt")
        try:
            print(json.dumps(run(args.data, args.out, args.salt, args.shift_dates)))
        except PipelineError as error:
            parser.exit(1, f"{error}\n")
        except ImportError:
            parser.exit(1, "Check installed dependencies and cross-check and report modules.\n")
        except PermissionError:
            parser.exit(1, "Check input and output permissions.\n")
        except ArithmeticError:
            parser.exit(1, "Research cross-check failed. No output published.\n")
        except Exception:
            parser.exit(1, "Pipeline failed. Check input files and use an empty output directory.\n")


if __name__ == "__main__":
    main()
