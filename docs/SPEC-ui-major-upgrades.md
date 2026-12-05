# Spec: console UI major dependency upgrades

Status: draft, awaiting owner approval (2026-12-05). Work item: `ui-npm-audit (2026-12-05)`.

## 1. Why

After the non-major bumps (merge `936318e`), `npm audit` in `master/controller/ui` still reports 8 findings
(2 critical, 2 high, 4 moderate). Every one needs a major upgrade to clear:

| Package | Severity | Vulnerable range | Fixed by |
|---|---|---|---|
| `tinypool` (via vitest) | critical | <= 2.1.1 | vitest 4.1.12 |
| `vitest` | critical | <= 4.1.10 | vitest 4.1.12 |
| `react-router` | high | 6.0.0 to 7.18.2 | react-router-dom 7.18.7 |
| `vite` | high | <= 6.4.3 | vite 8.4.1 |
| `react-router-dom` | moderate | follows react-router | react-router-dom 7.18.7 |
| `esbuild` (via vite) | moderate | <= 0.24.2 | vite 8.4.1 |
| `@vitest/mocker`, `vite-node` | moderate | follow vitest | vitest 4.1.12 |

Exposure: vite, vitest, esbuild and tinypool are build and test tooling and never ship. Only react-router is in the
bundle the controller serves. Whether the react-router advisories are reachable from this app is **unverified**; the
app uses no loaders, actions, fetchers or `<Form>` (checked by grep on 2026-12-05).

## 2. Scope

Change only these, all under `master/controller/ui`:

- `package.json`, `package-lock.json`
- `vite.config.ts`, `tsconfig*.json` (only if the new versions require it)
- `src/**` (only what the upgrades force: imports, renamed APIs, test API changes)
- `dist/**` (rebuilt output; committed, as the controller serves it)

Target versions (exact pins, no `^` or `~`; registry values read 2026-12-05):

| Package | From | To | Notes |
|---|---|---|---|
| `react-router-dom` | 6.30.6 | 7.18.7 | needs node >= 20, react >= 18 |
| `vite` | 5.4.21 | 8.4.1 | needs node ^20.19 or >= 22.12 |
| `vitest` | 2.1.9 | 4.1.12 | peer vite ^6, ^7 or ^8 |
| `@vitejs/plugin-react` | 4.3.4 | 5.2.0 | 4.3.4 peers vite <= 6; 5.2.0 peers vite 4 to 8 |

`@vitejs/plugin-react` 6.x is out of scope: it peers vite 8 only and adds new peer packages whose optionality is
unverified. Use 6.x only if 5.2.0 does not work with vite 8, and say so in the report.

Out of scope: React 19, TypeScript, `@tanstack/react-query`, any feature or visual change, any Python file,
`scripts/gate.sh`.

Environment: the master runs Node v25.8.1 and npm 11.11.0, which satisfy every engine range above.

## 3. What the code uses today

- Router (27 files import `react-router-dom`): `createBrowserRouter` with `{ basename: "/app" }` and `RouterProvider`
  in `src/main.tsx`; `Link`, `NavLink`, `Navigate`, `Outlet`, `MemoryRouter`, `useNavigate`, `useSearchParams`,
  `useParams`, `useLocation` elsewhere. One splat route (`path: "*"`, the not-found page). No `future` flags set.
- Vite config: `base: "/app/"`, `plugins: [react()]`, dev proxy for `/api` and `/login` to `127.0.0.1:8700`,
  `build: { outDir: "dist", emptyOutDir: true, sourcemap: false }`, `test: { environment: "node" }`.
- Tests: 40 test files, run by `vitest run`; 4 files use `vi.mock`, `vi.fn`, `vi.spyOn` or fake timers.

## 4. Known migration risks

The builder reads the official migration guides for each package before editing (react-router v6 to v7, vite 6, 7
and 8, vitest 3 and 4) and lists in its report which breaking changes applied. The points below are the
orchestrator's expectations and are **unverified** until checked against those guides.

1. **react-router 7** changes defaults that v6 kept behind `future` flags (relative splat paths, transitions
   wrapped in `startTransition`, and others). The not-found splat route and every `useNavigate` call must behave
   as before.
2. **react-router 7 packaging.** `react-router-dom` 7 is expected to re-export from `react-router`. Keep the
   `react-router-dom` import name unless the guide requires a change; if it does, change all 27 files in one commit.
3. **vite 8** moves to a new bundler and drops older Node versions. `base: "/app/"`, the dev proxy and the
   `dist` layout (`dist/index.html`, `dist/assets/index-<hash>.js`, `dist/assets/index-<hash>.css`) must stay as they
   are, because the controller serves that layout at `/app/`.
4. **vitest 4** changes mock and timer behaviour and some config keys. The 4 files using `vi.*` are the likely
   breakage; the `test.environment: "node"` setting must keep working.
5. **Three majors at once** make a failure hard to attribute. Upgrade in three commits, in this order, each one
   passing typecheck, tests and build before the next: (a) vite + plugin-react + vitest tooling, (b) react-router,
   (c) rebuilt `dist`. If vitest 4 cannot run on vite 5, (a) is one commit; do not split it further.

## 5. Acceptance criteria

All run in `master/controller/ui` on the task branch:

- A1. `npm audit` reports 0 vulnerabilities. If a finding remains that no released version fixes, the report names
  it with the advisory and the task stops for the owner instead of forcing an override.
- A2. `npm run typecheck` passes with no new `any`, `@ts-ignore` or `@ts-expect-error`.
- A3. `npx vitest run` passes with the same number of test files (40) and no test deleted, skipped or weakened.
  A test may change only where the vitest API changed, and the report lists each such change.
- A4. `npm run build` succeeds; `dist/index.html` references `/app/assets/index-<hash>.js` and a CSS file that both
  exist; no source maps are emitted.
- A5. `package.json` pins exactly the versions in section 2; `package-lock.json` resolves only from
  `https://registry.npmjs.org/`; no new dependency is added to `dependencies`.
- A6. The repo gate (`scripts/gate.sh`, run once by the runner) passes.
- A7. No file outside section 2's list changes.

## 6. Test cases

Unit and build (builder, covered by A2 to A4):

- T1. Existing 40 test files pass unchanged in intent.
- T2. A router test using `MemoryRouter` still renders a nested route and the not-found route for an unknown path.
  Add one if none exists (tests first: write it against v6, see it pass, then upgrade).
- T3. A test asserts that a link built under the router resolves with the `/app` basename. Add one if none exists.

Click-through (a separate `check` task on Haiku after merge and controller restart, read-only, no button that
changes state):

- T4. `/app/` loads with no console error and no failed asset request.
- T5. Each route in `src/main.tsx` renders: Now, Work, a Work detail, Lineage, a Lineage root, Plan, Budget, Models,
  Roles, Nodes, a Node detail, Policies, Skills, Evals, Activity, Settings.
- T6. Legacy paths (`/app/live`, `/app/overview`, `/app/tasks`, `/app/pipelines`) redirect as they do today.
- T7. An unknown path shows "Page not found".
- T8. A hard reload on a deep link (`/app/work/<root>`) loads the page (the controller's fallback still serves
  `index.html`).
- T9. Back and forward keep search parameters on a page that uses `useSearchParams`.

## 7. Pipeline and routing

| Step | Who | Notes |
|---|---|---|
| Build | Sonnet, `kind="build"`, worktree | Needs owner approval in the dashboard for `npm install` and `npm view` (fleet policy refused them on 2026-12-05 until approved) |
| Gate | runner | `scripts/gate.sh`, once |
| Review | Codex (`gpt-5.6-terra`, medium), `kind="review"` | A design-level dependency change that ships in the bundle; Fable if Codex is at its budget |
| Click-through | Haiku, `kind="check"` | After merge and restart |
| Merge | orchestrator | `--no-ff`; restart the controller so `/app/` serves the new bundle |

Rollback: revert the merge commit and restart the controller. `dist` is tracked, so the revert restores the old
bundle with no rebuild.

## 8. Open questions for the owner

1. Approve this spec as written, or split it into two tasks (tooling first, react-router second)? One task is
   cheaper; two give a smaller diff to review and a clean point to stop if react-router 7 turns out to be costly.
2. Reviewer: Codex (default above) or Fable?
