import { create } from 'zustand'

export interface PlatformUser {
  id?: string
  sub?: string          // external_task_user_id 或其他稳定登录主体
  role: string
  role_name?: string
  menu_keys?: string[]
  name?: string
  email?: string
  username?: string
}

interface AuthStore {
  user: PlatformUser | null
  isAdmin: boolean
  menuKeys: string[]
  setUser: (u: PlatformUser | null) => void
  logout: () => void
}

export const useAuthStore = create<AuthStore>((set) => ({
  user: null,
  isAdmin: false,
  menuKeys: [],
  setUser: (u) => set({ user: u, isAdmin: u?.role === 'admin', menuKeys: u?.menu_keys || [] }),
  logout: () => {
    localStorage.removeItem('platform_jwt')
    localStorage.removeItem('platform_user')
    set({ user: null, isAdmin: false, menuKeys: [] })
  },
}))

/** 从 localStorage 恢复用户状态（页面刷新后调用）。 */
export function restoreAuth(): PlatformUser | null {
  try {
    const raw = localStorage.getItem('platform_user')
    if (!raw) return null
    return JSON.parse(raw) as PlatformUser
  } catch {
    return null
  }
}
