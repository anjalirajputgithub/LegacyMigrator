"""Replay real original observations and compare two fixed candidates through a local API."""

import argparse
import json
from urllib.request import Request, urlopen

EXAMPLES = {
    "python": (
        "def divide(a, b):\n    return a / b\n",
        "def divide(a, b):\n    return a / b\n",
        "def divide(a, b):\n    return a // b if isinstance(a, int) and isinstance(b, int) else a / b\n",
    ),
    "javascript": (
        "function coerces(value) { var one = 1; return value == one; }",
        "function coerces(value) { return value === 1; }",
        "const coerces = (value) => Number(value) === 1;",
    ),
}


def post(base, path, body):
    request = Request(base + path, data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=130) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("language", choices=EXAMPLES)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    original, incorrect, corrected = EXAMPLES[args.language]
    base = args.base_url.rstrip("/")
    dataset = post(base, "/characterize", {
        "language": args.language, "code": original, "max_total_cases": 3, "max_cases_per_function": 3,
    })
    if dataset["status"] != "completed" or not dataset["dataset_id"]:
        print(json.dumps({"status": dataset["status"], "issues": dataset["issues"], "cases": dataset["cases"]}, indent=2))
        return 1
    shared = {"language": args.language, "source_sha256": dataset["source_sha256"],
              "characterization_id": dataset["dataset_id"], "max_sandbox_s": 120}
    wrong = post(base, "/verify/differential", {**shared, "migrated_code": incorrect})
    fixed = post(base, "/verify/differential", {**shared, "migrated_code": corrected})
    print(json.dumps({
        "characterization_id": dataset["dataset_id"], "incorrect_status": wrong["status"],
        "counterexamples": wrong["counterexamples"], "corrected_status": fixed["status"],
        "matched_cases": fixed["matched_cases"],
    }, indent=2))
    return 0 if wrong["status"] == "regression_detected" and fixed["status"] == "equivalent_on_tested_inputs" else 1


if __name__ == "__main__":
    raise SystemExit(main())
