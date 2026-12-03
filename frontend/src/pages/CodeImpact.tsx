import { useEffect, useRef, useState } from 'react'
import {
  Card, Form, Input, Select, Button, Space, Tag, Table, message, Alert,
  Descriptions, Divider, Typography, List, Empty, Modal,
} from 'antd'
import { MinusCircleOutlined, PlusOutlined, ThunderboltOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { useProjectStore } from '../store/projectStore'
import { requirementsApi, codeImpactApi, executionsApi } from '../api'
import type { Requirement, ChangeImpactRecord, ChangedFeature, GuardianRepo, ImpactCase } from '../types/api'
import ExperiencePanel from '../components/ExperiencePanel'
import RegressionScope from '../components/RegressionScope'
import ExecConfigModal, { categorizeCaseByPlatform, isAutoExecutable } from '../components/ExecConfigModal'
import { confirmDialog } from '../components/ConfirmModal'

const RISK_COLOR: Record<string, string> = { P0: 'red', P1: 'orange', P2: 'default' }
const CHANGE_COLOR: Record<string, string> = { 新增: 'green', 修改: 'gold', 删除: 'red', 无行为变化: 'default' }
const KIND_LABEL: Record<string, string> = { changed: '直接改动', affected: '受波及', suggested: '补充验证' }
const KIND_COLOR: Record<string, string> = { changed: 'gold', affected: 'geekblue', suggested: 'default' }
const GROUP_LABEL: Record<ImpactCase['group'], { text: string; color: string }> = {
  adjust: { text: '需调整', color: 'warning' },
  regression: { text: '需回归', color: 'processing' },
  generated: { text: '本次生成', color: 'purple' },
}

// 存量用例在用例列表里打开（新标签页，不打断当前分析页）
const openLibraryCase = (caseUuid: string) => window.open(`/testcases/list?case=${caseUuid}`, '_blank')

// embedded=true 时收拢进「需求详情」的代码分析 tab：requirementId 固定为当前需求，
// 隐藏关联需求下拉；「生成测试用例」写入本需求用例后回调 onCasesGenerated 通知父页刷新用例 tab。
export default function CodeImpact({ requirementId, embedded, onCasesGenerated }: {
  requirementId?: string; embedded?: boolean; onCasesGenerated?: () => void
} = {}) {
  const { currentProject } = useProjectStore()
  const navigate = useNavigate()
  const [form] = Form.useForm()
  const [reqs, setReqs] = useState<Requirement[]>([])
  const [repos, setRepos] = useState<GuardianRepo[]>([])
  const [reposError, setReposError] = useState<string | null>(null)
  const [triggering, setTriggering] = useState(false)
  const [genLoading, setGenLoading] = useState(false)
  const [current, setCurrent] = useState<ChangeImpactRecord | null>(null)
  const [history, setHistory] = useState<ChangeImpactRecord[]>([])
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null)
  // 回归执行：本次变更的用例清单 → 勾选 → 执行配置弹窗
  const [regOpen, setRegOpen] = useState(false)
  const [regLoading, setRegLoading] = useState(false)
  const [regCases, setRegCases] = useState<ImpactCase[]>([])
  const [regSelected, setRegSelected] = useState<string[]>([])
  const [execOpen, setExecOpen] = useState(false)

  // 仓库清单以 Guardian 为准（代码与图谱都在 Guardian），平台不另行登记
  const loadRepos = () =>
    codeImpactApi.repos()
      .then((r) => { setRepos(r.data); setReposError(null) })
      .catch((e: any) => { setRepos([]); setReposError(e?.response?.data?.detail || '取 Guardian 仓库清单失败') })

  useEffect(() => {
    if (!embedded) {
      requirementsApi.list(currentProject ? { project_id: currentProject.id } : undefined).then((r) => setReqs(r.data))
    }
    loadRepos()
    loadHistory()
    return () => { if (pollRef.current) clearInterval(pollRef.current) }
  }, [currentProject, embedded, requirementId])

  const loadHistory = () => codeImpactApi.listByRequirement(
    embedded ? requirementId : undefined, 30, embedded ? undefined : currentProject?.id,
  ).then((r) => setHistory(r.data))

  // 分析完成后还要跑阶段 B（匹配存量用例；关联需求的再生成缺口用例），generation 落库后才算结束
  // 兜底：既无需求也无项目的老记录没有阶段 B；旧格式记录（无 changed_features）没有阶段 B 结果；
  // 分析结束超 15 分钟仍无结果视为阶段 B 异常
  const isSettled = (r: ChangeImpactRecord) =>
    r.status === 'failed' ||
    (['done', 'degraded'].includes(r.status) && (
      (!r.requirement_id && !r.project_id) || r.changed_features === undefined ||
      (!!r.generation && !r.generation.rematching && !r.generation.generating) ||
      (!!r.finished_at && Date.now() - new Date(r.finished_at).getTime() > 15 * 60 * 1000)))

  const startPoll = (impactId: string) => {
    if (pollRef.current) clearInterval(pollRef.current)
    pollRef.current = setInterval(async () => {
      const r = await codeImpactApi.get(impactId)
      setCurrent(r.data)
      if (isSettled(r.data)) {
        if (pollRef.current) clearInterval(pollRef.current)
        loadHistory()
        if (r.data.generation?.status === 'done' && (r.data.generation.created ?? 0) > 0) onCasesGenerated?.()
      }
    }, 4000)
  }

  const onTrigger = async () => {
    const v = await form.validateFields()
    setTriggering(true)
    try {
      // 代码由 Guardian 拉取（平台不持有业务仓库）；一个需求改了几个仓库就选几个，合并成一次分析。
      // 内嵌模式固定关联当前需求
      // 带上当前项目：不关联需求也能去本项目用例库匹配存量用例
      const base = { trigger_mode: 'repo_branch' as const, requirement_id: v.requirement_id, repos: v.repos, project_id: currentProject?.id }
      const payload = embedded ? { ...base, requirement_id: requirementId } : base
      const r = await codeImpactApi.trigger(payload)
      setCurrent(r.data)
      message.success('已提交分析，Guardian 正在拉取变更…')
      startPoll(r.data.impact_id)
      loadHistory()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '触发失败')
    } finally {
      setTriggering(false)
    }
  }

  // 重跑本次变更的缺口用例生成（只针对变化点，不是整条需求重新生成）；已生成过的确认后强制再生成
  const regenGapCases = async (rec: ChangeImpactRecord) => {
    if (!rec.requirement_id) { message.warning('该分析未关联需求，无法生成测试用例'); return }
    const force = rec.generation?.status === 'done'
    if (force && !(await confirmDialog({
      title: '重新生成用例',
      desc: '本次变更已经生成过用例。重新生成会先重新匹配存量用例，再为没有存量用例的场景生成；与需求下已有用例（含上次生成的）重复的会剔除。确认继续？',
      ok: '重新生成',
    }))) return
    setGenLoading(true)
    try {
      await codeImpactApi.generateCases(rec.impact_id, force)
      message.success('已重新触发变更用例生成，完成后自动刷新')
      setCurrent({ ...rec, generation: undefined, case_match: undefined })
      startPoll(rec.impact_id)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '触发失败')
    } finally { setGenLoading(false) }
  }

  // 按选中的回归范围生成用例：沿用已有匹配结果，生成结果累加
  const generateForScope = async (rec: ChangeImpactRecord, scenarioIds: string[]) => {
    setGenLoading(true)
    try {
      await codeImpactApi.generateCases(rec.impact_id, false, scenarioIds)
      message.success(`已开始为 ${scenarioIds.length} 项回归范围生成用例，完成后自动刷新`)
      setCurrent({ ...rec, generation: { ...(rec.generation || { status: 'skipped' }), generating: true } })
      startPoll(rec.impact_id)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '触发失败')
    } finally { setGenLoading(false) }
  }

  // 只重新匹配存量用例：用例库更新后刷新命中与回归标记，不生成新用例
  const rematch = async (rec: ChangeImpactRecord) => {
    setGenLoading(true)
    try {
      await codeImpactApi.rematch(rec.impact_id)
      message.success('已开始重新匹配存量用例，完成后自动刷新')
      setCurrent({ ...rec, case_match: undefined, generation: rec.generation ? { ...rec.generation, rematching: true } : undefined })
      startPoll(rec.impact_id)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '触发失败')
    } finally { setGenLoading(false) }
  }

  // 回归执行：默认勾选仍带本次回归标记的存量用例 + 本次生成的用例
  const openRegression = async (rec: ChangeImpactRecord) => {
    setRegOpen(true)
    setRegLoading(true)
    try {
      const r = await codeImpactApi.cases(rec.impact_id)
      setRegCases(r.data)
      setRegSelected(r.data.filter((c) => c.still_flagged || c.group === 'generated').map((c) => c.id))
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '加载回归用例失败')
    } finally { setRegLoading(false) }
  }

  const handleRegExecConfirm = async (runMode: string, accountOverrides?: Record<string, any>, targetDevice?: string | null, env?: string, packageOverrides?: Record<string, string>, appLogin?: Record<string, any>) => {
    const targetCases = regCases.filter((c) => regSelected.includes(c.id))
    let executable = targetCases.filter((c) => isAutoExecutable(categorizeCaseByPlatform(c)))
    // 已连真机时，App 用例也纳入(AI 直连真机执行)
    const mobile = targetCases.filter((c) => categorizeCaseByPlatform(c) === 'mobile')
    if (mobile.length) {
      try {
        const dev = await executionsApi.devices()
        if (dev.data.devices?.length || dev.data.sonic_devices?.length) executable = [...executable, ...mobile]
      } catch { /* 探测失败按不可执行处理 */ }
    }
    if (!executable.length) {
      message.warning('所选用例中没有可自动执行的用例，App 需先连真机、小程序需接入小程序自动化环境')
      return
    }
    try {
      await executionsApi.create({
        project_id: executable[0].project_id,
        name: `代码变更回归 - ${current?.repo_label || current?.impact_id.slice(0, 8)}`,
        case_ids: executable.map((c) => c.id),
        run_mode: runMode,
        account_overrides: accountOverrides && Object.keys(accountOverrides).length ? accountOverrides : undefined,
        target_device: targetDevice ?? undefined,
        env: env || undefined,
        package_overrides: packageOverrides,
        app_login: appLogin && Object.keys(appLogin).length ? appLogin : undefined,
      })
      setExecOpen(false)
      setRegOpen(false)
      const skipped = targetCases.length - executable.length
      message.success(`已创建回归执行（${executable.length} 条${skipped ? `，${skipped} 条不可自动执行已跳过，请手动测试` : ''}），执行通过的用例会自动清除回归标记`)
      navigate('/executions')
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '执行启动失败，请稍后重试')
    }
  }

  const scope = current?.impact_scope
  const status = current?.status
  const analyzing = status === 'pending' || status === 'running'
  const generating = !!current && !analyzing && !isSettled(current)
  const gen = current?.generation

  return (
    <div style={{ padding: embedded ? 0 : 20 }}>
      <Card size="small" title="发起代码影响分析" style={{ marginBottom: 16 }}
        extra={<span style={{ color: '#94A3B8', fontSize: 12 }}>仓库与代码由 Guardian 提供，平台不保存仓库与凭证</span>}>
        <Form form={form} layout="vertical">
          {!embedded && (
            <Form.Item name="requirement_id" label="关联需求（可选，关联后可自动增量生成缺口用例）">
              <Select allowClear showSearch optionFilterProp="label" placeholder="选择需求"
                options={reqs.map((r) => ({ label: r.title, value: r.id }))} style={{ maxWidth: 480 }} />
            </Form.Item>
          )}

          {reposError && (
            <Alert type="warning" showIcon style={{ marginBottom: 12 }} message={reposError}
              action={<Button size="small" onClick={loadRepos}>重试</Button>} />
          )}
          <Form.List name="repos" initialValue={[{ base_branch: 'master' }]}>
            {(fields, { add, remove }) => (
              <>
                {fields.map(({ key, name }) => (
                  <Space key={key} wrap align="end">
                    <Form.Item name={[name, 'name']} label="仓库" rules={[{ required: true, message: '请选择仓库' }]}>
                      <Select
                        showSearch optionFilterProp="label" placeholder="选择仓库" style={{ width: 260 }}
                        options={repos.map((r) => ({
                          value: r.name,
                          // 没 clone 的仓库出不了变更集，不可选；没建图谱的能分析，但影响面靠 AI 推断
                          label: r.name + (!r.changeSet ? '（未接入）' : !r.graphReady ? '（未建图谱）' : ''),
                          disabled: !r.changeSet,
                        }))}
                        notFoundContent={<span style={{ color: '#999' }}>Guardian 里还没有仓库</span>}
                      />
                    </Form.Item>
                    <Form.Item name={[name, 'target_branch']} label="目标分支" rules={[{ required: true, message: '请输入目标分支' }]}>
                      <Input placeholder="feature/x" style={{ width: 180 }} />
                    </Form.Item>
                    <Form.Item name={[name, 'commit_id']} label="目标 commit（可选）">
                      <Input placeholder="留空取分支最新" style={{ width: 180 }} />
                    </Form.Item>
                    <Form.Item name={[name, 'base_branch']} label="基准（分支或 commit）"
                      tooltip="默认 master：分析本分支自从 master 分叉以来的全部改动。填同一分支上的旧 commit id：只分析这两个 commit 之间的改动（适合提测后的增量变更）">
                      <Input placeholder="master" style={{ width: 160 }} />
                    </Form.Item>
                    {fields.length > 1 && (
                      <Form.Item label=" ">
                        <Button type="text" icon={<MinusCircleOutlined />} onClick={() => remove(name)} aria-label="移除该仓库" />
                      </Form.Item>
                    )}
                  </Space>
                ))}
                <Space>
                  <Button icon={<PlusOutlined />} onClick={() => add({ base_branch: 'master' })}>添加仓库</Button>
                  <Button type="primary" loading={triggering} onClick={onTrigger}>开始分析</Button>
                  <span style={{ color: '#94A3B8', fontSize: 12 }}>一个需求改了几个仓库就加几个，合并成一次分析、一份报告</span>
                </Space>
              </>
            )}
          </Form.List>
        </Form>
      </Card>

      {current && (
        <Card size="small" title={<span>分析结果 <Tag color={status === 'done' ? 'success' : status === 'degraded' ? 'warning' : status === 'failed' ? 'error' : 'processing'}>{status}</Tag></span>}
          style={{ marginBottom: 16 }}
          extra={<a href={codeImpactApi.reportUrl(current.impact_id)} target="_blank" rel="noreferrer">下载 impact.md</a>}>
          {analyzing && <Alert type="info" showIcon message="分析进行中，结果生成后自动刷新…" style={{ marginBottom: 12 }} />}
          {status === 'failed' && <Alert type="warning" showIcon message={`影响分析缺失：${current.error_message || '分析失败'}（不阻断流程）`} style={{ marginBottom: 12 }} />}
          {current.change_source?.fetch_error && (
            <Alert type="warning" showIcon style={{ marginBottom: 12 }}
              message="Guardian 没能拉取远端最新代码，本次分析用的是它本地已有的版本，可能不是最新提交"
              description={current.change_source.fetch_error} />
          )}
          {current.change_source?.diff_truncated && (
            <Alert type="info" showIcon style={{ marginBottom: 12 }}
              message={`变更较大，Guardian 只给出了部分文件的 diff（共 ${current.change_source.files ?? '—'} 个改动文件），未附 diff 的文件按文件名判断并标注证据不足`} />
          )}
          {generating && (
            <Alert type="info" showIcon style={{ marginBottom: 12 }}
              message={gen?.rematching ? '正在重新匹配存量用例…'
                : gen?.generating ? '正在按选中的回归范围生成用例…'
                : current.requirement_id ? '影响分析已完成，正在按场景匹配用例库、为没有存量用例的场景生成用例…'
                : '影响分析已完成，正在按场景匹配本项目用例库…'} />
          )}
          {gen && !generating && (
            <Alert
              style={{ marginBottom: 12 }} showIcon
              type={gen.status === 'done' ? 'success' : gen.status === 'failed' ? 'error' : 'info'}
              message={
                (() => {
                  const marked = `用例库命中：需调整 ${gen.adjust_marked ?? 0} 条、需回归 ${gen.regression_marked ?? 0} 条`
                  if (gen.status === 'done') {
                    const dups = gen.dropped_duplicates?.length ?? 0
                    return `${gen.scenario_ids?.length ?? gen.feature_ids?.length ?? 0} 个场景没有存量用例，已生成 ${gen.created ?? 0} 条用例（待 Review）`
                      + (dups ? `，与需求已有用例重复剔除 ${dups} 条` : '') + `；${marked}`
                  }
                  if (gen.status === 'failed') return `变更用例生成失败：${gen.error || '未知错误'}；${marked}`
                  return `未生成新用例：${gen.reason || ''}；${marked}`
                })()
              }
              description={gen.dedupe_error ? `去重没能完成（${gen.dedupe_error}），生成的用例已全部保留，Review 时请留意重复` : undefined}
              action={
                <Space direction="vertical" size={4}>
                  {((gen.adjust_marked ?? 0) + (gen.regression_marked ?? 0) + (gen.created ?? 0)) > 0 && (
                    <Button size="small" type="primary" icon={<ThunderboltOutlined />} onClick={() => openRegression(current)}>回归执行</Button>
                  )}
                  <Button size="small" loading={genLoading} onClick={() => rematch(current)}>重新匹配存量用例</Button>
                  {current.requirement_id && (
                    <Button size="small" loading={genLoading} onClick={() => regenGapCases(current)}>重新生成用例</Button>
                  )}
                </Space>
              }
            />
          )}

          {current.change_summary && (
            <Descriptions size="small" column={3} style={{ marginBottom: 12 }}>
              <Descriptions.Item label="总体风险"><Tag color={RISK_COLOR[current.change_summary.overall_risk || ''] || 'default'}>{current.change_summary.overall_risk || '—'}</Tag></Descriptions.Item>
              <Descriptions.Item label="变更文件数">{current.change_summary.changed_files_count ?? '—'}</Descriptions.Item>
              <Descriptions.Item label="功能簇">{(current.change_summary.feature_clusters || []).join('、') || '—'}</Descriptions.Item>
            </Descriptions>
          )}

          {(current.affected_scenarios?.length ?? 0) > 0 && (
            <>
              <Divider orientation="left" plain style={{ margin: '8px 0' }}>需回归范围</Divider>
              <RegressionScope record={current} busy={genLoading || !!gen?.generating}
                onGenerate={(ids) => generateForScope(current, ids)} onOpenCase={openLibraryCase} />
            </>
          )}

          {(current.changed_features?.length ?? 0) > 0 && (
            <>
              <Divider orientation="left" plain style={{ margin: '8px 0' }}>功能点变化</Divider>
              <Table
                size="small" rowKey="feature_id" pagination={false} style={{ marginBottom: 8 }}
                dataSource={current.changed_features}
                rowClassName={(f: ChangedFeature) => (f.change_type === '无行为变化' ? 'ant-table-row-disabled' : '')}
                columns={[
                  { title: '变化点', key: 'feature', render: (_: unknown, f: ChangedFeature) => (
                    <span>
                      <Tag color={CHANGE_COLOR[f.change_type] || 'default'}>{f.change_type}</Tag>{f.feature}
                      {gen?.feature_ids?.includes(f.feature_id) && <Tag color="blue" style={{ marginLeft: 6 }}>已生成用例</Tag>}
                    </span>
                  ) },
                  { title: '变化前 → 变化后', key: 'ba', render: (_: unknown, f: ChangedFeature) => (
                    <div style={{ fontSize: 12 }}>
                      {f.before && <div style={{ color: '#999' }}>前：{f.before}</div>}
                      <div>后：{f.after}</div>
                    </div>
                  ) },
                  { title: '需求点', dataIndex: 'req_point_ref', key: 'ref', width: 110,
                    render: (v?: string | null) => v ? <Tag>{v}</Tag> : <Tag color="orange">需求外</Tag> },
                  { title: '风险', dataIndex: 'risk', key: 'risk', render: (v?: string) => <span style={{ fontSize: 12 }}>{v || '—'}</span> },
                ] as any}
              />
            </>
          )}

          {scope && (
            <>
              <Divider orientation="left" plain style={{ margin: '8px 0' }}>影响面</Divider>
              {([['affected_pages', '页面'], ['affected_components', '组件'], ['affected_apis', '接口'], ['affected_services', '服务'], ['affected_flows', '流程']] as const).map(([k, label]) =>
                (scope[k]?.length ?? 0) > 0 ? (
                  <div key={k} style={{ marginBottom: 4 }}><b style={{ color: '#888' }}>{label}：</b>{scope[k]!.map((x) => <Tag key={x}>{x}</Tag>)}</div>
                ) : null,
              )}
            </>
          )}

          {(() => {
            const gi = (current as any).guardian_impact
            if (gi === undefined) return null  // 老记录未跑该字段
            if (!gi || !(gi.items?.length)) return (
              <Alert type="info" showIcon style={{ margin: '8px 0' }}
                message={`存量依赖面：${gi?.unavailable_reason || 'Guardian 合入态图谱未接入/不可用'} —— 本次「谁依赖改动代码」为 AI 基于 diff 的推断，跨仓调用方可能看不全`} />
            )
            return (
              <>
                <Divider orientation="left" plain style={{ margin: '12px 0 8px' }}>
                  存量依赖面 <Tag color="geekblue">Guardian 图谱</Tag>
                </Divider>
                {gi.items.map((it: any) => (
                  <div key={it.path} style={{ marginBottom: 6 }}>
                    <b style={{ color: '#555', fontFamily: 'monospace', fontSize: 12.5 }}>{it.path}</b>
                    {it.hotness != null && <Tag color="volcano" style={{ marginLeft: 6 }}>热度 {it.hotness}</Tag>}
                    {it.graph_status === 'new_file'
                      ? <Tag style={{ marginLeft: 6 }}>新增文件</Tag>
                      : <span style={{ color: '#94A3B8', fontSize: 11.5, marginLeft: 6 }}>依赖者 {it.dependents?.length ?? 0} 个</span>}
                    <div style={{ marginTop: 2 }}>
                      {(it.dependent_files ?? 0) > Math.min(it.dependents?.length ?? 0, 20) && (
                        <div style={{ color: '#d46b08', fontSize: 12 }}>
                          受影响文件共 {it.dependent_files} 个，仅列出部分{it.dependent_files >= 20 ? '（受影响文件多，按核心文件对待）' : ''}
                        </div>
                      )}
                      {it.graph_status === 'new_file'
                        ? <span style={{ color: '#999' }}>分支新增文件，master 图谱中没有，下游影响由 AI 按 diff 推断</span>
                        : it.graph_status === 'not_in_graph'
                        ? <span style={{ color: '#d46b08' }}>不在图谱中（未入图或图谱过旧），影响未知</span>
                        : it.graph_status === 'leaf'
                        ? <span style={{ color: '#389e0d' }}>叶子文件：图谱确认无依赖者</span>
                        : (it.dependents?.length ?? 0) === 0 && (it.api_callers?.length ?? 0) > 0
                        ? <span style={{ color: '#999' }}>仓内无人引用，接口被下列前端调用</span>
                        : (it.dependents?.length ?? 0) === 0
                        ? <span style={{ color: '#d46b08' }}>未查到依赖者：可能是叶子文件，也可能未入图（.vue 消费暂未入图），不代表无影响</span>
                        : it.dependents.slice(0, 20).map((d: any, i: number) => (
                          <Tag key={i} color="blue" style={{ marginBottom: 4, fontFamily: 'monospace', fontSize: 11.5 }}>{d.file}</Tag>
                        ))}
                      {(it.dependents?.length ?? 0) > 20 && <span style={{ color: '#999' }}>等 {it.dependents.length} 个</span>}
                    </div>
                    {/* 跨仓前端调用方：改动文件声明的接口被哪些前端调用（图谱按仓库隔离，由 Guardian 调用索引补） */}
                    {(it.api_callers || []).map((a: any) => (
                      <div key={a.endpoint} style={{ marginTop: 4, paddingLeft: 10, borderLeft: '2px solid #b5f5ec', fontSize: 12 }}>
                        <Tag color="green">接口</Tag><span style={{ fontFamily: 'monospace' }}>{a.endpoint}</span>
                        <span style={{ color: '#94A3B8', marginLeft: 6 }}>前端调用 {a.callers_total} 处</span>
                        {(a.callers || []).map((c: any, i: number) => (
                          <div key={i} style={{ marginTop: 2 }}>
                            <Tag color="cyan">{c.repo}</Tag><span style={{ fontFamily: 'monospace' }}>{c.file}:{c.line}</span>
                            {(c.used_by?.length ?? 0) > 0 && (
                              <div style={{ marginLeft: 8 }}>
                                <span style={{ color: '#666' }}>使用页面/组件：</span>
                                {c.used_by.map((u: string) => <Tag key={u} style={{ marginBottom: 2, fontFamily: 'monospace', fontSize: 11.5 }}>{u}</Tag>)}
                                {c.used_by_total > c.used_by.length && <span style={{ color: '#999' }}>等 {c.used_by_total} 个</span>}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    ))}
                    {(it.api_endpoints_total ?? 0) > (it.api_callers?.length ?? 0) && (
                      <div style={{ color: '#999', fontSize: 12 }}>该文件共 {it.api_endpoints_total} 个接口有前端调用，仅列出 {it.api_callers.length} 个</div>
                    )}
                    {(it.gaps?.length ?? 0) > 0 && <div style={{ color: '#d46b08', fontSize: 12 }}>影响未知: {it.gaps.slice(0, 3).join('；')}</div>}
                  </div>
                ))}
              </>
            )
          })()}

          {(current.suggested_validation_items?.length ?? 0) > 0 && (
            <>
              <Divider orientation="left" plain style={{ margin: '12px 0 8px' }}>建议覆盖项</Divider>
              <Table
                size="small" rowKey={(_, i) => String(i)} pagination={false}
                dataSource={current.suggested_validation_items}
                columns={[
                  { title: '覆盖项', dataIndex: 'item', key: 'item' },
                  { title: '优先级', dataIndex: 'priority', key: 'priority', width: 90, render: (p: string) => <Tag color={RISK_COLOR[p] || 'default'}>{p}</Tag> },
                  { title: '原因', dataIndex: 'reason', key: 'reason' },
                  { title: '风险标签', dataIndex: 'risk_tags', key: 'risk_tags', render: (t?: string[]) => (t || []).map((x) => <Tag key={x}>{x}</Tag>) },
                ] as any}
              />
            </>
          )}

          {current.case_match && (
            <>
              <Divider orientation="left" plain style={{ margin: '12px 0 8px' }}>
                存量用例匹配 <span style={{ color: '#94A3B8', fontSize: 12 }}>（按场景查已入库用例，共 {current.case_match.library_size ?? 0} 条）</span>
              </Divider>
              {current.case_match.status === 'failed' && (
                <Alert type="warning" showIcon style={{ marginBottom: 8 }}
                  message={`用例库匹配失败：${current.case_match.error || '未知错误'}——所有场景都按「没有存量用例」处理`} />
              )}
              {current.case_match.status === 'skipped' && (
                <div style={{ color: '#999', fontSize: 12, marginBottom: 8 }}>未匹配：{current.case_match.reason}</div>
              )}
              <Space direction="vertical" style={{ width: '100%' }} size={6}>
                {(current.case_match.scenarios || []).map((s) => (
                  <div key={s.scenario_id}>
                    <Tag color={KIND_COLOR[s.kind]}>{KIND_LABEL[s.kind]}</Tag>
                    <span style={{ color: '#999', fontSize: 12, marginRight: 4 }}>{s.scenario_id}</span>{s.scenario}
                    {s.hits.length === 0 ? (
                      <span style={{ color: '#94A3B8', fontSize: 12, marginLeft: 8 }}>
                        没有存量用例{gen?.scenario_ids?.includes(s.scenario_id) ? ' → 已生成用例' : ''}
                      </span>
                    ) : s.hits.map((h) => {
                      const adjust = h.expect_changes ?? s.kind === 'changed'
                      return (
                      <div key={h.case_uuid} style={{ fontSize: 12, marginLeft: 16 }}>
                        <Tag color={adjust ? 'warning' : 'processing'} style={{ fontSize: 11 }}>
                          {adjust ? '需调整' : '需回归'}
                        </Tag>
                        <a onClick={() => openLibraryCase(h.case_uuid)} title="在用例列表中打开">{h.case_id} {h.title}</a>
                        {h.reason && <span style={{ color: '#999' }}> — {h.reason}</span>}
                        {adjust && h.old_expected && (
                          <div style={{ color: '#d46b08', marginLeft: 8 }}>原预期「{h.old_expected}」→ 改为「{h.new_expected}」</div>
                        )}
                      </div>
                      )
                    })}
                  </div>
                ))}
              </Space>
            </>
          )}

          {(gen?.dropped_duplicates?.length ?? 0) > 0 && (
            <>
              <Divider orientation="left" plain style={{ margin: '12px 0 8px' }}>去重剔除（与需求已有用例重复）</Divider>
              {gen!.dropped_duplicates!.map((d, i) => (
                <div key={i} style={{ fontSize: 12, marginBottom: 2 }}>
                  · {d.title} <span style={{ color: '#999' }}>≈ {d.duplicate_of} {d.duplicate_title}{d.reason ? `（${d.reason}）` : ''}</span>
                </div>
              ))}
            </>
          )}

          {(current.risk_assessment?.length ?? 0) > 0 && (
            <>
              <Divider orientation="left" plain style={{ margin: '12px 0 8px' }}>风险评估</Divider>
              {current.risk_assessment!.map((r, i) => (
                <div key={i} style={{ marginBottom: 4 }}>
                  <Tag color={RISK_COLOR[r.risk_level || ''] || 'default'}>{r.risk_level}</Tag>
                  <b>{r.area}</b>：{r.reason}
                </div>
              ))}
            </>
          )}

          {(current.analysis_notes?.length ?? 0) > 0 && (
            <>
              <Divider orientation="left" plain style={{ margin: '12px 0 8px' }}>分析说明</Divider>
              <List size="small" dataSource={current.analysis_notes} renderItem={(q) => <List.Item>{q}</List.Item>} />
            </>
          )}
        </Card>
      )}

      {current && (current.requirement_id || current.impact_id) && (
        <div style={{ marginBottom: 16 }}>
          <ExperiencePanel requirementId={current.requirement_id || undefined} impactId={current.impact_id} title="历史经验召回（本次影响面）" />
        </div>
      )}

      <Card size="small" title="历史分析记录">
        {history.length === 0 ? <Empty description="暂无记录" /> : (
          <Table
            size="small" rowKey="impact_id" pagination={{ pageSize: 10 }}
            dataSource={history}
            onRow={(r) => ({ onClick: () => { setCurrent(r); if (!isSettled(r)) startPoll(r.impact_id) }, style: { cursor: 'pointer' } })}
            columns={[
              { title: '比对范围', key: 'range', render: (_: unknown, r: ChangeImpactRecord) => (
                (r.repo_targets?.length ?? 0) > 0 ? (
                  <div style={{ fontFamily: 'monospace', fontSize: 12 }}>
                    {r.repo_targets!.map((t) => (
                      <div key={t.name}>
                        <span style={{ color: '#555' }}>{t.name}</span> {(t.base_branch || 'master').slice(0, 12)} → {t.commit_id || t.target_branch || '—'}
                        {t.head_sha && <span style={{ color: '#999' }}> @{t.head_sha.slice(0, 8)}</span>}
                      </div>
                    ))}
                  </div>
                ) : (
                  <span style={{ fontFamily: 'monospace', fontSize: 12 }}>
                    {(r.base_branch || 'master').slice(0, 12)} → {r.target_branch || '—'}
                    {r.head_sha && <span style={{ color: '#999' }}> @{r.head_sha.slice(0, 8)}</span>}
                  </span>
                )
              ) },
              { title: '仓库/标签', dataIndex: 'repo_label', key: 'repo_label', render: (v: string) => v || '—' },
              { title: '状态', dataIndex: 'status', key: 'status', width: 100, render: (st: string) => <Tag color={st === 'done' ? 'success' : st === 'degraded' ? 'warning' : st === 'failed' ? 'error' : 'processing'}>{st}</Tag> },
              { title: '时间', dataIndex: 'created_at', key: 'created_at', width: 170, render: (v: string) => v?.replace('T', ' ').slice(0, 19) },
            ] as any}
          />
        )}
      </Card>

      {/* 回归执行：本次变更的用例清单（需调整/需回归/本次生成），勾选后进执行配置 */}
      <Modal
        title="本次代码变更回归执行" open={regOpen} width={880}
        onCancel={() => setRegOpen(false)}
        okText={`执行选中（${regSelected.length}）`} okButtonProps={{ disabled: !regSelected.length }}
        onOk={() => setExecOpen(true)}
      >
        <div style={{ color: '#94A3B8', fontSize: 12, marginBottom: 8 }}>
          默认勾选仍带本次回归标记的存量用例和本次生成的用例；执行通过的用例会自动清除回归标记。
          「需调整」的用例旧预期可能已不成立，建议先到用例列表按变化调整后再执行。
        </div>
        <Table
          size="small" rowKey="id" loading={regLoading} pagination={false} scroll={{ y: 420 }}
          dataSource={regCases}
          rowSelection={{ selectedRowKeys: regSelected, onChange: (k) => setRegSelected(k as string[]) }}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本次变更没有命中或生成用例" /> }}
          columns={[
            { title: '类别', key: 'group', width: 90, render: (_: unknown, c: ImpactCase) => (
              <Tag color={GROUP_LABEL[c.group].color}>{GROUP_LABEL[c.group].text}</Tag>
            ) },
            { title: '用例', key: 'title', render: (_: unknown, c: ImpactCase) => (
              <div>
                {c.group === 'generated'
                  ? <span>{c.case_id} {c.title}</span>
                  : <a onClick={() => openLibraryCase(c.id)}>{c.case_id} {c.title}</a>}
                {c.hit_scenarios.length > 0 && (
                  <div style={{ color: '#999', fontSize: 12 }}>命中场景：{c.hit_scenarios.join('；')}</div>
                )}
              </div>
            ) },
            { title: '端', dataIndex: 'platforms', key: 'platforms', width: 140, render: (v: string[]) => (v || []).map((p) => <Tag key={p}>{p}</Tag>) },
            { title: '状态', key: 'state', width: 130, render: (_: unknown, c: ImpactCase) => (
              c.group === 'generated'
                ? (c.review_status === 'pending_review' ? <Tag color="orange">待 Review</Tag> : <Tag>已采纳</Tag>)
                : c.still_flagged ? <Tag color="red">待回归</Tag> : <Tag color="success">已处理</Tag>
            ) },
          ] as any}
        />
      </Modal>
      <ExecConfigModal
        open={execOpen}
        cases={regCases.filter((c) => regSelected.includes(c.id))}
        categorizeCase={categorizeCaseByPlatform}
        onCancel={() => setExecOpen(false)}
        onConfirm={handleRegExecConfirm}
      />
    </div>
  )
}
