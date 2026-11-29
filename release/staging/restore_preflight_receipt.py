"""Read the exact owner-dispatched staging preflight receipt through authenticated GitHub job history."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import setup
import stage_restore_receipt as history
from stage_restore_receipt import CODE, common, dispatch_inputs, preflight


def collect(runner, run_id, proof, approved_pin):
    def get(path):
        return runner.run(["gh", "api", "--hostname", "github.com", "--method", "GET", path])
    return history.collect(get, run_id, proof, approved_pin)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run-id")
    mode.add_argument("--dispatch-inputs", action="store_true")
    parser.add_argument("--fingerprints", required=True, type=Path)
    parser.add_argument("--expected-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        with args.fingerprints.open("rb") as stream:
            raw = stream.read(16385)
        preflight.require(0 < len(raw) <= 16384, CODE)
        proof = common.loads_strict(raw, code=CODE)
        if args.dispatch_inputs:
            result = dispatch_inputs(proof, args.expected_sha256)
        else:
            result = collect(setup.Runner(), args.run_id, proof, args.expected_sha256)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (Exception, KeyboardInterrupt):
        print("staging restore preflight receipt unavailable or unverified", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
