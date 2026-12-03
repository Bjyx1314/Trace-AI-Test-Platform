"""代码影响场景 → 存量用例匹配 + 生成用例去重（按场景语义，不按接口/页面标识）。

- match_library：场景去**已入库用例**里找本次改动涉及其验证点的用例。两轮 LLM：
  ① 目录粗筛（编号/模块/二级功能/标题，宁多勿漏）→ ② 候选用例带步骤细判：改动是否涉及这条用例核对的结果
  （只是同页面/同模块、核对点没被改动碰到的不算），涉及的再判预期会不会变。
  用例库按批切目录，库变大也不会塞爆一个 prompt。
- dedupe：生成的用例与需求下已有用例比较，同一业务功能里入口+操作+核对结果相同的视为重复剔除。
  已有用例按用例编号（TC-xxx）列给模型、按编号回填，不用序号——序号容易错位一条，把用例算成别的功能的重复。

prompt 构造与结果解析是纯函数（可单测）；LLM 调用失败不抛，返回 error 由调用方如实记录。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from app.services.impact_generation import KIND_LABEL

logger = logging.getLogger(__name__)

_CATALOG_BATCH = 400       # 粗筛每批目录条数
_CANDIDATES_PER_SCENARIO = 15
_JUDGE_BATCH_CASES = 15    # 细判每批带步骤的候选用例数（每个组合要回理由和预期改动，批大了输出会被截断）
_DEDUPE_BATCH = 250        # 去重每批已有用例数
_MAX_TOKENS = 8000

_MATCH_SYSTEM = "你是资深测试专家，负责从用例库里找出被本次代码改动涉及的已有用例。按给定的函数参数结构输出。"
_DEDUPE_SYSTEM = "你是资深测试专家，负责判断新生成的测试用例是否与已有用例重复。按给定的函数参数结构输出。"

_CANDIDATE_SCHEMA = {
    "type": "object",
    "properties": {"candidates": {"type": "array", "items": {
        "type": "object",
        "properties": {"scenario_id": {"type": "string"},
                       "case_refs": {"type": "array", "items": {"type": "integer"}}},
        "required": ["scenario_id", "case_refs"],
    }}},
    "required": ["candidates"],
}
_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"judgements": {"type": "array", "items": {
        "type": "object",
        "properties": {"scenario_id": {"type": "string"}, "case_ref": {"type": "integer"},
                       "hit": {"type": "boolean"}, "expect_changes": {"type": "boolean"},
                       "old_expected": {"type": "string", "description": "expect_changes=true 时：用例里改动后不再成立的那句原预期（原文摘录）"},
                       "new_expected": {"type": "string", "description": "expect_changes=true 时：按改动后行为应改成的预期"},
                       "reason": {"type": "string"}},
        "required": ["scenario_id", "case_ref", "hit", "expect_changes"],
    }}},
    "required": ["judgements"],
}
_DEDUPE_SCHEMA = {
    "type": "object",
    "properties": {"results": {"type": "array", "items": {
        "type": "object",
        "properties": {"index": {"type": "integer"},
                       "duplicate_of": {"type": ["string", "null"], "description": "重复的已有用例编号，如 TC-ZN-0768"},
                       "reason": {"type": "string"}},
        "required": ["index"],
    }}},
    "required": ["results"],
}


def _attr(c: Any, name: str):
    return c.get(name) if isinstance(c, dict) else getattr(c, name, None)


def scenario_lines(scenarios: list[dict]) -> str:
    return "\n".join(
        f"[{s['scenario_id']}|{KIND_LABEL.get(s['kind'], s['kind'])}] {s['scenario']}"
        + (f"：{s['detail'][:160]}" if s.get("detail") else "")
        for s in scenarios)


def catalog_lines(cases: list, offset: int = 0) -> str:
    """用例目录：#编号 [模块/二级功能] 标题。编号从 offset+1 起，对应 cases 下标 +1。"""
    out = []
    for i, c in enumerate(cases, offset + 1):
        mods = "、".join(_attr(c, "modules") or [])
        grp = "/".join(x for x in (mods, _attr(c, "secondary_feature") or "") if x)
        out.append(f"#{i} [{grp or '未分组'}] {_attr(c, 'title') or ''}")
    return "\n".join(out)


def case_detail(ref: int, c: Any) -> str:
    steps = "；".join(
        f"{st.get('seq', j)}. {st.get('action', '')}" + (f" → {st['expected']}" if st.get("expected") else "")
        for j, st in enumerate(_attr(c, "steps") or [], 1) if isinstance(st, dict))
    pre = "；".join(_attr(c, "preconditions") or [])
    return (f"#{ref} {_attr(c, 'title') or ''}"
            + (f"\n  前置：{pre[:200]}" if pre else "")
            + (f"\n  步骤：{steps[:600]}" if steps else "")
            + (f"\n  预期：{str(_attr(c, 'expected_result'))[:200]}" if _attr(c, "expected_result") else ""))


def build_candidate_prompt(scenarios: list[dict], cases: list, offset: int) -> str:
    return (
        "## 本次代码变更涉及的场景\n" + scenario_lines(scenarios) + "\n\n"
        "## 用例库目录（#编号 [模块/二级功能] 标题）\n" + catalog_lines(cases, offset) + "\n\n"
        "为每个场景挑出【核对的结果可能被该场景的改动涉及】的用例编号；只是同模块、同页面但验证点明显无关的不要挑"
        "（例如改动是数据按组织隔离，日期控件、输入校验这类用例不挑）。"
        f"这是第一轮粗筛，宁多勿漏，第二轮会逐条细判；每个场景最多 {_CANDIDATES_PER_SCENARIO} 条，没有就给空数组。"
        "每个场景都要返回一项。"
    )


def parse_candidates(result: dict | None, valid_ids: set[str], lo: int, hi: int) -> dict[str, set[int]]:
    """粗筛结果 → {scenario_id: {case_ref}}，丢掉越界编号和未知场景。"""
    out: dict[str, set[int]] = {}
    for it in (result or {}).get("candidates") or []:
        if not isinstance(it, dict) or it.get("scenario_id") not in valid_ids:
            continue
        refs = {r for r in it.get("case_refs") or [] if isinstance(r, int) and lo <= r <= hi}
        if refs:
            out.setdefault(it["scenario_id"], set()).update(sorted(refs)[:_CANDIDATES_PER_SCENARIO])
    return out


def _judge_scenario_lines(scenarios: list[dict]) -> str:
    """细判用的场景描述：直接改动的带上改动前后，判断预期会不会变要用。"""
    out = []
    for s in scenarios:
        line = f"[{s['scenario_id']}|{KIND_LABEL.get(s['kind'], s['kind'])}] {s['scenario']}"
        src = s.get("source") or {}
        before, after = str(src.get("before") or "").strip(), str(src.get("after") or "").strip()
        if s["kind"] == "changed" and (before or after):
            line += f"\n  改动前：{before[:200] or '无'}\n  改动后：{after[:200] or '无'}"
        elif s.get("detail"):
            line += f"：{s['detail'][:300]}"
        out.append(line)
    return "\n".join(out)


def build_judge_prompt(scenarios: list[dict], cases_by_ref: dict[int, Any], pairs: list[tuple[str, int]]) -> str:
    pair_lines = "\n".join(f"- {sid} × #{ref}" for sid, ref in pairs)
    return (
        "## 场景（本次代码改动）\n" + _judge_scenario_lines(scenarios) + "\n\n"
        "## 候选用例\n" + "\n".join(case_detail(r, c) for r, c in sorted(cases_by_ref.items())) + "\n\n"
        "## 需要判断的组合\n" + pair_lines + "\n\n"
        "逐个组合判断：\n"
        "- hit=true：这条用例核对的结果（某一步的预期或总预期）正好落在本次改动上，改动会影响它通不通过。\n"
        "- hit=false：只是同页面、同模块、同一流程会路过，但用例核对的点（如控件、格式、输入校验、和改动无关的字段）"
        "不被改动涉及；或只是名词相近。拿不准时判 false，不涉及的用例不需要回归。\n"
        "- expect_changes（只对 hit=true 有意义，hit=false 时填 false）：按原步骤执行改动后的系统，用例里写的某句预期"
        "会不会不成立（用例按原样执行会失败）。会 → true，并在 old_expected 摘录那句原预期原文、new_expected 写应改成什么；"
        "原预期照样成立、只需重跑确认 → false。\n"
        "  以下都不算预期会变，填 false：只是建议给用例补充检查点或断言（如「需补充租户隔离校验」「建议增加跨组织验证」）；"
        "改动是内部实现（上下文传递、隔离、重构），用户看到的结果不变；说不出具体哪句原预期会失败。\n"
        "reason 用一句话说明依据：指出用例哪一步核对的内容被改动涉及（hit=false 的 reason 不超过 15 字，不填 old_expected/new_expected）。"
        "每个组合都要返回。"
    )


def parse_judgements(result: dict | None, pairs: set[tuple[str, int]]) -> dict[tuple[str, int], dict]:
    """细判结果 → {(scenario_id, case_ref): {reason, expect_changes, old_expected?, new_expected?}}，只保留命中且在待判组合里的。

    expect_changes=true 必须给出具体的原预期和新预期（且不同），否则按「预期不变、只需回归」——
    模型常把「建议补测」也判成预期会变。
    """
    out: dict[tuple[str, int], dict] = {}
    for it in (result or {}).get("judgements") or []:
        if not isinstance(it, dict) or not it.get("hit"):
            continue
        key = (it.get("scenario_id"), it.get("case_ref"))
        if key in pairs:
            old = str(it.get("old_expected") or "").strip()
            new = str(it.get("new_expected") or "").strip()
            changes = it.get("expect_changes") is True and bool(old) and bool(new) and old != new
            out[key] = {"reason": str(it.get("reason") or ""), "expect_changes": changes}
            if changes:
                out[key].update(old_expected=old, new_expected=new)
    return out


async def match_library(scenarios: list[dict], cases: list) -> dict:
    """场景 → 已入库用例。返回 {status, library_size, hits: {scenario_id: [{case_uuid, case_id, title, reason, expect_changes,
    old_expected?, new_expected?}]}, error?}。"""
    from app.agents.llm import get_provider
    result: dict = {"library_size": len(cases), "hits": {}}
    if not scenarios or not cases:
        return {**result, "status": "skipped",
                "reason": "用例库没有已入库用例" if not cases else "没有需要匹配的场景"}
    provider = get_provider()
    valid = {s["scenario_id"] for s in scenarios}
    try:
        candidates: dict[str, set[int]] = {}
        for start in range(0, len(cases), _CATALOG_BATCH):
            batch = cases[start:start + _CATALOG_BATCH]
            out = await provider.tool(_MATCH_SYSTEM, build_candidate_prompt(scenarios, batch, start),
                                      "submit_candidates", _CANDIDATE_SCHEMA, _MAX_TOKENS, reasoning_effort="low")
            for sid, refs in parse_candidates(out, valid, start + 1, start + len(batch)).items():
                candidates.setdefault(sid, set()).update(refs)

        all_pairs = [(sid, ref) for sid in sorted(candidates) for ref in sorted(candidates[sid])]
        hits: dict[tuple[str, int], dict] = {}
        empty_batches: list[str] = []

        async def judge(refs: list[int]) -> None:
            pairs = [p for p in all_pairs if p[1] in set(refs)]
            sids = {sid for sid, _ in pairs}
            out = await provider.tool(
                _MATCH_SYSTEM,
                build_judge_prompt([s for s in scenarios if s["scenario_id"] in sids],
                                   {r: cases[r - 1] for r in refs}, pairs),
                "submit_judgements", _JUDGE_SCHEMA, _MAX_TOKENS, reasoning_effort="low")
            if not isinstance((out or {}).get("judgements"), list):
                # 输出超长被截断时解析出空结果：拆半重判，单条还空就如实记下，不当成「都没命中」
                if len(refs) > 1:
                    mid = len(refs) // 2
                    await judge(refs[:mid])
                    await judge(refs[mid:])
                else:
                    empty_batches.append(f"#{refs[0]}")
                return
            hits.update(parse_judgements(out, set(pairs)))

        refs_sorted = sorted({ref for _, ref in all_pairs})
        for start in range(0, len(refs_sorted), _JUDGE_BATCH_CASES):
            await judge(refs_sorted[start:start + _JUDGE_BATCH_CASES])
        if empty_batches:
            logger.warning("存量用例细判有 %d 条候选没拿到结果：%s", len(empty_batches), "、".join(empty_batches[:20]))
            result["judge_missing"] = len(empty_batches)
    except Exception as e:  # noqa: BLE001 匹配失败不阻断：场景全部按「无存量用例」处理
        logger.warning("存量用例场景匹配失败：%s", e)
        return {**result, "status": "failed", "error": str(e)[:300]}

    for (sid, ref), j in sorted(hits.items()):
        c = cases[ref - 1]
        result["hits"].setdefault(sid, []).append({
            "case_uuid": _attr(c, "id"), "case_id": _attr(c, "case_id"),
            "title": _attr(c, "title"), **j})
    return {**result, "status": "done"}


def existing_label(c: Any, i: int) -> str:
    """已有用例在去重 prompt 里的标识：用例编号；没有编号时退回 #序号。"""
    return str(_attr(c, "case_id") or f"#{i}")


def build_dedupe_prompt(new_cases: list[dict], existing: list, offset: int) -> str:
    ex_lines = []
    for i, c in enumerate(existing, offset + 1):
        items = "；".join(str(ci.get("name") or "") for ci in (_attr(c, "covered_items") or [])
                         if isinstance(ci, dict) and ci.get("name"))
        mods = "、".join(_attr(c, "modules") or [])
        ex_lines.append(f"[{existing_label(c, i)}] {f'[{mods}] ' if mods else ''}{_attr(c, 'title') or ''}"
                        + (f" | 验证点：{items[:200]}" if items else ""))
    new_lines = []
    for j, c in enumerate(new_cases):
        steps = "；".join(str(st.get("action") or "") for st in c.get("steps") or [] if isinstance(st, dict))
        new_lines.append(f"[{j}] {c.get('title') or ''} | 步骤：{steps[:300]} | 预期：{str(c.get('expected_result') or '')[:200]}")
    return (
        "## 已有用例（[用例编号] [模块] 标题 | 验证点）\n" + "\n".join(ex_lines) + "\n\n"
        "## 新生成用例\n" + "\n".join(new_lines) + "\n\n"
        "逐条判断新用例是否与某条已有用例重复：同一业务功能里，入口、操作和要核对的结果基本相同即为重复（文字表述不同也算）；"
        "不同业务功能（如维修工单与服务订单审批）一律不算重复；同一页面但验证点不同、或核对的结果不同，不算重复。"
        "duplicate_of 原样填方括号里的已有用例编号（如 TC-ZN-0768），不重复填 null。"
        "每条新用例都要返回。"
    )


def parse_dedupe(result: dict | None, n_new: int, labels: dict[str, int]) -> dict[int, tuple[int, str]]:
    """去重结果 → {新用例下标: (已有用例序号, reason)}。labels 是本批 {用例编号: 序号}，编号对不上的丢掉。"""
    out: dict[int, tuple[int, str]] = {}
    for it in (result or {}).get("results") or []:
        if not isinstance(it, dict):
            continue
        idx, dup = it.get("index"), it.get("duplicate_of")
        ref = labels.get(str(dup).strip()) if dup is not None else None
        if isinstance(idx, int) and 0 <= idx < n_new and ref is not None:
            out[idx] = (ref, str(it.get("reason") or ""))
    return out


async def dedupe(new_cases: list[dict], existing: list) -> tuple[list[dict], list[dict], str | None]:
    """剔除与已有用例重复的新用例。返回 (保留的用例, 剔除清单[{title, duplicate_of, reason}], error)。

    调用失败时全部保留（宁可重复交 Review，也不丢用例），error 如实返回。
    """
    from app.agents.llm import get_provider
    if not new_cases or not existing:
        return new_cases, [], None
    provider = get_provider()
    dups: dict[int, tuple[int, str]] = {}
    try:
        for start in range(0, len(existing), _DEDUPE_BATCH):
            batch = existing[start:start + _DEDUPE_BATCH]
            out = await provider.tool(_DEDUPE_SYSTEM, build_dedupe_prompt(new_cases, batch, start),
                                      "submit_dedupe", _DEDUPE_SCHEMA, _MAX_TOKENS, reasoning_effort="low")
            labels = {existing_label(c, i): i for i, c in enumerate(batch, start + 1)}
            for idx, hit in parse_dedupe(out, len(new_cases), labels).items():
                dups.setdefault(idx, hit)
    except Exception as e:  # noqa: BLE001
        logger.warning("影响用例去重失败，全部保留：%s", e)
        return new_cases, [], str(e)[:300]
    dropped = []
    for idx, (ref, reason) in sorted(dups.items()):
        ex = existing[ref - 1]
        dropped.append({"title": new_cases[idx].get("title"), "source_reason": new_cases[idx].get("reason"),
                        "duplicate_of": _attr(ex, "case_id"), "duplicate_uuid": _attr(ex, "id"),
                        "duplicate_title": _attr(ex, "title"), "reason": reason})
    return [c for i, c in enumerate(new_cases) if i not in dups], dropped, None
