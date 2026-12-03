"""Guardian 影响查询：「未入图」不能被当成「无依赖者」。"""
import asyncio

from app.services import guardian_client as gc
from app.services.code_impact_runner import _guardian_section

CFG = {"max_files": 20}


def _run(monkeypatch, responses: dict, paths: list[str], new_paths=None):
    async def fake_config():
        return CFG

    async def fake_impact_one(cfg, path, repo=None):
        return responses.get(path)

    monkeypatch.setattr(gc, "_config", fake_config)
    monkeypatch.setattr(gc, "_impact_one", fake_impact_one)
    return asyncio.run(gc.impact_of(paths, new_paths=new_paths))


def test_all_empty_is_treated_as_unavailable(monkeypatch):
    res = _run(monkeypatch, {"a.ts": {"downstream": []}, "b.ts": {"downstream": []}}, ["a.ts", "b.ts"])
    assert res["items"] == []
    assert "未接入" in res["unavailable_reason"]
    section = _guardian_section(res)
    assert "推断" in section and "依赖者:" not in section


def test_mixed_marks_empty_as_unknown_not_leaf(monkeypatch):
    res = _run(monkeypatch, {
        "a.ts": {"downstream": [{"node": "./src/page.ts", "depth": 1, "confidence": 1}]},
        "b.ts": {"downstream": []},
    }, ["a.ts", "b.ts"])
    status = {it["path"]: it["graph_status"] for it in res["items"]}
    assert status == {"a.ts": gc.GRAPH_HAS_DEPENDENTS, "b.ts": gc.GRAPH_NO_DEPENDENTS}
    section = _guardian_section(res)
    assert "src/page.ts" in section
    assert "叶子文件或未入图，无法区分" in section
    assert "不得**据此缩小回归范围" in section


def test_new_files_are_not_queried(monkeypatch):
    res = _run(monkeypatch, {"a.ts": {"downstream": [{"node": "./x.ts", "depth": 1}]}},
               ["a.ts", "new.ts"], new_paths={"new.ts"})
    status = {it["path"]: it["graph_status"] for it in res["items"]}
    assert status["new.ts"] == gc.GRAPH_NEW_FILE
    assert "分支新增文件" in _guardian_section(res)


def test_only_new_files(monkeypatch):
    res = _run(monkeypatch, {}, ["new.ts"], new_paths={"new.ts"})
    assert res["items"] == [] and "新增文件" in res["unavailable_reason"]


def test_new_guardian_distinguishes_leaf_and_not_in_graph(monkeypatch):
    res = _run(monkeypatch, {
        "leaf.ts": {"found": True, "downstream": [], "downstreamTotal": 0},
        "gone.ts": {"found": False, "downstream": [], "downstreamTotal": 0},
    }, ["leaf.ts", "gone.ts"])
    status = {it["path"]: it["graph_status"] for it in res["items"]}
    assert status == {"leaf.ts": gc.GRAPH_LEAF, "gone.ts": gc.GRAPH_NOT_IN_GRAPH}
    section = _guardian_section(res)
    assert "leaf.ts → 叶子文件：图谱确认无依赖者" in section
    assert "gone.ts → 不在图谱中" in section


def test_all_not_in_graph_is_unavailable(monkeypatch):
    res = _run(monkeypatch, {"a.ts": {"found": False, "downstream": []}}, ["a.ts"])
    assert res["items"] == [] and res["unavailable_reason"]


def test_truncated_hub_counts_as_has_dependents(monkeypatch):
    # 旧版 Guardian 曾把核心文件截成空列表；新版即便列表被截，也给 downstreamTotal / dependentFiles
    res = _run(monkeypatch, {"hub.ts": {"found": True, "downstream": [], "downstreamTotal": 1940,
                                        "dependentFiles": 46, "truncated": "响应超预算"}}, ["hub.ts"])
    it = res["items"][0]
    assert it["graph_status"] == gc.GRAPH_HAS_DEPENDENTS and it["dependent_files"] == 46
    section = _guardian_section(res)
    assert "受影响文件共 46 个" in section and "按核心文件对待" in section


def test_symbol_heavy_page_is_not_called_core(monkeypatch):
    """真实案例：页面只被路由和 main.ts 依赖，但下游含 129 个符号节点且响应被截断——不能说成核心文件。"""
    res = _run(monkeypatch, {"page.vue.ts": {
        "found": True, "downstreamTotal": 129, "dependentFiles": 2, "truncated": "仅保留文件级依赖者",
        "downstream": [{"node": "./src/route/index.ts", "depth": 1}, {"node": "./src/main.ts", "depth": 2}],
    }}, ["page.vue.ts"])
    section = _guardian_section(res)
    assert "src/route/index.ts(深度1)、src/main.ts(深度2)" in section
    assert "核心文件" not in section and "129" not in section and "仅列出" not in section


def test_path_variant_prefers_found(monkeypatch):
    calls = []

    async def fake_config():
        return CFG

    async def fake_call(cfg, name, args):
        calls.append(args["path"])
        return {"found": args["path"].startswith("./"), "downstream": []}

    monkeypatch.setattr(gc, "_config", fake_config)
    monkeypatch.setattr(gc, "_call_tool", fake_call)
    res = asyncio.run(gc.impact_of(["src/a.ts"]))
    assert calls == ["./src/a.ts"]  # 图谱口径带 './'，首个变体即命中，不再多打一次
    assert res["items"][0]["graph_status"] == gc.GRAPH_LEAF


def test_path_variants_cover_prefix_and_vue_shim():
    assert gc._path_variants("src/a.ts") == ["./src/a.ts", "src/a.ts"]
    assert gc._path_variants("./src/a.ts") == ["./src/a.ts", "src/a.ts"]
    # .vue 在图里是 x.vue.ts 抽取 shim，优先试 shim
    assert gc._path_variants("src/views/a.vue") == [
        "./src/views/a.vue.ts", "src/views/a.vue.ts", "./src/views/a.vue", "src/views/a.vue"]


def test_all_calls_failed_returns_none(monkeypatch):
    # 已有文件全部调用失败，即使有新增文件也按不可用降级，不能误报成「改动均为新增」
    assert _run(monkeypatch, {}, ["a.ts", "new.ts"], new_paths={"new.ts"}) is None


def test_controller_with_frontend_callers_is_not_leaf(monkeypatch):
    """Controller 仓内没人引用，但声明的接口被前端调用：算有依赖者，跨仓调用方带进 prompt。"""
    res = _run(monkeypatch, {
        "web/ItemController.java": {
            "found": True, "downstream": [], "downstreamTotal": 0,
            "apiCallers": [{
                "endpoint": "GET /items/search", "file": "web/ItemController.java", "callersTotal": 1,
                "callers": [{"repo": "catalog_web", "file": "src/apis/items.ts", "line": 8,
                             "url": "/catalog-api/items/search",
                             "usedBy": ["./src/components/ItemSearch/index.vue.ts"], "usedByTotal": 12}],
            }],
            "apiEndpointsTotal": 1,
        },
    }, ["web/ItemController.java"])
    it = res["items"][0]
    assert it["graph_status"] == gc.GRAPH_HAS_DEPENDENTS
    assert it["api_callers"][0]["callers"][0]["used_by"] == ["src/components/ItemSearch/index.vue"]
    section = _guardian_section(res)
    assert "仓内无人引用" in section
    assert "跨仓前端调用：接口 GET /items/search ← catalog_web 的 src/apis/items.ts" in section
    assert "src/components/ItemSearch/index.vue 等 12 个" in section


def test_java_symbol_nodes_are_not_listed_as_dependents(monkeypatch):
    """Java 图谱的 semanticdb 符号节点不是文件，不能占依赖者名额。"""
    res = _run(monkeypatch, {
        "biz/OrderService.java": {"found": True, "downstream": [
            {"node": "./web/OrderController.java", "depth": 1},
            {"node": "semanticdb maven maven/com.x/web 1.0 com/x/web/OrderController#submit().", "depth": 1},
        ]},
    }, ["biz/OrderService.java"])
    deps = [d["file"] for d in res["items"][0]["dependents"]]
    assert deps == ["web/OrderController.java"]


def test_dependent_controller_frontend_callers_are_attached(monkeypatch):
    """改的是 Service：依赖它的 Controller 的接口被前端调用，再查一跳挂进来并写进 prompt。"""
    res = _run(monkeypatch, {
        "biz/ApprovalService.java": {"found": True, "downstream": [
            {"node": "./web/ApprovalController.java", "depth": 1},
            {"node": "./biz/Handler.java", "depth": 1},
        ]},
        "web/ApprovalController.java": {"found": True, "downstream": [], "apiCallers": [{
            "endpoint": "POST /approval/submit", "callersTotal": 1,
            "callers": [{"repo": "service_pc", "file": "src/apis/approval.ts",
                         "usedBy": ["./src/views/approval/index.vue.ts"], "usedByTotal": 1}],
        }]},
    }, ["biz/ApprovalService.java"])
    hops = res["items"][0]["controller_api_callers"]
    assert hops[0]["controller"] == "web/ApprovalController.java"
    section = _guardian_section(res)
    assert "经依赖者 ApprovalController.java 的跨仓前端调用：接口 POST /approval/submit ← service_pc" in section
    assert "src/views/approval/index.vue" in section


def test_business_controllers_get_hop_quota_before_test_ones(monkeypatch):
    """名额不够时先查业务 Controller；TestController/TempController 这类排到最后。"""
    monkeypatch.setattr(gc, "_MAX_CONTROLLER_HOPS", 2)
    queried = []
    deps = [{"node": f"./web/{n}.java", "depth": 1}
            for n in ("TestController", "TempController", "OrderController", "ReportController")]

    async def fake_config():
        return CFG

    async def fake_impact_one(cfg, path, repo=None):
        queried.append(path)
        return {"found": True, "downstream": deps} if path == "biz/S.java" else {"found": True, "downstream": []}

    monkeypatch.setattr(gc, "_config", fake_config)
    monkeypatch.setattr(gc, "_impact_one", fake_impact_one)
    asyncio.run(gc.impact_of(["biz/S.java"]))
    assert queried[1:] == ["web/OrderController.java", "web/ReportController.java"]
