"""Guardian envoy MCP 客户端(HTTP)：查代码「合入态图谱」的确定性影响半径。

用途：代码变更影响分析时，把「改动文件在 master 上有谁依赖」这类**确定性事实**补进 LLM 上下文，
替代 LLM 靠 diff 猜调用方。Guardian 只读、图谱按 master 更新——提测分支的新代码不进图，
这里查的是「改动的存量文件在合入态有哪些下游」。

**降级安全铁律**：总开关关 / 未配置 / 不可达 / 未接入(空图) / 超时 —— 一律返回 None，绝不抛，
不改变影响分析的现有行为。envoy 是 MCP Streamable HTTP：JSON-RPC over POST，响应为 SSE 文本。
"""
from __future__ import annotations

import json
import logging
import re

import httpx

logger = logging.getLogger(__name__)


async def _config() -> dict | None:
    """读生效配置(后台 > env)。未启用返回 None。自开会话，调用方无需持有 db。"""
    try:
        from app.database import AsyncSessionLocal
        from app.services.app_settings import resolve_guardian_config
        async with AsyncSessionLocal() as db:
            cfg = await resolve_guardian_config(db)
        return cfg if cfg.get("enabled") else None
    except Exception as e:  # noqa: BLE001
        logger.info("Guardian 配置解析失败(降级跳过)：%s", e)
        return None


def _parse_sse(text: str) -> dict | None:
    """MCP Streamable HTTP 响应是 SSE：取 `data:` 行的 JSON；也兼容纯 JSON。"""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("data:"):
            try:
                return json.loads(s[5:].strip())
            except Exception:  # noqa: BLE001
                continue
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return None


async def _call_tool_detailed(cfg: dict, name: str, args: dict,
                              timeout: float | None = None) -> tuple[dict | None, str | None]:
    """调一个 MCP 工具，返回 (结构化结果, 错误原因)。成功时错误为 None，失败时结果为 None。"""
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}
    headers = {
        "authorization": f"Bearer {cfg['pat']}",
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout or cfg["timeout"]) as c:
            r = await c.post(cfg["base_url"], json=payload, headers=headers)
    except Exception as e:  # noqa: BLE001 不可达
        return None, f"Guardian 不可达：{e}"
    if r.status_code != 200:
        return None, f"Guardian 返回 HTTP {r.status_code}（多为 PAT 失效或无权限）"
    msg = _parse_sse(r.text)
    if not msg or msg.get("error"):
        return None, f"Guardian 协议错误：{(msg or {}).get('error')}"
    result = msg.get("result") or {}
    texts = [i.get("text") or "" for i in result.get("content") or [] if i.get("type") == "text"]
    if result.get("isError"):  # 工具执行失败（如找不到分支）：正文是错误说明，不能当结果用
        return None, (texts[0] if texts else "Guardian 工具执行失败").removeprefix("GuardianError: ")
    # MCP 工具正文在 content[].text（处理器输出 JSON 字符串）
    for t in texts:
        try:
            return json.loads(t), None
        except Exception:  # noqa: BLE001
            return {"text": t}, None
    return result.get("structuredContent") or None, None


async def _call_tool(cfg: dict, name: str, args: dict) -> dict | None:
    """调一个 MCP 工具，返回其结构化结果 dict；任何失败/错误 → None（降级场景用）。"""
    res, err = await _call_tool_detailed(cfg, name, args)
    if err:
        logger.info("Guardian 工具 %s 失败(降级)：%s", name, err)
    return res


def _path_variants(path: str) -> list[str]:
    """git diff 路径 → 图谱可能的节点路径，按命中概率排序（_impact_one 依次试，在图即停）。

    - 图谱路径通常带 './' 前缀（ingest 的 projectDir 口径），平台传的 git diff 路径不带；
    - .vue 单文件组件在图里是抽取 shim `x.vue.ts`（scip 只认 ts），按 `x.vue` 永远查不到。
    """
    p = (path or "").strip().lstrip("/")
    if p.startswith("./"):
        p = p[2:]
    bases = [p + ".ts", p] if p.endswith(".vue") else [p]
    out: list[str] = []
    for b in bases:
        out += ["./" + b, b]
    return out


def _with_repo(args: dict, repo: str | None) -> dict:
    """多仓库：指定了仓库才带 repo 参数；不带时 Guardian 用默认仓库（兼容只认单仓库的老 envoy）。"""
    return {**args, "repo": repo} if repo else args


async def _impact_one(cfg: dict, path: str, repo: str | None = None) -> dict | None:
    """单文件影响：按路径口径试多种变体，返回首个在图里的结果（新版 Guardian 给 found）、
    或首个有下游的结果；都没有则返回最后一次非 None。"""
    last: dict | None = None
    for v in _path_variants(path):
        res = await _call_tool(cfg, "guardian_impact", _with_repo({"path": v}, repo))
        if res is not None:
            last = res
            if res.get("found") is True or res.get("downstream"):
                return res
    return last


def _clean_dependents(downstream: list[dict], self_path: str) -> list[dict]:
    """从 downstream 里抽出「文件级依赖者」(去掉符号节点/自身)，给出干净可读的路径列表。
    符号节点形如 'scip-typescript npm ... `x.ts`/sym'；文件节点形如 './src/apis/index.ts'。"""
    self_norm = self_path.strip().lstrip("./").lstrip("/")
    out: list[dict] = []
    seen: set[str] = set()
    for d in downstream:
        node = str(d.get("node") or "")
        # 符号节点：TS 形如 'scip-typescript npm ...'，Java 形如 'semanticdb maven ...'（都带空格）
        if node.startswith(("scip-", "semanticdb", "http")) or " " in node or not node:
            continue  # 符号节点 / component 等，非文件
        p = _clean_file(node.lstrip("/"))
        if not p or p == self_norm or p in seen:
            continue
        seen.add(p)
        out.append({"file": p, "depth": d.get("depth"), "confidence": d.get("confidence")})
    return out


# 单文件图谱状态。新版 Guardian 返回 found（是否在图里）与 downstreamTotal（截断前下游规模），
# 能区分叶子与未入图；旧版两者都是空 downstream，只能标 no_dependents_found，不能当「确定无依赖」。
GRAPH_HAS_DEPENDENTS = "has_dependents"
GRAPH_LEAF = "leaf"                            # 在图里、确实没有依赖者（确定性事实）
GRAPH_NOT_IN_GRAPH = "not_in_graph"            # 不在图里：影响未知
GRAPH_NO_DEPENDENTS = "no_dependents_found"    # 旧版 Guardian：叶子 或 未入图，无法区分
GRAPH_NEW_FILE = "new_file"                    # 分支新增文件：master 图谱里必然没有
# 视为「图谱没给出信息」的状态：全部已有文件都是这些时按未接入处理
_UNKNOWN_STATUSES = {GRAPH_NOT_IN_GRAPH, GRAPH_NO_DEPENDENTS}


def _clean_file(p: str) -> str:
    p = (p or "").removeprefix("./")
    return p[:-3] if p.endswith(".vue.ts") else p  # .vue 页面的抽取 shim 还原成真实文件名


def _clean_api_callers(raw: list | None) -> list[dict]:
    """envoy apiCallers（改动文件声明的接口 → 调用它的前端）→ 平台口径：文件名去 ./ 与 .vue.ts shim。"""
    out: list[dict] = []
    for a in raw or []:
        callers = []
        for c in a.get("callers") or []:
            callers.append({
                "repo": c.get("repo"), "file": _clean_file(str(c.get("file") or "")), "line": c.get("line"),
                "url": c.get("url"),
                "used_by": [_clean_file(str(u)) for u in c.get("usedBy") or []],
                "used_by_total": c.get("usedByTotal") or 0,
            })
        out.append({"endpoint": a.get("endpoint"), "file": a.get("file"), "callers": callers,
                    "callers_total": a.get("callersTotal") or len(callers)})
    return out


def _graph_status(res: dict) -> str:
    found = res.get("found")
    if found is False:
        return GRAPH_NOT_IN_GRAPH
    # 仓内没人引用、但声明的接口被别的仓库（前端）调用，同样是有依赖者
    if res.get("downstream") or (res.get("downstreamTotal") or 0) > 0 or res.get("apiCallers"):
        return GRAPH_HAS_DEPENDENTS  # 截断后列表可能不全，但确有依赖者
    return GRAPH_LEAF if found is True else GRAPH_NO_DEPENDENTS


# 依赖者里的 Controller 最多再查这么多个（每个一次 guardian_impact 调用）
_MAX_CONTROLLER_HOPS = 24
# 测试/修数/临时用的 Controller 不对应用户页面，排到最后，名额先给业务 Controller
_AUX_CONTROLLER_RE = re.compile(r"(?:Test|Temp|FixData|Fix|Job\w*|Demo|Mock)Controller\.(?:java|kt)$")


def _is_controller(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.endswith(("Controller.java", "Controller.kt"))


async def _attach_controller_callers(cfg: dict, items: list[dict], repo: str | None) -> None:
    """后端改的多是 Service：前端调用方挂在依赖它的 Controller 的接口上，图谱里没有这条边。
    这里对依赖者中的 Controller 再查一跳，把其接口的跨仓前端调用方挂到 item.controller_api_callers，
    让 LLM 能落到真实前端页面，而不是凭类名猜「xx页」。失败静默跳过。"""
    import asyncio
    controllers: list[str] = []
    for it in items:
        for d in it.get("dependents") or []:
            f = d.get("file") or ""
            if _is_controller(f) and f not in controllers:
                controllers.append(f)
    controllers.sort(key=lambda f: bool(_AUX_CONTROLLER_RE.search(f.rsplit("/", 1)[-1])))  # 稳定排序
    controllers = controllers[:_MAX_CONTROLLER_HOPS]
    if not controllers:
        return

    async def one(f: str) -> list[dict]:
        try:
            res = await _impact_one(cfg, f, repo)
        except Exception:  # noqa: BLE001
            return []
        return _clean_api_callers((res or {}).get("apiCallers"))

    found = dict(zip(controllers, await asyncio.gather(*[one(f) for f in controllers])))
    for it in items:
        hops = [{"controller": d["file"], "api_callers": found[d["file"]]}
                for d in it.get("dependents") or [] if found.get(d.get("file"))]
        if hops:
            it["controller_api_callers"] = hops


async def impact_of(paths: list[str], new_paths: set[str] | None = None,
                    repo: str | None = None) -> dict | None:
    """逐改动文件查影响半径并聚合。返回
        {items:[{path, graph_status, dependents, downstream_count, hotness, gaps}], queried, total,
         unavailable_reason?}
    或 None（未启用/全部调用失败——由调用方走"LLM 推断"降级）。

    new_paths：分支新增的文件，不查图谱，直接标 new_file。
    repo：Guardian 仓库名（guardian_repos 列出），查该仓库的图谱；None 用 Guardian 默认仓库。
    已有文件**全部**查不到依赖者时，多半是该业务仓没接入图谱（envoy 绑定的是别的产品），
    此时 items 置空并给 unavailable_reason，按「图谱不可用」处理，不把整批空结果当事实。
    """
    if not paths:
        return None
    cfg = await _config()
    if not cfg:
        return None
    new_paths = new_paths or set()
    items: list[dict] = []
    attempted = 0  # 实际去查图谱的已有文件数
    for p in paths[: cfg["max_files"]]:
        if p in new_paths:
            items.append({"path": p, "graph_status": GRAPH_NEW_FILE, "dependents": [],
                          "downstream_count": 0, "hotness": None, "gaps": []})
            continue
        attempted += 1
        res = await _impact_one(cfg, p, repo)
        if res is None:
            continue
        ds = res.get("downstream") or []
        deps = _clean_dependents(ds, p)               # 文件级依赖者(干净可读)
        items.append({
            "path": p,
            "graph_status": _graph_status(res),
            "dependents": deps,
            # 下游总规模（含符号节点）：新版给截断前总数；旧版只能用返回条数
            "downstream_count": res.get("downstreamTotal") or len(ds),
            # 受影响的文件数（截断前）。判断「影响面大不大 / 列表有没有列全」只能看它——
            # downstream_count 大多是这些文件内部的符号节点，页面文件也能上百
            "dependent_files": res.get("dependentFiles") if res.get("dependentFiles") is not None else len(deps),
            "truncated": res.get("truncated"),
            "hotness": res.get("hotness"),
            "gaps": res.get("gaps") or [],
            # 跨仓调用方：改动文件声明的接口被哪些前端调用（图谱按仓库隔离，这层关系由 envoy 调用索引补）
            "api_callers": _clean_api_callers(res.get("apiCallers")),
            "api_endpoints_total": res.get("apiEndpointsTotal") or 0,
        })
    await _attach_controller_callers(cfg, items, repo)
    queried = min(len(paths), cfg["max_files"])
    existing = [it for it in items if it["graph_status"] != GRAPH_NEW_FILE]
    if attempted and not existing:  # 已有文件全部调用失败（不可达/鉴权/未装配）→ 交调用方降级
        return None
    if existing and all(it["graph_status"] in _UNKNOWN_STATUSES for it in existing):
        logger.info("Guardian 图谱对 %d 个已有改动文件均无有效信息，按未接入处理", len(existing))
        return {"items": [], "queried": queried, "total": len(paths),
                "unavailable_reason": f"图谱中查不到这 {len(existing)} 个已有改动文件，"
                                      "该仓库多半未接入 Guardian 图谱（envoy 绑定的产品不是这个仓库）或图谱过旧"}
    if not existing:
        return {"items": [], "queried": queried, "total": len(paths),
                "unavailable_reason": "改动均为分支新增文件，master 图谱中没有对应节点"}
    return {"items": items, "queried": queried, "total": len(paths)}


class ChangeSetUnavailable(RuntimeError):
    """取不到变更集。消息直接展示给用户（未启用 / 不可达 / 找不到分支等）。"""


# 变更集要 fetch + 算 diff，比影响查询慢得多，单独给足超时
_CHANGE_SET_TIMEOUT_SEC = 180


async def change_set(target: str, base: str = "master", repo: str | None = None) -> dict:
    """向 Guardian 要「target 相对 base」的变更集（文件清单 + unified diff）。

    职责边界：TraceAI 不持有业务仓库与 git 凭证，代码一律由 Guardian 拉取。
    这里取不到就是取不到，抛 ChangeSetUnavailable 让调用方把原因如实展示，
    不像影响查询那样静默降级——没有变更集就没有分析对象。
    repo：Guardian 仓库名（guardian_repos 列出）；None 用 Guardian 默认仓库。
    返回 Guardian 原样结果：{product, repo, base, headSha, mergeBase, files, diff,
    diffBytes, diffTruncated, fetchError?}。
    """
    cfg = await _config()
    if not cfg:
        raise ChangeSetUnavailable(
            "Guardian 未启用或未配置（系统设置 → Guardian：地址 / PAT / 开关）——代码变更分析的代码由 Guardian 提供")
    res, err = await _call_tool_detailed(cfg, "guardian_change_set",
                                         _with_repo({"target": target, "base": base or "master"}, repo),
                                         timeout=_CHANGE_SET_TIMEOUT_SEC)
    if err:
        raise ChangeSetUnavailable(f"{repo}：{err}" if repo else err)
    if not isinstance(res, dict) or "diff" not in res or not res.get("headSha"):
        raise ChangeSetUnavailable("Guardian 返回的变更集格式不对（envoy 版本过旧？需支持 guardian_change_set）")
    return res


async def list_repos() -> list[dict]:
    """Guardian 服务的业务仓库清单（代码变更分析的仓库下拉以此为准，平台不另行登记）。

    返回 [{name, product, branch, git, default, changeSet, graphReady}]。
    Guardian 未启用 / 不可达 / 版本过旧（没有 guardian_repos）时抛 ChangeSetUnavailable，原因如实展示。
    """
    cfg = await _config()
    if not cfg:
        raise ChangeSetUnavailable("Guardian 未启用或未配置（系统设置 → Guardian：地址 / PAT / 开关）")
    res, err = await _call_tool_detailed(cfg, "guardian_repos", {})
    if err:
        raise ChangeSetUnavailable(err)
    repos = (res or {}).get("repos")
    if not isinstance(repos, list):
        raise ChangeSetUnavailable("Guardian 返回的仓库清单格式不对（envoy 版本过旧？需支持 guardian_repos）")
    return repos


async def graph_browse(repo: str | None, args: dict) -> dict:
    """代码图谱浏览页：调 guardian_graph（search 按名称找节点 / node 看一个节点的依赖与被依赖）。

    给人看的页面，取不到就如实报原因（图谱加载中、没建图谱、envoy 版本过旧），抛 ChangeSetUnavailable。
    """
    cfg = await _config()
    if not cfg:
        raise ChangeSetUnavailable("Guardian 未启用或未配置（系统设置 → Guardian：地址 / PAT / 开关）")
    res, err = await _call_tool_detailed(cfg, "guardian_graph", _with_repo(args, repo))
    if err:
        if "guardian_graph" in err and "not found" in err.lower():
            err = "envoy 版本过旧，不支持图谱浏览（需 guardian_graph）"
        raise ChangeSetUnavailable(err)
    if not isinstance(res, dict):
        raise ChangeSetUnavailable("Guardian 返回的图谱数据格式不对")
    return res


async def ping() -> dict:
    """联调用：探测 Guardian 连通性。返回 {ok, detail}。"""
    cfg = await _config()
    if not cfg:
        return {"ok": False, "detail": "未启用或未配置(base_url/PAT/开关)"}
    res = await _call_tool(cfg, "guardian_ping", {})
    if res is None:
        return {"ok": False, "detail": f"连接失败或鉴权失败：{cfg['base_url']}"}
    return {"ok": True, "detail": res}
