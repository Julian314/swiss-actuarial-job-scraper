# `actjobs` developer documentation

This is developer documentation for the Swiss actuarial job scraper. For installation, the quick
start and scheduling, see the [project README](../README.md).

## Suggested reading order

| # | Guide | Read it to learn | Time |
|---|---|---|---|
| 1 | [Architecture](architecture.md) | Layers, dependency rules, core types, and *why* the design looks the way it does (D1–D10) | 10 min |
| 2 | [Data flow](data-flow.md) | Exactly what happens during one run: per source, per posting, and when jobs close | 15 min |
| 3 | [Module reference](module-reference.md) | What every module and its main symbols do, plus their gotchas | look up as needed |
| 4 | [Data model](data-model.md) | Tables, columns, lifecycle, views, migrations | 10 min |
| 5 | [Classification](classification.md) | The scoring algorithm, `keywords.yaml`, tuning, the optional local LLM | 10 min |
| 6 | [Location resolution](location.md) | How "Swiss?" and the canton are determined | 5 min |
| — | [Scraped companies](companies.md) | Every job board search and every company, and how each one is scraped | look up as needed |
| 7 | [Sources](sources.md) | The adapter contract, each adapter, the polite HTTP client, adding an employer or platform | 15 min |
| 8 | [Configuration](configuration.md) | Every setting with its default and effect | look up as needed |
| 9 | [Operations](operations.md) | CLI map, exit codes, monitoring, a troubleshooting runbook | look up as needed |
| 10 | [Development](development.md) | Setup, tests and fixtures, conventions, change recipes | 10 min |
| — | [Glossary](glossary.md) | Code terms (listing vs. job, healthy run, …) and domain terms (SST, BVG, Pensum, …) | |

## "I want to…"

| Goal | Go to |
|---|---|
| Understand the system in one picture | [architecture.md §2](architecture.md#2-layers) |
| Trace why a job was (not) stored | [data-flow.md §4](data-flow.md#4-per-posting-runner_process) |
| Understand why a job is (not) relevant | [classification.md §2](classification.md#2-the-scoring-algorithm), then `actjobs show <id>` |
| Tune relevance rules | [classification.md §5](classification.md#tuning-workflow) |
| See which companies are scraped, and how | [companies.md](companies.md) |
| Add an employer's career site | [sources.md §5](sources.md#5-recipe-adding-an-employer) |
| Fix a source that broke | [operations.md §4](operations.md#4-troubleshooting-runbook) |
| Understand why a job was closed, or wasn't | [data-flow.md §5](data-flow.md#5-closing-vanished-jobs-runner_lifecycle) |
| Write a trend query | [data-model.md](data-model.md) and the [README](../README.md#data-model-sqlite) |
| Change the DB schema | [data-model.md §6](data-model.md#6-migrations) |
| Build the Discord bot | `JobService` in [module-reference.md](module-reference.md#actjobsservice), and the [README](../README.md#discord-integration-later) |
| Change a setting | [configuration.md](configuration.md) |
| Run or write tests | [development.md §4](development.md#4-tests) |

## Codebase at a glance

```text
            ┌──────────── cli.py ────────────┐   (future) Discord bot
            └───────────────┬────────────────┘          │
                            ▼                           ▼
                 service.JobService  ◄──────────────────┘   public API, lock, wiring
                            │
                            ▼
                 pipeline.runner.Runner                     one run: sources → posting → lifecycle
          ┌─────────┬───────┼──────────┬─────────────┐
          ▼         ▼       ▼          ▼             ▼
      sources/  location  dedupe   classify (+llm)  db.repository ──► SQLite
          │
          ▼
        http.HttpClient (robots.txt · per-host/domain delay · retries)
```

## Conventions used in these docs

- Code is referenced by **symbol**, e.g. `pipeline/runner.py` `Runner._process`, not by line
  number, so references stay valid as the code changes. Use your editor's "go to symbol".
- "Default" means the code default in `config.py`. The shipped `config/settings.toml` may override it.
- Diagrams are Mermaid, which renders on GitHub and in most Markdown editors.
