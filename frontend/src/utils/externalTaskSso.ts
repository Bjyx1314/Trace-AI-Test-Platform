import { authApi } from '../api'

// 登录后回跳地址：只允许站内绝对路径，防开放重定向；指向登录页本身时回首页。
export function safeRedirect(value: string | null | undefined): string {
  const v = (value || '').trim()
  if (!v.startsWith('/') || v.startsWith('//') || v.startsWith('/\\') || v.startsWith('/login')) return '/'
  return v
}

// 可选外部任务系统（SSO IdP）地址。生产环境应通过构建变量显式配置。
export function externalTaskUrl(): string {
  const fromEnv = import.meta.env.VITE_EXTERNAL_TASK_URL
  if (fromEnv) return fromEnv
  return 'http://sso.example.test'
}

// 整页跳到外部任务系统发券入口。取不到后台配置时回落到显式构建变量/示例地址。
export function goExternalTaskSso(returnHref: string = window.location.href) {
  const here = encodeURIComponent(returnHref)
  const go = (base: string) => {
    const b = (base || '').replace(/\/+$/, '') || externalTaskUrl()
    window.location.href = `${b}/api/auth/sso/launch?redirect=${here}`
  }
  authApi.ssoConfig()
    .then((r) => go(r.data.external_task_url))
    .catch(() => go(externalTaskUrl()))
}
