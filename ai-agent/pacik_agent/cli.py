"""Command line: python -m pacik_agent.cli <command>

  import-csv FILE [--no-value]     import an authorised CSV export
  import-submissions [--no-value]  import PACIK.LV valuation leads from Firestore
  top [--limit N]                  print the highest-priority leads
  rescore [--value]                recompute all scores
"""
import argparse
import json
import sys

from .service import AgentService
from .sources import CsvExportSource, PacikSubmissionsSource
from .storage_sync import open_store, persist
from .valuation import PacikValuationClient


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pacik_agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("import-csv")
    p.add_argument("file")
    p.add_argument("--no-value", action="store_true")
    p = sub.add_parser("import-submissions")
    p.add_argument("--no-value", action="store_true")
    p = sub.add_parser("top")
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("rescore")
    p.add_argument("--value", action="store_true")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    store = open_store()
    svc = AgentService(store, PacikValuationClient())
    if args.cmd == "import-csv":
        with open(args.file, encoding="utf-8-sig") as fh:
            result = svc.run_import(CsvExportSource(fh.read()), value=not args.no_value)
    elif args.cmd == "import-submissions":
        result = svc.run_import(PacikSubmissionsSource(), value=not args.no_value)
    elif args.cmd == "rescore":
        result = {"rescored": svc.rescore(value=args.value)}
    else:
        result = [{k: c[k] for k in ("id", "score", "priority", "address", "price", "next_action")}
                  for c in svc.leads(limit=args.limit)]
    persist(store)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
