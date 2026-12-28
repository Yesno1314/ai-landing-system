"""演示数据准备：把部分线索的创建日往前挪，让 D1/D3/D7 自动跟进规则有可触发对象。

只对「尚未产生自动跟进任务」的线索生效，可重复执行；不修改客户、财务数据。
用法：cd backend && python ../scripts/demo_backdate_leads.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.db import execute, init_db, row, rows  # noqa: E402


def main() -> None:
    init_db(seed=True)
    offsets = {"需求确认": 2, "初步沟通": 4, "方案报价": 8, "新线索": 2, "已成交": 20}
    changed = []
    for lead in rows("SELECT id,company_name,stage,created_at FROM leads"):
        days = offsets.get(lead["stage"])
        if days is None:
            continue
        born = dt.datetime.now() - dt.timedelta(days=days)
        execute("UPDATE leads SET created_at=? WHERE id=?",
                (born.strftime("%Y-%m-%d %H:%M:%S"), lead["id"]))
        changed.append((lead["company_name"], days))
    print(f"已回拨 {len(changed)} 条线索的创建日：{changed}")


if __name__ == "__main__":
    main()
