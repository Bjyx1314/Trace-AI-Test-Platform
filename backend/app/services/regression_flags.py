"""用例回归标记（regression_flag）的生命周期。

- 代码影响分析命中存量用例（改动涉及其验证点才算命中）→ 打标：判定预期会变的 need_adjust，预期不变的 need_regression；
  标记记下来源变更 regression_impact_id，同一次分析重新匹配时只撤自己打的、已不再命中的标记；
- 执行通过（自动/手动）→ 清除：回归已经做过；
- 人工改过用例内容 → need_adjust 降为 need_regression：预期已调整，但还要跑一遍；
- 人工确认无需回归/无需调整 → 清除 / 降级。

纯函数只改传入对象的属性，不碰 DB 会话，调用方负责提交。
"""
from __future__ import annotations

from typing import Any, Iterable

NEED_ADJUST, NEED_REGRESSION = "need_adjust", "need_regression"

# 改了这些字段才算「按变化调整过用例」
CONTENT_FIELDS = frozenset({"title", "steps", "expected_result", "preconditions"})


def apply_match(cases_by_id: dict[str, Any], scenarios: list[dict], hits: dict[str, list[dict]],
                impact_id: str, changed_kind: str = "changed") -> tuple[set[str], set[str], set[str]]:
    """按本次匹配结果打标，并撤掉本次分析之前打过、这次不再命中的标记。

    返回 (need_adjust 用例 id, need_regression 用例 id, 撤标用例 id)。
    已是 need_adjust 的用例不会被降成 need_regression（不管是哪次变更标的，预期要改的提示优先）。
    """
    adjust: set[str] = set()
    regression: set[str] = set()
    for sc in scenarios:
        for h in hits.get(sc["scenario_id"]) or []:
            cid = h.get("case_uuid")
            if cid in cases_by_id:
                # 细判给了「预期会不会变」就按它；老结果没有这个字段时按场景类型兜底
                changes = h["expect_changes"] if "expect_changes" in h else sc["kind"] == changed_kind
                (adjust if changes else regression).add(cid)
    regression -= adjust
    for cid in adjust:
        tc = cases_by_id[cid]
        tc.regression_flag = NEED_ADJUST
        tc.regression_impact_id = impact_id
    for cid in regression:
        tc = cases_by_id[cid]
        if tc.regression_flag != NEED_ADJUST:
            tc.regression_flag = NEED_REGRESSION
            tc.regression_impact_id = impact_id
    revoked: set[str] = set()
    for cid, tc in cases_by_id.items():
        if cid in adjust or cid in regression:
            continue
        if tc.regression_flag and tc.regression_impact_id == impact_id:
            clear(tc)
            revoked.add(cid)
    return adjust, regression, revoked


def clear(tc: Any) -> bool:
    """清除回归标记。返回是否真的清了。"""
    if not tc.regression_flag and not tc.regression_impact_id:
        return False
    tc.regression_flag = None
    tc.regression_impact_id = None
    return True


def on_passed(tc: Any) -> bool:
    """执行通过：回归已完成，清标记。"""
    return clear(tc)


def on_content_edited(tc: Any, changed_fields: Iterable[str]) -> bool:
    """用例内容被人工改过：need_adjust → need_regression（来源变更保留）。返回是否降级。"""
    if tc.regression_flag != NEED_ADJUST or not (CONTENT_FIELDS & set(changed_fields)):
        return False
    tc.regression_flag = NEED_REGRESSION
    return True


def mark_adjusted(tc: Any) -> bool:
    """人工确认「无需调整 / 已调整」：need_adjust → need_regression。"""
    if tc.regression_flag != NEED_ADJUST:
        return False
    tc.regression_flag = NEED_REGRESSION
    return True
