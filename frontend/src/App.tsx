import { useEffect, useState } from 'react'
import { BrowserRouter, Routes, Route, Navigate, useSearchParams, useNavigate, useLocation } from 'react-router-dom'
import { ConfigProvider, Spin, Result } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { themeConfig } from './styles/theme'
import AppLayout from './components/AppLayout'
import Dashboard from './pages/Dashboard'
import Requirements from './pages/Requirements'
import RequirementDetail from './pages/RequirementDetail'
import TestCases from './pages/TestCases'
import TestCaseList from './pages/TestCaseList'
import CodeDeps from './pages/CodeDeps'
import QualityRules from './pages/QualityRules'
import ProjectSettings from './pages/ProjectSettings'
import ExecutionHistory from './pages/ExecutionHistory'
import DefectReview from './pages/DefectReview'
import EnumManagement from './pages/EnumManagement'
import AppLoginRecipes from './pages/AppLoginRecipes'
import PageCache from './pages/PageCache'
import DataOrchestration from './pages/DataOrchestration'
import FrameworkRepos from './pages/FrameworkRepos'
import UserManagement from './pages/UserManagement'
import SystemSettings from './pages/SystemSettings'
import Unauthorized from './pages/Unauthorized'
import Login from './pages/Login'
import { useAuthStore, restoreAuth } from './store/authStore'
import { authApi } from './api'
import { loadPlatformGroups } from './components/ExecConfigModal'
import { safeRedirect } from './utils/externalTaskSso'

function AuthInit({ children }: { children: React.ReactNode }) {
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const { setUser } = useAuthStore()
  const [ready, setReady] = useState(false)

  useEffect(() => {
    const init = async () => {
      const saveUser = (user: any) => {
        localStorage.setItem('platform_user', JSON.stringify(user))
        setUser(user)
      }
      const refreshUser = async (fallback?: any) => {
        try {
          const me = await authApi.me()
          saveUser(me.data)
          return true
        } catch (err: any) {
          if ([401, 403].includes(err?.response?.status)) {
            localStorage.removeItem('platform_jwt')
            localStorage.removeItem('platform_user')
            setUser(null)
            return false
          }
          if (fallback) saveUser(fallback)
          return false
        }
      }
      const urlToken = searchParams.get('token')
      const feishuTicket = searchParams.get('feishu_ticket')

      if (feishuTicket) {
        // 飞书 OAuth 回调只带短期票据；立即换平台 JWT，并从地址栏清除票据。
        try {
          const r = await authApi.exchangeFeishu(feishuTicket)
          localStorage.setItem('platform_jwt', r.data.jwt)
          saveUser(r.data.user)
          await refreshUser(r.data.user)
          const params = new URLSearchParams(searchParams)
          params.delete('feishu_ticket')
          const p = window.location.pathname
          // 落在登录页/无权限页时，回到登录前想访问的页面(?redirect=)，没有则回首页
          const onEntry = p === '/login' || p === '/unauthorized'
          const newSearch = params.toString()
          navigate(onEntry ? safeRedirect(params.get('redirect')) : p + (newSearch ? `?${newSearch}` : ''), { replace: true })
        } catch (err: any) {
          const detail = err?.response?.data?.detail || '飞书登录失败，请重新授权'
          navigate(`/login?feishu_error=${encodeURIComponent(detail)}`, { replace: true })
        }
      } else if (urlToken) {
        // 从可选外部任务系统跳转过来：用 token 静默换平台 JWT。
        try {
          const r = await authApi.verify(urlToken)
          localStorage.setItem('platform_jwt', r.data.jwt)
          saveUser(r.data.user)
          await refreshUser(r.data.user)
          // 清除 URL 中的 token 参数；若落在 /login 或 /unauthorized 则回首页
          const params = new URLSearchParams(searchParams)
          params.delete('token')
          const p = window.location.pathname
          // 落在登录页/无权限页时，回到登录前想访问的页面(?redirect=)，没有则回首页
          const onEntry = p === '/login' || p === '/unauthorized'
          const newSearch = params.toString()
          navigate(onEntry ? safeRedirect(params.get('redirect')) : p + (newSearch ? `?${newSearch}` : ''), { replace: true })
        } catch {
          navigate('/unauthorized', { replace: true })
        }
      } else {
        // 尝试从 localStorage 恢复
        const saved = restoreAuth()
        if (saved) {
          saveUser(saved)
          await refreshUser(saved)
        }
        // mock_mode 下不要求必须登录，正常进入
      }
      // 载入「端→执行口径」配置映射(来自 platform 枚举 parent_key)，供执行分流用。失败保留内置兜底，不阻断进入。
      loadPlatformGroups()
      setReady(true)
    }
    init()
  }, [])

  if (!ready) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh' }}>
        <Spin size="large" tip="验证身份中..." />
      </div>
    )
  }

  return <>{children}</>
}

function RequireAuth({ children }: { children: React.ReactNode }) {
  const authed = !!localStorage.getItem('platform_jwt')
  const location = useLocation()
  if (!authed) {
    // 未登录进入本平台登录页并带上原路径；外部任务系统携带 token 时由 AuthInit 静默换票。
    const from = location.pathname + location.search
    const to = from && from !== '/' ? `/login?redirect=${encodeURIComponent(from)}` : '/login'
    return <Navigate to={to} replace />
  }
  return <>{children}</>
}

function RequireAdmin({ children }: { children: React.ReactNode }) {
  const { isAdmin } = useAuthStore()
  if (!isAdmin) {
    return (
      <Result status="403" title="无权限" subTitle="该功能仅管理员可访问，请联系管理员。" />
    )
  }
  return <>{children}</>
}

function RequireMenu({ menu, children }: { menu: string; children: React.ReactNode }) {
  const { isAdmin, menuKeys } = useAuthStore()
  if (!isAdmin && !menuKeys.includes(menu)) {
    return <Result status="403" title="无权限" subTitle="当前角色未配置该菜单，请联系管理员。" />
  }
  return <>{children}</>
}

function HomeRoute() {
  const { isAdmin, menuKeys } = useAuthStore()
  if (isAdmin || menuKeys.includes('/')) return <Dashboard />
  return <Navigate to={menuKeys[0] || '/unauthorized'} replace />
}

const menu = (key: string, node: React.ReactNode) => <RequireMenu menu={key}>{node}</RequireMenu>

export default function App() {
  return (
    <ConfigProvider locale={zhCN} theme={themeConfig}>
      <BrowserRouter>
        <AuthInit>
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/unauthorized" element={<Unauthorized />} />
            <Route
              path="*"
              element={
                <RequireAuth>
                  <AppLayout>
                    <Routes>
                      <Route path="/" element={<HomeRoute />} />
                      <Route path="/requirements" element={menu('/requirements', <Requirements />)} />
                      <Route path="/requirements/:id" element={menu('/requirements', <RequirementDetail />)} />
                      <Route path="/testcases" element={menu('/testcases', <TestCases />)} />
                      <Route path="/testcases/list" element={menu('/testcases', <TestCaseList />)} />
                      <Route path="/code-graph" element={<Navigate to="/code-deps" replace />} />
                      <Route path="/code-deps" element={menu('/code-deps', <CodeDeps />)} />
                      <Route path="/executions" element={menu('/executions', <ExecutionHistory />)} />
                      <Route path="/defects" element={menu('/defects', <DefectReview />)} />
                      <Route path="/enums" element={menu('/enums', <RequireAdmin><EnumManagement /></RequireAdmin>)} />
                      <Route path="/app-login-recipes" element={menu('/app-login-recipes', <RequireAdmin><AppLoginRecipes /></RequireAdmin>)} />
                      <Route path="/page-cache" element={menu('/page-cache', <PageCache />)} />
                      <Route path="/data-orchestration" element={menu('/data-orchestration', <RequireAdmin><DataOrchestration /></RequireAdmin>)} />
                      <Route path="/frameworks" element={menu('/frameworks', <RequireAdmin><FrameworkRepos /></RequireAdmin>)} />
                      <Route path="/users" element={menu('/users', <RequireAdmin><UserManagement /></RequireAdmin>)} />
                      <Route path="/system-settings" element={menu('/system-settings', <RequireAdmin><SystemSettings /></RequireAdmin>)} />
                      <Route path="/quality-rules" element={menu('/quality-rules', <RequireAdmin><QualityRules /></RequireAdmin>)} />
                      <Route path="/project-settings" element={menu('/project-settings', <ProjectSettings />)} />
                    </Routes>
                  </AppLayout>
                </RequireAuth>
              }
            />
          </Routes>
        </AuthInit>
      </BrowserRouter>
    </ConfigProvider>
  )
}
