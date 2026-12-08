"""Command-line entrypoint for relay_contact_query."""

import argparse
import json
from pathlib import Path
import sys

from .relay_workflow import RelayWorkbench, StaleVersionError, default_project_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="relay_contact_query.cli",
        description="Industrial relay silver-alloy contact query rewrite and arc-suppression dictionary CLI.",
    )
    parser.add_argument("--db-path", default=None, help="Optional SQLite WAL database path (default in-memory)")
    parser.add_argument("--config-dir", default=None, help="Optional config directory override")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run standard end-to-end relay contact rewrite and eval demo")
    sub.add_parser("degraded", help="Run dirty-input, extreme-logit, overlap, stale-lock, and OOD demo")

    rw = sub.add_parser("rewrite", help="Normalize, rewrite, guard, and calibrate a single query")
    rw.add_argument("--query", required=True, help="Raw industrial relay query string")
    rw.add_argument("--load", default=None, help="Optional utilization category hint (e.g., DC-13, AC-3)")
    rw.add_argument("--logits", default=None, help="Optional comma-separated logits matching candidates")
    rw.add_argument("--time-utc", default=None, help="Optional evaluation UTC timestamp")

    ro = sub.add_parser("rollout", help="Inspect, publish, or rollback arc-suppression dictionary editions")
    ro_sub = ro.add_subparsers(dest="rollout_action", required=True)
    ro_sub.add_parser("state", help="Show active dictionary rollout state and editions")

    ro_pub = ro_sub.add_parser("publish", help="Publish a new dictionary edition JSON file")
    ro_pub.add_argument("--file", required=True, help="Path to edition JSON payload")
    ro_pub.add_argument("--expected-version", type=int, required=True, help="Optimistic lock expected version")
    ro_pub.add_argument("--label", default="", help="Edition label override")
    ro_pub.add_argument("--actor", default="cli-operator", help="Operator identifier")

    ro_rb = ro_sub.add_parser("rollback", help="Rollback to a previous edition version")
    ro_rb.add_argument("--target-version", type=int, required=True, help="Historical version to restore")
    ro_rb.add_argument("--expected-version", type=int, required=True, help="Optimistic lock expected version")
    ro_rb.add_argument("--actor", default="cli-operator", help="Operator identifier")

    ev = sub.add_parser("eval", help="Run offline ranking evaluation on a JSON case file")
    ev.add_argument(
        "--cases",
        default=str(default_project_root() / "sample_data" / "relay_eval_cases.json"),
        help="Path to offline evaluation cases JSON",
    )
    ev.add_argument("--k", type=int, default=None, help="Cutoff rank k (default from JSON or 3)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    wb = RelayWorkbench(db_path=args.db_path, config_dir=args.config_dir)
    try:
        if args.command == "demo":
            out = wb.run_demo()
        elif args.command == "degraded":
            out = wb.run_degraded_demo()
        elif args.command == "rewrite":
            logits = (
                [float(part.strip()) for part in args.logits.split(",") if part.strip()]
                if args.logits
                else None
            )
            out = wb.rewrite_and_guard(
                raw_query=args.query,
                load_hint=args.load,
                logits=logits,
                eval_time_utc=args.time_utc,
            )
        elif args.command == "rollout":
            if args.rollout_action == "state":
                out = {
                    "state": wb.rollout.get_state().to_dict(),
                    "editions": [e.to_summary_dict() for e in wb.rollout.list_editions()],
                }
            elif args.rollout_action == "publish":
                payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
                out = wb.publish_dictionary(
                    payload=payload,
                    expected_version=args.expected_version,
                    edition_label=args.label,
                    actor=args.actor,
                ).to_dict()
            else:
                out = wb.rollback_dictionary(
                    target_version=args.target_version,
                    expected_version=args.expected_version,
                    actor=args.actor,
                ).to_dict()
        elif args.command == "eval":
            data = json.loads(Path(args.cases).read_text(encoding="utf-8"))
            cases = data["cases"] if isinstance(data, dict) else data
            k_val = args.k if args.k is not None else int(data.get("k", 3) if isinstance(data, dict) else 3)
            out = wb.run_eval(cases=cases, k=k_val).to_dict()
        else:
            parser.error(f"unknown command: {args.command}")
            return 2
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except StaleVersionError as exc:
        print(
            json.dumps(
                {
                    "error": str(exc),
                    "code": "STALE_VERSION_CONFLICT",
                    "expected_version": exc.expected_version,
                    "active_version": exc.active_version,
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        print(json.dumps({"error": str(exc), "code": "CLI_ERROR"}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        wb.close()


if __name__ == "__main__":
    sys.exit(main())
