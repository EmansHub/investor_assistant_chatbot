# AI-Powered Investor Assistant Chatbot

A bilingual (English / Arabic) conversational assistant that answers questions about an investor's profile, portfolio and the funds available on a platform. It reads from a PostgreSQL database and gives brief, factual commentary without making investment recommendations.

Built with **LangGraph**, **OpenAI**, **PostgreSQL**, **Chainlit** and **FastAPI**. 

## Features

- **Text-to-SQL agent.** The assistant lists the tables, inspects their schema, drafts a query, has it double-checked, and runs it.
- **Per-investor access.** PostgreSQL Row-Level Security limits every query to the current investor's rows.
- **Paged results.** Long lists come back 10 rows at a time, and the user can ask for more.
- **English and Arabic.** The language is detected on every message. Arabic replies use the Gulf dialect, and funds are shown by their stored Arabic or English name.
- **Compliance reviewer.** Every draft answer is checked before it is shown: no buy/sell advice or predictions, no backend details, and nothing outside investments. Failed drafts are rewritten.
- **Follow-up suggestions.** Each answer ends with a few suggested next questions.
- **Rolling summary.** The last 5 user turns are kept in full, and older turns are summarized.
- **Two front ends.** A Chainlit chat UI and a FastAPI endpoint.

## How it works

```
detect_language -> assistant <-> tools -> translate -> validator
                                                         |-- fail: back to assistant
                                                         '-- pass: suggest -> summarize (after 5 turns) -> END
```

| Node | What it does |
|---|---|
| `detect_language` | Sets the reply language (English, Arabic or mixed) from the user's message. |
| `assistant` | The model that decides which database tools to call and writes the answer. |
| `tools` | Runs the database tools: list tables, schema, query checker, paged query, next page. |
| `translate` | If the reply is not in the user's language, translates it and looks up stored names. |
| `validator` | The compliance reviewer. It passes the draft or sends it back with feedback. |
| `suggest` | Adds follow-up questions to the answer. |
| `summarize` | Summarizes older turns once the conversation grows. |

## Project structure

```
config.py         environment, current investor, database connection, language model
prompts.py        system prompt, reviewer prompt, suggestion prompt, translation prompt
db_tools.py       the database tools and result paging
graph.py          state, nodes, routing and the LangGraph graph
chainlit_app.py   Chainlit chat UI
main.py           FastAPI endpoint
```

## Requirements

- Python 3.13 (the version it was developed with)
- PostgreSQL, with the tables described below
- An OpenAI API key

## Setup

**1. Install**

```bash
python -m venv .venv
source .venv/bin/activate
pip install langgraph langchain langchain-openai langchain-core psycopg2-binary python-dotenv pydantic chainlit fastapi uvicorn
```

**2. Configure.** Create a `.env` file in the project folder (it is listed in `.gitignore`, so it is never committed):

```
OPENAI_API_KEY=your-openai-key
DB_NAME=your_database
DB_USER=chatbot
DB_PASSWORD=your_password
DB_HOST=localhost
DB_PORT=5432
```

The model name is set in `config.py`.

**3. Database.** The app expects four tables in the `public` schema:

| Table | Keys | Main columns |
|---|---|---|
| `investors` | `investor_id` (primary key) | risk profile, investment objective, investment horizon, total assets |
| `funds` | `fund_id` (primary key) | fund name, category, risk level, minimum investment, historical return, volatility |
| `investor_portfolios` | `portfolio_id` (primary key); `investor_id` references `investors`; `fund_id` references `funds` | units, allocation percentage, current value |
| `transactions` | `transaction_id` (primary key); `investor_id` references `investors`; `fund_id` references `funds` | transaction type, amount, transaction date |

Fund and category names are stored in both English and Arabic.

**Row-Level Security.** It is enabled on `investors`, `investor_portfolios` and `transactions`. The `funds` table is platform-wide and has no row-level security. Each protected table has a `SELECT` policy for the `chatbot` role that compares `investor_id` with the session setting `app.current_investorID`, which `config.py` sets on every connection. For example:

```sql
ALTER TABLE investors ENABLE ROW LEVEL SECURITY;

CREATE POLICY view_profile_info ON investors
  FOR SELECT TO chatbot
  USING (investor_id = (current_setting('app.current_investorID', true))::integer);
```

The same pattern is used for `investor_portfolios` (policy `view_portfolio_info`) and `transactions` (policy `view_transactions_info`).

The app must connect as the `chatbot` role. Give that role `SELECT` on the four tables and nothing else. The policies are not forced, so table owners and superusers bypass them. Do not use an owner account for the chatbot.

## Run

**Chat UI**

```bash
chainlit run chainlit_app.py -w
```

Open http://localhost:8000.

**API** (use another port if the chat UI is running)

```bash
uvicorn main:app --reload --port 8001
```

```bash
curl -X POST http://localhost:8001/chatbot \
  -H "Content-Type: application/json" \
  -d '{"message": "Which funds do I hold?", "thread_id": "demo"}'
```

The response is `{"response": "..."}`. Messages with the same `thread_id` share one conversation.

## Example questions

- Which funds do I hold?
- What is my risk profile?
- Show me the Sukuk funds
- Which funds match my risk profile?
- Comment on my portfolio
- وش الصناديق الي عندي؟
- ايش آخر معاملة لي؟
- وش معنى مستوى مخاطرتي؟ 
## Safety rules

- Read-only: only `SELECT` queries are allowed.
- No investment recommendations, predictions or projections.
- Internal IDs, the schema and backend details are never shown to the user.
- Each investor can only see their own data (enforced by Row-Level Security).
- Questions outside investments, portfolios and funds are politely refused.

## Known limitations

- **Demo investor.** There is no login. `current_investorID` is picked at random (1 to 20) when the server starts, and every session shares it. A real deployment needs authentication and a per-session investor.
- **In-memory conversations.** Memory is lost on restart. The Chainlit app and the API run as separate processes with separate memory.
- **Shared paging state.** The "show more" position is global, so two people using it at the same time would interfere with each other.
- **No retry limit in the reviewer.** If the reviewer keeps rejecting a draft, the graph can end with a recursion error instead of a reply.
- **Inconsistent output format.** The same kind of data can appear as a table or as a bullet list.
- **Language is not guaranteed.** The reply language is correct in almost all tests, but one answer once came back in the wrong language.
- **Accuracy is checked manually.** There is no automated evaluation set yet.
- **Hand-written schema list for suggestions.** The suggestion step uses a fixed list of tables and columns (ID columns left out on purpose), so it must be updated if the schema changes.

## Related branch

The `rag-extension` branch adds an experimental English and Arabic knowledge base (RAG with pgvector) for general investment questions. It is not part of this version. Its README lists the extra requirements.
