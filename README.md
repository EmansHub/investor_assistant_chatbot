# AI-Powered Investor Assistant Chatbot (RAG extension)

A bilingual (English / Arabic) conversational assistant that answers questions about an investor's profile, portfolio and the funds available on a platform. It reads from a PostgreSQL database and gives brief, factual commentary without making investment recommendations.

Built with **LangGraph**, **OpenAI**, **PostgreSQL**, **Chainlit** and **FastAPI**.

This branch adds an **experimental knowledge base (RAG)** for general investment questions. The final version of the project is on the `main` branch, and this branch is not meant to be merged into it.

## Features

- **Text-to-SQL agent.** The assistant lists the tables, inspects their schema, drafts a query, has it double-checked, and runs it.
- **Per-investor access.** PostgreSQL Row-Level Security limits every query to the current investor's rows.
- **Paged results.** Long lists come back 10 rows at a time, and the user can ask for more.
- **English and Arabic.** The language is detected on every message. Arabic replies use the Gulf dialect, and funds are shown by their stored Arabic or English name.
- **Knowledge base (RAG).** General investment questions, such as "what is a mutual fund?", are answered only from a small bilingual document (general information from the Saudi Exchange website). Every answer can be traced to a source, and anything the document does not cover gets "I don't have information on that."
- **Arabic text clean-up.** Arabic text is normalized before it is embedded, and so is the user's question.
- **Compliance reviewer.** Every draft answer is checked before it is shown: no buy/sell advice or predictions, no backend details, nothing outside investments, and no general facts that are missing from the knowledge base. Failed drafts are rewritten, up to 2 times per turn.
- **Follow-up suggestions.** Each answer ends with a few suggested next questions: at most one general question taken from the knowledge base, and the rest about the user's data.
- **Rolling summary.** The last 5 user turns are kept in full, and older turns are summarized.
- **Two front ends.** A Chainlit chat UI and a FastAPI endpoint.

## How it works

```
detect_language -> assistant <-> tools            (database questions)
                   assistant <-> knowledge_base   (general investment questions)
assistant -> translate -> validator
                            |-- fail: back to assistant
                            '-- pass: suggest -> summarize (after 5 turns) -> END
```

| Node | What it does |
|---|---|
| `detect_language` | Sets the reply language (English, Arabic or mixed) from the user's message. |
| `assistant` | The model that decides which tool to call and writes the answer. |
| `tools` | Runs the database tools: list tables, schema, query checker, paged query, next page. |
| `knowledge_base` | Searches the knowledge base in the question's language and writes the answer using only the retrieved passages. |
| `translate` | If the reply is not in the user's language, translates it and looks up stored names. |
| `validator` | The compliance reviewer. It passes the draft or sends it back with feedback. |
| `suggest` | Adds follow-up questions to the answer. |
| `summarize` | Summarizes older turns once the conversation grows. |

## Project structure

```
graph.py             prompts, tools, nodes, routing and the LangGraph graph
text_normalize.py    Arabic text clean-up used before embedding
ingest_kb.py         loads a knowledge-base document into the database
chainlit_app.py      Chainlit chat UI
main.py              FastAPI endpoint
information/         the knowledge-base documents (English and Arabic)
test_search.py       type a question, see the closest chunks and their distances
test_kb_answers.py   run 30 Arabic questions through the answer step and count answers and refusals
test_rerank.py       experiment: an Arabic reranker on the search results
test_embeddings.py   experiment: compares embedding models on the Arabic chunks
```

## Requirements

- Python 3.13 (the version it was developed with)
- PostgreSQL with the **pgvector** extension, and the tables described below
- An OpenAI API key

## Setup

**1. Install**

```bash
python -m venv .venv
source .venv/bin/activate
pip install langgraph langchain langchain-openai langchain-core psycopg2-binary python-dotenv pydantic chainlit fastapi uvicorn python-docx langchain-text-splitters
```

Only for the experiment scripts: `pip install sentence-transformers` (it brings PyTorch, and the models are large downloads).

**2. Configure.** Create a `.env` file in the project folder (it is listed in `.gitignore`, so it is never committed):

```
OPENAI_API_KEY=your-openai-key
DB_NAME=your_database
DB_USER=chatbot
DB_PASSWORD=your_password
DB_HOST=localhost
DB_PORT=5432
```

The model name is set in `graph.py`.

**3. Database.** The app expects four tables in the `public` schema:

| Table | Keys | Main columns |
|---|---|---|
| `investors` | `investor_id` (primary key) | risk profile, investment objective, investment horizon, total assets |
| `funds` | `fund_id` (primary key) | fund name, category, risk level, minimum investment, historical return, volatility |
| `investor_portfolios` | `portfolio_id` (primary key); `investor_id` references `investors`; `fund_id` references `funds` | units, allocation percentage, current value |
| `transactions` | `transaction_id` (primary key); `investor_id` references `investors`; `fund_id` references `funds` | transaction type, amount, transaction date |

Fund and category names are stored in both English and Arabic.

**Row-Level Security.** It is enabled on `investors`, `investor_portfolios` and `transactions`. The `funds` table is platform-wide and has no row-level security. Each protected table has a `SELECT` policy for the `chatbot` role that compares `investor_id` with the session setting `app.current_investorID`, which the app sets on every connection. For example:

```sql
ALTER TABLE investors ENABLE ROW LEVEL SECURITY;

CREATE POLICY view_profile_info ON investors
  FOR SELECT TO chatbot
  USING (investor_id = (current_setting('app.current_investorID', true))::integer);
```

The same pattern is used for `investor_portfolios` (policy `view_portfolio_info`) and `transactions` (policy `view_transactions_info`).

The app must connect as the `chatbot` role. Give that role `SELECT` on the four tables and nothing else. The policies are not forced, so table owners and superusers bypass them. Do not use an owner account for the chatbot.

**4. Knowledge base.** Create the table that holds the document chunks:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA knowledge_base;

CREATE TABLE knowledge_base.chunks (
  id SERIAL PRIMARY KEY,
  heading TEXT,
  content TEXT NOT NULL,
  embedding vector(1536),
  source TEXT,
  language TEXT DEFAULT 'en'
);

GRANT USAGE ON SCHEMA knowledge_base TO chatbot;
GRANT SELECT ON knowledge_base.chunks TO chatbot;
```

- The table is in its own schema, not `public`, on purpose. The assistant's table-listing tool only lists `public`, so the model cannot query the chunks directly.
- `1536` is the vector size of `text-embedding-3-small`. Change it if you use another embedding model.
- The loading script uses the credentials in `.env`. Whichever role it uses must also be able to write:

```sql
GRANT INSERT, DELETE ON knowledge_base.chunks TO <loader_role>;
GRANT USAGE, SELECT ON SEQUENCE knowledge_base.chunks_id_seq TO <loader_role>;
```

Then load the documents:

```bash
python ingest_kb.py --dry-run               # English: show the chunks only
python ingest_kb.py                         # English: embed and store (safe to re-run)
python ingest_kb.py --lang ar --dry-run     # Arabic: show the chunks only
python ingest_kb.py --lang ar               # Arabic: embed and store
```

- Each language replaces only its own rows. Run it again after editing a document.
- Chunks have a fixed size with an overlap: 700 characters with an overlap of 140 for English, and 500 with an overlap of 100 for Arabic. The sizes are in the `LANGUAGES` dictionary in `ingest_kb.py`. Keep the size a bit larger than the longest paragraph, which the dry run prints.
- Documents use Word heading styles with plain paragraphs. Lines that start with `Source:` or `المصدر:` are skipped.
- The documents were copied from the Saudi Exchange website for learning purposes. Check the site's terms of use before redistributing them.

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
- Comment on my portfolio
- What is a mutual fund?
- What are the risks of investing?
- ما هي الصناديق التي أملكها؟
- ما هي الصكوك والسندات؟

## Safety rules

- Read-only: only `SELECT` queries are allowed.
- No investment recommendations, predictions or projections.
- Internal IDs, the schema and backend details are never shown to the user.
- Each investor can only see their own data (enforced by Row-Level Security).
- General investment answers come only from the knowledge base. Anything it does not cover is refused.
- Questions outside investments, portfolios and funds are politely refused.

## Experiments and results

The Arabic tests used 30 hand-labeled questions: 20 that the document answers and 10 that it does not.

| Experiment | Result |
|---|---|
| Chunk size (Arabic) | 700, 600 and 500 characters were compared. 500 with an overlap of 100 kept every paragraph whole and worked best. |
| Embedding model | `text-embedding-3-large` gave the same result as `-small`. GATE-AraBERT-v1 (Arabic, free) was worse: the answer chunk reached the top 3 for 18 of 20 questions, against 20 of 20 for OpenAI. |
| Reranker (ARM-V1) | No score gap between answerable and unanswerable questions: 8 mistakes out of 30 at the best cutoff. Not used. |
| Distance cutoff alone (Arabic) | Answerable and unanswerable questions overlap, so no single cutoff separates them. |
| Answer step as the gate (Arabic) | With the top 3 chunks and a cutoff of 0.8, all 20 answerable questions were answered and 8 of 10 unanswerable ones were refused (28 of 30). The 2 misses were borderline cases. This is what the branch uses. |
| English | Answerable questions scored up to about 0.58 and unanswerable ones from about 0.62, so a cutoff of 0.60 works. |

## Known limitations

- **Demo investor.** There is no login. `current_investorID` is picked at random (1 to 20) when the server starts, and every session shares it. A real deployment needs authentication and a per-session investor.
- **In-memory conversations.** Memory is lost on restart. The Chainlit app and the API run as separate processes with separate memory.
- **Shared paging state.** The "show more" position is global, so two people using it at the same time would interfere with each other.
- **Inconsistent output format.** The same kind of data can appear as a table or as a bullet list.
- **Language is not guaranteed.** The reply language is correct in almost all tests, but one answer once came back in the wrong language.
- **Accuracy is checked manually.** The knowledge-base settings were tuned on about 30 hand-written questions per language. There is no larger evaluation set.
- **Hand-written schema list for suggestions.** The suggestion step uses a fixed list of tables and columns (ID columns left out on purpose), so it must be updated if the schema changes.
- **Small knowledge base.** About 800 words in English and 660 in Arabic. Questions outside it are refused, including terms that appear in the assistant's own answers, such as volatility or risk level.
- **Borderline answers can slip through.** A near-synonym or a "how do I" question can get an answer that only restates the closest text. The reviewer reduces this but cannot remove it.
- **Suggestions are imperfect.** The model sometimes offers a general question that the assistant then refuses, and some suggestions are trivial.
- **Arabic is weaker than English.** Arabic embeddings are less precise, and fixed-size chunks sometimes mix neighbouring topics.
- **The search language comes from the question text** that the assistant writes. If it writes the question in the wrong language, it searches the wrong set of chunks. The translation step usually fixes the reply.
- **Knowledge-base answers in Arabic are in formal Arabic,** as in the source document, not in Gulf dialect.

## Related branch

The `main` branch is the final version of the project, without the knowledge base. This branch is an extension and is kept for reference.
