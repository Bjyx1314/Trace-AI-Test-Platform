import { useEffect, useMemo, useState } from 'react'
import { Button, Card, Checkbox, Form, Input, Modal, Space, Table, Tag, message } from 'antd'
import { rolesApi, type MenuCatalogItem, type PlatformRole } from '../api'
import { confirmDialog } from '../components/ConfirmModal'
import { PANEL_CARD_STYLE } from '../styles/theme'

export default function RoleManagement({ onChanged }: { onChanged?: () => void }) {
  const [roles, setRoles] = useState<PlatformRole[]>([])
  const [catalog, setCatalog] = useState<MenuCatalogItem[]>([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [editing, setEditing] = useState<PlatformRole | null | undefined>(undefined)
  const [form] = Form.useForm()

  const load = async () => {
    setLoading(true)
    try {
      const [roleRes, menuRes] = await Promise.all([rolesApi.list(), rolesApi.menuCatalog()])
      setRoles(roleRes.data)
      setCatalog(menuRes.data)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '角色配置加载失败，请稍后重试')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const groups = useMemo(() => {
    const out = new Map<string, MenuCatalogItem[]>()
    catalog.forEach((item) => out.set(item.group, [...(out.get(item.group) || []), item]))
    return [...out.entries()]
  }, [catalog])

  const openCreate = () => {
    form.setFieldsValue({ name: '', menu_keys: [] })
    setEditing(null)
  }

  const openEdit = (role: PlatformRole) => {
    form.setFieldsValue({ name: role.name, menu_keys: role.menu_keys })
    setEditing(role)
  }

  const save = async () => {
    const values = await form.validateFields()
    setSaving(true)
    try {
      if (editing) await rolesApi.update(editing.id, values)
      else await rolesApi.create(values)
      message.success(editing ? '角色已更新，用户刷新页面后立即生效' : '角色已创建')
      setEditing(undefined)
      await load()
      onChanged?.()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const remove = async (role: PlatformRole) => {
    if (!await confirmDialog({ title: '删除角色', desc: `确认删除「${role.name}」？`, ok: '删除', danger: true })) return
    try {
      await rolesApi.remove(role.id)
      message.success('角色已删除')
      await load()
      onChanged?.()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '删除失败')
    }
  }

  const labelByKey = Object.fromEntries(catalog.map((item) => [item.key, item.label]))
  const columns = [
    {
      title: '角色', dataIndex: 'name', key: 'name', width: 180,
      render: (value: string, row: PlatformRole) => <Space><b>{value}</b>{row.is_system && <Tag>内置</Tag>}</Space>,
    },
    { title: '用户数', dataIndex: 'user_count', key: 'user_count', width: 100, render: (value: number) => `${value} 人` },
    {
      title: '可见菜单', dataIndex: 'menu_keys', key: 'menu_keys',
      render: (keys: string[]) => keys?.length
        ? <Space size={[4, 6]} wrap>{keys.map((key) => <Tag key={key}>{labelByKey[key] || key}</Tag>)}</Space>
        : <span style={{ color: '#94A3B8' }}>未配置菜单</span>,
    },
    {
      title: '操作', key: 'actions', width: 150,
      render: (_: unknown, row: PlatformRole) => <Space>
        <Button type="link" size="small" disabled={row.key === 'admin'} onClick={() => openEdit(row)}>配置</Button>
        {!row.is_system && <Button type="link" danger size="small" onClick={() => remove(row)}>删除</Button>}
      </Space>,
    },
  ]

  return <>
    <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 16 }}>
      <Button type="primary" onClick={openCreate}>新增角色</Button>
    </div>
    <Card bordered={false} style={PANEL_CARD_STYLE}>
      <Table rowKey="id" loading={loading} dataSource={roles} columns={columns} pagination={false} />
    </Card>
    <Modal
      title={editing ? `配置角色 — ${editing.name}` : '新增角色'}
      open={editing !== undefined}
      onCancel={() => setEditing(undefined)}
      onOk={save}
      confirmLoading={saving}
      okText="保存"
      width={720}
      destroyOnClose
    >
      <Form form={form} layout="vertical">
        <Form.Item name="name" label="角色名称" rules={[{ required: true, message: '请输入角色名称' }, { max: 100 }]}>
          <Input placeholder="例如：研发、测试、产品" />
        </Form.Item>
        <Form.Item name="menu_keys" label="可见菜单" extra="管理员专属菜单涉及敏感配置和账号权限，仅管理员角色可访问。">
          <Checkbox.Group style={{ width: '100%' }}>
            {groups.map(([group, items]) => (
              <div key={group} style={{ marginBottom: 16 }}>
                <div style={{ fontWeight: 700, marginBottom: 8, color: '#334155' }}>{group}</div>
                <Space size={[18, 10]} wrap>
                  {items.map((item) => (
                    <Checkbox key={item.key} value={item.key} disabled={item.admin_only}>
                      {item.label}{item.admin_only && <span style={{ color: '#94A3B8', fontSize: 12 }}>（管理员专属）</span>}
                    </Checkbox>
                  ))}
                </Space>
              </div>
            ))}
          </Checkbox.Group>
        </Form.Item>
      </Form>
    </Modal>
  </>
}
