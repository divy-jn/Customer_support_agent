# Support Team — Frontend

This is the Next.js 16 frontend for the Support Team platform. It provides the customer chat interface, agent co-pilot dashboard, and tech admin settings.

## Getting Started

First, install dependencies and run the development server:

```bash
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

## Routes

- `/` or `/chat`: Main Customer Chat interface
- `/agent`: Agent Live Co-Pilot dashboard
- `/agent/sessions`: Live session monitoring
- `/agent/tickets`: Ticket management
- `/agent/customers`: Customer database
- `/agent/products`: Product catalog
- `/admin`: System Admin dashboard
- `/admin/settings`: Real-time model configuration
- `/admin/logs`: Application logs
- `/admin/knowledge`: RAG Knowledge Base management

## Environment Configuration

By default, the frontend connects to the backend at `http://localhost:8000` and `ws://localhost:8000`.

To override these, create a `.env.local` file:

```ini
NEXT_PUBLIC_API_URL=https://api.yourdomain.com
NEXT_PUBLIC_WS_URL=wss://api.yourdomain.com
```

## Password recovery

In Supabase **Authentication → URL Configuration → Redirect URLs**, add the exact frontend URL ending in `/reset-password` for each deployment and `http://localhost:3003/reset-password` for local development. The **Reset password** email template should link to `{{ .ConfirmationURL }}`. The frontend uses the same public Supabase URL and key as sign-in.

## Development Commands

- `npm run dev`: Start the development server
- `npm run lint`: Run ESLint checks
- `npm run build`: Create an optimized production build

## Order triage browser integration

The D07 and D19 Playwright cases require a disposable local PostgreSQL database with the order triage schema and a fresh demo seed, served by PostgREST. Seed near test time so the D07 report falls within 48 hours of delivery. Set `TEST_DEMO_POSTGREST_PORT` to the loopback gateway port and `TEST_DEMO_GATEWAY_SECRET` to its test JWT signing secret. From `frontend`, run `npm run test:e2e -- e2e/order_triage.spec.js`.

With the port unset, Playwright skips the case and reports the prerequisite. With the port set, the preflight checks Mira's D07 basket through the real `order_triage` RPC before the browser flow begins. Gateway and seed errors fail the test.
