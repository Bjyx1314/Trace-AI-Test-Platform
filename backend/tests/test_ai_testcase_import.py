from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.models import Project
from app.routers import testcases
from app.schemas import AiTestCaseImportRequest, TestCaseOut as CaseOutSchema


def _request(**overrides) -> AiTestCaseImportRequest:
    payload = {
        "requirement_name": "订单需求",
        "cases": [{
            "title": "提交订单成功",
            "scenario": "登录用户购买库存充足的商品",
            "preconditions": ["用户已登录"],
            "steps": [
                {"action": "选择商品并提交订单", "expected": "订单创建成功"},
            ],
            "priority": "P1",
            "modules": ["订单", "订单", ""],
            "platforms": ["web"],
        }],
    }
    payload.update(overrides)
    return AiTestCaseImportRequest.model_validate(payload)


def test_ai_import_schema_is_simple_and_normalizes_text():
    body = _request()
    case = body.cases[0]

    assert case.title == "提交订单成功"
    assert case.scenario == "登录用户购买库存充足的商品"
    assert case.modules == ["订单"]
    assert case.steps[0].action == "选择商品并提交订单"
    assert body.project_id is None
    assert body.requirement_id is None
    assert body.requirement_name == "订单需求"
    assert "requirement_title" in CaseOutSchema.model_json_schema()["properties"]


def test_ai_import_requires_non_blank_requirement_name():
    schema = AiTestCaseImportRequest.model_json_schema()
    assert "requirement_name" in schema["required"]

    with pytest.raises(ValidationError):
        _request(requirement_name=None)
    with pytest.raises(ValidationError):
        _request(requirement_name="   ")


def test_ai_import_accepts_500_cases_but_rejects_501():
    item = {
        "title": "批量导入用例",
        "scenario": "验证批量导入上限",
        "steps": [{"action": "提交用例"}],
    }

    accepted = _request(cases=[item] * 500)
    assert len(accepted.cases) == 500
    with pytest.raises(ValidationError):
        _request(cases=[item] * 501)


def test_file_import_rejects_blank_requirement_name_before_parsing():
    import asyncio

    with pytest.raises(HTTPException) as exc:
        asyncio.run(testcases.import_testcases(
            file=object(),
            project_id="project-1",
            requirement_name="   ",
            requirement_id=None,
            db=object(),
            current_user={"name": "导入人"},
        ))

    assert exc.value.status_code == 422
    assert exc.value.detail == "归属需求名称不能为空"


def test_ai_import_conversion_does_not_generate_anchors_or_covered_items():
    project = Project(id="project-1", name="TraceAI", case_id_prefix="TAI", product_line="demo")

    data = testcases._ai_import_case_data(_request().cases[0], project, None, "订单需求")

    assert data["steps"] == [{"seq": 1, "action": "选择商品并提交订单", "expected": "订单创建成功"}]
    assert all("check_points" not in step for step in data["steps"])
    assert data["covered_items"] == []
    assert data["expected_result"] == "订单创建成功"
    assert data["reason"] == "登录用户购买库存充足的商品"
    assert data["requirement_id"] is None
    assert data["requirement_name"] == "订单需求"
    assert data["in_library"] is True


def test_ai_import_resolves_internal_default_project_when_project_is_omitted():
    project = Project(id="project-1", name="默认项目", case_id_prefix="ZN")

    class _Result:
        def scalar_one_or_none(self):
            return project

    class _Db:
        async def execute(self, _query):
            return _Result()

    import asyncio
    resolved = asyncio.run(testcases._resolve_ai_import_project(_Db(), None))

    assert resolved is project


def test_ai_import_endpoint_creates_library_case_with_requirement_name_only(monkeypatch):
    project = Project(id="project-1", name="TraceAI", case_id_prefix="TAI", product_line="demo")

    class _Scalars:
        def all(self):
            return []

    class _Result:
        def scalars(self):
            return _Scalars()

    class _Db:
        def __init__(self):
            self.added = []
            self.committed = False

        async def execute(self, _query):
            return _Result()

        def add(self, value):
            self.added.append(value)

        async def flush(self):
            for index, value in enumerate(self.added, start=1):
                if not value.id:
                    value.id = f"case-{index}"

        async def commit(self):
            self.committed = True

    ids = iter(["TC-QLX-0001"])

    async def _case_id(_db, _project):
        return next(ids)

    async def _log(*_args, **_kwargs):
        return None

    async def _project(_db, _project_id):
        assert _project_id is None
        return project

    monkeypatch.setattr(testcases, "_generate_case_id", _case_id)
    monkeypatch.setattr(testcases, "_write_log", _log)
    monkeypatch.setattr(testcases, "_resolve_ai_import_project", _project)
    db = _Db()

    import asyncio
    result = asyncio.run(testcases.ai_import_testcases(
        _request(), db=db, current_user={"name": "AI 调用人"},
    ))

    assert result["created"] == 1
    assert result["skipped"] == 0
    assert result["requirement_id"] is None
    assert result["requirement_name"] == "订单需求"
    assert result["requirement_title"] == "订单需求"
    assert result["cases"][0]["case_id"] == "TC-QLX-0001"
    assert db.committed is True
    assert len(db.added) == 1
    assert db.added[0].requirement_id is None
    assert db.added[0].requirement_name == "订单需求"
    assert db.added[0].in_library is True


def test_ai_import_endpoint_skips_duplicate_title(monkeypatch):
    project = Project(id="project-1", name="TraceAI", case_id_prefix="TAI")

    class _Result:
        def scalars(self):
            return SimpleNamespace(all=lambda: ["提交订单成功"])

    class _Db:
        committed = False

        async def execute(self, _query):
            return _Result()

        def add(self, _value):
            raise AssertionError("重复用例不应写库")

        async def commit(self):
            self.committed = True

    db = _Db()
    async def _project(_db, _project_id):
        return project

    monkeypatch.setattr(testcases, "_resolve_ai_import_project", _project)
    import asyncio
    result = asyncio.run(testcases.ai_import_testcases(
        _request(), db=db, current_user={"name": "AI 调用人"},
    ))

    assert result["created"] == 0
    assert result["skipped"] == 1
    assert result["cases"][0]["reason"] == "同归属需求下已存在同名用例"
    assert db.committed is True
