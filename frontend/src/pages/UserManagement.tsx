import { useEffect, useState } from 'react'
import { Table, Tag, message, Card, Button, Modal, Form, Input, Select, Tabs } from 'antd'
import { confirmDialog } from '../components/ConfirmModal'
import { rolesApi, usersApi, type PlatformRole } from '../api'
import { PANEL_CARD_STYLE } from '../styles/theme'
import RoleManagement from './RoleManagement'

export default function UserManagement() {
  const [data, setData] = useState<any[]>([])
  const [roles, setRoles] = useState<PlatformRole[]>([])
  const [loading, setLoading] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [form] = Form.useForm()
  const [keyModal, setKeyModal] = useState<{ open: boolean; user?: any }>({ open: false })
  const [keyValue, setKeyValue] = useState('')
  const [savingKey, setSavingKey] = useState(false)

  const load = () => {
    setLoading(true)
    Promise.allSettled([usersApi.list(), rolesApi.list()])
      .then(([users, roleRes]) => {
        if (users.status === 'fulfilled') setData(users.value.data)
        if (roleRes.status === 'fulfilled') setRoles(roleRes.value.data)
        if (users.status === 'rejected' || roleRes.status === 'rejected') {
          message.error('用户或角色数据加载失败，请稍后重试')
        }
      })
      .finally(() => setLoading(false))
  }

  useEffect(load, [])

  const handleRoleChange = async (userId: string, role: string) => {
    try {
      await usersApi.updateRole(userId, role)
      message.success('角色已更新')
      load()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '更新失败')
    }
  }

  const handleSetActive = async (userId: string, isActive: boolean) => {
    try {
      await usersApi.setActive(userId, isActive)
      message.success(isActive ? '账号已启用' : '账号已禁用')
      load()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '操作失败')
    }
  }

  const openKeyModal = (user: any) => { setKeyValue(''); setKeyModal({ open: true, user }) }

  const handleSaveKey = async (clear = false) => {
    const u = keyModal.user
    if (!u) return
    setSavingKey(true)
    try {
      await usersApi.setAiKey(u.id, clear ? null : keyValue.trim())
      message.success(clear ? '已清除该用户的 AI key' : '已保存该用户的 AI key')
      setKeyModal({ open: false })
      load()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '保存失败')
    } finally {
      setSavingKey(false)
    }
  }

  const handleCreate = async () => {
    const values = await form.validateFields()
    setCreating(true)
    try {
      await usersApi.create(values)
      message.success('账号已创建')
      setCreateOpen(false)
      form.resetFields()
      load()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '创建失败')
    } finally {
      setCreating(false)
    }
  }

  const columns = [
    { title: '账号', dataIndex: 'username', key: 'username', width: 150, render: (v: string) => v || '—' },
    { title: '姓名', dataIndex: 'name', key: 'name', width: 130, render: (v: string) => v || '—' },
    {
      title: '来源', dataIndex: 'auth_source', key: 'auth_source', width: 120,
      render: (v: string) => {
        const source = v === 'local'
          ? { color: 'blue', label: '本地账号' }
          : v === 'feishu'
            ? { color: 'cyan', label: '飞书' }
            : { color: 'default', label: '外部任务系统' }
        return <Tag color={source.color}>{source.label}</Tag>
      },
    },
    {
      title: '状态', dataIndex: 'is_active', key: 'is_active', width: 90,
      render: (v: boolean) => <Tag color={v ? 'success' : 'error'}>{v ? '正常' : '已禁用'}</Tag>,
    },
    {
      title: 'AI key', key: 'ai_key', width: 200,
      render: (_: any, row: any) => (
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          {row.has_ai_key
            ? <Tag color="success" style={{ fontFamily: 'monospace' }}>{row.ai_key_masked}</Tag>
            : <Tag color="error">缺 key</Tag>}
          <Button type="link" size="small" onClick={() => openKeyModal(row)}>
            {row.has_ai_key ? '修改' : '配置'}
          </Button>
        </div>
      ),
    },
    {
      title: '角色', key: 'role_action', width: 180,
      render: (_: any, row: any) => <Select
        value={row.role}
        style={{ width: 150 }}
        options={roles.map((role) => ({ value: role.key, label: role.name }))}
        onChange={(value) => handleRoleChange(row.id, value)}
      />,
    },
    {
      title: '操作', key: 'action', width: 100,
      render: (_: any, row: any) => (
        row.is_active ? (
          <Button type="link" danger size="small"
            onClick={async () => { if (await confirmDialog({ title: '禁用账号', desc: `确认禁用「${row.name || row.username || row.email}」？`, ok: '禁用', danger: true })) handleSetActive(row.id, false) }}>禁用</Button>
        ) : (
          <Button type="link" size="small" onClick={() => handleSetActive(row.id, true)}>启用</Button>
        )
      ),
    },
    {
      title: '加入时间', dataIndex: 'created_at', key: 'created_at',
      render: (v: string) => v ? new Date(v).toLocaleString('zh-CN') : '—',
    },
  ]

  const userPanel = <>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', marginBottom: 16 }}>
        <Button type="primary" onClick={() => setCreateOpen(true)}>新增账号</Button>
      </div>
      <Card bordered={false} style={PANEL_CARD_STYLE}>
        <Table rowKey="id" dataSource={data} columns={columns} loading={loading} pagination={false} />
      </Card>

      <Modal
        title={`配置 AI key — ${keyModal.user?.name || keyModal.user?.username || ''}`}
        open={keyModal.open} onCancel={() => setKeyModal({ open: false })}
        footer={[
          keyModal.user?.has_ai_key && <Button key="clear" danger onClick={() => handleSaveKey(true)} loading={savingKey}>清除</Button>,
          <Button key="cancel" onClick={() => setKeyModal({ open: false })}>取消</Button>,
          <Button key="ok" type="primary" loading={savingKey} disabled={!keyValue.trim()} onClick={() => handleSaveKey(false)}>保存</Button>,
        ]}
        destroyOnClose
      >
        <div style={{ fontSize: 12.5, color: '#64748B', marginBottom: 10 }}>
          该用户专属的中转 key（同一中转站，仅 key 不同）。配置后该用户的所有 AI 操作都走自己的 key。
        </div>
        <Input.Password value={keyValue} onChange={(e) => setKeyValue(e.target.value)}
          placeholder={keyModal.user?.has_ai_key ? `当前：${keyModal.user?.ai_key_masked}，输入新 key 覆盖` : '粘贴该用户的中转 key，如 sk-...'}
          autoComplete="new-password" />
      </Modal>

      <Modal title="新增账号" open={createOpen} onCancel={() => setCreateOpen(false)} onOk={handleCreate} confirmLoading={creating} okText="创建" cancelText="取消" destroyOnClose>
        <Form form={form} layout="vertical" initialValues={{ role: 'user' }}>
          <Form.Item name="username" label="账号" rules={[{ required: true, message: '请输入账号' }]}>
            <Input placeholder="登录账号，如 zhangsan" autoComplete="off" />
          </Form.Item>
          <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }, { min: 6, message: '密码至少 6 位' }]}>
            <Input.Password placeholder="至少 6 位" autoComplete="new-password" />
          </Form.Item>
          <Form.Item name="name" label="姓名">
            <Input placeholder="选填，显示名称" />
          </Form.Item>
          <Form.Item name="role" label="角色">
            <Select options={roles.map((role) => ({ value: role.key, label: role.name }))} />
          </Form.Item>
        </Form>
      </Modal>
  </>

  return (
    <div style={{ padding: 24 }}>
      <Tabs items={[
        { key: 'users', label: '用户管理', children: userPanel },
        { key: 'roles', label: '角色与菜单', children: <RoleManagement onChanged={load} /> },
      ]} />
    </div>
  )
}
