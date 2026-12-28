"""客户健康分口径（V1.9 / M13-04）。

原来健康分的扣分项（门户冷/温、应收占比、回访逾期、合同到期、非服务中）和
「≥80 健康 / ≥55 关注」两条线是写在代码里的。不同代账公司的容忍度不一样：
有的客户欠款 30% 就要报警，有的 60% 才当回事；有的老板把 70 分就叫健康。
所以把权重与阈值做成设置项，存在 settings.health.config 里，看板按它算。
分数与理由都在这一处算，避免「页面上扣分规则」和「文档里写的」两套。
"""
import json

from ..core.db import get_setting, set_setting

KEY = "health.config"

DEFAULTS = {
    "w_cold": 30,            # 近 30 天客户没看门户，扣分
    "w_warm": 10,            # 门户活跃度低
    "ar_ratio_high": 0.5,    # 欠款/年费 超过这个比例算「高」
    "w_ar_high": 25,
    "w_ar_low": 10,
    "w_task_overdue": 20,
    "w_contract_expiring": 15,
    "w_status": 20,
    "level_ok": 80,          # ≥ 此为健康
    "level_watch": 55,       # ≥ 此为关注，否则风险
}

# 允许的取值范围：权重 0~100，阈值 0~100，比例为 0~1
_LIMITS = {"ar_ratio_high": (0.0, 1.0), "level_ok": (0, 100), "level_watch": (0, 100)}
for _k in ("w_cold", "w_warm", "w_ar_high", "w_ar_low", "w_task_overdue",
           "w_contract_expiring", "w_status"):
    _LIMITS[_k] = (0, 100)


def get() -> dict:
    raw = get_setting(KEY, "")
    cfg = dict(DEFAULTS)
    if raw:
        try:
            data = json.loads(raw)
            for k in DEFAULTS:
                if k in data:
                    cfg[k] = data[k]
        except (ValueError, TypeError):
            pass                                     # 配置坏了就用默认，不让看板崩
    return cfg


def save(data: dict) -> dict:
    cfg = get()
    for k, (lo, hi) in _LIMITS.items():
        if k in data and data[k] is not None:
            try:
                v = float(data[k])
            except (TypeError, ValueError):
                raise ValueError(f"{k} 必须是数字")
            if not (lo <= v <= hi):
                raise ValueError(f"{k} 需在 {lo}~{hi} 之间")
            cfg[k] = int(v) if isinstance(DEFAULTS[k], int) else round(v, 4)
    if cfg["level_watch"] >= cfg["level_ok"]:
        raise ValueError("「关注」阈值必须小于「健康」阈值")
    set_setting(KEY, json.dumps(cfg, ensure_ascii=False))
    return cfg


def reset() -> dict:
    set_setting(KEY, json.dumps(DEFAULTS, ensure_ascii=False))
    return dict(DEFAULTS)


def level_of(score: int, cfg: dict | None = None) -> str:
    cfg = cfg or get()
    if score >= cfg["level_ok"]:
        return "健康"
    return "关注" if score >= cfg["level_watch"] else "风险"


def score_of(customer: dict, ar_open: float, heat: str, overdue_tasks: int,
             expiring: bool, cfg: dict | None = None) -> tuple[int, str, list[str]]:
    """返回 (分数, 等级, 扣分理由)。理由文案跟着分数走，看板上能直接解释为什么低。"""
    cfg = cfg or get()
    score = 100
    reasons: list[str] = []
    if heat == "冷":
        score -= cfg["w_cold"]; reasons.append("近 30 天客户没看门户")
    elif heat == "温":
        score -= cfg["w_warm"]; reasons.append("客户门户活跃度低")
    if ar_open > 0:
        ratio = ar_open / (float(customer.get("annual_fee") or 1) or 1)
        if ratio > cfg["ar_ratio_high"]:
            score -= cfg["w_ar_high"]
            reasons.append(f"欠款 {ar_open:,.0f} 占年费 {ratio * 100:.0f}%")
        else:
            score -= cfg["w_ar_low"]; reasons.append(f"有应收 {ar_open:,.0f} 未收")
    if overdue_tasks:
        score -= cfg["w_task_overdue"]; reasons.append(f"{overdue_tasks} 条回访逾期")
    if expiring:
        score -= cfg["w_contract_expiring"]; reasons.append(f"合同 {customer.get('contract_end')} 到期")
    if customer.get("status") not in ("服务中",):
        score -= cfg["w_status"]; reasons.append(f"状态 {customer.get('status')}")
    score = max(score, 0)
    return score, level_of(score, cfg), reasons
