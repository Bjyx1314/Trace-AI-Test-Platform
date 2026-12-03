import { Tooltip } from 'antd'
import type { GraphBrowseNode, GraphNeighbor, GraphNodeDetail } from '../types/api'

/**
 * 代码图谱关系图：以一个节点为中心的分栏图（不用力导向——真实图谱里一个节点动辄上百个邻居，力导向只会缠成一团）。
 *   左：它依赖谁    中：当前节点    右：谁依赖它    （接口节点）再右：前端调用方 → 使用它的页面/组件
 * 前端调用方来自 Guardian 的跨仓调用索引，与仓内依赖用不同颜色区分。点节点即以它为中心重新展开。
 */

interface Box {
  key: string
  label: string
  full: string
  color: string
  repo?: string    // 不传 = 当前仓库
  iri?: string     // 有 iri 才能点开
  tag?: string     // 左上角小标签（类型 / 仓库）
  edge?: string    // 与上一栏节点的边说明
}

const TYPE_STYLE: Record<string, { color: string; text: string }> = {
  File: { color: '#1677ff', text: '文件' },
  Symbol: { color: '#722ed1', text: '符号' },
  Table: { color: '#d48806', text: '表' },
  Endpoint: { color: '#389e0d', text: '接口' },
}
const EDGE_TEXT: Record<string, string> = {
  references: '引用', calls: '调用', depends_on: '依赖', reads: '读表', writes: '写表', serves: '接口处理',
}
const CALLER_COLOR = '#08979c'
const PAGE_COLOR = '#8c8c8c'

const MAX_PER_COLUMN = 18
const COL_W = 220
const GAP = 56
const ROW_H = 40
const BOX_H = 30

/** 10.5px 字号下标签的大致宽度（中文约 11px，ASCII 约 6px） */
const textWidth = (s: string) => [...s].reduce((w, ch) => w + (ch.charCodeAt(0) > 255 ? 11 : 6.2), 0)

/** 长路径只留末两段，全名放 tooltip */
const shortName = (s: string, segs = 2) => {
  const clean = s.replace(/^\.\//, '').replace(/\.vue\.ts$/, '.vue')
  const parts = clean.split('/')
  return parts.length > segs ? `…/${parts.slice(-segs).join('/')}` : clean
}

const nodeBox = (n: GraphBrowseNode, edge?: string): Box => {
  const t = TYPE_STYLE[n.type] || { color: '#595959', text: n.type }
  return { key: n.iri, label: shortName(n.name), full: n.name, color: t.color, iri: n.iri, tag: t.text, edge }
}
const neighborBox = (n: GraphNeighbor) =>
  nodeBox(n, `${n.edges.map((e) => EDGE_TEXT[e] || e).join('/')}${n.count > 1 ? ` ×${n.count}` : ''}`)

/** 一栏最多画 MAX_PER_COLUMN 个，多的折成一个「还有 N 个」 */
function capped(boxes: Box[], total: number, what: string): Box[] {
  const shown = boxes.slice(0, MAX_PER_COLUMN)
  const rest = Math.max(total, boxes.length) - shown.length
  return rest > 0
    ? [...shown, { key: `more-${what}`, label: `还有 ${rest} 个${what}，见下方列表`, full: '', color: '#bfbfbf' }]
    : shown
}

export default function CodeGraphView({ repo, detail, onOpen }: {
  repo: string
  detail: GraphNodeDetail
  onOpen: (repo: string, iri: string) => void
}) {
  const node = detail.node
  if (!node) return null

  const left = capped(detail.dependsOn.map(neighborBox), detail.dependsOnTotal, '依赖')
  const right = capped(detail.dependents.map(neighborBox), detail.dependentsTotal, '依赖者')
  // 接口：声明它的后端文件放左栏；前端调用方与使用页面放右侧两栏
  const declared: Box[] = (detail.api?.declaredIn || []).map((e) => ({
    key: `decl-${e.file}`, label: shortName(e.file), full: e.file, color: TYPE_STYLE.File.color,
    iri: e.iri, tag: '声明处', edge: '声明',
  }))
  const callers: Box[] = (detail.api?.callers || []).map((c) => ({
    key: `caller-${c.repo}-${c.file}-${c.line}`, label: shortName(c.file), full: `${c.repo}：${c.file}:${c.line}\n${c.url}`,
    color: CALLER_COLOR, repo: c.repo, iri: c.symbolIri || c.fileIri, tag: c.repo,
    edge: c.key || (c.via?.length ? `${c.via.join('、')}()` : '直接调用'),
  }))
  const pages: { box: Box; from: string }[] = []
  for (const c of detail.api?.callers || []) {
    const used = c.usedByNodes || (c.usedBy || []).map((name) => ({ name, iri: undefined as string | undefined }))
    for (const u of used) {
      pages.push({
        from: `caller-${c.repo}-${c.file}-${c.line}`,
        // 栏标题已说明是使用页面，不再加标签，把宽度留给路径
        box: { key: `page-${c.repo}-${u.name}`, label: shortName(u.name, 3), full: `${c.repo}：${u.name}`, color: PAGE_COLOR, repo: c.repo, iri: u.iri },
      })
    }
  }
  const leftCol = [...declared, ...left]
  // 前端调用方与仓内依赖者同栏（排在后面、换色），使用页面在下一栏
  const rightCol = [...right, ...(callers.length ? capped(callers, callers.length, '调用方') : [])]
  const uniqPages = [...new Map(pages.map((p) => [p.box.key, p.box])).values()]
  const columns: Box[][] = [leftCol, [nodeBox(node)], rightCol]
  if (uniqPages.length) columns.push(capped(uniqPages, uniqPages.length, '页面'))
  const centerIdx = 1

  const rows = Math.max(...columns.map((c) => c.length), 1)
  const height = rows * ROW_H + 40
  const width = columns.length * COL_W + (columns.length - 1) * GAP
  const pos = new Map<string, { x: number; y: number; col: number }>()
  columns.forEach((col, ci) => {
    const top = (height - col.length * ROW_H) / 2
    col.forEach((b, ri) => pos.set(`${ci}:${b.key}`, { x: ci * (COL_W + GAP), y: top + ri * ROW_H + (ROW_H - BOX_H) / 2, col: ci }))
  })
  const at = (ci: number, key: string) => pos.get(`${ci}:${key}`)

  // 边：左栏 → 中心（中心依赖它们），中心 → 右一栏（它们依赖中心），调用方 → 使用页面
  const edges: { from: { x: number; y: number }; to: { x: number; y: number }; color: string; dashed?: boolean }[] = []
  const c0 = at(centerIdx, node.iri)!
  const link = (a: { x: number; y: number }, b: { x: number; y: number }, color: string, dashed?: boolean) =>
    edges.push({ from: { x: a.x + COL_W, y: a.y + BOX_H / 2 }, to: { x: b.x, y: b.y + BOX_H / 2 }, color, dashed })
  leftCol.forEach((b) => { if (!b.key.startsWith('more-')) link(at(0, b.key)!, c0, '#d9d9d9') })
  rightCol.forEach((b) => {
    if (b.key.startsWith('more-')) return
    const caller = b.key.startsWith('caller-')
    link(c0, at(2, b.key)!, caller ? CALLER_COLOR : '#d9d9d9', caller)
  })
  for (const p of pages) {
    const a = at(2, p.from)
    const b = at(3, p.box.key)
    if (a && b) link(a, b, '#bfbfbf')
  }

  const headers = [
    declared.length ? '声明处 / 它依赖谁' : '它依赖谁',
    '当前节点',
    callers.length ? (right.length ? '谁依赖它 / 前端调用方（跨仓）' : '前端调用方（跨仓）') : '谁依赖它',
    '使用它的页面/组件',
  ].slice(0, columns.length)

  return (
    <div style={{ overflowX: 'auto', border: '1px solid #f0f0f0', borderRadius: 6, background: '#fafafa' }}>
      {/* 按容器宽度等比缩放，四栏也能一屏看全，不用横向滚动 */}
      <svg viewBox={`0 0 ${width + 24} ${height + 24}`} width="100%" style={{ display: 'block', margin: '0 auto', maxWidth: width + 24 }}>
        <g transform="translate(12, 20)">
          {headers.map((h, ci) => (
            <text key={h + ci} x={ci * (COL_W + GAP) + COL_W / 2} y={-4} textAnchor="middle" fontSize={12} fill="#8c8c8c">{h}</text>
          ))}
          {edges.map((e, i) => {
            const mx = (e.from.x + e.to.x) / 2
            return (
              <path key={i} d={`M${e.from.x},${e.from.y} C${mx},${e.from.y} ${mx},${e.to.y} ${e.to.x},${e.to.y}`}
                fill="none" stroke={e.color} strokeWidth={1.2} strokeDasharray={e.dashed ? '4 3' : undefined} />
            )
          })}
          {columns.map((col, ci) => col.map((b) => {
            const p = at(ci, b.key)!
            const center = ci === centerIdx
            const clickable = !!b.iri && !center
            const tip = [b.full, b.edge && `关系：${b.edge}`].filter(Boolean).join('\n')
            const tag = b.tag && b.tag.length > 14 ? `${b.tag.slice(0, 13)}…` : b.tag
            const lx = tag ? 14 + textWidth(tag) : 8
            const maxChars = Math.max(6, Math.floor((COL_W - lx - 6) / 7.2))  // 12px 等宽字约 7.2px
            const label = b.label.length > maxChars ? `…${b.label.slice(-(maxChars - 1))}` : b.label
            return (
              <Tooltip key={`${ci}:${b.key}`} title={tip ? <span style={{ whiteSpace: 'pre-wrap' }}>{tip}</span> : undefined}>
                <g transform={`translate(${p.x}, ${p.y})`} style={{ cursor: clickable ? 'pointer' : 'default' }}
                  onClick={() => clickable && onOpen(b.repo || repo, b.iri!)}>
                  <rect width={COL_W} height={BOX_H} rx={5} fill={center ? b.color : '#fff'} stroke={b.color} strokeWidth={center ? 0 : 1.2} />
                  {tag && (
                    <text x={8} y={BOX_H / 2 + 4} fontSize={10.5} fill={center ? '#fff' : b.color} fontWeight={600}>{tag}</text>
                  )}
                  <text x={lx} y={BOX_H / 2 + 4} fontSize={12}
                    fill={center ? '#fff' : clickable ? '#262626' : '#8c8c8c'} fontFamily="monospace">{label}</text>
                </g>
              </Tooltip>
            )
          }))}
        </g>
      </svg>
    </div>
  )
}
