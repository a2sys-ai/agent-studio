/**
 * Single definition of the screens; both the router and the sidebar derive from it.
 */

/**
 * Display order. `labs` groups experimental features.
 */
export const NAV_GROUPS = ['agents', 'gym', 'labs', 'settings'] as const

export type NavGroup = (typeof NAV_GROUPS)[number]

/** Group names shown on screen, kept apart from the identifiers. */
export const NAV_GROUP_LABELS: Record<NavGroup, string> = {
  agents: 'Agents',
  gym: 'GYM',
  labs: 'Labs',
  settings: 'Settings',
}

export type Screen = {
  path: string
  title: string
  group: NavGroup
  /** Whether the screen is a top-level sidebar entry; false for subviews reached only in context */
  nav: boolean
  /**
   * Whether the screen content is implemented.
   * Unready screens are still routed, so they open by URL.
   */
  ready: boolean
  /** Shown in the menu to admins only; still routed, and the screen explains itself when opened. */
  adminOnly?: true
}

export const HOME_PATH = '/experiments'

/**
 * Sign-in screen, kept out of SCREENS because it is neither in the sidebar nor inside AppLayout.
 */
export const LOGIN_PATH = '/login'

/** 사용자 가이드. AppLayout 밖에 서는 유일한 화면이라 라우터가 이 값으로 갈라 낸다. */
export const GUIDE_PATH = '/guide'

/** Sign-up screen, outside SCREENS for the same reason as the sign-in screen. */
export const SIGNUP_PATH = '/signup'

/** Server route that redirects to Google; it needs a full navigation, not SPA routing. */
export const LOGIN_START_PATH = '/api/auth/login'

/** Server route that redirects to GitHub. */
export const GITHUB_LOGIN_START_PATH = '/api/auth/github/login'

export const SCREENS: Screen[] = [
  {
    path: '/experiments',
    title: 'Experiments',
    group: 'gym',
    nav: true,
    ready: true,
  },
  {
    path: '/experiments/:experimentId',
    title: 'Experiment',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/experiments/:experimentId/compare',
    title: 'Experiment Compare',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/experiments/:experimentId/history',
    title: 'Experiment History',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/experiments/:experimentId/access',
    title: 'Experiment Access',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/experiments/:experimentId/agents/:agentId',
    title: 'Agent',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/experiments/:experimentId/runs/:variantId',
    title: 'Run',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/experiments/:experimentId/runs/:variantId/repeats/:runId',
    title: 'Run Repeat',
    group: 'gym',
    nav: false,
    ready: true,
  },
  ...(['', '/trace', '/runlog', '/files'] as const).map((tab) => ({
    path: `/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task${tab}`,
    title: 'Problem',
    group: 'gym' as const,
    nav: false,
    ready: true,
  })),
  ...(['', '/trace'] as const).map((tab) => ({
    path: `/experiments/:experimentId/forks/:runId${tab}`,
    title: 'Fork',
    group: 'gym' as const,
    nav: false,
    ready: true,
  })),
  {
    // Old links and bookmarks; the screen reads the run and redirects to the new address.
    path: '/runs/:runId',
    title: 'Run Details',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/runs/:runId/problems/:instanceId',
    title: 'Problem Details',
    group: 'gym',
    nav: false,
    ready: true,
  },
  {
    path: '/datasets',
    title: 'Datasets',
    group: 'gym',
    nav: true,
    ready: true,
  },
  // Users and User Settings open from the user menu at the top right (layouts/UserMenu.tsx).
  { path: '/users', title: 'Users', group: 'settings', nav: false, ready: true },
  {
    // Personal settings such as the user's API keys.
    path: '/settings',
    title: 'User Settings',
    group: 'settings',
    nav: false,
    ready: true,
  },
  {
    // 사이드바 nav 아래의 별도 줄로 들어가고, 사이드바 없이 열린다. group 은 nav=false
    // 라 표시에 쓰이지 않지만, 성격이 개인 설정과 같은 settings 다.
    path: GUIDE_PATH,
    title: 'User Guide',
    group: 'settings',
    nav: false,
    ready: true,
  },
]

export type NavSection = {
  group: NavGroup
  screens: Screen[]
}

/**
 * Top-level sidebar screens grouped by section.
 * Unready screens are included but dimmed so they can still be opened; subviews are left out.
 */
export function buildNav(screens: Screen[] = SCREENS, admin = false): NavSection[] {
  return NAV_GROUPS.map((group) => ({
    group,
    screens: screens.filter(
      (screen) => screen.group === group && screen.nav && (admin || !screen.adminOnly),
    ),
  })).filter((section) => section.screens.length > 0)
}
