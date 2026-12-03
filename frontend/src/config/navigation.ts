export type NavItem = { key: string; icon: string; label: string; adminOnly?: boolean; match?: (p: string) => boolean }
export type NavGroup = { label: string; items: NavItem[] }

export const NAV_GROUPS: NavGroup[] = [
  { label: '概览', items: [
    { key: '/', icon: 'space_dashboard', label: '质量看板', match: (p) => p === '/' },
  ]},
  { label: '测试管理', items: [
    { key: '/requirements', icon: 'assignment', label: '需求列表', match: (p) => p.startsWith('/requirements') },
    { key: '/testcases', icon: 'list_alt', label: '用例库', match: (p) => p.startsWith('/testcases') },
    { key: '/executions', icon: 'history', label: '执行历史' },
    { key: '/defects', icon: 'bug_report', label: '缺陷复核' },
  ]},
  { label: 'AI 执行', items: [
    { key: '/code-deps', icon: 'hub', label: '代码依赖图谱' },
    { key: '/page-cache', icon: 'schema', label: '页面结构缓存' },
    { key: '/data-orchestration', icon: 'database', label: '数据编排', adminOnly: true },
  ]},
  { label: '系统', items: [
    { key: '/project-settings', icon: 'settings', label: '项目设置' },
    { key: '/quality-rules', icon: 'rule', label: '质量规则', adminOnly: true },
    { key: '/frameworks', icon: 'deployed_code', label: '框架仓库', adminOnly: true },
    { key: '/enums', icon: 'label', label: '枚举管理', adminOnly: true },
    { key: '/app-login-recipes', icon: 'passkey', label: 'App 登录配方', adminOnly: true },
    { key: '/users', icon: 'group', label: '用户与角色', adminOnly: true },
    { key: '/system-settings', icon: 'tune', label: '系统设置', adminOnly: true },
  ]},
]

export const ALL_MENU_KEYS = NAV_GROUPS.flatMap((group) => group.items.map((item) => item.key))

export const TITLE_MAP: { test: (p: string) => boolean; title: string }[] = [
  { test: (p) => p === '/', title: '质量看板' },
  { test: (p) => p.startsWith('/requirements/'), title: '需求详情' },
  { test: (p) => p.startsWith('/requirements'), title: '需求列表' },
  { test: (p) => p.startsWith('/testcases/list'), title: '用例列表' },
  { test: (p) => p.startsWith('/testcases'), title: '用例库' },
  { test: (p) => p.startsWith('/code-deps'), title: '代码依赖图谱' },
  { test: (p) => p.startsWith('/executions'), title: '执行历史' },
  { test: (p) => p.startsWith('/defects'), title: '缺陷复核' },
  { test: (p) => p.startsWith('/page-cache'), title: '页面结构缓存' },
  { test: (p) => p.startsWith('/project-settings'), title: '项目设置' },
  { test: (p) => p.startsWith('/quality-rules'), title: '质量规则' },
  { test: (p) => p.startsWith('/data-orchestration'), title: '数据编排' },
  { test: (p) => p.startsWith('/frameworks'), title: '框架仓库' },
  { test: (p) => p.startsWith('/enums'), title: '枚举管理' },
  { test: (p) => p.startsWith('/app-login-recipes'), title: 'App 登录配方' },
  { test: (p) => p.startsWith('/users'), title: '用户与角色' },
  { test: (p) => p.startsWith('/system-settings'), title: '系统设置' },
]

export function menuKeyForPath(path: string): string | null {
  if (path === '/code-graph') return '/code-deps'
  const matches = ALL_MENU_KEYS.filter((key) => key === '/' ? path === '/' : path === key || path.startsWith(`${key}/`))
  return matches.sort((a, b) => b.length - a.length)[0] || null
}
