"""一个需求改多个仓库：仓库清单来自 Guardian，变更集按仓库取、合并成一次分析。"""
import asyncio

import pytest
from fastapi import HTTPException

from app.routers.code_impact import (
    RepoTarget, _combined_head, _combined_source, _targets_summary, _validate_local_path_mode, _validate_targets,
)
from app.config import settings
from app.services import code_change_static, code_impact_runner, guardian_client as gc


def _cs(path: str, sha: str, *, fetch_error=None, truncated=False) -> dict:
    diff = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"
    return {"product": "p", "repo": "r", "base": "origin/master", "headSha": sha, "mergeBase": "m",
            "diff": diff, "diffBytes": len(diff), "diffTruncated": truncated,
            "files": [{"path": path, "status": "M", "additions": 1, "deletions": 1}],
            **({"fetchError": fetch_error} if fetch_error else {})}


def test_local_path_mode_is_rejected_outside_mock_development(monkeypatch):
    monkeypatch.setattr(settings, "mock_mode", False)
    with pytest.raises(HTTPException) as exc:
        _validate_local_path_mode("local_path", "/srv/demo/repo")
    assert exc.value.status_code == 403

    monkeypatch.setattr(settings, "mock_mode", True)
    _validate_local_path_mode("local_path", "/srv/demo/repo")


# ── Guardian 客户端：按仓库取 ─────────────────────────────────────────────────────
def _patch_detailed(monkeypatch, result=None, error=None, seen=None):
    async def fake_config():
        return {"base_url": "http://g", "pat": "p", "timeout": 5, "max_files": 20}

    async def fake_detailed(cfg, name, args, timeout=None):
        if seen is not None:
            seen.append((name, args))
        return result, error

    monkeypatch.setattr(gc, "_config", fake_config)
    monkeypatch.setattr(gc, "_call_tool_detailed", fake_detailed)


def test_change_set_passes_repo_and_names_it_in_errors(monkeypatch):
    seen = []
    _patch_detailed(monkeypatch, result=_cs("a.ts", "s1"), seen=seen)
    asyncio.run(gc.change_set("feat/x", "master", repo="web_app"))
    assert seen == [("guardian_change_set", {"target": "feat/x", "base": "master", "repo": "web_app"})]

    _patch_detailed(monkeypatch, error="找不到分支或 commit：feat/x")
    with pytest.raises(gc.ChangeSetUnavailable, match="^web_app：找不到分支"):
        asyncio.run(gc.change_set("feat/x", repo="web_app"))


def test_change_set_without_repo_keeps_old_call(monkeypatch):
    """不指定仓库时不带 repo 参数：兼容只认单仓库的老 envoy。"""
    seen = []
    _patch_detailed(monkeypatch, result=_cs("a.ts", "s1"), seen=seen)
    asyncio.run(gc.change_set("feat/x"))
    assert seen[0][1] == {"target": "feat/x", "base": "master"}


def test_list_repos(monkeypatch):
    repos = [{"name": "service_api", "changeSet": True, "graphReady": True}]
    _patch_detailed(monkeypatch, result={"repos": repos})
    assert asyncio.run(gc.list_repos()) == repos

    _patch_detailed(monkeypatch, result={"text": "unknown tool"})
    with pytest.raises(gc.ChangeSetUnavailable, match="guardian_repos"):
        asyncio.run(gc.list_repos())


def test_graph_browse_passes_repo_and_reports_reasons(monkeypatch):
    seen = []
    _patch_detailed(monkeypatch, result={"matches": [], "total": 0}, seen=seen)
    assert asyncio.run(gc.graph_browse("web_app", {"action": "search", "query": "Order"})) == {"matches": [], "total": 0}
    assert seen == [("guardian_graph", {"action": "search", "query": "Order", "repo": "web_app"})]

    _patch_detailed(monkeypatch, error="仓库 web_app 的图谱还在加载（envoy 刚启动），稍后重试")
    with pytest.raises(gc.ChangeSetUnavailable, match="还在加载"):
        asyncio.run(gc.graph_browse("web_app", {"action": "node", "iri": "x"}))

    _patch_detailed(monkeypatch, error="Guardian 协议错误：{'code': -32602, 'message': 'Tool guardian_graph not found'}")
    with pytest.raises(gc.ChangeSetUnavailable, match="envoy 版本过旧"):
        asyncio.run(gc.graph_browse("web_app", {"action": "search", "query": "a"}))


# ── 合并变更集 ────────────────────────────────────────────────────────────────────
def test_merge_prefixes_repo_so_same_paths_do_not_collide():
    s = code_change_static.extract_from_change_sets(
        [("backend", _cs("src/index.ts", "b1")), ("web", _cs("src/index.ts", "w1"))])
    by = {f.path: f for f in s.changed_files}
    assert set(by) == {"backend:src/index.ts", "web:src/index.ts"}
    assert by["web:src/index.ts"].repo == "web"
    assert by["web:src/index.ts"].repo_path == "src/index.ts"   # 查图谱用原始路径
    assert by["web:src/index.ts"].diff.startswith("# 仓库：web\n")
    assert "# 仓库：backend" in s.bounded_diff and "# 仓库：web" in s.bounded_diff
    assert s.total_files == 2
    assert s.ranges == ["backend: origin/master…b1", "web: origin/master…w1"]


def test_single_repo_merge_keeps_plain_paths():
    s = code_change_static.extract_from_change_sets([("web", _cs("src/a.ts", "w1"))])
    f = s.changed_files[0]
    assert f.path == "src/a.ts" and f.repo == "web" and f.repo_path == "src/a.ts"
    assert s.head_sha == "w1" and s.base == "origin/master"


def test_prompt_lists_every_repo_range():
    s = code_change_static.extract_from_change_sets(
        [("backend", _cs("a.java", "b1")), ("web", _cs("a.vue", "w1"))])
    prompt = code_impact_runner._build_prompt(s, mr_id=None, requirement_context=None)
    assert "跨 2 个仓库" in prompt and "backend: origin/master…b1" in prompt
    assert "backend:a.java" in prompt


# ── 存量依赖面：按仓库查各自图谱 ─────────────────────────────────────────────────
def _patch_impact(monkeypatch, by_repo: dict):
    calls = []

    async def fake_impact_of(paths, new_paths=None, repo=None):
        calls.append((repo, paths))
        return by_repo.get(repo)

    monkeypatch.setattr(gc, "impact_of", fake_impact_of)
    return calls


def test_impact_queries_each_repo_with_its_own_paths(monkeypatch):
    s = code_change_static.extract_from_change_sets(
        [("backend", _cs("a.java", "b1")), ("web", _cs("a.vue", "w1"))])
    calls = _patch_impact(monkeypatch, {
        "backend": {"items": [{"path": "a.java", "graph_status": "leaf", "dependents": []}], "queried": 1, "total": 1},
        "web": {"items": [], "queried": 1, "total": 1, "unavailable_reason": "图谱中查不到"},
    })
    res = asyncio.run(code_impact_runner._guardian_impact(s))
    assert sorted(calls) == [("backend", ["a.java"]), ("web", ["a.vue"])]  # 原始路径，各查各的
    assert [it["path"] for it in res["items"]] == ["backend:a.java"]
    assert res["unavailable_repos"] == {"web": "图谱中查不到"}
    section = code_impact_runner._guardian_section(res)
    assert "仓库 web：图谱中查不到" in section                 # 没图谱的仓库如实告知，不当无依赖


def test_impact_all_repos_unavailable(monkeypatch):
    s = code_change_static.extract_from_change_sets(
        [("backend", _cs("a.java", "b1")), ("web", _cs("a.vue", "w1"))])
    _patch_impact(monkeypatch, {})  # 全部调用失败
    assert asyncio.run(code_impact_runner._guardian_impact(s)) is None


def test_impact_single_repo_passes_repo_through(monkeypatch):
    s = code_change_static.extract_from_change_sets([("web", _cs("a.vue", "w1"))])
    calls = _patch_impact(monkeypatch, {"web": {"items": [], "queried": 1, "total": 1}})
    asyncio.run(code_impact_runner._guardian_impact(s))
    assert calls == [("web", ["a.vue"])]


# ── 请求校验 / 汇总 / 缓存键 ─────────────────────────────────────────────────────
def test_validate_targets():
    ok = [RepoTarget(name="a", target_branch="f"), RepoTarget(name="b", commit_id="abc")]
    assert _validate_targets(ok) == ok
    with pytest.raises(HTTPException, match="仓库重复"):
        _validate_targets([RepoTarget(name="a", target_branch="f"), RepoTarget(name="a", target_branch="g")])
    with pytest.raises(HTTPException, match="必须填目标分支或 commit"):
        _validate_targets([RepoTarget(name="a")])


def test_targets_summary():
    same = [RepoTarget(name="a", target_branch="f"), RepoTarget(name="b", target_branch="f")]
    assert _targets_summary(same) == ("a、b", "master", "f")
    mixed = [RepoTarget(name="a", target_branch="f", base_branch="dev"), RepoTarget(name="b", target_branch="g")]
    assert _targets_summary(mixed) == ("a、b", "多个基准", "多个分支")


def test_combined_head_is_order_independent_and_tracks_commits():
    a, b = ("a", _cs("x", "s1")), ("b", _cs("y", "s2"))
    key = _combined_head([a, b])
    assert key.startswith("g:") and len(key) <= 60
    assert _combined_head([b, a]) == key
    assert _combined_head([a, ("b", _cs("y", "s3"))]) != key  # 任一仓库有新提交，缓存键就变


def test_combined_source_aggregates_warnings():
    src = _combined_source([("a", _cs("x", "s1", truncated=True)), ("b", _cs("y", "s2", fetch_error="auth"))])
    assert src["files"] == 2 and src["diff_truncated"] is True
    assert src["fetch_error"] == "b：auth"
    assert [r["name"] for r in src["repos"]] == ["a", "b"]
