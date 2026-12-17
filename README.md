# LangChain Sidekick

Sidekick is an agentic chat application built with LangChain, LangGraph,
FastAPI, Streamlit, PostgreSQL, and SQLAlchemy. It provides account
authentication and persistent, user-owned conversations.

## Architecture

- **Streamlit UI:** login/signup screens, conversation list, chat, plans, reset,
  and human-approval controls.
- **FastAPI backend:** authentication, authorization, session management,
  and agent operations.
- **SQLAlchemy:** stores users and conversation metadata in PostgreSQL.
- **LangGraph PostgreSQL checkpointer:** stores agent execution state and
  supports resuming interrupted conversations.
- **Sidekick agent:** runs the Bedrock worker and evaluator, tool calls,
  middleware, and MCP browser/filesystem tools.

```text
Streamlit
  -> Bearer JWT
FastAPI
  -> SQLAlchemy -> PostgreSQL (users, session records)
  -> LangGraph -> PostgreSQL (agent checkpoints)
  -> Sidekick -> Bedrock, MCP, web tools
```

## Requirements

- Python 3.12 or later
- `uv`
- PostgreSQL
- Node.js/npm/npx for Playwright and filesystem MCP servers
- AWS credentials/configuration with access to the configured Bedrock models

Install dependencies:

```bash
uv sync
```

## Environment variables

Create or update `src/langchain_project/.env`:

```dotenv
POSTGRES_URI=postgresql://user:password@localhost:5432/Langchain
SIDEKICK_JWT_SECRET=a-long-random-secret

AWS_DEFAULT_REGION=us-east-1
BEDROCK_MODEL_ID_WORKER=anthropic.claude-v2
BEDROCK_MODEL_ID_EVALUATOR=anthropic.claude-v2

EMAIL_SMTP_SERVER=smtp.gmail.com
EMAIL_ADDRESS=your-email@example.com
EMAIL_APP_PASSWORD=your-email-app-password

SERPER_API_KEY=optional-serper-key
```

Optional UI/backend variables:

```dotenv
SIDEKICK_API_URL=http://127.0.0.1:8000
SIDEKICK_API_PORT=8000
SIDEKICK_API_RELOAD=false
```

## Langfuse tracing

Configure the Langfuse SDK for traces and LLM/generation telemetry:

```dotenv
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_BASE_URL=https://cloud.langfuse.com
LANGFUSE_ENVIRONMENT=development
LANGFUSE_RELEASE=1.0.0
LANGFUSE_TRACING_ENABLED=true
```

Tracing is disabled when the public or secret key is missing. For local
Langfuse deployments, set `LANGFUSE_BASE_URL` to the local instance URL.

The application uses Langfuse in the following way:

- Each Sidekick turn and resume is an observed agent trace.
- The trace is attributed with the authenticated user ID and Sidekick session
  ID.
- LangChain/LangGraph callbacks attach worker model calls to the same trace.
- The evaluator model call is included in the same trace.
- `password`, `password_hash`, `token`, `api_key`, `authorization`, and
  `secret` fields are masked before export.
- Message input and output capture is disabled at the FastAPI trace level.
- Traces flush and shut down with the FastAPI lifespan.

`POSTGRES_URI` is used for both SQLAlchemy and LangGraph. At startup, FastAPI
tries to create the configured database if it is missing, then creates the
SQLAlchemy tables through `Base.metadata.create_all`.

Never commit real API keys, passwords, SMTP credentials, or JWT secrets.
Replace the default JWT secret before running in a shared environment.

## Database tables

SQLAlchemy creates these tables in the PostgreSQL database:

| Table | Purpose |
|---|---|
| `sidekick_users` | User ID, name, unique email, bcrypt password hash, and creation time |
| `sidekick_sessions` | Owner, title, and timestamps |

Each session record is linked to a user through `user_id`. LangGraph also stores
checkpoint rows in the same PostgreSQL database, keyed by the Sidekick session
ID.

## Running the application

Start the FastAPI backend:

```bash
uv run sidekick-api
```

In another terminal, start the Streamlit UI:

```bash
uv run streamlit run src/langchain_project/app.py
```

Open the Streamlit URL printed by Streamlit, normally
`http://localhost:8501`.

Use the following endpoints for a quick API check:

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/docs
```

## Complete application flow

### 1. Backend startup

1. FastAPI enters its lifespan handler.
2. SQLAlchemy reads `POSTGRES_URI`.
3. The database initializer connects to PostgreSQL's `postgres` database and
   creates the configured database if necessary.
4. `Base.metadata.create_all()` creates `sidekick_users` and
   LangGraph's PostgreSQL checkpointer; todos and interrupt/paused state are also
   reconstructed from the graph state.
5. The backend starts listening for authenticated and health requests.
6. When FastAPI shuts down, active agent MCP and PostgreSQL resources are
   cleaned up.

### 2. Sign up

1. Streamlit submits name, email, and password to `POST /auth/signup`.
2. FastAPI normalizes the email to lowercase.
3. SQLAlchemy checks whether the email already exists.
4. A bcrypt hash is generated for the password; the raw password is not stored.
5. The user is inserted into `sidekick_users`.
6. FastAPI returns a seven-day JWT bearer token.
7. Streamlit stores the token in Streamlit session state and calls
   `GET /auth/me`.

### 3. Log in

1. Streamlit submits email and password to `POST /auth/login`.
2. FastAPI finds the user and verifies the bcrypt password hash.
3. Invalid credentials return `401`.
4. A valid login returns the JWT used for subsequent API calls.

The Streamlit UI sends this header on authenticated requests:

```text
Authorization: Bearer <jwt>
```

### 4. Authorization

`get_current_user` verifies the JWT signature and expiration, extracts the user
ID, and loads the user from PostgreSQL. Session routes apply both the JWT user
and `SidekickSessionRecord.user_id` filter, preventing users from opening,
modifying, resetting, or deleting another user's sessions.

### 5. Create a session

1. Streamlit calls `POST /sessions`.
2. FastAPI generates a UUID and creates a `Sidekick` instance with that ID.
3. Sidekick setup starts MCP browser/filesystem tools and opens an
   `AsyncPostgresSaver` checkpointer.
4. A `sidekick_sessions` row is inserted with the owning user ID and title.
5. The live Sidekick object is stored in the backend's `active_sessions` map.

### 6. Open an existing session

1. Streamlit calls `POST /sessions/{session_id}/open`.
2. FastAPI verifies ownership by matching both session ID and user ID.
3. If the session is not already active, FastAPI creates a new Sidekick instance
   with the same session ID, allowing LangGraph to recover its Postgres
   checkpoint state.
4. Chat history and todos are reconstructed from LangGraph PostgreSQL
   checkpoint state. Interrupt/paused state is read from graph tasks.
5. If the session is already active, FastAPI returns the live state.

### 7. Send a message

1. Streamlit submits the message and optional success criteria.
2. FastAPI verifies session ownership and that the session was opened.
3. `Sidekick.run_turn()` builds the worker payload and stores the conversation
   thread under `sidekick_id` in LangGraph.
4. The worker uses Bedrock and available tools to complete the task.
5. The Todo and PII middleware, tool-error wrapper, model limit, and human-in-the-loop
   middleware enforce the Sidekick policies.
6. The evaluator compares the latest answer with the success criteria.
7. A turn is accepted, retried, or stopped for missing user input.
8. LangGraph saves the agent checkpoint; the SQL session record keeps the
   title and timestamps. Separate chat-history, todo, and paused columns are
   not duplicated in SQLAlchemy.

If a sensitive action or human-only action needs approval, the worker returns
an interrupt instead of continuing. Streamlit displays **Approve and continue**.

### 8. Resume an interrupted session

1. Streamlit calls `POST /sessions/{session_id}/resume`.
2. FastAPI verifies ownership and forwards the approval to the live LangGraph
   worker.
3. The run continues with the existing thread ID and checkpointer state.
4. The resulting graph state is persisted by LangGraph. The SQL title and
   timestamps are updated separately.

### 9. Reset or delete

**Reset**

- Verifies ownership.
- Cleans up the active Sidekick and MCP resources.
- Creates a fresh Sidekick using the same session ID.
- Deletes the LangGraph checkpoint for the thread and creates a fresh thread.
- Clears the title metadata in `sidekick_sessions`.

**Delete**

- Verifies ownership.
- Deletes the `sidekick_sessions` row.
- Removes and cleans up the live session instance.
- Deletes the LangGraph checkpoint thread for the session.

### 10. Log out

Streamlit clears the token, user, active session ID, history, and todo state.
Deleting or expiring the JWT is not currently implemented server-side; because
this is a stateless JWT, it remains valid until it expires or
`SIDEKICK_JWT_SECRET` changes.

## API summary

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Health check |
| `POST` | `/auth/signup` | Create an account and receive a JWT |
| `POST` | `/auth/login` | Log in and receive a JWT |
| `GET` | `/auth/me` | Return the authenticated user |
| `GET` | `/sessions` | List the user's sessions |
| `POST` | `/sessions` | Create a session |
| `POST` | `/sessions/{id}/open` | Open and restore a session |
| `POST` | `/sessions/{id}/turn` | Send a message |
| `POST` | `/sessions/{id}/resume` | Approve and continue |
| `POST` | `/sessions/{id}/reset` | Clear a session and start fresh |
| `DELETE` | `/sessions/{id}` | Delete a session |

FastAPI's interactive API documentation is available at `/docs`.

## Development

Compile Python files:

```bash
uv run python -m compileall -q src
```

Refresh pinned dependencies:

```bash
uv pip compile pyproject.toml --python-version 3.12 --output-file requirements.txt
```
