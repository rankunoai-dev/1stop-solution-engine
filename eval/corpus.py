"""Fixture corpus for the evaluation harness.

Eight documents across three synthetic tools. Content is written so that
full-text-search recall is high even when query vectors are constant
(the typical CI configuration — no model download required).

Tools
-----
rankpilot     : keyword ranking and SERP tracking
devops-suite  : CI/CD pipeline and deployment management
analytics-hub : internal analytics and reporting
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass
class CorpusTool:
    """A tool entry in the fixture corpus."""

    slug: str
    name: str


@dataclass
class CorpusDoc:
    """A document in the fixture corpus."""

    tool_slug: str
    path: str
    title: str
    content: str
    doc_type: str = "guide"
    authoritative: bool = False
    restricted: bool = False
    doc_date: date | None = None


TOOLS: list[CorpusTool] = [
    CorpusTool(slug="rankpilot", name="RankPilot"),
    CorpusTool(slug="devops-suite", name="DevOps Suite"),
    CorpusTool(slug="analytics-hub", name="Analytics Hub"),
]

DOCUMENTS: list[CorpusDoc] = [
    # ── RankPilot ──────────────────────────────────────────────────────────
    CorpusDoc(
        tool_slug="rankpilot",
        path="docs/getting-started.md",
        title="Getting Started with RankPilot",
        content="""\
# Getting Started with RankPilot

RankPilot is a keyword ranking and SERP tracking tool built by RankUno.
This guide explains how to install, configure, and begin keyword ranking.

## Installation

Install the RankPilot agent to get started:

    npm install -g @rankuno/rankpilot-agent

## Configuration

Configure your API key in the environment before starting:

    export RANKPILOT_API_KEY=<your-key>

The agent reads RANKPILOT_API_KEY at startup and uses it for all requests.
Set this variable in your shell profile or CI environment.

## Basic usage

Add a keyword list and start a keyword ranking run:

    rankpilot add-keywords --file keywords.txt
    rankpilot run

Results appear in the dashboard under "Rankings".
""",
        authoritative=True,
        doc_date=date(2026, 9, 1),
    ),
    CorpusDoc(
        tool_slug="rankpilot",
        path="docs/api-reference.md",
        title="RankPilot API Reference",
        content="""\
# RankPilot API Reference

## Authentication

All RankPilot API requests require an `Authorization: Bearer <token>` header.
Generate a token from Settings → API Keys. Tokens do not expire but can be revoked.

API authentication failures return HTTP 401 with a JSON body describing the error.

## Rate limits

The API enforces rate limits per API key:

- 60 requests per minute for keyword lookups
- 10 requests per minute for full SERP snapshots

When a rate limit is exceeded, the API returns HTTP 429 with a
`Retry-After` header. Implement exponential back-off in your client.

## Endpoints

### GET /v1/keywords
Returns the current keyword set for the workspace.

### POST /v1/run
Starts a new ranking run. Returns a run ID.

### GET /v1/runs/{id}
Returns run status and results when complete.

## Error codes

| Code | Meaning |
| :-- | :-- |
| 401 | Invalid or missing API key |
| 403 | Insufficient permissions |
| 429 | Rate limit exceeded |
| 500 | Internal server error |
""",
        authoritative=True,
        doc_date=date(2026, 9, 1),
    ),
    CorpusDoc(
        tool_slug="rankpilot",
        path="docs/troubleshooting.md",
        title="RankPilot Troubleshooting",
        content="""\
# RankPilot Troubleshooting

## Connection errors

If the agent fails to connect, verify these steps to troubleshoot connection errors:

1. `RANKPILOT_API_KEY` is set and valid.
2. The agent machine has outbound HTTPS access to `api.rankpilot.rankuno.com`.
3. There is no proxy stripping the Authorization header.

To debug connection errors, run with `--debug`:

    rankpilot run --debug

This prints the full HTTP request and response to stderr.

## Rate limit errors

HTTP 429 responses mean your API key has exceeded its rate limit.
Handling rate limit errors: check the `Retry-After` header for the reset time.
If you consistently hit the 10 req/min SERP limit, upgrade your plan
or use the `--interval` flag to slow requests:

    rankpilot run --interval 10s

## Debugging

Enable verbose logging by setting `LOG_LEVEL=DEBUG`. Logs include timing,
HTTP status codes, and retry attempts. Send the log output to
`support@rankuno.com` when requesting help.
""",
        doc_date=date(2026, 8, 15),
    ),
    # ── DevOps Suite ───────────────────────────────────────────────────────
    CorpusDoc(
        tool_slug="devops-suite",
        path="docs/setup.md",
        title="DevOps Suite Setup",
        content="""\
# DevOps Suite Setup and Configuration

## System requirements

- Ubuntu 22.04 or Debian 12 (amd64)
- Docker Engine 24+
- 4 GB RAM minimum

## Installation

    curl -sSfL https://install.devops.rankuno.com | bash

This script installs the `devops` CLI and registers the systemd service.

## Environment variables configuration

DevOps Suite reads configuration from environment variables at startup.
Configure each variable in `/etc/devops/env` or export before running:

| Variable | Required | Description |
| :-- | :-- | :-- |
| `DEVOPS_SECRET_KEY` | Yes | Signing key for deployment tokens |
| `DEVOPS_DB_URL` | Yes | PostgreSQL connection string |
| `DEVOPS_REGISTRY_URL` | No | Docker registry URL (default: hub.docker.com) |
| `DEVOPS_LOG_LEVEL` | No | Log verbosity (default: `info`) |

These environment variables control all aspects of the DevOps Suite service.
""",
        doc_date=date(2026, 8, 1),
    ),
    CorpusDoc(
        tool_slug="devops-suite",
        path="docs/ci-configuration.md",
        title="CI Configuration",
        content="""\
# CI Configuration with DevOps Suite

## Overview

DevOps Suite integrates with your CI system to enforce quality gates,
run pipeline stages, and trigger deployments. Setup takes under 10 minutes.

## GitHub Actions integration

Add the DevOps Suite action to your workflow:

```yaml
- uses: rankuno/devops-suite-action@v2
  with:
    secret-key: ${{ secrets.DEVOPS_SECRET_KEY }}
    pipeline: ./devops/pipeline.yaml
```

This GitHub Actions integration triggers the CI pipeline on every push.

## Pipeline configuration

A `pipeline.yaml` file defines the continuous integration stages:

```yaml
stages:
  - name: test
    run: pytest --cov=src -m "not integration"
  - name: lint
    run: ruff check .
  - name: type-check
    run: mypy src
  - name: build
    run: docker build -t myapp:$CI_COMMIT_SHA .
```

Set up each CI pipeline stage to run independently.

## Concurrency settings

Pipelines from the same branch cancel previous CI runs automatically.
To disable this, set `concurrency: null` at the top level.
""",
        authoritative=True,
        doc_date=date(2026, 9, 15),
    ),
    CorpusDoc(
        tool_slug="devops-suite",
        path="docs/deployment.md",
        title="Deployment Guide",
        content="""\
# Deployment Guide

## Standard deployment procedure

1. Ensure all CI pipeline stages pass.
2. Tag the release: `git tag -a v1.2.3 -m "Release v1.2.3"`.
3. Push the tag: `git push origin v1.2.3`.
4. DevOps Suite detects the tag and starts the production deployment.

## Rollback procedure

If a deployment fails or causes regressions, follow this rollback procedure:

1. Identify the last known-good release tag.
2. Run: `devops rollback --to v1.2.2 --env production`
3. DevOps Suite deploys the rollback image and updates the load balancer.

For zero-downtime rollback of a failed deployment, two replicas must be running:

    devops scale --replicas 2 --env production

## Production checklist

Before every production deployment verify:

- [ ] Integration tests pass against the staging database.
- [ ] DEVOPS_SECRET_KEY is rotated if any developer left the team.
- [ ] The new image starts up cleanly locally.
""",
        authoritative=True,
        doc_date=date(2026, 9, 20),
    ),
    # ── Analytics Hub ──────────────────────────────────────────────────────
    CorpusDoc(
        tool_slug="analytics-hub",
        path="docs/overview.md",
        title="Analytics Hub Overview",
        content="""\
# Analytics Hub Overview

Analytics Hub is RankUno's internal analytics and reporting platform.
It aggregates data from all in-house tools and presents it in a
unified dashboard.

## Features and overview

- **Dashboard configuration**: customisable widgets, date range pickers, comparison periods.
- **Cross-tool data**: combine RankPilot keyword data with DevOps Suite deployment metrics.
- **Real-time updates**: metrics refresh every 60 seconds via WebSocket push.
- **Role-based access**: admin users see all workspaces; staff see only their own.

## Dashboard configuration

Create a new dashboard from Settings → Dashboards → New.
Add widgets from the widget library. Each widget can be scoped to
a specific tool or show aggregate data.

Saved dashboards are accessible at a stable URL and can be shared
with stakeholders. The Analytics Hub overview page lists all dashboards.
""",
        doc_date=date(2026, 7, 1),
    ),
    CorpusDoc(
        tool_slug="analytics-hub",
        path="docs/reports.md",
        title="Reports and Exports",
        content="""\
# Reports and Exports

## Report generation

Analytics Hub generates reports from any saved dashboard:

1. Open the dashboard.
2. Click **Export → PDF** or **Export → CSV**.
3. The export is queued and delivered to your email when ready.

## Scheduled weekly reports

Configure a weekly report to be delivered automatically:

1. Go to Settings → Scheduled Reports → New.
2. Select the dashboard, report format (PDF or CSV), and recipients.
3. Set the schedule: day of week and time (UTC).

Weekly reports run on Sunday at 02:00 UTC by default.
Use scheduled exports to generate weekly summaries automatically.

## Exports

For one-off data exports, use the **Export** button on any chart or table.
Large exports (> 100 000 rows) are batched and delivered by email.

## Retention

Raw metric data is retained for 90 days.
""",
        doc_date=date(2026, 8, 30),
    ),
]
