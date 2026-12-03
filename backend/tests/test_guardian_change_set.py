"""代码由 Guardian 提供：变更集客户端、变更集解析、仓库登记去凭证。"""
import asyncio

import pytest

from app.routers.business_repos import strip_credentials
from app.services import code_change_static, guardian_client as gc

DIFF = (
    "diff --git a/src/views/a.vue b/src/views/a.vue\n"
    "--- a/src/views/a.vue\n+++ b/src/views/a.vue\n@@ -1 +1 @@\n-old\n+new\n"
    "diff --git a/src/设备.ts b/src/设备.ts\nnew file mode 100644\n"
    "--- /dev/null\n+++ b/src/设备.ts\n@@ -0,0 +1 @@\n+export const d = 1\n"
)
CS = {
    "product": "merchant-device-center", "repo": "http://h:82/x.git", "base": "origin/master",
    "headSha": "abc123", "mergeBase": "def456", "diff": DIFF, "diffBytes": len(DIFF), "diffTruncated": True,
    "files": [
        {"path": "src/views/a.vue", "status": "M", "additions": 1, "deletions": 1},
        {"path": "src/设备.ts", "status": "A", "additions": 1, "deletions": 0},
        # diff 超上限被 Guardian 截掉的文件：只在清单里
        {"path": "src/services/api/BOSSApi.ts", "status": "M", "additions": 40, "deletions": 3},
    ],
}


def _patch(monkeypatch, *, cfg=True, result=None, error=None):
    async def fake_config():
        return {"base_url": "http://g", "pat": "p", "timeout": 5, "max_files": 20} if cfg else None

    async def fake_detailed(cfg, name, args, timeout=None):
        assert name == "guardian_change_set"
        return result, error

    monkeypatch.setattr(gc, "_config", fake_config)
    monkeypatch.setattr(gc, "_call_tool_detailed", fake_detailed)


def test_change_set_returns_guardian_result(monkeypatch):
    _patch(monkeypatch, result=CS)
    assert asyncio.run(gc.change_set("feat/x"))["headSha"] == "abc123"


def test_change_set_not_configured_says_so(monkeypatch):
    _patch(monkeypatch, cfg=False)
    with pytest.raises(gc.ChangeSetUnavailable, match="Guardian 未启用"):
        asyncio.run(gc.change_set("feat/x"))


def test_change_set_passes_guardian_error_through(monkeypatch):
    _patch(monkeypatch, error="找不到分支或 commit：feat/x")
    with pytest.raises(gc.ChangeSetUnavailable, match="找不到分支"):
        asyncio.run(gc.change_set("feat/x"))


def test_change_set_rejects_old_envoy(monkeypatch):
    _patch(monkeypatch, result={"text": "unknown tool"})
    with pytest.raises(gc.ChangeSetUnavailable, match="格式不对"):
        asyncio.run(gc.change_set("feat/x"))


def test_tool_is_error_is_not_a_result(monkeypatch):
    """MCP isError：正文是错误说明，不能被当成结果（以前会被影响查询误读成「未查到依赖者」）。"""
    class Resp:
        status_code = 200
        text = 'data: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"GuardianError: 图谱未恢复"}],"isError":true}}'

    class Client:
        def __init__(self, **kw): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): ...
        async def post(self, *a, **kw): return Resp()

    monkeypatch.setattr(gc.httpx, "AsyncClient", Client)
    res, err = asyncio.run(gc._call_tool_detailed({"base_url": "u", "pat": "p", "timeout": 1}, "guardian_impact", {}))
    assert res is None and err == "图谱未恢复"


def test_extract_from_change_set_keeps_truncated_files():
    s = code_change_static.extract_from_change_set(CS)
    paths = {f.path: f for f in s.changed_files}
    assert set(paths) == {"src/views/a.vue", "src/设备.ts", "src/services/api/BOSSApi.ts"}
    assert paths["src/设备.ts"].status == "A"          # 中文路径从 diff 头正常解析
    assert paths["src/services/api/BOSSApi.ts"].diff == ""
    assert "src/services/api/BOSSApi.ts" in s.truncated_files  # 无 diff → 提示 LLM 证据不足
    assert s.head_sha == "abc123" and s.base == "origin/master"
    assert s.total_files == 3


def test_strip_credentials():
    assert strip_credentials("http://u:p@203.0.113.24:82/a/b.git") == "http://203.0.113.24:82/a/b.git"
    assert strip_credentials("https://git.example.test/a/b.git?token=secret&ref=main") == (
        "https://git.example.test/a/b.git?ref=main"
    )
    assert strip_credentials("http://u@h/x.git") == "http://h/x.git"
    assert strip_credentials("git@h:a/b.git") == "git@h:a/b.git"  # ssh 写法不动
