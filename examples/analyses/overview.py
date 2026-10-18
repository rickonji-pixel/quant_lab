"""自由分析样例：导出后复权价格表与简单折线 SVG；不计算正式账户收益。"""
import csv
import json
from pathlib import Path


def analyze(data, params, output_dir):
    path = Path(output_dir)
    with (path / "prices.csv").open("w",newline="",encoding="utf-8") as f:
        writer = csv.DictWriter(f,fieldnames=["date","raw_close","close","volume"])
        writer.writeheader()
        writer.writerows({k:r[k] for k in writer.fieldnames} for r in data)
    prices = [float(r["close"]) for r in data]
    low,high = min(prices),max(prices)
    points = " ".join(f"{20+i*760/max(1,len(prices)-1):.2f},{260-(p-low)*240/max(1e-9,high-low):.2f}" for i,p in enumerate(prices))
    (path / "price.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 300"><rect width="800" height="300" fill="white"/><polyline fill="none" stroke="#2463eb" stroke-width="2" points="'+points+'"/></svg>',encoding="utf-8")
    result = {"rows":len(data),"from":data[0]["date"],"to":data[-1]["date"],"adjusted_close_min":low,"adjusted_close_max":high,
              "meaning":"价格概览，不是账户收益，也没有发现有效策略的含义"}
    (path / "summary.json").write_text(json.dumps(result,ensure_ascii=False),encoding="utf-8")
    return result
