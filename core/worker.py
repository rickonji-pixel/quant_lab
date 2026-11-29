"""One initialization per independent script run; shared interface checks."""
import contextlib
import copy
import json
import math
import os
import random
import resource
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core.strategy import MonthlyPreparation, checked_function, has_monthly_hook, load_function, load_strategy, validate_decision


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
    initialized = False
    month = MonthlyPreparation() if mode == "strategy" and has_monthly_hook(code) else None
    for line in sys.stdin:
        request = json.loads(line)
        try:
            with contextlib.redirect_stdout(sys.stderr):
                if not initialized:
                    random.seed(int(seed))
                    filename = os.path.abspath("source.py")
                    if mode == "strategy":
                        function = load_strategy(code, filename)
                        if month is not None:
                            hook = checked_function(function.__globals__.get("prepare_month"), "prepare_month")

                            def prepare(history, params, effective):
                                prepared = json.dumps(hook(history, params, effective), allow_nan=False)
                                if len(prepared.encode()) > int(output_bytes):
                                    raise ValueError("月度模型超过输出上限")
                                return json.loads(prepared)
                    else:
                        function = load_function(code, "prepare_month" if mode == "prepare_month" else "analyze", filename)
                    initialized = True
                if mode == "strategy":
                    args = [request["history"], request["holding"], request["params"]]
                    if month is not None:
                        value = (request["prepared"] if "prepared" in request else
                                 copy.deepcopy(month.get(request["history"], request["params"], prepare)))
                        args.append(value)
                    value = validate_decision(function(*args))
                elif mode == "prepare_month":
                    value = function(request["history"], request["params"], request["effective"])
                else:
                    value = function(request["data"], request["params"], os.path.abspath("artifacts"))
            response = {"seq": request["seq"], "ok": True, "value": value}
            encoded = json.dumps(response, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode()) > int(output_bytes):
                raise ValueError("脚本返回内容超过输出上限")
        except BaseException:
            encoded = json.dumps({"seq": request["seq"], "ok": False, "error": traceback.format_exc(limit=6)[-8000:]}, ensure_ascii=False)
        output.write(encoded + "\n")
        output.flush()
        if mode != "strategy":
            break


if __name__ == "__main__":
    main()
