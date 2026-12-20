# Deploy IntelliSupport

Use a clean checkout of the reviewed AWS release commit. Keep the deployment environment file on the host and enter credentials through the host's secret-management process.

## Environment variable names

| Purpose | Names |
|---|---|
| Runtime and model | `APP_ENVIRONMENT`, `AGENT_ARCHITECTURE_MODE`, `LLM_PROVIDER`, `LLM_MODEL`, `AWS_REGION`, `AWS_EC2_METADATA_DISABLED` |
| Public routing and browser configuration | `APP_DOMAIN`, `CORS_ORIGINS`, `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_WS_URL`, `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` |
| Backend data and auth | `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_ANON_KEY`, `JWT_SECRET`, `APPROVAL_SIGNING_SECRET`, `SUPPORT_TEAM_EMAIL` |
| Knowledge retrieval | `PINECONE_API_KEY`, `PINECONE_INDEX_NAME` |
| Notification dispatch and reconciliation | `OUTBOX_WORKER_ENABLED`, `DATABASE_URL` or `DATABASE_PASSWORD`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD` |
| Optional hosted tracing | `LANGSMITH_TRACING`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT`, `LANGSMITH_API_KEY`, `LANGSMITH_HIDE_INPUTS`, `LANGSMITH_HIDE_OUTPUTS` |
| Optional app token lifetime override | `JWT_EXPIRATION_MINUTES` |
| Optional alternate env file | `PROD_ENV_FILE` |
| Set by the build command | `BUILD_GIT_SHA` |

Select production mode, V2 all-domain routing, and the Amazon Bedrock DeepSeek V3.2 model in US East (N. Virginia). Enable AWS instance metadata when authenticating through the EC2 instance role. Use the site's HTTPS and WSS origins in the frontend build inputs and authorize the frontend origin in CORS. Use the same Supabase project for the backend and browser. The browser receives only the public Supabase key.

Compose starts the standalone outbox dispatcher and reconciliation by default. Configure the database and Gmail credentials before enabling email. To disable both jobs, set `OUTBOX_WORKER_ENABLED` to false in the Compose env file and apply the Compose configuration again. Ticket and escalation transactions can still enqueue work, which the worker can process when re-enabled.

## Build and start

Run from the checkout on the deployment host. The Compose env file must be readable by the deploying account.

```sh
git status --short
git rev-parse HEAD
BUILD_GIT_SHA="$(git rev-parse HEAD)" COMPOSE_PARALLEL_LIMIT=1 \
  docker compose --env-file .env.prod -f docker-compose.prod.yml build
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --no-build
```

Record the printed Git SHA and the image IDs and revision labels for the running backend and frontend. The outbox shares the backend image.

```sh
for service in backend frontend; do
  container="$(docker compose --env-file .env.prod -f docker-compose.prod.yml ps -q "$service")"
  image="$(docker inspect --format '{{.Image}}' "$container")"
  docker image inspect --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$image"
done
```

The revision on both images should match the clean checkout's commit. Restarting containers alone cannot apply frontend build-time URL changes.

## Enable automatic claim-photo processing

Before upgrading the API and standalone worker, apply the additive
`WORKER RECOVERY` section of `backend/scripts/schema.sql` through the existing
migration process. It adds retry fields and a private heartbeat table.
For older schemas, first apply the preceding claim photo sections including
processing and routing, then `CLAIM RESOLUTION OFFERS` and
`CLAIM REFUND RECONCILIATION` in file order. Fresh installs include these changes.
For an up-to-date local demo, run `python -m scripts.rebuild_demo --add-worker-recovery`
from `backend` with `DEMO_DATABASE_URL` pointing to the local demo. No reset is needed.

Keep `CLAIM_PHOTO_WORKER_VISION_CONCURRENCY` and detector settings aligned on
the API and worker. After startup, check **Admin → System Health → Claim workers**.
Each task records a successful poll at most once every 30 seconds, including
empty batches. A poll shows that a task ran even if individual jobs failed.
Replicas share a timestamp per task, so use process logs to check each replica.
If the dashboard cannot retrieve a new snapshot, it marks prior data as stale.

Set `CLAIM_PHOTO_VISION_MODEL_ID` in `.env.prod` to an image-capable Bedrock
model or inference profile permitted by the existing AWS credentials.
The worker uses the backend image, database connection, and Bedrock
configuration. The default authenticity detector uses local metadata.
Once the backend image is built, enable the Compose profile:

```bash
docker compose --env-file .env.prod -f docker-compose.prod.yml --profile claim-photo-processing up -d --no-build claim-photo-worker
```

Outside Compose, run `python -m app.claim_photo_worker` from `backend` with the
same environment. [Worker configuration and receipt progress](docs/ARCHITECTURE.md#automatic-claim-photo-processing)

## EC2 release guards

The production timer runs `/usr/local/bin/intellisupport-main` as `ubuntu` against
`/home/ubuntu/app`. It checks the remote main revision and all CI checks before
and after building. A GitHub job waiting for that very deployment creates a
cycle. Keep `verify-release.yml` manual. The automatic check runs on EC2 after
Compose starts the new containers, inside the existing rollback trap.

### Install once on the existing host

Use the reviewed release containing these files. From the clean, deployed
checkout (after the first merge), run as `ubuntu`

```sh
cd /home/ubuntu/app
git status --short
git rev-parse HEAD
python3 -I deploy/verify_release.py "$(git rev-parse HEAD)" &&
  python3 -I deploy/install_release_guards.py
```

Read the displayed diff, then type `INSTALL`. The installer takes the existing
deployment lock, checks the host script structure and Bash syntax, backs up
the original and replaces it atomically. It leaves the timer, CI validator,
Docker configuration and current containers alone. If the lock is busy, wait
for the current run. If the script differs, review the drift before proceeding.
To undo the installation while the service is idle, restore the printed backup
under the same lock with `flock -n ~/.local/state/intellisupport/lock sudo cp -a BACKUP /usr/local/bin/intellisupport-main`.
The manual GitHub check remains available independently.

### Approve a database migration

An ordinary code release needs no approval file. Changes to either production
Compose file or Caddy still stop deployment, even with a valid schema approval.
For a schema change, inspect the exact revisions on EC2

```sh
cd /home/ubuntu/app
git fetch origin main
old=$(git rev-parse HEAD)
next=$(git rev-parse FETCH_HEAD)
printf 'From %s to %s\n' "$old" "$next"
git diff "$old" "$next" -- backend/scripts/schema.sql
```

Apply the reviewed migration separately, verify it on the target database and
confirm that the prior app still works during rollout or rollback. Only then,
in the same shell, record that exact pair. This step allows the next timer run
to deploy. It never executes SQL.

```sh
printf '%s %s\n' "${old:?}" "${next:?}" | sudo install -o root -g root -m 0644 /dev/stdin /etc/intellisupport-schema-approval
```

The root-owned approval expires after 24 hours. It is checked before the build
and again before startup. A different base or target needs fresh approval.
Revoke it after rollout or to stop a retry with
`sudo rm -f /etc/intellisupport-schema-approval`. Application rollback does
not revert database changes.

### Verify a rollout

The timer checks roughly every minute and backs off five minutes after a CI
block. Keep the 40-minute systemd limit for builds, the 180-second Compose
startup limit and a separate 180-second cap for public checks. The verifier
retries for up to two minutes plus the final request batch. It checks the
healthy revision, Supabase connection, homepage links and all three sign-in
headings. Failure triggers the existing rollback. Check
`journalctl -u intellisupport-main.service -n 40 --no-pager` and the live SHA.
Only after the SHA is live, use **Actions > Verify hosted release > Run workflow**
on that revision for an independent GitHub check. Running it early can block
the timer again. No deployment or AWS credentials are needed by this workflow.

## Verify the release

1. When tracing is configured, check the startup log for `LangSmith tracing enabled project=`, the expected endpoint, and `api_key_set=True`. Send a synthetic chat and open the new LangGraph run. Match its `git_sha` metadata to the build and check `chat_inputs` and `chat_outputs`. An intentionally disabled installation logs `LangSmith tracing disabled`.
2. Confirm the backend logs identify the expected Bedrock provider and model. When email is enabled, check the outbox logs for `Standalone Outbox Worker Initialized` and `Standalone process started background reconciliation scheduler.`
3. Check `/health` for the application version, `git_sha` matching both image labels, outbox dispatch and reconciliation status, and `last_model_success_at` after the chat turn. The timestamp is process-local and resets on restart. The outbox status reports worker-loop liveness. Confirm email delivery separately.
4. Sign in with the designated test customer. Send these four queries in one chat and compare the answers with the customer's known records.

| Query | Expected result |
|---|---|
| Check my ticket status | Active cases with status and last update, or a verified empty reply |
| is there any active ticket for my account | Active cases or a verified empty reply |
| give me my order history | The customer's order history or a verified empty reply |
| my order history | The customer's order history or a verified empty reply |

The opt-in classifier regression uses the real configured LLM and synthetic data. Run it from `backend` in an authorized test environment with `RUN_LIVE_INCIDENT_ROUTING` enabled. It can make billable model calls.

```sh
RUN_LIVE_INCIDENT_ROUTING=1 python -m pytest -m llm_eval tests/evals/test_semantic_routing.py tests/evals/test_incident_routing_live.py -q
```


## If a query still fails

1. Confirm `/health` reports the intended `git_sha`. In backend startup logs, look for `LangSmith tracing enabled project=CSA endpoint=https://api.smith.langchain.com api_key_set=True`. An intentionally disabled instance logs `LangSmith tracing disabled`. A startup line that says the key is set confirms configuration. Verify ingestion separately by looking for a completed trace in CSA.
2. Use a test account and send a single verification query. In LangSmith, open **Tracing → CSA**, find the corresponding LangGraph run by time, expand **semantic_supervisor**, and open its classifier model span. In its output, locate the exact JSON `intent` value. Compare it with the normalized `intent` and `semantic_failure_type` on the backend `workflow_turn` event. The event records approved raw intent labels under `raw_classifier_intent` and redacts unfamiliar labels.
3. With tracing enabled, staging, production and an unset environment default to `redacted` for the chat graph. Inspect the root input `message`, output `response` and classifier `intent`. The filter omits history, customer records and tool state, and masks common contact details and credentials in free text. Development and test default to `full`. Each `LANGSMITH_HIDE_INPUTS` or `LANGSMITH_HIDE_OUTPUTS` flag overrides one side. Set it to `true` for `hidden`, or `false` for full payloads in an isolated replay. Remove both the current and legacy `LANGCHAIN_HIDE_*` overrides to restore defaults. Check the actual Compose env file, normally `.env.prod`. Recreate the backend after environment changes and inspect a fresh run. Previously hidden content cannot be recovered from LangSmith.
4. For a valid but unfamiliar account intent, add the observed label to the appropriate alias set in [routing_policy.py](backend/app/agents/routing_policy.py). [domain_graph.py](backend/app/agents/domain_graph.py) calls that normalizer before dispatch. Extend [test_customer_lookup_routing.py](backend/tests/test_customer_lookup_routing.py) with the exact observed label and assert the authenticated lookup is called. Use [test_incident_routing_live.py](backend/tests/evals/test_incident_routing_live.py) to verify the live classifier-to-tool contract against synthetic data.
5. Repeat the four verification prompts in one conversation.

   - “Check my ticket status”
   - “give me my order history”
   - “my order history”
   - “is there any active ticket for my account”

The GitHub **Live Bedrock Routing Evaluation** workflow runs only when dispatched manually. Set repository variable `BEDROCK_EVAL_ROLE_ARN` to an existing evaluation role trusted for GitHub OIDC and permitted to call the Bedrock model. The workflow uses synthetic data for tool lookups.
