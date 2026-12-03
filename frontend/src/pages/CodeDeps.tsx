import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Alert, Button, Card, Col, Empty, Input, List, Row, Segmented, Select, Space, Spin, Statistic, Table, Tabs, Tag, Tooltip, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { codeImpactApi } from '../api'
import CodeGraphView from '../components/CodeGraphView'
import type { ApiCaller, ApiIndexStatus, ApiLocateResult, ApiLocateTarget, GraphBrowseNode, GraphNeighbor, GraphNodeDetail, GuardianRepo, RepoApiOverview } from '../types/api'

/**
 * Guardian 代码依赖图谱：左边仓库总览（图谱状态），右边选中仓库的接口总览 / 按名称找节点，下方看节点详情。
 * 顶部按接口地址跨仓库查：前端调后端只是一串地址字符串，图里没有这条边，由 envoy 的跨仓调用索引补。
 * 顶部结果只给摘要，调用位置、使用页面与关系图都在点接口路径打开的节点详情里，不重复列。
 * 数据全部来自 Guardian envoy（guardian_repos / guardian_graph），平台不存图谱。
 * 选中的仓库与节点写在 URL（?repo=&iri=），链接可以直接发给别人。
 */

/** 像接口地址：/段/段...（带不带服务前缀都算） */
const API_RE = /^\/?[A-Za-z][\w-]*\/\S+$/
const fileIri = (path: string) => `https://guardian.dev/ns#file/${encodeURIComponent(path)}`
const INDEX_HINT: Record<ApiIndexStatus, string> = {
  ready: '',
  loading: 'Guardian 刚重启，接口调用索引还在建（约 1 分钟），稍后重试',
  unavailable: 'Guardian 未提供接口调用索引（envoy 版本过旧或未配置仓库清单）',
}
/** 图谱里的文件名 → 源码路径（去 ./ 与 .vue 垫片后缀） */
const cleanPath = (p: string) => p.replace(/^\.\//, '').replace(/\.vue\.ts$/, '.vue')
const baseName = (p: string) => p.split('/').pop() || p
const uniq = <T,>(xs: T[]) => [...new Set(xs)]
const mono: CSSProperties = { fontFamily: 'monospace' }
const gray: CSSProperties = { color: '#999' }

/** 一个调用点用到它的页面/组件 */
function UsedByList({ caller, onOpen }: { caller: ApiCaller; onOpen: (repo: string, iri: string) => void }) {
  const nodes = caller.usedByNodes || (caller.usedBy || []).map((name) => ({ name, iri: '' }))
  const total = caller.usedByTotal ?? nodes.length
  return (
    <div style={{ padding: '4px 0 4px 8px' }}>
      <div style={{ ...gray, fontSize: 12, marginBottom: 4 }}>
        通过 {[caller.key, ...(caller.via || [])].filter(Boolean).join(' / ')} 用到这个接口的页面/组件（{total}）：
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: '2px 16px' }}>
        {nodes.map((n) => (
          <div key={n.name} style={{ ...mono, fontSize: 12, wordBreak: 'break-all' }}>
            {n.iri ? <a onClick={() => onOpen(caller.repo, n.iri)}>{cleanPath(n.name)}</a> : cleanPath(n.name)}
          </div>
        ))}
      </div>
      {total > nodes.length && <div style={{ ...gray, fontSize: 12, marginTop: 4 }}>只列出前 {nodes.length} 个</div>}
    </div>
  )
}

/** 前端调用方：一行一个调用位置，展开看用到它的页面/组件 */
function CallerTable({ callers, onOpen }: { callers: ApiCaller[]; onOpen: (repo: string, iri: string) => void }) {
  if (!callers.length) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没找到前端调用（前缀来自环境变量的拼接地址、APP 原生代码里的扫不到）" />
  }
  type Row = ApiCaller & { rowKey: string }
  const rows: Row[] = callers.map((c, i) => ({ ...c, rowKey: `${c.repo}:${c.file}:${c.line}:${i}` }))
  const columns: ColumnsType<Row> = [
    { title: '调用方仓库', dataIndex: 'repo', key: 'repo', width: 150, render: (v) => <Tag color="cyan">{v}</Tag> },
    {
      title: '调用位置', key: 'loc', render: (_, c) => {
        const target = c.symbolIri || c.fileIri
        return (
          <div style={{ wordBreak: 'break-all' }}>
            {target ? <a onClick={() => onOpen(c.repo, target)}>{c.file}</a> : c.file}
            <span style={gray}>:{c.line}</span>
            <div style={{ ...mono, ...gray, fontSize: 12 }}>{c.url}</div>
          </div>
        )
      },
    },
    {
      title: '常量 / 包装函数', key: 'name', width: 230, render: (_, c) => (
        <Space size={2} wrap>
          {c.key && <Tooltip title="地址赋给的常量"><Tag bordered={false}>{c.key}</Tag></Tooltip>}
          {(c.via || []).map((v) => <Tooltip key={v} title="同文件里包装这个地址的函数"><Tag bordered={false} color="blue">{v}()</Tag></Tooltip>)}
          {!c.key && !c.via?.length && <span style={gray}>地址直接写在调用处</span>}
        </Space>
      ),
    },
    {
      title: '使用页面/组件', key: 'used', width: 110, align: 'right', render: (_, c) => {
        if (c.graph === 'loading') return <Tag color="processing">图谱加载中</Tag>
        if (c.graph === 'none') return <Tooltip title="该仓库没建图谱（如 Flutter APP）或图里找不到这个文件，只能给出调用位置"><Tag>无图谱</Tag></Tooltip>
        const n = c.usedByTotal ?? c.usedBy?.length ?? 0
        return n ? <b>{n}</b> : <Tooltip title="常量/函数没被别的文件引用：页面就是调用位置所在文件本身"><span style={gray}>—</span></Tooltip>
      },
    },
  ]
  return (
    <Table<Row> size="small" rowKey="rowKey" columns={columns} dataSource={rows}
      pagination={rows.length > 10 ? { pageSize: 10, size: 'small', showSizeChanger: false } : false}
      expandable={{
        rowExpandable: (c) => !!(c.usedByNodes?.length || c.usedBy?.length),
        expandedRowRender: (c) => <UsedByList caller={c} onOpen={onOpen} />,
        defaultExpandedRowKeys: rows.length <= 2 ? rows.map((r) => r.rowKey) : [],
      }} />
  )
}

/** 顶部按地址查的一个目标仓库：只给摘要，详情点进节点看 */
function LocateSummary({ result, target: t, onDetail, onOpen }: {
  result: ApiLocateResult
  target: ApiLocateTarget
  onDetail: (repo: string, iri: string) => void
  onOpen: (repo: string, iri: string) => void
}) {
  const [showCallers, setShowCallers] = useState(false)
  const callerRepos = uniq(t.callers.map((c) => c.repo))
  const pages = uniq(t.callers.flatMap((c) => (c.usedBy || []).map((u) => `${c.repo}:${u}`))).length
  const loading = t.callers.some((c) => c.graph === 'loading')
  return (
    <div style={{ border: '1px solid #f0f0f0', borderRadius: 6, padding: '10px 12px' }}>
      <Space wrap size={6}>
        <span style={gray}>后端仓库</span><Tag color="blue">{t.repo}</Tag>
        {result.api && <span style={{ ...gray, fontSize: 12 }}>服务前缀 /{result.api.prefix} → {t.repo}</span>}
      </Space>
      {t.endpoints.length === 0 ? (
        <div style={{ marginTop: 6 }}>
          <b style={mono}>{t.path}</b>
          <span style={{ ...gray, marginLeft: 8 }}>后端代码里没找到这个路径的 Mapping 声明（可能是拼接路径、网关转发或接口已删）</span>
        </div>
      ) : t.endpoints.map((e) => (
        <div key={`${e.method} ${e.file}:${e.line}`} style={{ marginTop: 6, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <Tag color="green" style={{ marginRight: 0 }}>{e.method}</Tag>
          <Tooltip title="看接口详情：声明处、前端调用方、使用页面、关系图">
            <a style={{ ...mono, fontWeight: 600 }} onClick={() => onDetail(t.repo, e.iri)}>{e.path}</a>
          </Tooltip>
          <span style={gray}>声明在</span>
          <Tooltip title={e.file}><a onClick={() => onOpen(t.repo, fileIri(e.file))}>{baseName(e.file)}:{e.line}</a></Tooltip>
        </div>
      ))}
      <div style={{ marginTop: 8, display: 'flex', gap: 24, flexWrap: 'wrap', alignItems: 'baseline' }}>
        <span>前端调用 {t.endpoints[0] && t.callers.length
          ? <a style={{ fontSize: 16, fontWeight: 600 }} onClick={() => onDetail(t.repo, t.endpoints[0].iri)}>{t.callers.length}</a>
          : <b style={{ fontSize: 16 }}>{t.callers.length}</b>} 处</span>
        <span>来自 {callerRepos.length ? callerRepos.map((r) => <Tag key={r} color="cyan">{r}</Tag>) : <span style={gray}>无</span>}</span>
        <span>使用页面/组件 <b style={{ fontSize: 16 }}>{pages}</b> 个{loading && <Tag color="processing" style={{ marginLeft: 6 }}>部分图谱加载中</Tag>}</span>
        {t.endpoints.length === 0 && t.callers.length > 0 && (
          <a onClick={() => setShowCallers((v) => !v)}>{showCallers ? '收起调用位置' : '看调用位置'}</a>
        )}
      </div>
      {t.endpoints.length > 0 && t.callers.length > 0 && (
        <div style={{ ...gray, fontSize: 12, marginTop: 4 }}>点接口路径或调用数，看调用位置、使用页面与关系图</div>
      )}
      {showCallers && <div style={{ marginTop: 8 }}><CallerTable callers={t.callers} onOpen={onOpen} /></div>}
    </div>
  )
}

function LocatePanel({ result, onDetail, onOpen }: {
  result: ApiLocateResult
  onDetail: (repo: string, iri: string) => void
  onOpen: (repo: string, iri: string) => void
}) {
  if (result.index !== 'ready') return <Alert type="warning" showIcon message={INDEX_HINT[result.index]} />
  if (!result.targets.length) {
    return <Alert type="info" showIcon message={`没找到接口 ${result.query}`}
      description="地址前缀对不上任何仓库、后端没有声明这个路径、也没有前端调用它。可以去掉服务前缀只输路径再试，或在下方选仓库看接口总览。" />
  }
  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      {result.targets.map((t) => <LocateSummary key={t.repo} result={result} target={t} onDetail={onDetail} onOpen={onOpen} />)}
    </Space>
  )
}

type EpRow = RepoApiOverview['endpoints'][number]
type ApiView = 'all' | 'called' | 'uncalled' | 'undeclared'

/** 仓库接口总览：后端仓库看声明的接口与调用方，前端仓库看调了哪些后端接口 */
function RepoApis({ repo, onDetail, onLocate }: {
  repo: string
  onDetail: (iri: string) => void
  onLocate: (url: string) => void
}) {
  const [data, setData] = useState<RepoApiOverview | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('')
  const [view, setView] = useState<ApiView>('all')
  const [side, setSide] = useState<'declared' | 'outbound'>('declared')
  const [target, setTarget] = useState<string>('all')

  const load = () => {
    setLoading(true)
    setError('')
    codeImpactApi.graphApis(repo)
      .then((r) => {
        setData(r.data)
        setSide(r.data.endpoints.length || !r.data.outbound.length ? 'declared' : 'outbound')
      })
      .catch((e) => { setData(null); setError(errText(e, '取接口总览失败')) })
      .finally(() => setLoading(false))
  }
  useEffect(() => { setData(null); setFilter(''); setView('all'); setTarget('all'); load() }, [repo])

  const f = filter.trim().toLowerCase()
  const eps = useMemo(() => (data?.endpoints || [])
    .filter((e) => (view === 'all' || (view === 'called' ? e.callers > 0 : e.callers === 0)))
    .filter((e) => !f || e.path.toLowerCase().includes(f) || e.file.toLowerCase().includes(f)), [data, view, f])
  const undeclared = useMemo(() => (data?.undeclared || []).filter((u) => !f || u.path.toLowerCase().includes(f)), [data, f])
  const outbound = useMemo(() => (data?.outbound || [])
    .filter((o) => target === 'all' || o.target === target)
    .filter((o) => !f || o.path.toLowerCase().includes(f) || o.files.some((x) => x.toLowerCase().includes(f))), [data, target, f])

  if (loading) return <div style={{ textAlign: 'center', padding: 24 }}><Spin /></div>
  if (error) return <Alert type="error" showIcon message={error} action={<Button size="small" onClick={load}>重试</Button>} />
  if (!data) return null
  if (data.index !== 'ready') return <Alert type="warning" showIcon message={INDEX_HINT[data.index]} action={<Button size="small" onClick={load}>重试</Button>} />
  if (!data.endpoints.length && !data.outbound.length && !data.undeclared.length) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这个仓库既没声明 Spring 接口，也没扫到调用后端接口的地址" />
  }

  const called = data.endpoints.filter((e) => e.callers > 0).length
  const epColumns: ColumnsType<EpRow> = [
    { title: '方法', dataIndex: 'method', key: 'method', width: 76, render: (v) => <Tag color="green">{v}</Tag> },
    { title: '接口路径', dataIndex: 'path', key: 'path', sorter: (a, b) => a.path.localeCompare(b.path),
      render: (v, e) => <a style={{ ...mono, wordBreak: 'break-all' }} onClick={() => onDetail(e.iri)}>{v}</a> },
    { title: '声明在', dataIndex: 'file', key: 'file', width: 290, ellipsis: { showTitle: false },
      sorter: (a, b) => baseName(a.file).localeCompare(baseName(b.file)),
      render: (v, e) => <Tooltip title={v}><span>{baseName(v)}<span style={gray}>:{e.line}</span></span></Tooltip> },
    { title: '前端调用', dataIndex: 'callers', key: 'callers', width: 110, align: 'right', defaultSortOrder: 'descend',
      sorter: (a, b) => a.callers - b.callers,
      render: (v, e) => (v ? <Tooltip title={`来自 ${e.callerRepos.join('、')}`}><b>{v}</b> <span style={{ ...gray, fontSize: 12 }}>处</span></Tooltip> : <span style={gray}>0</span>) },
  ]
  const declaredPart = (
    <>
      <Space wrap style={{ marginBottom: 8 }}>
        <Segmented size="small" value={view} onChange={(v) => setView(v as ApiView)} options={[
          { label: `全部 ${data.endpoints.length}`, value: 'all' },
          { label: `有前端调用 ${called}`, value: 'called' },
          { label: `无前端调用 ${data.endpoints.length - called}`, value: 'uncalled' },
          ...(data.undeclared.length ? [{ label: <Tooltip title="前端在调、本仓库却没找到 Mapping 声明：拼接路径、网关转发，或接口已删">在调但没声明 {data.undeclared.length}</Tooltip>, value: 'undeclared' }] : []),
        ]} />
        {view === 'uncalled' && <span style={{ ...gray, fontSize: 12 }}>没有前端调用不代表废弃：可能只给 APP、小程序或其他后端调用</span>}
      </Space>
      {view === 'undeclared' ? (
        <Table size="small" rowKey="path" dataSource={undeclared} pagination={{ pageSize: 10, size: 'small', showSizeChanger: false }}
          columns={[
            { title: '前端调用的路径', dataIndex: 'path', key: 'path',
              render: (v: string) => <a style={{ ...mono, wordBreak: 'break-all' }} onClick={() => onLocate(`/${repo}${v}`)}>{v}</a> },
            { title: '调用方仓库', dataIndex: 'callerRepos', key: 'repos', width: 220,
              render: (v: string[]) => v.map((r) => <Tag key={r} color="cyan">{r}</Tag>) },
            { title: '调用处', dataIndex: 'callers', key: 'callers', width: 80, align: 'right' },
          ]} />
      ) : (
        <Table<EpRow> size="small" rowKey={(e) => `${e.method} ${e.path} ${e.file}:${e.line}`} columns={epColumns} dataSource={eps}
          pagination={{ pageSize: 10, size: 'small', showSizeChanger: false, showTotal: (n) => `共 ${n} 个` }} />
      )}
    </>
  )
  const targets = uniq(data.outbound.map((o) => o.target))
  const outboundPart = (
    <>
      <Space wrap style={{ marginBottom: 8 }}>
        <span style={gray}>后端仓库</span>
        <Select size="small" style={{ width: 260 }} value={target} onChange={setTarget} showSearch options={[
          { label: `全部（${data.outbound.length} 个接口）`, value: 'all' },
          ...targets.map((t) => ({ label: `${t}（${data.outbound.filter((o) => o.target === t).length}）`, value: t })),
        ]} />
        <span style={{ ...gray, fontSize: 12 }}>
          共调用 {targets.length} 个后端仓库的 {data.outbound.length} 个接口，{data.outbound.filter((o) => o.declared).length} 个能对上后端声明
        </span>
      </Space>
      <Table size="small" rowKey={(o) => `${o.target} ${o.path}`} dataSource={outbound}
        pagination={{ pageSize: 10, size: 'small', showSizeChanger: false, showTotal: (n) => `共 ${n} 个` }}
        columns={[
          { title: '后端仓库', dataIndex: 'target', key: 'target', width: 170, render: (v: string) => <Tag color="blue">{v}</Tag> },
          { title: '接口路径', dataIndex: 'path', key: 'path',
            render: (v: string, o) => (
              <span>
                <a style={{ ...mono, wordBreak: 'break-all' }} onClick={() => onLocate(`/${o.target}${v}`)}>{v}</a>
                {!o.declared && <Tooltip title="后端仓库里没找到这个路径的 Mapping 声明：拼接路径、网关转发，或接口已删"><Tag style={{ marginLeft: 6 }}>未找到声明</Tag></Tooltip>}
              </span>
            ) },
          { title: '调用文件', dataIndex: 'files', key: 'files', width: 220, ellipsis: { showTitle: false },
            render: (v: string[]) => <Tooltip title={<span style={{ whiteSpace: 'pre-wrap' }}>{v.join('\n')}</span>}>
              <span>{baseName(v[0] || '')}{v.length > 1 && <span style={gray}> 等 {v.length} 个</span>}</span></Tooltip> },
          { title: '调用处', dataIndex: 'sites', key: 'sites', width: 80, align: 'right' },
        ]} />
    </>
  )
  const both = data.outbound.length > 0 && (data.endpoints.length > 0 || data.undeclared.length > 0)
  return (
    <>
      <Space wrap style={{ marginBottom: 8, width: '100%', justifyContent: 'space-between' }}>
        <Space wrap>
          {both && <Segmented value={side} onChange={(v) => setSide(v as typeof side)} options={[
            { label: '本仓库声明的接口', value: 'declared' }, { label: '本仓库调用的接口', value: 'outbound' }]} />}
          <Input allowClear size="small" style={{ width: 260 }} placeholder="筛选接口路径 / 文件名" value={filter} onChange={(e) => setFilter(e.target.value)} />
        </Space>
        <span style={{ ...gray, fontSize: 12 }}>点接口路径看详情（声明处、前端调用方、使用页面、关系图）</span>
      </Space>
      {side === 'declared' ? declaredPart : outboundPart}
    </>
  )
}

const TYPE_TAG: Record<string, { color: string; text: string }> = {
  File: { color: 'blue', text: '文件' },
  Symbol: { color: 'purple', text: '符号' },
  Table: { color: 'gold', text: '表' },
  Endpoint: { color: 'green', text: '接口' },
}
const EDGE_TEXT: Record<string, string> = {
  references: '引用', calls: '调用', depends_on: '依赖', reads: '读表', writes: '写表', serves: '接口处理',
}

type RepoStatus = 'ready' | 'loading' | 'none'
const repoStatus = (r: GuardianRepo): RepoStatus => (r.graphLoading ? 'loading' : r.graphReady ? 'ready' : 'none')
const STATUS_TAG: Record<RepoStatus, JSX.Element> = {
  ready: <Tag color="success">已建图谱</Tag>,
  loading: <Tag color="processing">加载中</Tag>,
  none: <Tag>未建图谱</Tag>,
}

const errText = (e: any, fallback: string) => e?.response?.data?.detail || fallback

function TypeTag({ type }: { type: string }) {
  const t = TYPE_TAG[type] || { color: 'default', text: type }
  return <Tag color={t.color} style={{ marginRight: 6 }}>{t.text}</Tag>
}

/** 节点名：符号名下面小字给全名，方便核对重名 */
function NodeName({ node, onOpen }: { node: GraphBrowseNode; onOpen?: (iri: string) => void }) {
  const name = onOpen ? <a onClick={() => onOpen(node.iri)}>{node.name}</a> : <b>{node.name}</b>
  return (
    <span style={{ wordBreak: 'break-all' }}>
      <TypeTag type={node.type} />{name}
      {node.type === 'Symbol' && node.label !== node.name && (
        <div style={{ fontSize: 12, color: '#999', fontFamily: 'monospace', marginTop: 2 }}>{node.label}</div>
      )}
    </span>
  )
}

function NeighborList({ title, hint, items, total, onOpen }: {
  title: string; hint: string; items: GraphNeighbor[]; total: number; onOpen: (iri: string) => void
}) {
  return (
    <Card size="small" style={{ marginTop: 12 }}
      title={<Space>{title}<Tag>{total}</Tag><span style={{ fontWeight: 'normal', color: '#999', fontSize: 12 }}>{hint}</span></Space>}>
      {items.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="无" /> : (
        <List size="small" dataSource={items} style={{ maxHeight: 360, overflow: 'auto' }} renderItem={(n) => (
          <List.Item extra={<Space size={4}>
            {n.edges.map((e) => <Tag key={e} bordered={false}>{EDGE_TEXT[e] || e}</Tag>)}
            {n.count > 1 && <Tooltip title="汇总的引用条数"><span style={{ color: '#999' }}>×{n.count}</span></Tooltip>}
          </Space>}>
            <NodeName node={n} onOpen={onOpen} />
          </List.Item>
        )} />
      )}
      {total > items.length && <div style={{ color: '#999', marginTop: 6 }}>只列出前 {items.length} 个（按引用条数排序）</div>}
    </Card>
  )
}

export default function CodeDeps() {
  const [params, setParams] = useSearchParams()
  const repo = params.get('repo') || ''
  const iri = params.get('iri') || ''

  const [repos, setRepos] = useState<GuardianRepo[]>([])
  const [reposLoading, setReposLoading] = useState(false)
  const [reposError, setReposError] = useState('')
  const [repoFilter, setRepoFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | RepoStatus>('all')

  const [tab, setTab] = useState<'apis' | 'search'>('apis')
  const [query, setQuery] = useState('')
  const [searching, setSearching] = useState(false)
  const [results, setResults] = useState<{ matches: GraphBrowseNode[]; total: number } | null>(null)
  const [searchError, setSearchError] = useState('')

  const [apiQuery, setApiQuery] = useState('')
  const [locating, setLocating] = useState(false)
  const [located, setLocated] = useState<ApiLocateResult | null>(null)
  const [locateError, setLocateError] = useState('')
  // 仓库内搜索输了别的仓库的接口地址：提示去顶部看
  const [elsewhere, setElsewhere] = useState<string | null>(null)

  const [showGraph, setShowGraph] = useState(true)
  const [detail, setDetail] = useState<GraphNodeDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const topRef = useRef<HTMLDivElement>(null)
  const detailRef = useRef<HTMLDivElement>(null)

  const loadRepos = () => {
    setReposLoading(true)
    setReposError('')
    codeImpactApi.repos()
      .then((r) => setRepos(r.data))
      .catch((e) => setReposError(errText(e, '取 Guardian 仓库清单失败')))
      .finally(() => setReposLoading(false))
  }
  useEffect(loadRepos, [])

  const select = (next: { repo?: string; iri?: string }) => {
    const p: Record<string, string> = {}
    const r = next.repo ?? repo
    if (r) p.repo = r
    if (next.iri) p.iri = next.iri
    setParams(p)
  }
  /** 打开节点详情并滚过去 */
  const openDetail = (r: string, x: string) => {
    select({ repo: r, iri: x })
    setTimeout(() => detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 200)
  }

  // 换仓库清空搜索
  useEffect(() => { setResults(null); setSearchError(''); setQuery(''); setElsewhere(null) }, [repo])

  const locate = async (q: string) => {
    if (!q.trim()) return null
    setApiQuery(q.trim())
    setLocating(true)
    setLocateError('')
    try {
      const r = await codeImpactApi.graphLocate(q.trim())
      setLocated(r.data)
      return r.data
    } catch (e) {
      setLocated(null)
      setLocateError(errText(e, '按接口地址查询失败'))
      return null
    } finally {
      setLocating(false)
    }
  }
  /** 接口总览里点没有图谱节点的地址：放到顶部按地址查 */
  const locateFromList = (url: string) => {
    void locate(url)
    topRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  useEffect(() => {
    if (!repo || !iri) { setDetail(null); setDetailError(''); return }
    setDetailLoading(true)
    setDetailError('')
    codeImpactApi.graphNode(repo, iri)
      .then((r) => setDetail(r.data))
      .catch((e) => { setDetail(null); setDetailError(errText(e, '查询节点失败')) })
      .finally(() => setDetailLoading(false))
  }, [repo, iri])

  const search = async (q: string) => {
    if (!repo || !q.trim()) return
    setSearching(true)
    setSearchError('')
    setElsewhere(null)
    let term = q.trim()
    // 带服务前缀的接口地址（/service-api/x/y）：图里的接口不含网关前缀，前缀是本仓库就去掉再搜
    if (API_RE.test(term)) {
      const loc = await locate(term)
      if (loc?.api?.repo === repo) term = loc.api.path
      else if (loc?.api) setElsewhere(loc.api.repo)
    }
    codeImpactApi.graphSearch(repo, term)
      .then((r) => setResults(r.data))
      .catch((e) => { setResults(null); setSearchError(errText(e, '搜索失败')) })
      .finally(() => setSearching(false))
  }

  const counts = useMemo(() => {
    const c = { ready: 0, loading: 0, none: 0 }
    repos.forEach((r) => { c[repoStatus(r)] += 1 })
    return c
  }, [repos])

  const shownRepos = useMemo(() => repos.filter((r) =>
    (statusFilter === 'all' || repoStatus(r) === statusFilter)
    && (!repoFilter || r.name.toLowerCase().includes(repoFilter.toLowerCase()))), [repos, repoFilter, statusFilter])

  const current = repos.find((r) => r.name === repo)
  const isEndpoint = detail?.node?.type === 'Endpoint'

  const columns: ColumnsType<GuardianRepo> = [
    { title: '仓库', dataIndex: 'name', key: 'name', ellipsis: true,
      render: (v, r) => <Tooltip title={r.git}><span style={{ fontWeight: v === repo ? 600 : undefined }}>{v}</span></Tooltip> },
    { title: '状态', key: 'status', width: 96, render: (_, r) => STATUS_TAG[repoStatus(r)] },
    { title: '规模', dataIndex: 'graphTriples', key: 'size', width: 80, align: 'right',
      sorter: (a, b) => (a.graphTriples || 0) - (b.graphTriples || 0),
      render: (v?: number) => (v ? <Tooltip title={`${v.toLocaleString()} 条图谱事实`}>{v >= 10000 ? `${Math.round(v / 1000)}k` : v}</Tooltip> : '-') },
  ]

  const searchPart = (
    <>
      <Input.Search enterButton="搜索" loading={searching} value={query} onChange={(e) => setQuery(e.target.value)} onSearch={search}
        placeholder="文件路径 / 类名 / 方法名 / 表名 / 接口路径，如 OrderService、t_order、/order/add" />
      {searchError && <Alert type="error" showIcon message={searchError} style={{ marginTop: 8 }} />}
      {elsewhere && (
        <Alert type="info" showIcon style={{ marginTop: 8 }}
          message={<span>这个接口地址属于仓库 <b>{elsewhere}</b>，摘要见页面顶部「按接口地址查」，或
            <a onClick={() => select({ repo: elsewhere })}> 切到 {elsewhere}</a></span>} />
      )}
      {results && (
        <div style={{ marginTop: 8 }}>
          <div style={{ color: '#999', marginBottom: 4 }}>
            共 {results.total} 个匹配{results.total > results.matches.length ? `，只列前 ${results.matches.length} 个，可输入更完整的名称` : ''}
          </div>
          <List size="small" bordered dataSource={results.matches} style={{ maxHeight: 280, overflow: 'auto' }}
            renderItem={(n) => (
              <List.Item style={{ background: n.iri === iri ? '#e6f4ff' : undefined }}>
                <NodeName node={n} onOpen={(x) => openDetail(repo, x)} />
              </List.Item>
            )} />
        </div>
      )}
    </>
  )

  return (
    <div style={{ padding: 20 }} ref={topRef}>
      <Row gutter={12} style={{ marginBottom: 16 }}>
        <Col span={6}><Card size="small"><Statistic title="仓库总数" value={repos.length} /></Card></Col>
        <Col span={6}><Card size="small"><Statistic title="已建图谱" value={counts.ready} valueStyle={{ color: '#389e0d' }} /></Card></Col>
        <Col span={6}><Card size="small"><Statistic title="加载中" value={counts.loading} valueStyle={{ color: '#1677ff' }} /></Card></Col>
        <Col span={6}><Card size="small"><Statistic title="未建图谱" value={counts.none} valueStyle={{ color: '#999' }} /></Card></Col>
      </Row>
      {counts.loading > 0 && (
        <Alert type="info" showIcon style={{ marginBottom: 12 }}
          message="Guardian 刚重启，图谱在后台加载（全部载完约 30 分钟），加载中的仓库暂时查不了，稍后点刷新" />
      )}

      <Card size="small" style={{ marginBottom: 12 }}
        title={<Space>按接口地址查<span style={{ fontWeight: 'normal', color: '#999', fontSize: 12 }}>不用选仓库：给出后端声明处、调用它的前端与页面数，点接口路径看详情</span></Space>}>
        <Input.Search enterButton="查询" loading={locating} value={apiQuery} onChange={(e) => setApiQuery(e.target.value)}
          onSearch={(q) => { void locate(q) }} allowClear
          placeholder="接口地址，带服务前缀如 /catalog-api/items/search，或只输路径 /items/search" />
        {locateError && <Alert type="error" showIcon message={locateError} style={{ marginTop: 8 }} />}
        {located && (
          <div style={{ marginTop: 12 }}>
            <LocatePanel result={located} onDetail={openDetail} onOpen={openDetail} />
          </div>
        )}
      </Card>

      <Row gutter={12}>
        <Col xs={24} lg={8}>
          <Card size="small" title="仓库" extra={<Button size="small" onClick={loadRepos} loading={reposLoading}>刷新</Button>}>
            <Space direction="vertical" style={{ width: '100%', marginBottom: 8 }}>
              <Input allowClear placeholder="筛选仓库名" value={repoFilter} onChange={(e) => setRepoFilter(e.target.value)} />
              <Segmented block size="small" value={statusFilter} onChange={(v) => setStatusFilter(v as typeof statusFilter)}
                options={[{ label: '全部', value: 'all' }, { label: '已建', value: 'ready' }, { label: '加载中', value: 'loading' }, { label: '未建', value: 'none' }]} />
            </Space>
            {reposError && <Alert type="error" showIcon message={reposError} style={{ marginBottom: 8 }} />}
            <Table rowKey="name" size="small" loading={reposLoading} columns={columns} dataSource={shownRepos}
              pagination={{ pageSize: 15, size: 'small', showSizeChanger: false }}
              onRow={(r) => ({
                onClick: () => repoStatus(r) === 'ready' && select({ repo: r.name }),
                style: { cursor: repoStatus(r) === 'ready' ? 'pointer' : 'not-allowed', background: r.name === repo ? '#e6f4ff' : undefined },
              })} />
            <div style={{ color: '#999', fontSize: 12 }}>点「已建图谱」的仓库开始查询；未建图谱的多是 Flutter / Python / 纯静态页，Guardian 暂不支持</div>
          </Card>
        </Col>

        <Col xs={24} lg={16}>
          {!current ? (
            <Card size="small"><Empty description="在左侧选一个已建图谱的仓库" /></Card>
          ) : (
            <>
              <Card size="small" title={<Space>{current.name}<Tag>{current.branch}</Tag>{STATUS_TAG[repoStatus(current)]}</Space>}
                styles={{ body: { paddingTop: 0 } }}>
                <Tabs activeKey={tab} onChange={(k) => setTab(k as typeof tab)} items={[
                  { key: 'apis', label: '接口总览', children: <RepoApis repo={repo} onDetail={(x) => openDetail(repo, x)} onLocate={locateFromList} /> },
                  { key: 'search', label: '按名称搜', children: searchPart },
                ]} />
              </Card>

              <div ref={detailRef} style={{ scrollMarginTop: 12 }}>
                {detailError && <Alert type="error" showIcon message={detailError} style={{ marginTop: 12 }} />}
                {detailLoading && <div style={{ textAlign: 'center', padding: 24 }}><Spin /></div>}
                {!detailLoading && detail && !detail.node && (
                  <Alert type="warning" showIcon style={{ marginTop: 12 }} message="该节点不在图谱中（可能图谱已刷新），请重新搜索" />
                )}
                {!detailLoading && detail?.node && (
                  <>
                    <Card size="small" style={{ marginTop: 12 }}>
                      <NodeName node={detail.node} />
                      {detail.file && (
                        <div style={{ marginTop: 6 }}>所在文件：<NodeName node={detail.file} onOpen={(x) => select({ iri: x })} /></div>
                      )}
                      {detail.api && (
                        <div style={{ marginTop: 6 }}>
                          声明处：
                          {detail.api.declaredIn.length === 0
                            ? <span style={gray}>{detail.api.status === 'ready' ? '没找到声明它的 Mapping 注解' : INDEX_HINT[detail.api.status]}</span>
                            : detail.api.declaredIn.map((e) => (
                              <span key={e.file} style={{ marginRight: 12 }}>
                                <Tooltip title={e.file}><a onClick={() => select({ iri: e.iri })}>{baseName(e.file)}</a></Tooltip>
                                <span style={gray}>:{e.line}</span>
                              </span>
                            ))}
                        </div>
                      )}
                      {detail.externalTotal > 0 && (
                        <div style={{ marginTop: 6, color: '#999', fontSize: 12 }}>另用到 {detail.externalTotal} 个仓库外符号（JDK / 三方库），不逐个列出</div>
                      )}
                    </Card>
                    <Card size="small" style={{ marginTop: 12 }}
                      title={<Space>关系图<span style={{ fontWeight: 'normal', color: '#999', fontSize: 12 }}>点节点以它为中心展开；悬停看全名与关系；虚线为跨仓前端调用</span></Space>}
                      extra={<Segmented size="small" value={showGraph ? 'on' : 'off'} onChange={(v) => setShowGraph(v === 'on')}
                        options={[{ label: '显示', value: 'on' }, { label: '收起', value: 'off' }]} />}>
                      {showGraph
                        ? <CodeGraphView repo={repo} detail={detail} onOpen={(r, x) => select({ repo: r, iri: x })} />
                        : <span style={{ color: '#999' }}>已收起</span>}
                    </Card>
                    {detail.api && (
                      <Card size="small" style={{ marginTop: 12 }}
                        title={<Space>前端调用方<Tag>{detail.api.callers.length}</Tag>
                          <span style={{ fontWeight: 'normal', color: '#999', fontSize: 12 }}>改这个接口会影响这些页面；展开一行看用到它的页面/组件</span></Space>}>
                        {detail.api.status !== 'ready'
                          ? <Alert type="warning" showIcon message={INDEX_HINT[detail.api.status]} />
                          : <CallerTable callers={detail.api.callers} onOpen={(r, x) => select({ repo: r, iri: x })} />}
                        <div style={{ ...gray, fontSize: 12, marginTop: 6 }}>
                          页面数按地址常量 / 包装函数被谁引用统计；点调用位置会打开那个常量或函数，看到的「被依赖」与此一致。
                          直接点开调用文件看到的是引用整个文件的页面（含只用了文件里别的接口的），会更多。
                        </div>
                      </Card>
                    )}
                    {/* 接口节点在图里没有仓内边，空列表不展示 */}
                    {!(isEndpoint && detail.dependentsTotal === 0) && (
                      <NeighborList title="被依赖" hint="谁用到了它——改它可能影响这些" items={detail.dependents}
                        total={detail.dependentsTotal} onOpen={(x) => select({ iri: x })} />
                    )}
                    {!(isEndpoint && detail.dependsOnTotal === 0) && (
                      <NeighborList title="依赖" hint="它用到了谁" items={detail.dependsOn}
                        total={detail.dependsOnTotal} onOpen={(x) => select({ iri: x })} />
                    )}
                    {detail.node.type === 'File' && (
                      <Card size="small" style={{ marginTop: 12 }} title={<Space>文件内符号<Tag>{detail.symbolsTotal}</Tag></Space>}>
                        {detail.symbols.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="无" /> : (
                          <List size="small" dataSource={detail.symbols} style={{ maxHeight: 320, overflow: 'auto' }}
                            renderItem={(s) => <List.Item><NodeName node={s} onOpen={(x) => select({ iri: x })} /></List.Item>} />
                        )}
                      </Card>
                    )}
                    <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginTop: 8 }}>
                      图谱按 {current.branch} 分支每天凌晨更新；符号之间的引用已汇总到所在文件。
                    </Typography.Paragraph>
                  </>
                )}
              </div>
            </>
          )}
        </Col>
      </Row>
    </div>
  )
}
