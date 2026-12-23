# NetGuard Frontend

Premium dark NOC dashboard for the NetGuard API. React + TypeScript + Vite +
Tailwind CSS v4 + Recharts + Framer Motion + Lucide.

Every figure on screen comes from the running API — there are no mock services,
no fabricated metrics and no fake success states. Simulated backend data is
labelled as simulated in the UI, and pages without a corresponding backend
subsystem (Automations, most of Integrations) say so explicitly instead of
pretending.

## Requirements

- Node.js 20+
- A running NetGuard API (defaults to `http://127.0.0.1:8000`)

## Run in development

```powershell
cd frontend
npm install
npm run dev
```

The Vite dev server binds `127.0.0.1:5173` and proxies `/api/*` to the API.
To point at another API instance, create a local `.env` (gitignored):

```
VITE_PROXY_TARGET=http://127.0.0.1:8001
```

## Scripts

| Script | Purpose |
| --- | --- |
| `npm run dev` | Dev server with HMR on `127.0.0.1:5173` |
| `npm run build` | Type-check (both tsconfigs) + production build to `dist/` |
| `npm run lint` | ESLint (flat config, typescript-eslint, react-hooks) |
| `npm run typecheck` | `tsc --noEmit` for app and node-side configs |
| `npm run preview` | Serve the production build on `127.0.0.1:4173` (same proxy) |

## Layout

```
src/
├── main.tsx                 entry (StrictMode)
├── App.tsx                  router: all 14 routes
├── index.css                design system (Tailwind v4 @theme tokens, glass, glow)
├── lib/
│   ├── api.ts               centralised API client: fetch wrapper + 25 typed calls
│   ├── format.ts            date/number/percent/duration formatters
│   └── nav.ts               sidebar sections + labels
├── types/api.ts             TypeScript mirrors of every backend schema + enums
├── hooks/useApi.ts          useApi (loading/error/refetch/auto-refresh),
│                            useConnection (background readiness polling)
├── context/connection.tsx   provider wiring the connection state to the topbar
├── components/
│   ├── ui/                  primitives (Card, Badge, Button, Modal, Skeleton,
│   │                        EmptyState, ErrorState, StatCard, Toggle, …)
│   │   └── charts.tsx       Recharts wrappers (TimeSeries, SimpleBars) with a
│   │                        shared glass tooltip
│   ├── domain.tsx           shared domain pieces (events table, findings
│   │                        table + evidence modal, incident chips)
│   └── layout/              AppLayout, Sidebar (collapsible + mobile drawer),
│                            Topbar (API connectivity indicator)
└── pages/                   one component per route (13 pages + 404)
```

## Routes

| Route | Page |
| --- | --- |
| `/overview` | KPIs, health timeline, latency/loss charts, status distribution, active incidents, activity feed |
| `/devices` | Searchable, filterable inventory table |
| `/devices/:id` | Detail: identity, metrics (multi-range charts), monitoring config + run cycle |
| `/discovery` | Discovery posture, scan runner, discovered hosts |
| `/monitoring` | Scheduler/conditions, synchronous cycle runner with force-scenarios, event stream |
| `/metrics` | Multi-device metric explorer: type + range + device selection, raw rows |
| `/incidents` | Filtered incident list with lifecycle actions |
| `/incidents/:id` | Detail: facts vs hypotheses findings, cited evidence, resolve/reopen |
| `/diagnostics` | Investigation runner (scope, window, incident creation) + findings browser |
| `/reports` / `/reports/:id` | Report list; detail with parameters, limitations, Reproduce |
| `/findings/:id` | Full finding: observed / interpretation / alternatives / evidence |
| `/automations` | Honest placeholder — subsystem not implemented yet |
| `/integrations` | Live API status + planned channels, clearly labelled |
| `/settings` | Read-only platform status (API, DB, monitoring, discovery) |

## API contract

`src/types/api.ts` mirrors the backend Pydantic schemas 1:1 (same field names,
snake_case on the wire). `src/lib/api.ts` is the single place that knows URLs.
The backend is authoritative: response shapes were generated from the routes
and schemas in `backend/app`, not from assumption.

## Design notes

- **Dark, premium NOC aesthetic** (deep navy/near-black, purple-blue-violet
  gradients, glassmorphism, subtle glow), adapted from the Genesis template's
  visual language — not its content.
- **Data honesty.** Charts plot only stored measurements; empty windows render
  as gaps, never interpolation. The simulated-mode badge is shown wherever the
  data source is the backend's scripted probes.
- **Motion** (Framer Motion) is reserved for navigation transitions, drawer
  spring, and card hover elevation, and is fully disabled under
  `prefers-reduced-motion` (both via `useReducedMotion` and a CSS media query).
- **Accessibility**: semantic tables, `aria-pressed` toggles, labelled selects,
  `role="alert"` error states, focus-visible rings, contrast-tuned text tokens.

## Testing the frontend

The project has no unit-test runner; verification is done through the quality
gates above plus a live walkthrough against a real API (see the root README's
Phase 5 section). The production build is served unchanged, so `npm run
preview` against the API is the closest thing to an end-to-end check.
