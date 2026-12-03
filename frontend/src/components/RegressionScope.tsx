import { useEffect, useMemo, useState } from 'react'
import { Button, Space, Table, Tag, Tooltip } from 'antd'
import type { AffectedScenario, CaseMatchScenario, ChangeImpactRecord } from '../types/api'

const RISK_COLOR: Record<string, string> = { P0: 'red', P1: 'orange', P2: 'default' }
const NO_MODULE = '未归属模块'

type Coverage = 'library' | 'generated' | 'none'
const COVERAGE_LABEL: Record<Coverage, { text: string; color: string }> = {
  library: { text: '有存量用例', color: 'green' },
  generated: { text: '已有生成用例', color: 'blue' },
  none: { text: '未覆盖', color: 'red' },
}

// 需回归范围：按业务功能（模块）分组，每项直接看到「回归什么 / 由哪个功能点变化引起 / 现在有没有用例覆盖」，
// 勾选后按回归范围生成用例（默认勾选还没有用例覆盖的）。
export default function RegressionScope({ record, busy, onGenerate, onOpenCase }: {
  record: ChangeImpactRecord
  busy: boolean
  onGenerate: (scenarioIds: string[]) => void
  onOpenCase: (caseUuid: string) => void
}) {
  const scenarios = record.affected_scenarios || []
  const gen = record.generation
  const hits = useMemo(() => {
    const m: Record<string, CaseMatchScenario['hits']> = {}
    for (const s of record.case_match?.scenarios || []) m[s.scenario_id] = s.hits || []
    return m
  }, [record.case_match])
  const featureName = useMemo(() => {
    const m: Record<string, string> = {}
    for (const f of record.changed_features || []) m[f.feature_id] = f.feature
    return m
  }, [record.changed_features])

  const generatedOf = (sid: string) => gen?.by_scenario?.[sid] || []
  const existingOf = (sid: string) => gen?.existing_by_scenario?.[sid] || []
  const coverage = (sid: string): Coverage =>
    (hits[sid]?.length ?? 0) > 0 ? 'library'
      : generatedOf(sid).length + existingOf(sid).length > 0 ? 'generated' : 'none'

  const groups = useMemo(() => {
    const m = new Map<string, AffectedScenario[]>()
    for (const a of scenarios) {
      const key = a.module?.trim() || NO_MODULE
      m.set(key, [...(m.get(key) || []), a])
    }
    return [...m.entries()]
  }, [scenarios])

  const [selected, setSelected] = useState<string[]>([])
  // 匹配结果到了（或换了一条分析）时，默认勾选还没有用例覆盖的
  useEffect(() => {
    setSelected(scenarios.filter((a) => coverage(a.scenario_id) === 'none').map((a) => a.scenario_id))
  }, [record.impact_id, record.case_match, gen?.by_scenario])

  const counts = scenarios.reduce((acc, a) => { acc[coverage(a.scenario_id)] += 1; return acc },
    { library: 0, generated: 0, none: 0 } as Record<Coverage, number>)
  const matched = !!record.case_match
  const canGenerate = !!record.requirement_id

  const columns = [
    { title: '回归什么', key: 'scenario', render: (_: unknown, a: AffectedScenario) => (
      <div>
        <div>{a.priority && <Tag color={RISK_COLOR[a.priority] || 'default'}>{a.priority}</Tag>}{a.scenario}</div>
        {a.expected && <div style={{ fontSize: 12, color: '#52c41a' }}>应保持：{a.expected}</div>}
        {(a.feature_refs?.length ?? 0) > 0 && (
          <div style={{ marginTop: 2 }}>
            {a.feature_refs!.map((fid) => (
              <Tag key={fid} color="gold" style={{ fontSize: 11 }}>因「{featureName[fid] || fid}」变化</Tag>
            ))}
          </div>
        )}
      </div>
    ) },
    { title: '用例覆盖', key: 'coverage', width: 260, render: (_: unknown, a: AffectedScenario) => {
      if (!matched) return <span style={{ color: '#999', fontSize: 12 }}>匹配中…</span>
      const cov = coverage(a.scenario_id)
      const lib = hits[a.scenario_id] || []
      const genIds = generatedOf(a.scenario_id)
      return (
        <div style={{ fontSize: 12 }}>
          <Tag color={COVERAGE_LABEL[cov].color}>{COVERAGE_LABEL[cov].text}</Tag>
          {lib.map((h) => (
            <div key={h.case_uuid}>
              {h.expect_changes && <Tag color="warning" style={{ fontSize: 11 }}>需调整</Tag>}
              <a onClick={() => onOpenCase(h.case_uuid)} title={h.reason || '在用例列表中打开'}>{h.case_id} {h.title}</a>
              {h.expect_changes && h.old_expected && (
                <div style={{ color: '#d46b08', marginLeft: 8 }}>原预期「{h.old_expected}」→ 改为「{h.new_expected}」</div>
              )}
            </div>
          ))}
          {genIds.map((id) => {
            const info = gen?.case_info?.[id]
            return (
              <div key={id}>
                <span style={{ color: '#1677ff' }}>本次生成（待 Review）：</span>
                <a onClick={() => onOpenCase(id)} title="在用例列表中打开">
                  {info ? `${info.case_id || ''} ${info.title || ''}` : '查看用例'}
                </a>
              </div>
            )
          })}
          {existingOf(a.scenario_id).map((x) => (
            <div key={x.case_uuid}>
              <span style={{ color: '#999' }}>需求下已有：</span>
              <a onClick={() => onOpenCase(x.case_uuid)} title="生成的用例与它重复，未重复入库">{x.case_id} {x.title}</a>
            </div>
          ))}
        </div>
      )
    } },
    { title: '为什么要回归', key: 'reason', render: (_: unknown, a: AffectedScenario) => (
      <div style={{ fontSize: 12 }}>
        <div>{a.reason}</div>
        {(a.via?.length ?? 0) > 0 && (
          <details style={{ color: '#999' }}>
            <summary style={{ cursor: 'pointer' }}>代码依赖链</summary>
            <div style={{ fontFamily: 'monospace', fontSize: 11.5 }}>{a.via!.join('；')}</div>
          </details>
        )}
      </div>
    ) },
  ]

  return (
    <div style={{ marginBottom: 8 }}>
      <Space wrap style={{ marginBottom: 8 }}>
        <span style={{ fontSize: 12, color: '#666' }}>
          共 {scenarios.length} 项，涉及 {groups.length} 个功能
          {matched && <>：有存量用例 {counts.library}、已生成 {counts.generated}、<b style={{ color: counts.none ? '#cf1322' : undefined }}>未覆盖 {counts.none}</b></>}
        </span>
        <Tooltip title={!canGenerate ? '关联需求后才能生成用例（生成的用例归到需求下待 Review）' : !matched ? '等存量用例匹配完成' : undefined}>
          <Button size="small" type="primary" loading={busy} disabled={!canGenerate || !matched || !selected.length}
            onClick={() => onGenerate(selected)}>
            按选中的回归范围生成用例（{selected.length}）
          </Button>
        </Tooltip>
        {matched && counts.none > 0 && selected.length !== counts.none && (
          <a style={{ fontSize: 12 }} onClick={() => setSelected(scenarios.filter((a) => coverage(a.scenario_id) === 'none').map((a) => a.scenario_id))}>
            只选未覆盖的
          </a>
        )}
      </Space>
      {gen?.last_error && <div style={{ color: '#cf1322', fontSize: 12, marginBottom: 6 }}>上次按回归范围生成没成功：{gen.last_error}</div>}
      {groups.map(([module, items]) => (
        <div key={module} style={{ marginBottom: 10 }}>
          <div style={{ fontWeight: 600, margin: '4px 0' }}>
            <Tag color="geekblue">{module}</Tag>
            <span style={{ fontSize: 12, color: '#999', fontWeight: 400 }}>
              {items.length} 项{matched ? `，未覆盖 ${items.filter((a) => coverage(a.scenario_id) === 'none').length}` : ''}
            </span>
          </div>
          <Table
            size="small" rowKey="scenario_id" pagination={false} dataSource={items} columns={columns as any}
            rowSelection={canGenerate ? {
              selectedRowKeys: selected.filter((id) => items.some((a) => a.scenario_id === id)),
              onChange: (keys) => {
                const ids = new Set(items.map((a) => a.scenario_id))
                setSelected([...selected.filter((id) => !ids.has(id)), ...(keys as string[])])
              },
            } : undefined}
          />
        </div>
      ))}
    </div>
  )
}
