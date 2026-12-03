"""代码影响分析执行器（platform mode，方案 8.2/8.4；req 2/3/7 重构）。

**重构要点**：过去放 claude 用 `Bash(git *)/Grep/Glob` 满仓库自己找——违反「静态扫描为主、
LLM 只吃 changed diff」。现在改为：
- 变更清单 / 增删 / 分类 / 风险排序 / 大变更截断由 `code_change_static` 确定性算出；
- 本 runner 只把「结构化摘要 + 受限 bounded_diff + skill 方法论」拼进 prompt，
  `claude -p --output-format json` **不给任何仓库工具**（纯文本进、JSON 出）；
- 输入规模受控 → 相同 commit 可缓存（req 6，由 router 落地）、大变更自动限流（req 7）。

失败/超时不阻塞流程：异常时返回 status=failed、error_message，调用方照常继续。
"""
from __future__ import annotations
import json
from pathlib import Path

from app.config import settings
from app.agents.llm import get_provider
from app.services.code_change_static import StaticSummary

# code-impact LLM 输出预算（含推理 token；结构化影响分析可能较大，给足余量）
_CODE_IMPACT_MAX_TOKENS = 16000

_IMPACT_SYSTEM = (
    "你是资深测试架构师，对一次代码变更做「测试影响分析」。"
    "只依据我提供的结构化摘要 + 受限 diff + 存量依赖面作答，绝不臆造未提供的代码；证据不足处如实标注。"
    "按给定的函数参数结构输出。"
)

# 功能点变化类型。「无行为变化」(重构/格式/日志) 只给回归建议，不生成新用例。
CHANGE_TYPES = ("新增", "修改", "删除", "无行为变化")
NO_BEHAVIOR_CHANGE = "无行为变化"

# 方案 8.4 输出契约的精简 JSON Schema（platform mode）
IMPACT_SCHEMA = {
    "type": "object",
    "properties": {
        "schema_version": {"type": "string"},
        "analysis_mode": {"type": "string"},
        "change_summary": {
            "type": "object",
            "properties": {
                "mr_id": {"type": ["string", "null"]},
                "changed_files_count": {"type": "integer"},
                "feature_clusters": {"type": "array", "items": {"type": "string"}},
                "overall_risk": {"type": "string"},
            },
        },
        "changed_units": {"type": "array", "items": {"type": "object"}},
        "impact_scope": {
            "type": "object",
            "properties": {
                "affected_pages": {"type": "array", "items": {"type": "string"}},
                "affected_components": {"type": "array", "items": {"type": "string"}},
                "affected_apis": {"type": "array", "items": {"type": "string"}},
                "affected_services": {"type": "array", "items": {"type": "string"}},
                "affected_flows": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "array", "items": {"type": "object"}},
            },
        },
        # 功能点粒度的变化（用例生成的主输入）：每项一个业务可感知的变化点
        "changed_features": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "feature_id": {"type": "string", "description": "CF-1、CF-2… 顺序编号"},
                    "feature": {"type": "string", "description": "变化的功能点名称（业务语言，如『资源列表按区域筛选』）"},
                    "change_type": {"type": "string", "enum": list(CHANGE_TYPES)},
                    "before": {"type": "string", "description": "变化前的行为（新增类填『无』）"},
                    "after": {"type": "string", "description": "变化后的行为，写到可判定的具体程度（字段/取值/规则/文案）"},
                    "req_point_ref": {"type": ["string", "null"],
                                      "description": "对应需求功能点的 issue_id；对不上填 null（需求外变更）"},
                    "pages": {"type": "array", "items": {"type": "string"}},
                    "apis": {"type": "array", "items": {"type": "string"}},
                    "fields": {"type": "array", "items": {"type": "string"}},
                    "risk": {"type": "string", "description": "这个变化最可能出错的地方"},
                    "priority": {"type": "string", "enum": ["P0", "P1", "P2"]},
                    "evidence": {"type": "array", "items": {"type": "string"},
                                 "description": "diff 证据：file + hunk/相对位置"},
                },
                "required": ["feature_id", "feature", "change_type", "after"],
            },
        },
        # 受波及场景（回归主输入）：没直接改、但经存量依赖会走到改动代码的业务场景，行为应保持不变
        "affected_scenarios": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "scenario_id": {"type": "string", "description": "AS-1、AS-2… 顺序编号"},
                    "module": {"type": "string", "description": "业务模块（业务语言，如『维修工单』），不写类名"},
                    "scenario": {"type": "string",
                                 "description": "需回归的业务操作：在哪个功能里做什么、看什么结果；不得出现类名/文件名"},
                    "reason": {"type": "string", "description": "为什么受波及：哪个改动经哪个依赖者影响到它"},
                    "feature_refs": {"type": "array", "items": {"type": "string"},
                                     "description": "由哪些功能点变化波及（changed_features 的 feature_id）"},
                    "via": {"type": "array", "items": {"type": "string"},
                            "description": "依赖链，如『src/apis/deviceList/index.ts → src/views/deviceList/index.vue』"},
                    "expected": {"type": "string", "description": "该场景应保持的可观察结果（页面元素/字段/状态）"},
                    "priority": {"type": "string", "enum": ["P0", "P1", "P2"]},
                },
                "required": ["scenario_id", "module", "scenario", "reason", "expected"],
            },
        },
        "logic_changes": {"type": "array", "items": {"type": "object"}},
        "risk_assessment": {"type": "array", "items": {"type": "object"}},
        "suggested_validation_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "string"},
                    "object": {"type": "string", "description": "被验证对象，按页面/入口/业务对象归一（如『资源列表』）"},
                    "action": {"type": "string", "description": "对该对象的动作（如『按区域筛选』）"},
                    "expected": {"type": "string", "description": "可判定的预期结果"},
                    "scenario_type": {"type": "string", "enum": ["正常路径", "边界", "异常"]},
                    "feature_ref": {"type": ["string", "null"], "description": "对应 changed_features 的 feature_id"},
                    "priority": {"type": "string"},
                    "source": {"type": "string"},
                    "reason": {"type": "string"},
                    "affected_pages": {"type": "array", "items": {"type": "string"}},
                    "affected_apis": {"type": "array", "items": {"type": "string"}},
                    "risk_tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["item", "object", "action", "expected", "priority"],
            },
        },
        "entry_coverage_matrix": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["schema_version", "changed_features", "impact_scope", "suggested_validation_items"],
}

# 1.1：需回归范围加 module/expected、业务语言约束、依赖者 Controller 的前端调用方。改提示词/口径就升版，旧缓存不再复用
# 1.2：不再输出待确认问题
# 1.3：Guardian 能把常量前缀/Feign 接口上的接口对上前端调用，Controller 追溯名额翻倍——旧结果缺这些入口
_SCHEMA_VERSION = "1.3"
SCHEMA_VERSION = _SCHEMA_VERSION

# 受影响文件数达到这个量才提示「按核心文件对待」（文件数，不是含符号的下游节点数）
_WIDE_IMPACT_FILES = 20


def _skill_dir() -> Path:
    base = Path(settings.skills_dir)
    if not base.is_absolute():
        base = (Path.cwd() / base).resolve()
    return base / "code-change-test-impact"


def _load_skill_methodology() -> str:
    """读入 skill 方法论文本并按预算截断（装 prompt，不再让 LLM 去磁盘 Read）。

    只装 SKILL.md + reference.md（六步工作流 + 风险启发 + 入口覆盖矩阵），
    examples/maven-guide 略过以省 token；总量受 code_impact_skill_budget_chars 限制。
    """
    skill = _skill_dir()
    budget = settings.code_impact_skill_budget_chars
    chunks: list[str] = []
    for fname in ("SKILL.md", "reference.md"):
        fp = skill / fname
        if fp.exists():
            try:
                chunks.append(f"# {fname}\n" + fp.read_text(encoding="utf-8"))
            except OSError:
                pass
    if not chunks:
        return (
            "方法论（内置兜底）：先辨变更类型→定影响面（页面/组件/接口/服务/流程）→"
            "列逻辑变化与关注点→评风险等级→给带优先级的建议覆盖项。"
            "无搜索证据不得声称调用方覆盖完整。"
        )
    text = "\n\n".join(chunks)
    return text[:budget] + ("\n…（方法论已按预算截断）" if len(text) > budget else "")


def _guardian_section(gimpact: dict | None) -> str:
    """把 Guardian 合入态图谱的「存量依赖面」渲染成 prompt 段。None=不可用，如实标注让 LLM 别当有。"""
    if not gimpact or not gimpact.get("items"):
        reason = (gimpact or {}).get("unavailable_reason") or "图谱不可用/该仓未接入"
        return (
            "\n\n## 存量依赖面（Guardian 合入态图谱）\n"
            f"（{reason}——本次「谁依赖了改动代码」为 LLM 基于 diff 的**推断**，"
            "精度有限，跨仓调用方可能看不全；请对回归范围结论标注证据不足。）"
        )
    from app.services import guardian_client as gc
    lines = [
        "\n\n## 存量依赖面（Guardian 合入态图谱）",
        "「依赖者」与「叶子文件」是图谱查到的**确定性事实**：依赖者是改动文件在 master 上被谁 import/引用，"
        "回归建议必须覆盖；叶子文件确认无人依赖。带『热度』的是高流量路径，优先级更高。",
        "「不在图谱中」「未查到依赖者」都**不是**确定无依赖：这类文件的下游影响请按 diff 推断，"
        "并标注证据不足，**不得**据此缩小回归范围。",
    ]
    for repo, reason in (gimpact.get("unavailable_repos") or {}).items():
        lines.append(f"- 仓库 {repo}：{reason}——该仓库的下游影响按 diff 推断，标注证据不足")
    for it in gimpact["items"]:
        deps = it.get("dependents") or []
        hot = it.get("hotness")
        hot_s = f"  [热度 {hot}]" if hot is not None else ""
        st = it.get("graph_status")
        if st == gc.GRAPH_NEW_FILE:
            lines.append(f"- {it['path']} → 分支新增文件，master 图谱中没有，下游影响按 diff 推断")
        elif st == gc.GRAPH_NOT_IN_GRAPH:
            lines.append(f"- {it['path']} → 不在图谱中（未入图/图谱过旧），影响未知，按 diff 推断")
        elif st == gc.GRAPH_LEAF:
            lines.append(f"- {it['path']}{hot_s} → 叶子文件：图谱确认无依赖者")
        elif deps or st == gc.GRAPH_HAS_DEPENDENTS:
            tops = "、".join(f"{d.get('file')}(深度{d.get('depth')})" for d in deps[:15])
            total_files = it.get("dependent_files") or len(deps)
            shown = min(len(deps), 15)
            note = ""
            if total_files > shown:
                note = f"（受影响文件共 {total_files} 个，仅列出 {shown} 个）"
            if total_files >= _WIDE_IMPACT_FILES:
                note += "（受影响文件多，按核心文件对待）"
            if not deps and not total_files and it.get("api_callers"):
                tops = "（仓内无人引用，见下方跨仓前端调用方）"
            lines.append(f"- {it['path']}{hot_s} → 依赖者: {tops or '（列表被截断）'}{note}")
        else:
            lines.append(f"- {it['path']}{hot_s} → 未查到依赖者（叶子文件或未入图，无法区分）")
        lines += _api_caller_lines(it)
        for hop in (it.get("controller_api_callers") or [])[:6]:
            ctl = hop["controller"].rsplit("/", 1)[-1]
            for ln in _api_caller_lines({"api_callers": hop["api_callers"]}, max_endpoints=5, max_callers=3):
                lines.append(ln.replace("跨仓前端调用：", f"经依赖者 {ctl} 的跨仓前端调用：", 1))
        for g in (it.get("gaps") or [])[:3]:
            lines.append(f"    影响未知(gap): {g}")
    return "\n".join(lines)


def _api_caller_lines(it: dict, max_endpoints: int = 10, max_callers: int = 5) -> list[str]:
    """改动文件声明的接口被哪些前端调用：调用点 + 实际用到它的页面/组件（跨仓库，图谱里没有这条边）。"""
    out: list[str] = []
    apis = it.get("api_callers") or []
    for a in apis[:max_endpoints]:
        parts = []
        for c in (a.get("callers") or [])[:max_callers]:
            used = c.get("used_by") or []
            used_s = f"，使用页面/组件：{'、'.join(used[:6])}" if used else ""
            if (c.get("used_by_total") or 0) > len(used[:6]):
                used_s += f" 等 {c['used_by_total']} 个"
            parts.append(f"{c.get('repo')} 的 {c.get('file')}{used_s}")
        more = f"（共 {a['callers_total']} 处调用）" if (a.get("callers_total") or 0) > max_callers else ""
        out.append(f"    跨仓前端调用：接口 {a.get('endpoint')} ← {'；'.join(parts)}{more}")
    total = it.get("api_endpoints_total") or len(apis)
    if total > max_endpoints:
        out.append(f"    （该文件共 {total} 个接口有前端调用，仅列出 {max_endpoints} 个）")
    return out


def _build_prompt(summary: StaticSummary, *, mr_id: str | None, requirement_context: str | None,
                  guardian_impact: dict | None = None, business_glossary: str | None = None) -> str:
    """拼 prompt：方法论 + 结构化摘要 + 受限 bounded_diff（req 3：输入是摘要，不是全量代码）。"""
    methodology = _load_skill_methodology()
    sm = summary.summary_dict()
    files_tbl = "\n".join(
        f"- [{f.layer}|risk{f.risk_score}] {f.status} {f.path} (+{f.additions}/-{f.deletions})"
        for f in sorted(summary.changed_files, key=lambda x: -x.risk_score)[:settings.code_impact_max_files]
    ) or "（无变更文件）"
    trunc_note = (
        f"\n\n注意：本次变更较大，仅高风险核心文件的 diff 送入分析；以下文件因限流未附 diff，"
        f"请据文件名/层次判断其影响但标注证据不足：{'、'.join(summary.truncated_files)}"
        if summary.truncated_files else ""
    )
    req_note = (
        f"\n\n## 关联需求功能点（changed_features.req_point_ref 只能填这里的 issue_id）\n{requirement_context}"
        if requirement_context else
        "\n\n## 关联需求功能点\n（本次变更未关联需求，req_point_ref 一律填 null）"
    )
    glossary_note = (
        "\n\n## 本项目的业务功能叫法（来自用例库，affected_scenarios 的 module/scenario 优先用这里的说法）\n"
        f"{business_glossary}"
        if business_glossary else ""
    )
    if len(summary.ranges) > 1:
        range_line = (
            f"- 本次变更跨 {len(summary.ranges)} 个仓库（同一需求的改动，按一个整体分析；"
            "文件路径前缀「仓库:」标明所属仓库，前后端跨仓改动的同一功能点合成一项）：\n"
            + "\n".join(f"  - {r}" for r in summary.ranges) + "\n"
        )
    else:
        range_line = f"- base…head：{summary.base}…{summary.head_sha or summary.head or 'HEAD'}\n"
    return (
        "你是资深测试架构师，正在对一次代码变更做「测试影响分析」(platform mode)。\n"
        "下面已由平台**静态扫描**给出变更文件清单、分类与风险分，并只附上高风险核心文件的 diff。\n"
        "你**只能基于我提供的这些结构化摘要与 diff 作答，不要臆造未提供的代码**；证据不足处如实标注。\n\n"
        f"## 方法论（严格遵循）\n{methodology}\n\n"
        f"## 变更结构化摘要（静态扫描产出）\n"
        f"{range_line}"
        f"- 统计：{json.dumps(sm, ensure_ascii=False)}\n"
        f"## 变更文件清单\n{files_tbl}{trunc_note}{req_note}{glossary_note}"
        f"{_guardian_section(guardian_impact)}\n\n"
        f"## 受限 diff（仅高风险核心文件）\n```diff\n{summary.bounded_diff[:settings.code_impact_max_diff_bytes]}\n```\n\n"
        "分析完成后，只输出一个符合下面 JSON Schema 的 JSON 对象（不要 markdown 代码块、不要解释）。"
        f'schema_version 固定为 "{_SCHEMA_VERSION}"。change_summary.mr_id 填 {json.dumps(mr_id)}。'
        "每个影响面/逻辑变化结论尽量带 evidence（引用上面 diff 里的 file:相对位置或 hunk）。\n"
        "changed_features 是下游生成测试用例的主输入，要求：\n"
        "- 按【业务可感知的功能点】拆，一项一个变化点，不按文件拆；同一功能点跨前后端的改动合成一项；\n"
        "- before/after 写成可判定的具体行为（字段名、取值、校验规则、文案、状态流转），"
        "不要写『逻辑优化』『调整展示』这类无法验证的话；diff 看不出具体值的如实写『diff 未体现具体值』；\n"
        f"- change_type 从 {'/'.join(CHANGE_TYPES)} 中选；纯重构、改名、格式化、日志、注释等用户不可感知的改动标"
        f"『{NO_BEHAVIOR_CHANGE}』；\n"
        "- req_point_ref 按内容匹配需求功能点，对不上（需求外变更）填 null，不要硬凑；\n"
        "- suggested_validation_items 每项的 feature_ref 指向对应 changed_features 的 feature_id，"
        "object/action/expected 必填，object 按页面/入口/业务对象归一。\n"
        "affected_scenarios 是回归范围（需回归范围）的主输入，读者是不看代码的测试同学，要求：\n"
        "- 列本次【没有直接改】、但经存量依赖面（依赖者）或共享代码会走到改动代码的业务功能，这些功能行为应保持不变、需要回归；\n"
        "- module 写业务模块（如『维修工单』『服务订单审批』），scenario 写测试同学能直接照着做的业务操作："
        "「在哪个功能里 做什么操作 看什么结果」（如『服务订单审批：提交审批后审批人通过，订单状态变为已审批』）；\n"
        "- scenario/module 里【禁止】出现类名、方法名、文件名、英文标识符（Service/Controller/BeforeLoad 等）；"
        "这些只写在 via。类名要翻成业务含义（Exit 是设备退场/出场，不是『出口』；Enter 是进场），拿不准的照用例库叫法；\n"
        "- 只有「跨仓前端调用」「经依赖者 XxxController 的跨仓前端调用」给出了真实前端页面时，才能写『xx页』，并写明哪个前端（仓库）"
        "和页面文件；没有前端证据的后端依赖，写成业务流程（如『维修工单自动停止并发送通知』『低代码表单保存前校验』），不要编页面名；\n"
        "- 同一业务功能经多个依赖者波及的合成一项，via 列全依赖链；reason 一句话说清是哪个改动、为什么会影响这个功能；"
        "feature_refs 填是哪些 changed_features 波及过来的（feature_id），对不上留空数组；\n"
        "- expected 写该功能应保持的可观察结果（状态/数据/提示），不写『功能正常』；\n"
        "- 与 changed_features 是同一功能的不要重复列；路由表、main 入口、只做再导出的汇总文件、单元测试文件不单独成场景；\n"
        "- 没有依赖面信息时只列 diff 里看得出的共享调用方，看不出就留空数组，不要凭空编。\n"
        "不要输出待确认问题（方法论里的「待确认问题」一步本次不做）：diff 看不全的地方只写能确定的部分。\n"
        f"JSON Schema:\n{json.dumps(IMPACT_SCHEMA, ensure_ascii=False)}"
    )


async def _guardian_impact(summary: StaticSummary) -> dict | None:
    """按仓库分组查各自图谱，再合并成一份存量依赖面（返回结构与 guardian_client.impact_of 相同）。

    单仓库（含老路径 repo=None）原样返回 impact_of 的结果。多仓库时：
    - 有图谱结果的仓库，条目路径加「仓库:」前缀（与变更清单一致）后合并；
    - 图谱不可用的仓库记进 unavailable_repos，如实告诉 LLM 与页面，不当成「无依赖」；
    - 全部仓库都不可用：有原因给 unavailable_reason，全部调用失败返回 None（交调用方降级）。
    """
    from app.services import guardian_client
    groups: dict[str | None, list] = {}
    for f in sorted(summary.changed_files, key=lambda x: -x.risk_score):
        groups.setdefault(f.repo, []).append(f)

    async def one(files: list, repo: str | None) -> dict | None:
        paths = [f.repo_path for f in files]
        new_paths = {f.repo_path for f in files if f.status == "A"}
        return await guardian_client.impact_of(paths, new_paths=new_paths, repo=repo)

    if len(groups) <= 1:
        repo, files = next(iter(groups.items()), (None, []))
        return await one(files, repo)

    items: list[dict] = []
    unavailable: dict[str, str] = {}
    queried = total = 0
    for repo, files in groups.items():
        res = await one(files, repo)
        if res is None:
            unavailable[repo or "默认仓库"] = "Guardian 图谱不可用（未启用 / 不可达 / 该仓库未建图谱）"
            continue
        queried += res.get("queried") or 0
        total += res.get("total") or 0
        if not res.get("items"):
            unavailable[repo or "默认仓库"] = res.get("unavailable_reason") or "图谱中没有有效信息"
            continue
        for it in res["items"]:
            items.append({**it, "path": f"{repo}:{it['path']}"})
    if not items and not queried:
        return None
    merged: dict = {"items": items, "queried": queried, "total": total}
    if unavailable:
        merged["unavailable_repos"] = unavailable
        if not items:
            merged["unavailable_reason"] = "；".join(f"{r}：{why}" for r, why in unavailable.items())
    return merged


def _validate_and_degrade(impact: dict) -> tuple[str, dict]:
    """JSON Schema 字段级降级（方案 8.4 硬要求2）：缺关键字段则 degraded 但保留其它，不整单拒收。"""
    if not isinstance(impact, dict) or not impact:
        return "failed", {}
    impact.setdefault("schema_version", _SCHEMA_VERSION)
    impact.setdefault("analysis_mode", "platform")
    degraded = False
    if not impact.get("impact_scope"):
        impact["impact_scope"] = {}
        degraded = True
    if impact.get("suggested_validation_items") is None:
        impact["suggested_validation_items"] = []
        degraded = True
    if not isinstance(impact.get("changed_features"), list):
        impact["changed_features"] = []
        degraded = True
    if not isinstance(impact.get("affected_scenarios"), list):
        impact["affected_scenarios"] = []  # 可选输出：缺了只是没有受波及场景，不算降级
    return ("degraded" if degraded else "done"), impact


async def run_analysis(
    summary: StaticSummary,
    *,
    mr_id: str | None = None,
    requirement_context: str | None = None,
    business_glossary: str | None = None,
) -> dict:
    """基于静态摘要跑 LLM 影响分析，返回 {status, schema_version, impact_json, impact_md, error_message}。

    输入是 `code_change_static` 的确定性产出（摘要 + 受限 diff），LLM 不接触仓库全量代码。
    无变更文件时直接 done 空结果，不浪费 token。
    """
    if not summary.changed_files:
        empty = {"schema_version": _SCHEMA_VERSION, "analysis_mode": "platform",
                 "change_summary": {"mr_id": mr_id, "changed_files_count": 0},
                 "changed_features": [], "affected_scenarios": [], "impact_scope": {},
                 "suggested_validation_items": [],
                 "analysis_notes": ["未检测到变更文件（base 与 target 一致或 diff 为空）"]}
        return {"status": "done", "schema_version": _SCHEMA_VERSION, "impact_json": empty,
                "impact_md": _render_md(empty), "error_message": None}

    # Guardian 合入态图谱：查改动文件的存量下游依赖（确定性）。降级安全：不可用返回 None。
    guardian_impact = await _guardian_impact(summary)

    def _degraded_with_guardian(err: str) -> dict:
        """LLM 失败也保住确定性部分：变更清单 + Guardian 存量依赖面照常挂出、可展示。"""
        base = {
            "schema_version": _SCHEMA_VERSION, "analysis_mode": "platform",
            "change_summary": {"mr_id": mr_id, "changed_files_count": summary.total_files,
                               "overall_risk": None},
            "changed_features": [], "affected_scenarios": [], "impact_scope": {},
            "suggested_validation_items": [],
            "analysis_notes": [f"LLM 分析未完成：{err}（存量依赖面为确定性结果，不受影响）"],
            "guardian_impact": guardian_impact,
        }
        return {"status": "degraded", "schema_version": _SCHEMA_VERSION, "impact_json": base,
                "impact_md": _render_md(base), "error_message": err}

    prompt = _build_prompt(summary, mr_id=mr_id, requirement_context=requirement_context,
                           guardian_impact=guardian_impact, business_glossary=business_glossary)
    # 用平台已配的 provider(如 openai_responses/gpt-5.4)做结构化输出——发起人 key 由调用方经
    # set_current_ai_key 注入。输入仍是结构化摘要+受限diff(见 [[code-impact-llm-input]])，不给仓库工具。
    try:
        impact = await get_provider().tool(
            _IMPACT_SYSTEM, prompt, "emit_impact", IMPACT_SCHEMA, _CODE_IMPACT_MAX_TOKENS,
            reasoning_effort="low")  # 限推理档：防推理吃光预算导致结构化输出为空(gpt-5.x)
    except Exception as e:  # noqa: BLE001 失败不阻塞(存量依赖面仍保留)
        return _degraded_with_guardian(str(e)[:300])

    status, impact = _validate_and_degrade(impact)
    impact.pop("pending_questions", None)  # 代码变更影响不产出待确认问题
    if status == "failed":
        return _degraded_with_guardian("LLM 未产出合法结构化结果")
    # 回填静态扫描已知的确定性字段（LLM 可能漏填/少填）
    cs = impact.setdefault("change_summary", {})
    cs.setdefault("mr_id", mr_id)
    cs.setdefault("changed_files_count", summary.total_files)
    # 存量依赖面：确定性事实单独挂出（前端「代码影响分析」tab 展示，标注来源=Guardian图谱）
    impact["guardian_impact"] = guardian_impact  # None=图谱不可用/未接入（前端如实提示）
    return {
        "status": status,
        "schema_version": impact.get("schema_version"),
        "impact_json": impact,
        "impact_md": _render_md(impact),
        "error_message": None,
    }


def _render_md(impact: dict) -> str:
    """由结构化 impact_json 生成人读 impact.md（挂详情页/下载）。"""
    cs = impact.get("change_summary") or {}
    scope = impact.get("impact_scope") or {}
    lines = ["# 代码影响分析报告", ""]
    lines.append(f"- 总体风险：{cs.get('overall_risk', '—')}")
    lines.append(f"- 变更文件数：{cs.get('changed_files_count', '—')}")
    if cs.get("feature_clusters"):
        lines.append(f"- 功能簇：{'、'.join(cs['feature_clusters'])}")
    cfs = impact.get("changed_features") or []
    if cfs:
        lines += ["", "## 功能点变化", ""]
        for f in cfs:
            ref = f"（需求点 {f['req_point_ref']}）" if f.get("req_point_ref") else "（需求外变更）"
            lines.append(f"- [{f.get('change_type', '')}] {f.get('feature', '')}{ref}")
            if f.get("before"):
                lines.append(f"  - 变化前：{f['before']}")
            lines.append(f"  - 变化后：{f.get('after', '')}")
            if f.get("risk"):
                lines.append(f"  - 风险：{f['risk']}")
    afs = impact.get("affected_scenarios") or []
    if afs:
        lines += ["", "## 需回归范围", ""]
        for a in afs:
            mod = f"【{a['module']}】" if a.get("module") else ""
            lines.append(f"- [{a.get('priority', '')}] {mod}{a.get('scenario', '')}：{a.get('reason', '')}")
            if a.get("expected"):
                lines.append(f"  - 应保持：{a['expected']}")
            if a.get("via"):
                lines.append(f"  - 依赖链：{'；'.join(a['via'])}")
    lines += ["", "## 影响面", ""]
    for k, label in [("affected_pages", "页面"), ("affected_components", "组件"),
                     ("affected_apis", "接口"), ("affected_services", "服务"), ("affected_flows", "流程")]:
        vals = scope.get(k) or []
        if vals:
            lines.append(f"- {label}：{'、'.join(vals)}")
    sug = impact.get("suggested_validation_items") or []
    if sug:
        lines += ["", "## 建议覆盖项", ""]
        for s in sug:
            lines.append(f"- [{s.get('priority', '')}] {s.get('item', '')}"
                         + (f"（{s.get('reason')}）" if s.get("reason") else ""))
    gi = impact.get("guardian_impact")
    if gi and gi.get("items"):
        lines += ["", "## 存量依赖面（Guardian 合入态图谱）", ""]
        for it in gi["items"]:
            deps = it.get("dependents") or []
            hot = f"（热度 {it['hotness']}）" if it.get("hotness") is not None else ""
            st = it.get("graph_status")
            if st == "new_file":
                lines.append(f"- `{it['path']}`：分支新增文件，图谱未覆盖")
                continue
            if st == "not_in_graph":
                lines.append(f"- `{it['path']}`：不在图谱中，影响未知")
                continue
            if st == "leaf":
                lines.append(f"- `{it['path']}`{hot}：叶子文件，无依赖者")
                continue
            lines.append(f"- `{it['path']}`{hot}：依赖者 {len(deps)} 个"
                         + ("，" + "、".join(str(d.get("file")) for d in deps[:6]) if deps
                            else "，仓内无人引用" if it.get("api_callers")
                            else "，未查到（叶子文件或未入图）"))
            lines += [f"  - {x.strip()}" for x in _api_caller_lines(it)]
    elif gi and gi.get("unavailable_reason"):
        lines += ["", "## 存量依赖面（Guardian 合入态图谱）", "", f"- 不可用：{gi['unavailable_reason']}"]
    if gi and gi.get("items") and gi.get("unavailable_repos"):
        lines += [f"- 仓库 {r} 图谱不可用：{why}" for r, why in gi["unavailable_repos"].items()]
    notes = impact.get("analysis_notes") or []
    if notes:
        lines += ["", "## 分析说明", ""] + [f"- {q}" for q in notes]
    return "\n".join(lines)
