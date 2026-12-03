from __future__ import annotations
from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator


# ── Project ────────────────────────────────────────────────────────────────
class ProjectCreate(BaseModel):
    name: str
    description: Optional[str] = None
    product_line: Optional[str] = None
    case_id_prefix: str = "CASE"
    feishu_webhook: Optional[str] = None
    feishu_doc_url: Optional[str] = None
    # 飞书项目(Meego)生产缺陷同步配置(留空则不启用)
    feishu_project_space_id: Optional[str] = None
    feishu_project_rootcause_field: Optional[str] = None
    feishu_project_defect_filter: Optional[dict] = None
    ci_gate_enabled: bool = False
    pass_rate_threshold: float = 80.0


class ProjectOut(ProjectCreate):
    id: str
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# ── Requirement ────────────────────────────────────────────────────────────
class ConfirmationPoint(BaseModel):
    point_id: str
    content: str
    status: str = "pending_confirmation"  # pending_confirmation / confirmed
    confirmation: Optional[str] = None
    no_confirmation_needed: bool = False


class IssuePoint(BaseModel):
    issue_id: str
    description: str  # 需求文档原文中有争议/表述不清的内容片段（原文引用）
    feature: Optional[str] = None  # 所属「二级功能」名(粗粒度)，用例按此归类分组；同一功能块的问题点共用
    module: Optional[str] = None  # 内部使用：供Agent2选择modules，不在UI展示
    platforms: list[str] = Field(default_factory=list)  # 内部使用：供Agent2选择platforms/case_type，不在UI展示
    confirmation_points: list[ConfirmationPoint] = Field(default_factory=list)


class AnalysisResult(BaseModel):
    source_req_id: Optional[str] = None
    product_line: Optional[str] = None
    issue_points: list[IssuePoint] = Field(default_factory=list)


class RequirementCreate(BaseModel):
    project_id: str
    title: str
    content: str
    product_line: Optional[str] = None
    iteration: Optional[str] = None
    source: str = "manual"


class RequirementOut(RequirementCreate):
    id: str
    status: str
    attachment_path: Optional[str] = None
    analysis_result: Optional[dict[str, Any]] = None
    analysis_confirmation: Optional[str] = None
    source_record_id: Optional[str] = None
    owner_name: Optional[str] = None
    participant_names: list[str] = Field(default_factory=list)
    slice_count: int = 0  # 该需求的「负责范围」数(不含默认全文)；>0 时列表行才可展开看切片
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


class RequirementUpdate(BaseModel):
    analysis_confirmation: Optional[str] = None


# ── RequirementSlice（需求切片：多人多范围）────────────────────────────────────
class SliceCreate(BaseModel):
    scope_label: str = "全文"
    scope_text: Optional[str] = None
    scope_image_tokens: Optional[list[str]] = None
    owner_name: Optional[str] = None


class SliceUpdate(BaseModel):
    scope_label: Optional[str] = None
    scope_text: Optional[str] = None
    scope_image_tokens: Optional[list[str]] = None
    owner_name: Optional[str] = None


class SliceOut(BaseModel):
    id: str
    requirement_id: str
    owner_name: Optional[str] = None
    scope_label: str
    scope_text: Optional[str] = None
    scope_image_tokens: Optional[list[str]] = None
    analysis_result: Optional[dict[str, Any]] = None
    analysis_confirmation: Optional[str] = None
    status: str
    is_default: bool
    has_pending: bool = False  # 是否有「上次分析后新追加、尚未分析」的增量范围
    appended: bool = True       # 「加入我的范围」时本次圈选是否真正追加(False=已在范围内被去重跳过)
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


class ConfirmationPointUpdate(BaseModel):
    confirmation: Optional[str] = None
    no_confirmation_needed: bool = False


class FeishuLinkSyncRequest(BaseModel):
    link: str


# ── TestCase ───────────────────────────────────────────────────────────────
class TestStep(BaseModel):
    seq: int
    action: str
    expected: str = ""
    check_points: Optional[list[str]] = None  # 步骤级可核对判定锚点


class CoveredItem(BaseModel):
    """质量判断单元（方案 7.2）。内嵌 TestCase.covered_items，字段宽松容错。"""
    item_id: Optional[str] = None
    name: str
    object: Optional[str] = None
    action: Optional[str] = None
    expected: Optional[str] = None
    scenario_type: Optional[str] = None
    risk_tags: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    matched_rules: list[str] = Field(default_factory=list)
    priority: Optional[str] = None
    reason: Optional[str] = None
    coverage_status: Optional[str] = None  # not_covered/covered/failed
    source_issue_id: Optional[str] = None
    model_config = {"extra": "allow"}


class TestCaseCreate(BaseModel):
    project_id: str
    requirement_id: Optional[str] = None
    requirement_name: Optional[str] = None
    product_line: Optional[str] = None
    source_req_id: Optional[str] = None
    modules: list[str] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=list)
    title: str
    priority: str = "P2"  # P0/P1/P2
    preconditions: list[str] = Field(default_factory=list)
    steps: list[TestStep] = Field(default_factory=list)
    expected_result: Optional[str] = None
    source_issue_point: Optional[str] = None
    secondary_feature: Optional[str] = None  # 二级功能分组(从需求原文提取，脑图中间层)
    case_type: str = "ui"  # ui/api
    tags: Optional[list[str]] = None
    # ── AI 质量闭环覆盖项 ──
    covered_items: Optional[list[CoveredItem]] = None
    sources: Optional[list[str]] = None
    risk_tags: Optional[list[str]] = None
    reason: Optional[str] = None


class TestCaseOut(TestCaseCreate):
    id: str
    case_id: str
    matched_rules: Optional[list[str]] = None
    affected_page_nodes: Optional[list] = None
    affected_api_nodes: Optional[list] = None
    regression_flag: Optional[str] = None
    regression_impact_id: Optional[str] = None
    last_status: str
    script: Optional[str] = None
    script_path: Optional[str] = None
    script_status: str
    is_automated: bool = False
    in_library: bool = False
    review_status: Optional[str] = None
    similar_case_id: Optional[str] = None
    similar_case_case_id: Optional[str] = None  # computed: similar case's display ID
    similar_case_title: Optional[str] = None    # computed: similar case's title
    requirement_title: Optional[str] = None     # computed: 归属需求标题
    deleted_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


class AiTestCaseStepInput(BaseModel):
    """AI 导入用例的普通操作步骤；不接收平台内部判定锚点。"""
    action: str = Field(min_length=1, max_length=2000)
    expected: str = Field(default="", max_length=4000)

    @field_validator("action")
    @classmethod
    def strip_action(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("操作步骤不能为空")
        return value

    @field_validator("expected")
    @classmethod
    def strip_expected(cls, value: str) -> str:
        return value.strip()


class AiTestCaseInput(BaseModel):
    """给外部 AI 使用的精简用例结构。"""
    title: str = Field(min_length=1, max_length=500)
    scenario: str = Field(min_length=1, max_length=5000, description="清楚描述本用例覆盖的业务场景")
    preconditions: list[str] = Field(default_factory=list)
    steps: list[AiTestCaseStepInput] = Field(min_length=1, max_length=100)
    expected_result: Optional[str] = Field(default=None, max_length=5000)
    priority: Literal["P0", "P1", "P2"] = "P2"
    case_type: Literal["ui", "api"] = "ui"
    modules: list[str] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=list)

    @field_validator("title", "scenario")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("不能为空")
        return value

    @field_validator("expected_result")
    @classmethod
    def strip_optional_text(cls, value: Optional[str]) -> Optional[str]:
        value = value.strip() if value else None
        return value or None

    @field_validator("preconditions", "modules", "platforms")
    @classmethod
    def clean_text_list(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))


class AiTestCaseImportRequest(BaseModel):
    project_id: Optional[str] = Field(
        default=None, description="兼容项：不传时自动使用平台当前默认项目",
    )
    requirement_name: str = Field(
        min_length=1, max_length=500, description="必填：归属需求名称；不要求该需求已导入平台",
    )
    requirement_id: Optional[str] = Field(default=None, description="可选兼容项：平台已有需求 UUID")
    cases: list[AiTestCaseInput] = Field(
        min_length=1,
        max_length=500,
        description="单次最多导入 500 条；更大批次请拆分请求，避免整批事务失败",
    )
    deduplicate_by_title: bool = Field(default=True, description="同归属需求名称下标题相同则跳过")

    model_config = {
        "json_schema_extra": {
            "example": {
                "requirement_name": "订单需求",
                "deduplicate_by_title": True,
                "cases": [{
                    "title": "提交订单：库存充足时创建成功",
                    "scenario": "登录用户购买有库存的普通商品并提交订单",
                    "preconditions": ["用户已登录", "商品库存大于购买数量"],
                    "steps": [
                        {"action": "进入商品详情页，选择数量 1 并点击立即购买", "expected": "进入订单确认页"},
                        {"action": "确认收货地址并提交订单", "expected": "订单创建成功并展示订单号"},
                    ],
                    "expected_result": "订单状态为待支付，库存扣减 1",
                    "priority": "P1",
                    "case_type": "ui",
                    "modules": ["订单"],
                    "platforms": ["web"],
                }],
            }
        }
    }

    @field_validator("requirement_name")
    @classmethod
    def strip_requirement_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("归属需求名称不能为空")
        return value


class AiTestCaseImportItem(BaseModel):
    status: Literal["created", "skipped"]
    title: str
    id: Optional[str] = None
    case_id: Optional[str] = None
    reason: Optional[str] = None


class AiTestCaseImportResponse(BaseModel):
    status: str = "ok"
    created: int
    skipped: int
    requirement_id: Optional[str] = None
    requirement_name: Optional[str] = None
    requirement_title: Optional[str] = None
    cases: list[AiTestCaseImportItem]


class CaseReviewAction(BaseModel):
    action: str  # "keep" | "update_existing"


class BatchCaseReviewAction(BaseModel):
    case_ids: list[str]
    action: str  # "keep" | "update_existing"


class BatchNoConfirmRequest(BaseModel):
    point_ids: list[str]


class PlatformsConfirmRequest(BaseModel):
    requirement_id: str
    slice_id: Optional[str] = None
    platforms: list[str]


# ── Execution ──────────────────────────────────────────────────────────────
class ExecutionCreate(BaseModel):
    project_id: str
    name: str
    trigger: str = "manual"
    case_ids: Optional[list[str]] = None
    requirement_id: Optional[str] = None
    run_mode: str = "fresh"  # fresh=执行后通过则生成/更新脚本; automated=运行已有脚本不更新
    # PC web 执行的账号覆盖：{端名: {role} 选已配账号 | {username,password,tenant_name?} 临时账号(用完即弃,不入框架)}
    account_overrides: Optional[dict] = None
    # 批内按功能块排序(操作先于查询)。仅需求详情批量执行传 True；用例库执行不传。
    reorder: bool = False
    # App 真机执行的目标设备 serial：指定则派发到该真机的执行机 worker；不传则走公共默认设备兜底。
    target_device: Optional[str] = None
    # PC/Web 执行环境：sit(默认) / dev。决定 base_url 取哪个环境的地址；缺该环境地址的端回退 SIT。
    env: str = "sit"
    # App 换测试包：{app端名: 包版本id}。执行前按 app 解析下载链接，推到真机先卸旧包再装新包；不传=不换包。
    package_overrides: Optional[dict] = None
    # App 自动登录：{app端key: {env(选环境名), account(手机号), tenant(期望租户,Android App), label(端名)}}。
    # 装包后跑用例前按端配方 AI 视觉登录；验证码固定 768235。不传=不自动登录。
    app_login: Optional[dict] = None


class BlockingReason(BaseModel):
    rule: str
    message: str
    severity: str = "block"  # block / warn


class CIGateResult(BaseModel):
    releasable: bool
    blocking_reasons: list[BlockingReason] = Field(default_factory=list)


class ExecutionOut(BaseModel):
    id: str
    project_id: str
    name: str
    trigger: str
    status: str
    total: int
    passed: int
    failed: int
    skipped: int
    pass_rate: float
    duration_ms: int
    ci_gate_result: Optional[dict[str, Any]] = None
    error_message: Optional[str] = None
    created_at: datetime
    finished_at: Optional[datetime] = None
    model_config = {"from_attributes": True}


# ── TestResult ─────────────────────────────────────────────────────────────
class TestResultOut(BaseModel):
    id: str
    execution_id: str
    test_case_id: str
    status: str
    duration_ms: int
    error_message: Optional[str] = None
    screenshot_url: Optional[str] = None
    api_trace: Optional[dict[str, Any]] = None
    ui_trace: Optional[list[Any]] = None
    failure_type: Optional[str] = None
    ai_diagnosis: Optional[dict[str, Any]] = None
    repair_suggestion: Optional[str] = None
    defect_status: str
    # ── AI 质量闭环覆盖项级执行证据 ──
    checked_points: Optional[list[Any]] = None
    actual_visited_pages: Optional[list[Any]] = None
    actual_api_calls: Optional[list[Any]] = None
    created_at: datetime
    model_config = {"from_attributes": True}


class DefectReviewUpdate(BaseModel):
    defect_status: str  # confirmed / ignored / pending_review


# ── Defect ─────────────────────────────────────────────────────────────────
class DefectOut(BaseModel):
    id: str
    test_result_id: str
    execution_id: str
    test_case_id: str
    requirement_id: Optional[str] = None       # 关联需求（由 test_case 派生）
    requirement_title: Optional[str] = None
    title: str
    severity: str
    confidence: str
    status: str
    draft_ticket: Optional[dict[str, Any]] = None
    feishu_ticket_id: Optional[str] = None
    external_ticket_id: Optional[str] = None
    external_ticket_url: Optional[str] = None
    duplicate_of_defect_id: Optional[str] = None
    # ── AI 质量闭环：逃逸缺陷回溯 ──
    source: Optional[str] = None  # execution/production/manual
    covered_item_ids: Optional[list[Any]] = None
    retrospect: Optional[dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


class DefectUpdate(BaseModel):
    status: Optional[str] = None  # draft(待复核)/confirmed(待处理)/ignored,duplicate(无需处理)/ticket_created
    severity: Optional[str] = None  # 缺陷等级（取枚举 category=severity）
    duplicate_of_defect_id: Optional[str] = None
    title: Optional[str] = None  # 复核时可编辑标题
    draft_ticket: Optional[dict[str, Any]] = None  # 复核时可编辑缺陷草稿(摘要/复现步骤等)


# ── Enum ───────────────────────────────────────────────────────────────────
class EnumCreate(BaseModel):
    category: str
    key: str
    label: str
    parent_key: Optional[str] = None
    sort_order: int = 0
    is_active: Optional[bool] = None  # 启用/停用；None=不改动（仅在明确切换启用状态时传）


class EnumOut(EnumCreate):
    id: str
    is_active: bool
    created_at: datetime
    model_config = {"from_attributes": True}


# ── Quality Gate Config ───────────────────────────────────────────────────
class QualityGateConfigOut(BaseModel):
    id: str
    project_id: str
    overall_pass_rate_threshold: float
    enable_overall_pass_rate_gate: bool
    p1_failure_threshold: int
    enable_p1_failure_gate: bool
    pass_rate_wow_drop_threshold: float
    coverage_threshold: float
    release_policy: str = "advisory"  # advisory/warn/block
    model_config = {"from_attributes": True}


class QualityGateConfigUpdate(BaseModel):
    overall_pass_rate_threshold: Optional[float] = None
    enable_overall_pass_rate_gate: Optional[bool] = None
    p1_failure_threshold: Optional[int] = None
    enable_p1_failure_gate: Optional[bool] = None
    pass_rate_wow_drop_threshold: Optional[float] = None
    coverage_threshold: Optional[float] = None
    release_policy: Optional[str] = None


# ── Page Structure Cache（7.3）─────────────────────────────────────────────
class PageElement(BaseModel):
    name: str
    selector: str
    type: str = "unknown"  # input/button/link/...


class PageRegion(BaseModel):
    name: str
    selector: str
    elements: list[PageElement] = Field(default_factory=list)


# ── Agent4/Agent5 tool_use 输出 ────────────────────────────────────────────
class RepairSuggestion(BaseModel):
    root_cause: str
    fix_type: str  # selector_change/timing/data/environment/logic/unknown
    failure_type: str  # script_error/env_error/real_defect
    suggestion: str
    fixed_script: Optional[str] = None


class DefectDraft(BaseModel):
    is_real_defect: bool
    severity: str  # 缺陷等级，取枚举 category=severity（1级-致命/2级-严重/3级-一般/4级-轻微）
    confidence: str  # HIGH/MEDIUM/LOW
    title: str
    summary: str
    type: str  # functional/ui/performance/security/compatibility/other
    reproduction_steps: list[str] = Field(default_factory=list)
    affected_scope: str = ""


# ── Agent Pipeline ─────────────────────────────────────────────────────────
class PipelineRequest(BaseModel):
    requirement_id: str
    regenerate: bool = False
    scope_text: Optional[str] = None  # 仅针对选中的部分需求内容进行分析/生成；为空则用全文
    scope_image_tokens: Optional[list[str]] = None  # 选区内包含的图片 token(精确只发这些图)
    slice_id: Optional[str] = None  # 目标切片；为空或默认全文切片走需求级既有逻辑，非默认切片走切片级
    mode: Optional[str] = None  # 切片级分析/生成：full=全量(整段范围)，incremental=增量(仅新追加范围)；默认 full
    supplement: Optional[str] = None  # 人工补充需求点(选填)：随分析/生成一并交给 AI，用于补足识别遗漏


class PipelineStatus(BaseModel):
    requirement_id: str
    status: str
    message: str
    failed: bool = False  # 分析/生成是否刚失败(状态已回退，仅作提示，不是独立状态)
    cases_generated: int = 0
    scripts_generated: int = 0
