"""Copied into a clean sandbox with only the shared contract helpers."""
import contextlib
import json
import math
import os
import random
import resource
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core.strategy import load_function, load_strategy, validate_decision


def main():
    mode, seconds, memory_mb, output_bytes, seed = sys.argv[1:]
    resource.setrlimit(resource.RLIMIT_CPU, (max(1, math.ceil(float(seconds))), max(1, math.ceil(float(seconds)))))
    resource.setrlimit(resource.RLIMIT_FSIZE, (int(output_bytes), int(output_bytes)))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    # Darwin rejects a useful RLIMIT_DATA/AS cap for this runtime. The trusted
    # supervisor kills on RSS overrun; this is sampled, not a hard allocation cap.
    output = sys.stdout
    with open("source.py", encoding="utf-8") as f:
        code = f.read()
    for line in sys.stdin:
        request = json.loads(line)
        try:
            with contextlib.redirect_stdout(sys.stderr):
                random.seed(int(seed))
                if mode == "strategy":
                    # A fresh module namespace each day; explicit state is not
                    # part of stage one's strategy contract. Imported modules
                    # can still retain state, so this is not a purity proof.
                    decide = load_strategy(code, os.path.abspath("source.py"))
                    value = validate_decision(decide(request["history"], request["holding"], request["params"]))
                else:
                    analyze = load_function(code, "analyze", os.path.abspath("source.py"))
                    value = analyze(request["data"], request["params"], os.path.abspath("artifacts"))
            response = {"seq": request["seq"], "ok": True, "value": value}
            encoded = json.dumps(response, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode()) > int(output_bytes):
                raise ValueError("脚本返回内容超过输出上限")
        except BaseException:
            encoded = json.dumps({"seq": request["seq"], "ok": False, "error": traceback.format_exc(limit=6)[-8000:]}, ensure_ascii=False)
        output.write(encoded + "\n")
        output.flush()
        if mode == "analysis":
            break


if __name__ == "__main__":
    main()
