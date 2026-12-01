# StockSense system design

Every component below exists to solve a stated problem. Each decision records what was rejected, what it costs and when to revisit it.

## 1. Problem and scope

People want to ask plain-language questions about Indian stocks and trust the figures in the reply.

| In scope | Out of scope |
|---|---|
| Figures and descriptions for 50 NSE companies: look up, compare, screen, summarise by sector | Advice, forecasts, trading |
| A ranking of 208 stocks by past intraday behaviour | News, filings, quarterly results, price-return analysis |
| Daily price charts | User accounts and personal data |

## 2. Constraints that shape the design

| Constraint | Consequence |
|---|---|
| The data is small and mostly numeric: 50 rows, 11 figures each | Filtering and sorting must be exact, done in code |
| Language models are unreliable at sorting and arithmetic | The model never selects or calculates figures |
| The Groq free tier observed in testing allows 8,000 tokens a minute and 1,000 requests a day | Prompts stay small, answers are cached, tables survive a rate limit |
| Yahoo Finance and Screener.in are unofficial, slow at times and sometimes wrong | Users never wait on them; data is stored, dated and cross-checked |
| No traffic figures exist for this product | One process, with a clear path to more |

## 3. Architecture

```
Browser (static HTML, CSS, JavaScript)
   │  JSON for screener, rankings, company pages      SSE for questions
   ▼
FastAPI (one process)
   ├─ read APIs ───────────────────────────────┐
   ├─ chat: plan ─► execute ─► write ─► check  │
   │         │         │          │            ▼
   │       Groq     query.py     Groq     SQLite or PostgreSQL
   │                                            ▲
   └─ worker thread: refresh (hourly), rank (after close)
                         │
               Yahoo Finance, Screener.in
```

`mcp_server.py` is an optional stdio process that reads the same database through the same query code.

| Module | Responsibility |
|---|---|
| `main.py` | HTTP routes, validation, rate limits |
| `chat.py` | One question from start to finish |
| `llm.py` | Prompts, strict schema, provider errors |
| `query.py` | The plan and its exact execution |
| `verify.py` | Figures in the text against the data |
| `store.py`, `rankings.py`, `database.py` | Persistence |
| `providers.py`, `market.py` | External data |
| `ranker.py` | Intraday scoring |
| `jobs.py` | Background work and scheduling |
| `config.py`, `security.py`, `cache.py`, `metrics.py` | Settings, admin key and headers, cache, figure definitions |

## 4. A question, step by step

| Step | What happens | Why it is needed | If it fails |
|---|---|---|---|
| 1 | Validate: question up to 500 characters, up to 6 earlier turns | Bounds cost | 422 |
| 2 | Rate limit per client address | Protects a small shared model quota | 429 with `Retry-After` |
| 3 | Cache lookup on question, context and data version | Repeats cost nothing; new data invalidates | Continue |
| 4 | **Plan:** the model fills a strict schema (intent, companies, figures, filters, order) | Natural language to a precise query is the one thing rules did badly | Repair a near-miss, retry once with the reason, then a clear error |
| 5 | **Execute:** code selects, filters, sorts and formats | Exact and testable | A plain explanation, with no model call |
| 6 | Send the table | The user gets correct data before any prose | |
| 7 | **Write:** the model words the table | Readability | The table stays; the user is told the text failed |
| 8 | **Check:** each number in the text must exist in the data | Catches invented, converted or recalculated figures | Mismatches are named on screen |
| 9 | Cache complete answers; log the outcome | Cost and diagnosis | Logged server side |

Follow-ups send only earlier **questions** and the **symbols** shown. Answers are never sent back, so a client cannot forge what the assistant "said".

## 5. Decisions

| Decision | Problem solved | Rejected | Cost | Revisit when |
|---|---|---|---|---|
| Structured query plan | "Highest ROE" needs sorting all rows | Vector search over text chunks | Two model calls per new question | Unstructured sources such as filings are added; then retrieval is justified |
| Model names units, code converts | "5 lakh crore" was once applied as 5 crore | Asking the model to convert | One more field per filter | |
| Strict schema with real symbols as choices | The model cannot name a company that does not exist | Parsing free text | Larger prompt | The company list grows into the hundreds |
| Keyword match for business descriptions; companies matching several synonyms first | "Who makes two-wheelers?" over 50 short texts | Embeddings, which add a large model for 50 documents | Depends on the model's synonyms; lenders and suppliers can appear lower down | Many or long documents |
| Code guards on the plan | In testing the model sent a product search to a sector summary and refused an advice question outright | Relying on prompt wording | Each guard covers a known case only | A labelled question set can measure plan quality |
| Number check | Users cannot tell whether a figure was invented | A phrase-counting "confidence score" | Does not prove a figure belongs to the right company | A labelled evaluation set exists |
| Store data, refresh in the background | Screens need all companies at once; providers are slow and fail | Fetching during requests | Figures can be up to an hour old | Real-time prices are required, which needs a licensed feed |
| Check Screener pages against Yahoo's P/E | Some consolidated pages are outdated | Trusting one page | Occasional second request | A licensed data source |
| Saved snapshot as a labelled seed | A new install works at once | Empty screens | Old until the first refresh | Never needed with a persistent database |
| Rank only finished sessions; publish only with 80% coverage | A morning run scored minutes as a day; thin runs mislead | Publishing whatever downloads | Older ranking stays during outages | Exchange holiday calendar added |
| One process with a worker thread | Two periodic jobs for one instance | Celery, beat and Redis | A single instance | More than one instance |
| Database-enforced job uniqueness | A command and the server could run the same job | A lock in application memory | A crashed job blocks until its timeout | |
| In-memory cache and rate limit | Correct for one process, nothing to operate | Redis | Reset on restart | More than one instance |
| SQLite by default, PostgreSQL supported | Works with no services; scales to a server database | Requiring PostgreSQL | Both must be tested (CI does) | |
| Admin API key | Only an operator needs protected actions | Accounts and tokens that unlocked nothing for users | One shared secret | Users get personal features |
| Server-sent events | One-way streaming over HTTP | WebSockets | Proxies must not buffer | Two-way messaging |
| Plain JavaScript, own chart | Four screens; strict content policy | A framework and a chart library from a CDN | More hand-written interface code | The interface grows substantially |
| No orchestration framework | The flow is a straight line | LangGraph | None for this flow | Branching or looping agent behaviour |

## 6. Behaviour when things fail

| Failure | Behaviour |
|---|---|
| No model key | Ask page disabled with an explanation; everything else works |
| Model rate limited | Message with a countdown; if it happens while writing, the table stays |
| Model down or answer cut off | Table kept or clear error; nothing partial is cached |
| Yahoo down | Previous figures stay, dated; the refresh is marked failed and retried after 15 minutes |
| Screener down | Previous ratios stay with their own older date |
| Many downloads fail during ranking | The run stops early, publishes nothing and retries after 30 minutes |
| Server stops during a job | The job is released; after a hard crash it expires on timeout |
| Database down | `/health/ready` returns 503 |

## 7. Security

- Inputs are validated and bounded; database access goes through the ORM.
- The interface inserts all dynamic content as text. The content security policy allows only this origin.
- Admin routes need `X-Admin-Key`, compared in constant time, and are rate limited. Without a configured key they are disabled.
- The model has no tools and no private data. Its output is shown as text and its plan is validated.
- Questions are logged for diagnosis and deleted after `CHAT_LOG_RETENTION_DAYS`.
- TLS is expected from the hosting platform or a reverse proxy.

## 8. Capacity and scaling

A new question uses two model calls, an estimated 2,000 to 3,500 tokens together. On an 8,000 token a minute allowance that is only two to four new questions a minute **for all users combined**. Public use needs a higher provider tier; this is the first limit that will be reached. Cached repeats, the screener, rankings and company pages use no model quota.

Before running a second instance:
1. Move rate limits and the answer cache to Redis.
2. Run the scheduler in one dedicated process and disable it elsewhere (`SCHEDULER_ENABLED=false`).
3. Use PostgreSQL.

## 9. Known limitations

- Only 50 companies, from unofficial sources. Check each source's terms before commercial use.
- The ranking has not been backtested. It is not evidence of future behaviour.
- Exchange holidays are not modelled, so a ranking may be flagged "may be out of date" after one.
- The model can misread a question, and the same question can be planned differently after a prompt or model change. The table title and company list show what was actually looked up.
- Answer quality has been spot-checked with about fifteen live questions, not measured on a large labelled set.
- A product search can include companies that only finance or supply the product.
- The number check cannot catch a correct figure attached to the wrong company.
- Questions needing several different lookups at once are answered as one.
