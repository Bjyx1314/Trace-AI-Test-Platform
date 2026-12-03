"""代码影响分析 → 用例生成输入的转换（纯函数，不碰 DB / LLM）。

1. 影响分析前：把需求分析结果压成功能点摘要，交给影响分析 LLM 做 req_point_ref 对齐；
2. 影响分析后：把影响结果拆成「场景」——直接改动的变化点、受波及场景、未归属的建议验证项。
   每个场景先去已入库用例里按场景找存量用例（impact_case_match），找不到的拼成「变更影响清单」
   交给生成器。生成**只依据影响结果，不喂需求原文**；生成后再与需求下已有用例去重。
"""
from __future__ import annotations

import re

from app.services.code_impact_runner import NO_BEHAVIOR_CHANGE

# ── 不可判定预期检测（确定性）──────────────────────────────────────────────
# 两头都能通过：「或」后面接的是另一种结局（失败/错误/无结果/加载中/明确的…状态），
# 功能坏了也能判通过。「被清空或恢复为未选择状态」这类同义并列不算（「或」后不是失败类结局）。
_HEDGE = re.compile(r"或(者)?[^，。；,;]{0,20}?(错误|失败|异常|无结果|加载中|加载/|空状态|明确的)")
# 把当前代码行为当预期 / 预期悬而未决
_UNDECIDED = re.compile(r"按当前实现|符合产品(定义|预期|要求)|以实际为准|(记录|核对|确认)是否|若[^，。；]{0,12}(不)?存在")


def _is_hedge(t: str) -> bool:
    """「或」后面接失败类结局才算两头通过；「或异常结束后」「或写入前失败」这类「或」连接的是条件/时机，不算。"""
    for m in _HEDGE.finditer(t):
        middle = t[m.start() + 1:m.start(2)]
        tail = t[m.end():m.end() + 3]
        if any(ch in middle for ch in "前后时") or tail.startswith(("结束", "时", "后", "的情况", "场景")):
            continue
        return True
    return False


def find_vague_expectations(case: dict) -> list[str]:
    """返回用例里不可判定的预期/锚点片段（空列表 = 合格）。扫总预期、每步预期与 check_points。"""
    texts: list[str] = [str(case.get("expected_result") or "")]
    for st in case.get("steps") or []:
        texts.append(str(st.get("expected") or ""))
        texts.extend(str(cp) for cp in st.get("check_points") or [])
    hits: list[str] = []
    for t in texts:
        if _is_hedge(t) or _UNDECIDED.search(t):
            hits.append(t[:80])
    return hits


def apply_vague_repairs(cases: list[dict], flagged: list[int], results: list[dict | None],
                        drop_reason: str = "需求未定义该行为，属待确认，不生成断言用例",
                        ) -> tuple[list[dict], list[str], list[dict]]:
    """合并改写结果：改写后合格的替换原用例；drop 或改写后仍不可判定的丢弃。

    results 与 flagged 一一对应：None = 模型要求丢弃。返回 (新用例列表, 改写成功的标题, 丢弃清单[{title, reason}])。
    """
    out = list(cases)
    repaired: list[str] = []
    dropped: list[dict] = []
    drop_idx: set[int] = set()
    for idx, res in zip(flagged, results):
        original = cases[idx]
        if res is None:
            drop_idx.add(idx)
            dropped.append({"title": original.get("title"), "reason": drop_reason})
            continue
        still = find_vague_expectations(res)
        if still:
            drop_idx.add(idx)
            dropped.append({"title": original.get("title"), "reason": f"改写后预期仍不可判定：{still[0]}"})
            continue
        # 改写只改预期/锚点；reason（写着对应清单哪一项）和 tags 保留原样，模型常把改写说明塞进 reason
        out[idx] = {**res, **{k: original[k] for k in ("reason", "tags") if original.get(k)}}
        repaired.append(res.get("title") or original.get("title"))
    return [c for i, c in enumerate(out) if i not in drop_idx], repaired, dropped

# 摘要预算：功能点多的需求只截前 N 条，防止挤占 diff 的 prompt 空间
_DIGEST_MAX_POINTS = 60
_DIGEST_DESC_CHARS = 120


def suggested_item_name(s: dict) -> str:
    """建议覆盖项的名称：影响分析输出字段是 item，旧数据/人工补录可能是 name。"""
    return str(s.get("item") or s.get("name") or "").strip()


def requirement_points_digest(title: str | None, analysis_result: dict | None) -> str | None:
    """需求功能点摘要：每行 `issue_id [feature] description`。没有分析结果时只给标题。"""
    points = (analysis_result or {}).get("issue_points") or []
    lines: list[str] = []
    if title:
        lines.append(f"需求标题：{title[:200]}")
    for ip in points[:_DIGEST_MAX_POINTS]:
        iid = ip.get("issue_id")
        if not iid:
            continue
        desc = str(ip.get("description") or "")[:_DIGEST_DESC_CHARS]
        lines.append(f"- {iid} [{ip.get('feature') or '未分组'}] {desc}")
    if len(points) > _DIGEST_MAX_POINTS:
        lines.append(f"…（另有 {len(points) - _DIGEST_MAX_POINTS} 个功能点未列出）")
    return "\n".join(lines) or None


def behavior_features(impact: dict | None) -> list[dict]:
    """有用户可感知行为变化的功能点（剔除「无行为变化」）。"""
    return [f for f in (impact or {}).get("changed_features") or []
            if isinstance(f, dict) and f.get("change_type") != NO_BEHAVIOR_CHANGE]


# 场景类别：直接改动的变化点 / 受波及（应保持不变，需回归）/ 影响分析给的未归属建议验证项
KIND_CHANGED, KIND_AFFECTED, KIND_SUGGESTED = "changed", "affected", "suggested"
KIND_LABEL = {KIND_CHANGED: "直接改动", KIND_AFFECTED: "受波及", KIND_SUGGESTED: "补充验证"}


# 场景的前端页面入口：场景依赖链/原因里点名的接口类（Controller 或它实现的 API 接口）在 Guardian 里有跨仓前端调用，
# 就把调用它的页面挂到场景上。只认接口类名，不认改动文件名，避免共享工具把各模块页面全部拉进来
_MAX_ENTRY_PAGES = 8
_MAX_ENTRY_APIS = 3
_MIN_OWNER_NAME = 4
_API_MODULE_RE = re.compile(r"(?:^|/)(?:apis?|services?|request)/[^/]+$")


def _stem(path: str) -> str:
    return path.rsplit("/", 1)[-1].rsplit(":", 1)[-1].rsplit(".", 1)[0]


def _entry_owners(gimpact: dict | None) -> dict[str, list[dict]]:
    """接口类名 → 它的接口及前端调用方。

    每个接口只挂在声明它的文件名下（item.api_callers 可能来自依赖者的传递结果）；
    依赖者 Controller 一跳查到的接口另挂在 Controller 名下（接口常声明在它实现的 API/Feign 接口里）。
    """
    owners: dict[str, list[dict]] = {}

    def put(name: str, a: dict) -> None:
        if len(name) >= _MIN_OWNER_NAME:
            bucket = owners.setdefault(name, [])
            if a not in bucket:
                bucket.append(a)

    for it in (gimpact or {}).get("items") or []:
        hops = [(h.get("controller") or "", h.get("api_callers") or []) for h in it.get("controller_api_callers") or []]
        for a in (it.get("api_callers") or []) + [a for _, apis in hops for a in apis]:
            put(_stem(a.get("file") or ""), a)
        for ctl, apis in hops:
            for a in apis:
                put(_stem(ctl), a)
    return owners


def scenario_page_entries(source: dict, owners: dict[str, list[dict]]) -> tuple[list[dict], int]:
    """场景点名的接口类 → 前端页面入口 [{repo, page, endpoints}]（接口多的页面在前，截前 N 个）与页面总数。"""
    text = " ".join(str(v) for v in source.values())
    pages: dict[tuple, dict] = {}
    for name, apis in owners.items():
        if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text):
            continue
        for a in apis:
            for c in a.get("callers") or []:
                # 没查到使用页面的调用点只剩接口封装文件（src/apis/xx.ts），那不是页面入口
                for page in c.get("used_by") or [c.get("file")]:
                    if not page or _API_MODULE_RE.search(page):
                        continue
                    e = pages.setdefault((c.get("repo"), page), {"repo": c.get("repo"), "page": page, "endpoints": []})
                    if a.get("endpoint") and a["endpoint"] not in e["endpoints"]:
                        e["endpoints"].append(a["endpoint"])
    ranked = sorted(pages.values(), key=lambda e: (-len(e["endpoints"]), str(e["repo"]), e["page"]))
    return ranked[:_MAX_ENTRY_PAGES], len(ranked)


def impact_scenarios(impact: dict | None) -> list[dict]:
    """把影响结果拆成要找存量用例 / 生成用例的场景，每项 {scenario_id, kind, scenario, detail, source}。

    source 是原始条目（变化点 / 受波及场景 / 建议项），生成时取细节用。
    「无行为变化」的变化点不成场景；挂在变化点上的建议项并入该变化点，不单列。
    Guardian 查到前端页面的场景另带 entries / entries_total（见 scenario_page_entries）。
    """
    impact = impact or {}
    out = _split_scenarios(impact)
    owners = _entry_owners(impact.get("guardian_impact"))
    if owners:
        for sc in out:
            entries, total = scenario_page_entries(sc["source"], owners)
            if entries:
                sc["entries"], sc["entries_total"] = entries, total
    return out


def _split_scenarios(impact: dict) -> list[dict]:
    out: list[dict] = []
    feats = behavior_features(impact)
    for f in feats:
        out.append({"scenario_id": f.get("feature_id") or f"CF-{len(out) + 1}", "kind": KIND_CHANGED,
                    "scenario": str(f.get("feature") or ""), "detail": str(f.get("after") or ""), "source": f})
    for i, a in enumerate(impact.get("affected_scenarios") or [], 1):
        if isinstance(a, dict) and str(a.get("scenario") or "").strip():
            mod = str(a.get("module") or "").strip()
            out.append({"scenario_id": a.get("scenario_id") or f"AS-{i}", "kind": KIND_AFFECTED,
                        "scenario": f"{mod}：{a['scenario']}" if mod else str(a["scenario"]),
                        "detail": str(a.get("expected") or a.get("reason") or ""), "source": a})
    fids = {f.get("feature_id") for f in feats}
    orphans = [s for s in impact.get("suggested_validation_items") or []
               if isinstance(s, dict) and s.get("feature_ref") not in fids and suggested_item_name(s)]
    for i, s in enumerate(orphans, 1):
        out.append({"scenario_id": f"SV-{i}", "kind": KIND_SUGGESTED, "scenario": suggested_item_name(s),
                    "detail": str(s.get("expected") or ""), "source": s})
    return out


def _fmt_list(label: str, vals) -> str | None:
    vals = [str(v) for v in (vals or []) if str(v).strip()]
    return f"  - {label}：{'、'.join(vals)}" if vals else None


def _entry_lines(sc: dict, indent: str = "  ") -> list[str]:
    entries = sc.get("entries") or []
    if not entries:
        return []
    out = [f"{indent}- 前端页面入口（Guardian 查到的跨仓调用，步骤从这些页面进入）："]
    for e in entries:
        eps = e["endpoints"][:_MAX_ENTRY_APIS]
        more = f" 等 {len(e['endpoints'])} 个" if len(e["endpoints"]) > len(eps) else ""
        out.append(f"{indent}    - {e['repo']} {e['page']}" + (f"（调用 {'、'.join(eps)}{more}）" if eps else ""))
    if (sc.get("entries_total") or 0) > len(entries):
        out.append(f"{indent}    （共 {sc['entries_total']} 个页面，仅列出调用接口最多的 {len(entries)} 个）")
    return out


def build_change_focus(scenarios: list[dict], suggested_items: list[dict] | None = None) -> str | None:
    """把要生成用例的场景拼成「变更影响清单」，供生成器 prompt 使用。无场景返回 None。

    suggested_items 是影响分析的全部建议项，按 feature_ref 挂到对应变化点下作为验证提示。
    """
    if not scenarios:
        return None
    by_ref: dict[str, list[dict]] = {}
    for s in suggested_items or []:
        if s.get("feature_ref"):
            by_ref.setdefault(s["feature_ref"], []).append(s)

    lines: list[str] = []
    for sc in (s for s in scenarios if s["kind"] == KIND_CHANGED):
        f = sc["source"]
        lines.append(f"### {sc['scenario_id']} [变化点·{f.get('change_type', '')}] {f.get('feature', '')}")
        if f.get("change_type") == "删除":
            lines.append("  - 删除类：只生成「入口/功能/字段已不存在」的校验用例，不要再按旧行为生成功能用例")
        if f.get("before"):
            lines.append(f"  - 变化前：{f['before']}")
        lines.append(f"  - 变化后：{f.get('after', '')}")
        for part in (_fmt_list("涉及页面", f.get("pages")), _fmt_list("涉及接口", f.get("apis")),
                     _fmt_list("涉及字段", f.get("fields"))):
            if part:
                lines.append(part)
        if f.get("risk"):
            lines.append(f"  - 风险点（必须有用例覆盖）：{f['risk']}")
        if f.get("priority"):
            lines.append(f"  - 优先级：{f['priority']}")
        for s in by_ref.get(f.get("feature_id") or "", []):
            lines.append(f"  - 建议验证：{suggested_item_name(s)}"
                         + (f" → 预期：{s['expected']}" if s.get("expected") else ""))
        lines += _entry_lines(sc)
    for sc in (s for s in scenarios if s["kind"] == KIND_AFFECTED):
        a = sc["source"]
        lines.append(f"### {sc['scenario_id']} [回归场景] {sc['scenario']}")
        # 原因/依赖链是代码层面的说法，模型拿它概括标题会偏离功能描述（「…保持业务租户隔离」），明确只供理解
        if a.get("reason"):
            lines.append(f"  - 受波及原因（仅供理解，不写进标题）：{a['reason']}")
        if a.get("via"):
            lines.append(f"  - 依赖链（仅供理解，不写进用例）：{'；'.join(str(v) for v in a['via'])}")
        if a.get("expected"):
            lines.append(f"  - 应保持结果：{a['expected']}")
        if a.get("priority"):
            lines.append(f"  - 优先级：{a['priority']}")
        lines += _entry_lines(sc)
    suggested = [s for s in scenarios if s["kind"] == KIND_SUGGESTED]
    if suggested:
        lines.append("### 补充验证点（影响分析建议、未归入上面的变化点）")
        for sc in suggested:
            s = sc["source"]
            lines.append(f"  - {sc['scenario_id']} {suggested_item_name(s)}"
                         + (f" → 预期：{s['expected']}" if s.get("expected") else "")
                         + (f"（{s['reason']}）" if s.get("reason") else ""))
            lines += _entry_lines(sc, indent="    ")
    return "\n".join(lines)
