"""代码影响 → 场景拆分 / 变更影响清单 / 影响生成 prompt / 场景匹配与去重的解析（纯函数）。"""
from types import SimpleNamespace

from app.agents.testcase_generator import _build_generate_prompt, _build_impact_prompt
from app.services import impact_case_match as icm
from app.services.impact_generation import (
    apply_vague_repairs, build_change_focus, find_vague_expectations, impact_scenarios,
    requirement_points_digest, suggested_item_name,
)

IMPACT = {
    "changed_features": [
        {"feature_id": "CF-1", "feature": "资源列表按区域筛选", "change_type": "新增",
         "before": "无", "after": "筛选区新增『区域』多选，选中后列表只显示该区域资源",
         "req_point_ref": "ISSUE-2", "pages": ["资源列表"], "risk": "多选组合时条件丢失", "priority": "P1"},
        {"feature_id": "CF-2", "feature": "导出文件名", "change_type": "修改",
         "before": "导出文件名为 resources.xlsx", "after": "导出文件名为 资源列表_yyyyMMdd.xlsx",
         "req_point_ref": None},
        {"feature_id": "CF-3", "feature": "日志工具重构", "change_type": "无行为变化", "after": "无"},
        {"feature_id": "CF-4", "feature": "旧版统计入口", "change_type": "删除",
         "before": "列表页右上角有『统计』按钮", "after": "按钮移除", "req_point_ref": "ISSUE-1"},
    ],
    "suggested_validation_items": [
        {"item": "按单个区域筛选", "object": "资源列表", "action": "按区域筛选", "expected": "只显示该区域",
         "feature_ref": "CF-1", "priority": "P1"},
        {"item": "导出文件名带日期", "object": "资源列表", "action": "导出", "expected": "文件名含当天日期",
         "feature_ref": "CF-2", "priority": "P2"},
        {"item": "空数据时导出提示", "object": "资源列表", "action": "导出", "expected": "提示无数据",
         "feature_ref": None, "priority": "P2"},
    ],
    "affected_scenarios": [
        {"scenario_id": "AS-1", "scenario": "资源详情页查看资源信息", "reason": "共享的资源 API 改了参数",
         "via": ["src/apis/resource.ts → src/views/resourceDetail/index.vue"], "expected": "详情页展示资源编号与区域",
         "priority": "P1"},
        {"scenario_id": "AS-2", "scenario": "  ", "reason": "空场景应被忽略"},
    ],
}
ISSUES = [
    {"issue_id": "ISSUE-1", "feature": "资源列表", "description": "列表统计"},
    {"issue_id": "ISSUE-2", "feature": "资源列表", "description": "列表支持按区域筛选"},
    {"issue_id": "ISSUE-3", "feature": "资源详情", "description": "详情字段展示"},
]


def test_suggested_item_name_reads_item_then_name():
    assert suggested_item_name({"item": "A"}) == "A"
    assert suggested_item_name({"name": "B"}) == "B"
    assert suggested_item_name({}) == ""


def test_digest_lists_issue_ids_and_title():
    d = requirement_points_digest("资源管理", {"issue_points": ISSUES})
    assert "需求标题：资源管理" in d
    assert "ISSUE-2 [资源列表] 列表支持按区域筛选" in d
    assert requirement_points_digest(None, None) is None


def test_scenarios_cover_changed_affected_and_orphan_items():
    scs = impact_scenarios(IMPACT)
    assert [(s["scenario_id"], s["kind"]) for s in scs] == [
        ("CF-1", "changed"), ("CF-2", "changed"), ("CF-4", "changed"),   # 无行为变化 CF-3 不成场景
        ("AS-1", "affected"),                                           # 空白场景 AS-2 忽略
        ("SV-1", "suggested"),                                          # 只有未挂变化点的建议项单列
    ]
    assert scs[-1]["scenario"] == "空数据时导出提示"
    assert impact_scenarios(None) == []


def test_change_focus_has_no_requirement_wording_and_carries_regression():
    sv = IMPACT["suggested_validation_items"]
    focus = build_change_focus(impact_scenarios(IMPACT), sv)
    assert "CF-1 [变化点·新增] 资源列表按区域筛选" in focus
    assert "需求" not in focus                       # 影响生成不依据需求原文
    assert "风险点（必须有用例覆盖）：多选组合时条件丢失" in focus
    assert "变化前：导出文件名为 resources.xlsx" in focus
    assert "删除类" in focus
    assert "建议验证：按单个区域筛选 → 预期：只显示该区域" in focus
    assert "AS-1 [回归场景] 资源详情页查看资源信息" in focus
    assert "依赖链（仅供理解，不写进用例）：src/apis/resource.ts → src/views/resourceDetail/index.vue" in focus
    assert "应保持结果：详情页展示资源编号与区域" in focus
    assert "SV-1 空数据时导出提示" in focus
    assert "日志工具重构" not in focus


def test_change_focus_only_lists_given_scenarios():
    only_affected = [s for s in impact_scenarios(IMPACT) if s["kind"] == "affected"]
    focus = build_change_focus(only_affected, IMPACT["suggested_validation_items"])
    assert "AS-1" in focus and "CF-1" not in focus and "补充验证点" not in focus
    assert build_change_focus([]) is None


def _api(file, endpoint, *callers):
    return {"file": file, "endpoint": endpoint, "callers": [
        {"repo": repo, "file": f, "used_by": used} for repo, f, used in callers]}


GUARDIAN = {"items": [
    # 公共工具自己不声明接口，不能只凭共享工具文件名挂页面。
    {"path": "service:src/main/java/x/SharedContextUtil.java",
     "api_callers": [_api("api/OrderAPI.java", "POST /api/orders/cancel",
                          ("web", "src/apis/orders.ts", ["src/views/orders/OrderDetail.vue"]))],
     "controller_api_callers": [
         {"controller": "web/OrderController.java", "api_callers": [
             _api("api/OrderAPI.java", "POST /api/orders/cancel",
                  ("web", "src/apis/orders.ts", ["src/views/orders/OrderDetail.vue"])),
             _api("api/OrderAPI.java", "GET /api/orders/source", ("web", "src/apis/orders.ts", []))]},
         {"controller": "web/ReportController.java", "api_callers": [
             _api("api/ReportApi.java", "GET /api/reports",
                  ("web", "src/apis/reports.ts", ["src/views/reports/ReportList.vue", "src/views/reports/ReportDetail.vue"]),
                  ("app", "lib/page/report_detail.dart", []))]},
     ]},
]}


def test_scenarios_get_page_entries_only_from_named_endpoint_classes():
    impact = {"guardian_impact": GUARDIAN, "affected_scenarios": [
        {"scenario_id": "AS-1", "scenario": "报表详情查看", "via": ["SharedContextUtil → ReportController → 报表详情"]},
        {"scenario_id": "AS-2", "scenario": "取消订单", "via": ["SharedContextUtil → OrderController"]},
        {"scenario_id": "AS-3", "scenario": "上下文初始化", "via": ["SharedContextUtil → ContextInitService"]},
    ]}
    by_id = {s["scenario_id"]: s for s in impact_scenarios(impact)}
    assert [e["page"] for e in by_id["AS-1"]["entries"]] == [
        "lib/page/report_detail.dart", "src/views/reports/ReportDetail.vue", "src/views/reports/ReportList.vue"]
    # 接口封装文件（没查到使用页面的调用点）不算页面入口。
    assert by_id["AS-2"]["entries"] == [{"repo": "web", "page": "src/views/orders/OrderDetail.vue",
                                         "endpoints": ["POST /api/orders/cancel"]}]
    assert "entries" not in by_id["AS-3"]                 # 只点名了公共工具，不挂页面

    focus = build_change_focus([by_id["AS-2"]])
    assert "前端页面入口" in focus
    assert "web src/views/orders/OrderDetail.vue（调用 POST /api/orders/cancel）" in focus
    assert "前端页面入口" not in build_change_focus([by_id["AS-3"]])


def test_impact_prompt_tells_steps_to_start_from_page_entry():
    p = _build_impact_prompt("### AS-1 …", "- m: 模块", "- pc: PC")
    assert "前端页面入口" in p and "不要编按钮名" in p


def test_impact_prompt_keeps_titles_on_the_functional_description():
    p = _build_impact_prompt("### AS-1 …", "- m: 模块", "- pc: PC")
    assert "标题贴近功能描述" in p and "不写进标题" in p
    assert "标题、预期里不得出现类名、方法名、接口路径、文件路径" in p


def test_impact_prompt_has_no_requirement_and_forbids_vague():
    p = _build_impact_prompt("### CF-1 变化点X", "modA", "platA")
    assert "### CF-1 变化点X" in p and "modA" in p
    assert "需求文档内容" not in p and "问题点清单" not in p
    assert "禁止两头都能通过的预期" in p and "禁止空泛预期" in p
    assert "回归场景" in p
    plain = _build_generate_prompt("需求A", "内容", None, [], "modA", "platA", None)
    assert "代码变更影响" not in plain


def _tc(i, title, mods=(), grp=None, steps=(), items=()):
    return SimpleNamespace(id=f"u{i}", case_id=f"TC-{i}", title=title, modules=list(mods), secondary_feature=grp,
                           preconditions=[], expected_result=None,
                           steps=[{"seq": j + 1, "action": a, "expected": e} for j, (a, e) in enumerate(steps)],
                           covered_items=[{"name": n} for n in items])


def test_catalog_and_candidate_parsing_respect_batch_offsets():
    cases = [_tc(1, "设备列表按品牌筛选", ["设备"], "设备列表"), _tc(2, "资产盘点新建", [], None)]
    cat = icm.catalog_lines(cases, offset=400)
    assert "#401 [设备/设备列表] 设备列表按品牌筛选" in cat and "#402 [未分组] 资产盘点新建" in cat
    parsed = icm.parse_candidates(
        {"candidates": [{"scenario_id": "AS-1", "case_refs": [401, 999, 402]},
                        {"scenario_id": "XX", "case_refs": [401]},
                        {"scenario_id": "CF-1", "case_refs": []}]},
        {"AS-1", "CF-1"}, 401, 402)
    assert parsed == {"AS-1": {401, 402}}              # 越界编号、未知场景、空候选都丢掉


def test_judgements_keep_only_hits_in_requested_pairs():
    pairs = {("AS-1", 1), ("CF-1", 2)}
    out = icm.parse_judgements({"judgements": [
        {"scenario_id": "AS-1", "case_ref": 1, "hit": True, "expect_changes": True, "reason": "步骤2 在设备列表按品牌筛选",
         "old_expected": "只显示品牌A", "new_expected": "显示品牌A及其子品牌"},
        {"scenario_id": "CF-1", "case_ref": 2, "hit": False, "reason": "不经过"},
        {"scenario_id": "CF-1", "case_ref": 9, "hit": True},          # 没要求判的组合
    ]}, pairs)
    assert out == {("AS-1", 1): {"reason": "步骤2 在设备列表按品牌筛选", "expect_changes": True,
                                 "old_expected": "只显示品牌A", "new_expected": "显示品牌A及其子品牌"}}
    # 标了预期会变但说不出哪句原预期要改（只是建议补测）→ 按只需回归
    out = icm.parse_judgements({"judgements": [
        {"scenario_id": "AS-1", "case_ref": 1, "hit": True, "expect_changes": True, "reason": "需补充租户隔离校验"},
        {"scenario_id": "CF-1", "case_ref": 2, "hit": True, "expect_changes": True,
         "old_expected": "提交成功", "new_expected": "提交成功"},
    ]}, pairs)
    assert out[("AS-1", 1)]["expect_changes"] is False and out[("CF-1", 2)]["expect_changes"] is False
    # 没给 expect_changes 的命中按「预期不变」
    out = icm.parse_judgements({"judgements": [{"scenario_id": "CF-1", "case_ref": 2, "hit": True}]}, pairs)
    assert out == {("CF-1", 2): {"reason": "", "expect_changes": False}}


def test_judge_prompt_shows_before_after_for_changed():
    scs = [{"scenario_id": "CF-1", "kind": "changed", "scenario": "盘点列表按组织隔离", "detail": "只看本组织",
            "source": {"before": "看全部租户", "after": "只看本组织"}}]
    p = icm.build_judge_prompt(scs, {1: _tc(1, "盘点列表搜索")}, [("CF-1", 1)])
    assert "改动前：看全部租户" in p and "改动后：只看本组织" in p
    assert "expect_changes" in p and "不涉及的用例不需要回归" in p


def test_judge_prompt_shows_steps_of_candidates():
    scs = [{"scenario_id": "AS-1", "kind": "affected", "scenario": "设备列表按品牌筛选", "detail": "品牌 API 改了"}]
    p = icm.build_judge_prompt(scs, {3: _tc(3, "设备列表筛选", steps=[("进入设备列表", "展示列表"), ("选品牌A", "只显示A")])},
                               [("AS-1", 3)])
    assert "[AS-1|受波及] 设备列表按品牌筛选：品牌 API 改了" in p
    assert "#3 设备列表筛选" in p and "1. 进入设备列表 → 展示列表；2. 选品牌A → 只显示A" in p
    assert "- AS-1 × #3" in p


def test_dedupe_parsing_and_prompt():
    existing = [_tc(1, "添加设备选择品牌", items=["品牌不受品类限制"])]
    new = [{"title": "添加设备品牌不依赖品类", "steps": [{"action": "打开添加设备"}], "expected_result": "可选全部品牌"},
           {"title": "设备列表按品牌筛选", "steps": [], "expected_result": "只显示该品牌"}]
    p = icm.build_dedupe_prompt(new, existing, 0)
    assert "] 添加设备选择品牌 | 验证点：品牌不受品类限制" in p
    assert "[0] 添加设备品牌不依赖品类 | 步骤：打开添加设备 | 预期：可选全部品牌" in p
    # 按用例编号回填，编号对不上 / 越界下标的丢掉
    labels = {"TC-1": 1, "TC-2": 2}
    parsed = icm.parse_dedupe({"results": [{"index": 0, "duplicate_of": "TC-2", "reason": "同一验证点"},
                                           {"index": 1, "duplicate_of": None},
                                           {"index": 1, "duplicate_of": "TC-9"},
                                           {"index": 5, "duplicate_of": "TC-1"}]}, 2, labels)
    assert parsed == {0: (2, "同一验证点")}


def test_dedupe_prompt_lists_cases_by_case_id():
    from types import SimpleNamespace
    ex = [SimpleNamespace(case_id="TC-ZN-0768", title="维修工单自动停止", modules=["维修"], covered_items=[])]
    p = icm.build_dedupe_prompt([{"title": "x"}], ex, 0)
    assert "[TC-ZN-0768] [维修] 维修工单自动停止" in p and "不同业务功能" in p


def test_match_library_splits_judge_batch_when_output_empty(monkeypatch):
    """细判输出被截断解析成空：拆半重判，不当成都没命中。"""
    import asyncio
    from types import SimpleNamespace

    cases = [SimpleNamespace(id=f"u{i}", case_id=f"TC-{i}", title=f"用例{i}", modules=[], secondary_feature=None,
                             steps=[], preconditions=[], expected_result=None) for i in range(1, 5)]
    calls = []

    class FakeProvider:
        async def tool(self, system, prompt, name, schema, max_tokens, reasoning_effort=None):
            if name == "submit_candidates":
                return {"candidates": [{"scenario_id": "AS-1", "case_refs": [1, 2, 3, 4]}]}
            refs = [r for r in range(1, 5) if f"- AS-1 × #{r}" in prompt]
            calls.append(refs)
            if len(refs) > 2:
                return {}                                   # 批太大：截断成空
            return {"judgements": [{"scenario_id": "AS-1", "case_ref": r, "hit": True, "expect_changes": False}
                                   for r in refs]}

    monkeypatch.setattr("app.agents.llm.get_provider", lambda: FakeProvider())
    r = asyncio.run(icm.match_library([{"scenario_id": "AS-1", "kind": "affected", "scenario": "x", "detail": ""}], cases))
    assert r["status"] == "done" and len(r["hits"]["AS-1"]) == 4
    assert calls[0] == [1, 2, 3, 4] and [1, 2] in calls and [3, 4] in calls


def test_match_library_skips_without_library_or_scenarios():
    import asyncio
    r = asyncio.run(icm.match_library([{"scenario_id": "AS-1", "kind": "affected", "scenario": "x", "detail": ""}], []))
    assert r["status"] == "skipped" and r["hits"] == {}
    kept, dropped, err = asyncio.run(icm.dedupe([{"title": "a"}], []))
    assert kept == [{"title": "a"}] and dropped == [] and err is None


def _case(expected="", step_expected="", cps=()):
    return {"title": "t", "expected_result": expected,
            "steps": [{"seq": 1, "action": "a", "expected": step_expected, "check_points": list(cps)}]}


def test_vague_detector_flags_real_hedges_from_live_run():
    """样例取自 2026-10-14 线上实测（设备添加优化 edc7d278→642d775d）生成的用例。"""
    flagged = [
        _case(step_expected="品牌选择器不因未选择品类而禁用，并展示品牌数据或明确的加载/错误状态。"),
        _case(cps=["列表显示与关键词匹配的品牌结果或明确的无结果状态"]),
        _case(cps=["出现该品类配置的核心属性选项，或出现明确的加载失败提示"]),
        _case(cps=["列表刷新为匹配结果，或显示明确的无结果/错误提示"]),
        _case(expected="按当前实现核心属性不因品牌变更自动重置"),
        _case(cps=["记录是否存在“新增型号”或“+新建型号”入口"]),
        _case(cps=["若入口存在，入口是否可点击及点击后是否有可见响应"]),
        _case(expected="超出内容的滚动方式符合产品预期"),
    ]
    for c in flagged:
        assert find_vague_expectations(c), c


def test_vague_detector_keeps_decisive_expectations():
    ok = [
        _case(cps=["核心属性字段被清空或恢复为未选择状态"]),        # 同义并列，不是两种结局
        _case(cps=["品牌字段仍为空或显示“请选择”"]),
        _case(step_expected="页面显示“暂无匹配型号，请先添加型号”，不显示旧文案“暂无数据”"),
        _case(expected="品牌列表展示平台全部品牌，不受所选品类限制"),
        # 「或」连接的是条件/时机，结局只有一种
        _case(expected="后台任务正常结束或异常结束后，线程上下文均恢复为调用方原上下文。"),
        _case(expected="缺少上下文字段的消息在业务查询或写入前失败，且不产生业务写入。"),
    ]
    for c in ok:
        assert find_vague_expectations(c) == [], c


def test_apply_vague_repairs_replaces_drops_and_rechecks():
    good = _case(expected="品牌列表展示平台全部品牌")
    vague = _case(expected="展示品牌或明确的错误状态")
    cases = [{"title": "keep"}, {"title": "fix"}, {"title": "undefined"}, {"title": "still-vague"}]
    kept, repaired, dropped = apply_vague_repairs(cases, [1, 2, 3], [{**good, "title": "fixed"}, None, vague])
    assert [c["title"] for c in kept] == ["keep", "fixed"]
    assert repaired == ["fixed"]
    assert [d["title"] for d in dropped] == ["undefined", "still-vague"]
    assert "待确认" in dropped[0]["reason"] and "仍不可判定" in dropped[1]["reason"]
    # 改写结果的 reason 被模型换成改写说明时，保留原 reason（对应清单哪一项）
    orig = {"title": "o", "reason": "AS-9 回归：异步消息", "tags": ["AS-9"]}
    kept, _, _ = apply_vague_repairs([orig], [0], [{**good, "title": "o2", "reason": "改成了唯一结论"}])
    assert kept[0]["reason"] == "AS-9 回归：异步消息" and kept[0]["tags"] == ["AS-9"]
    # 影响生成：依据是变更影响清单，丢弃原因不说「需求未定义/待确认」
    _, _, dropped = apply_vague_repairs(cases, [2], [None], "变更影响清单没有给出该行为的确定结果")
    assert dropped[0]["reason"] == "变更影响清单没有给出该行为的确定结果"
