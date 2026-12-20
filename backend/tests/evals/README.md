# Customer support baseline

Run these commands from `backend` with the project dependencies installed.

## Offline checks

```sh
python -m tests.evals.support_baseline
python -m pytest -q tests/evals/test_support_baseline.py tests/test_model_contracts.py tests/evals/test_support_regressions.py
```

The first command lists the 24 synthetic inputs. The tests replay scripted replies to verify the scorer and error handling. A pass here says nothing about the accuracy of a live language model.

The offline matrix adds 40 arrival questions and 40 complaints or action requests in Hinglish, plus checks for repeated messages, timing claims and raw scoring. It uses scripted replies. The billable suite remains capped at 24 examples.

Suite version 2 scores the raw model intent and follow-up flag separately from the application's corrected intent and dispatch. For policy answers, compare `answer` with `displayed` to see when the application withheld a claim or added a citation. Compare results within a suite version. Replaying saved responses tests the application guards but cannot measure how the model responds to new prompts.

## One live run

In GitHub Actions, choose **Live Bedrock Routing Evaluation**, select the branch containing this suite and select **support-baseline**. Only run it after approving the cost. The workflow assumes the configured evaluation role. The original **routing** option runs the older checks separately.

For a local run with Bedrock access, use the test environment settings in [the workflow](../../../.github/workflows/llm-tests.yml), including placeholder Supabase credentials, disabled tracing and the US East (N. Virginia) region. Then run `python -m tests.evals.support_baseline --live`. The suite pins DeepSeek V3.2 for this process and leaves the application’s configured model unchanged.

One run sends at most 24 requests with a maximum of 512 output tokens each. It checks that each prompt contains at most 4,096 UTF-8 bytes of message content and stops on the first provider error. Bytes are a size guard, not billable tokens. The report estimates cost from actual usage at the [AWS standard rates](https://aws.amazon.com/bedrock/pricing/) checked on 20 December 2026, USD 0.62 per million input tokens and USD 1.85 per million output tokens. Missing usage produces a null estimate. GitHub runner charges and taxes are excluded.

## What the results mean

| Cases | What is checked |
| --- | --- |
| 16 routing | Domain, normalized intent, follow-up detection and the supervisor's dispatch decision, including missed and unnecessary handoffs |
| 4 order selection | Selection among synthetic orders, unknown IDs and requests that require clarification |
| 4 policy answers | Required facts, specified unsupported claims, citations and admitting missing information in a fixed evidence set |

The runner stops before business tools, never sends a customer message and never changes an order. Policy cases use supplied documents so they measure how the model uses evidence. They do not measure live Pinecone retrieval quality. Read flagged answers in the report because the text checks can miss paraphrases or unrelated invented facts. Use the separate WebSocket approval and retrieval tests for application behavior.

`support-baseline.json` contains results for each example, failure labels, counts by task and language, p95 latency and estimated cost. GitHub retains the report as a workflow artifact for seven days. A nonzero exit means one or more checks failed or the run was incomplete. Provider failures are excluded from the scored count. Compare the same suite version and inspect coverage before drawing conclusions. Older Nemotron reports are not DeepSeek baselines.
