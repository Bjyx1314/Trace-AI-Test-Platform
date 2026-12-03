"""回归标记生命周期（regression_flags）：打标/按变更撤标/执行通过清除/编辑后降级。"""
from types import SimpleNamespace

from app.services import regression_flags as rf


def _case(flag=None, impact=None):
    return SimpleNamespace(regression_flag=flag, regression_impact_id=impact)


SCENARIOS = [
    {"scenario_id": "CF-1", "kind": "changed"},
    {"scenario_id": "AS-1", "kind": "affected"},
]


def test_apply_match_marks_adjust_over_regression():
    cases = {"a": _case(), "b": _case()}
    hits = {"CF-1": [{"case_uuid": "a"}], "AS-1": [{"case_uuid": "a"}, {"case_uuid": "b"}]}
    adjust, regression, revoked = rf.apply_match(cases, SCENARIOS, hits, "imp1")
    assert adjust == {"a"} and regression == {"b"} and not revoked
    assert cases["a"].regression_flag == rf.NEED_ADJUST and cases["a"].regression_impact_id == "imp1"
    assert cases["b"].regression_flag == rf.NEED_REGRESSION and cases["b"].regression_impact_id == "imp1"


def test_apply_match_follows_expect_changes():
    # 直接改动命中但预期不变 → 只需回归；受波及命中但预期会变 → 需调整
    cases = {"a": _case(), "b": _case()}
    hits = {"CF-1": [{"case_uuid": "a", "expect_changes": False}],
            "AS-1": [{"case_uuid": "b", "expect_changes": True}]}
    adjust, regression, _ = rf.apply_match(cases, SCENARIOS, hits, "imp1")
    assert adjust == {"b"} and regression == {"a"}


def test_apply_match_keeps_other_impacts_adjust():
    cases = {"a": _case(rf.NEED_ADJUST, "old")}
    rf.apply_match(cases, SCENARIOS, {"AS-1": [{"case_uuid": "a"}]}, "imp2")
    assert cases["a"].regression_flag == rf.NEED_ADJUST
    assert cases["a"].regression_impact_id == "old"


def test_apply_match_revokes_only_own_stale_flags():
    cases = {"mine": _case(rf.NEED_REGRESSION, "imp1"), "other": _case(rf.NEED_REGRESSION, "imp0")}
    _, _, revoked = rf.apply_match(cases, SCENARIOS, {}, "imp1")
    assert revoked == {"mine"}
    assert cases["mine"].regression_flag is None and cases["mine"].regression_impact_id is None
    assert cases["other"].regression_flag == rf.NEED_REGRESSION


def test_apply_match_ignores_unknown_case():
    cases = {"a": _case()}
    adjust, regression, _ = rf.apply_match(cases, SCENARIOS, {"CF-1": [{"case_uuid": "gone"}]}, "imp1")
    assert not adjust and not regression


def test_on_passed_clears():
    tc = _case(rf.NEED_ADJUST, "imp1")
    assert rf.on_passed(tc) is True
    assert tc.regression_flag is None and tc.regression_impact_id is None
    assert rf.on_passed(tc) is False


def test_content_edit_downgrades_adjust_only():
    tc = _case(rf.NEED_ADJUST, "imp1")
    assert rf.on_content_edited(tc, ["priority"]) is False
    assert rf.on_content_edited(tc, ["steps"]) is True
    assert tc.regression_flag == rf.NEED_REGRESSION and tc.regression_impact_id == "imp1"
    assert rf.on_content_edited(tc, ["steps"]) is False


def test_mark_adjusted():
    tc = _case(rf.NEED_REGRESSION, "imp1")
    assert rf.mark_adjusted(tc) is False
    tc.regression_flag = rf.NEED_ADJUST
    assert rf.mark_adjusted(tc) is True and tc.regression_flag == rf.NEED_REGRESSION


def test_affected_scenario_carries_module_into_matching():
    from app.services.impact_generation import impact_scenarios
    sc = impact_scenarios({"affected_scenarios": [
        {"scenario_id": "AS-1", "module": "服务订单审批", "scenario": "提交后审批通过", "reason": "r", "expected": "状态变为已审批"},
    ]})
    assert sc[0]["scenario"] == "服务订单审批：提交后审批通过"
    assert sc[0]["detail"] == "状态变为已审批"


def test_generated_case_maps_back_to_scenario():
    from app.routers.pipeline import _case_scenario_ids
    c = {"reason": "AS-2 回归：服务订单审批提交后通过", "tags": ["CF-1", "异常", "AS-9"]}
    assert _case_scenario_ids(c, {"AS-2", "CF-1"}) == ["AS-2", "CF-1"]
    # 编号紧贴中文（「验证CF-1变化后」）也要认出来；CF-10 不能当成 CF-1
    c = {"reason": "验证CF-2变化点及AS-9中的消息租户传递，CF-10不算"}
    assert _case_scenario_ids(c, {"CF-1", "CF-2", "AS-9"}) == ["CF-2", "AS-9"]


def test_scope_generation_accumulates_and_keeps_previous_on_failure():
    from app.routers.pipeline import _merge_generation
    prev = {"status": "done", "case_ids": ["a"], "by_scenario": {"AS-1": ["a"]}, "scenario_ids": ["AS-1"],
            "regression_marked": 3, "generating": True}
    ok = _merge_generation(prev, {"status": "done", "created": 1, "case_ids": ["b"],
                                  "by_scenario": {"AS-2": ["b"]}, "scenario_ids": ["AS-2"]})
    assert ok["case_ids"] == ["a", "b"] and ok["created"] == 2 and ok["last_created"] == 1
    assert ok["by_scenario"] == {"AS-1": ["a"], "AS-2": ["b"]}
    assert "generating" not in ok and "regression_marked" not in ok
    bad = _merge_generation(prev, {"status": "failed", "error": "超时", "created": 0, "scenario_ids": ["AS-3"]})
    assert bad["status"] == "done" and bad["last_error"] == "超时" and bad["case_ids"] == ["a"]
    # 去重命中的需求下已有用例累加、不重复
    x = {"case_uuid": "u1", "case_id": "TC-1", "title": "t"}
    p2 = {**prev, "existing_by_scenario": {"AS-3": [x]}}
    m = _merge_generation(p2, {"status": "done", "created": 0, "existing_by_scenario": {
        "AS-3": [x], "AS-4": [{"case_uuid": "u2"}]}})
    assert m["existing_by_scenario"] == {"AS-3": [x], "AS-4": [{"case_uuid": "u2"}]}
    # 生成用例的编号/标题累加
    m = _merge_generation({**prev, "case_info": {"a": {"case_id": "TC-1", "title": "旧"}}},
                          {"status": "done", "created": 1, "case_ids": ["b"],
                           "case_info": {"b": {"case_id": "TC-2", "title": "新"}}})
    assert set(m["case_info"]) == {"a", "b"}
