import type { ReactElement } from 'react'
import type { RouteObject } from 'react-router'
import { Navigate } from 'react-router'

import { RequireAuth } from '@/app/RequireAuth'
import { GUIDE_PATH, HOME_PATH, LOGIN_PATH, SCREENS, SIGNUP_PATH } from '@/app/screens'
import { RouteError } from '@/components/RouteError'
import { AppLayout } from '@/layouts/AppLayout'
import { DatasetsPage } from '@/routes/datasets/DatasetsPage'
import { LoginPage } from '@/routes/LoginPage'
import { AgentPage } from '@/routes/experiments/AgentPage'
import { ExperimentListPage } from '@/routes/experiments/ExperimentListPage'
import { ExperimentPage } from '@/routes/experiments/ExperimentPage'
import { GuidePage } from '@/routes/guide/GuidePage'
import { NotFoundPage } from '@/routes/NotFoundPage'
import { ForkPage } from '@/routes/fork/ForkPage'
import { LegacyProblemRedirect, LegacyRunRedirect } from '@/routes/runs/LegacyRunRedirect'
import { ProblemPage } from '@/routes/runs/ProblemPage'
import { RunPage } from '@/routes/runs/RunPage'
import { SettingsPage } from '@/routes/settings/SettingsPage'
import { SignUpPage } from '@/routes/SignUpPage'
import { UsersPage } from '@/routes/users/UsersPage'

/** One screen per path; every path in screens.ts must be here. */
export const PAGES: Record<string, ReactElement> = {
  '/experiments': <ExperimentListPage />,
  '/experiments/:experimentId': <ExperimentPage />,
  '/experiments/:experimentId/compare': <ExperimentPage />,
  '/experiments/:experimentId/history': <ExperimentPage />,
  '/experiments/:experimentId/access': <ExperimentPage />,
  '/experiments/:experimentId/agents/:agentId': <AgentPage />,
  '/experiments/:experimentId/runs/:variantId': <RunPage />,
  '/experiments/:experimentId/runs/:variantId/repeats/:runId': <RunPage />,
  '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task': <ProblemPage />,
  '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task/trace': <ProblemPage />,
  '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task/runlog': (
    <ProblemPage />
  ),
  '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task/files': <ProblemPage />,
  '/experiments/:experimentId/forks/:runId': <ForkPage />,
  '/experiments/:experimentId/forks/:runId/trace': <ForkPage />,
  '/runs/:runId': <LegacyRunRedirect />,
  '/runs/:runId/problems/:instanceId': <LegacyProblemRedirect />,
  '/datasets': <DatasetsPage />,
  '/users': <UsersPage />,
  '/settings': <SettingsPage />,
  [GUIDE_PATH]: <GuidePage />,
}

/**
 * Every screen is registered, whatever its `ready` flag
 * in the sidebar, so unfinished screens open by URL.
 */
export const appRoutes: RouteObject[] = [
  // Sign-in sits outside the guard and AppLayout, with no sidebar or user info.
  { path: LOGIN_PATH, element: <LoginPage /> },
  { path: SIGNUP_PATH, element: <SignUpPage /> },
  {
    // 가이드는 사이드바 없이 창을 다 쓴다. 가드는 그대로라 로그인한 계정만 본다.
    // 절 하나가 화면 하나다. 절을 안 적으면 첫 절이 열린다.
    path: `${GUIDE_PATH}/:section?`,
    element: <RequireAuth>{PAGES[GUIDE_PATH]}</RequireAuth>,
    errorElement: <RouteError />,
  },
  {
    path: '/',
    element: (
      <RequireAuth>
        <AppLayout />
      </RequireAuth>
    ),
    // Catches failures of the layout itself, which the wrapper below cannot.
    errorElement: <RouteError />,
    children: [
      {
        // Pathless wrapper, so errors render inside the layout and the sidebar stays.
        errorElement: <RouteError />,
        children: [
          { index: true, element: <Navigate to={HOME_PATH} replace /> },
          ...SCREENS.filter((screen) => screen.path !== GUIDE_PATH).map((screen) => ({
            path: screen.path.slice(1),
            caseSensitive: true,
            element: PAGES[screen.path],
          })),
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
]
