# Software Expense Tracker API

A FastAPI backend for tracking software and team expenses in PostgreSQL with JWT authentication, Argon2 password hashing, and automatic live currency conversion to **INR**.

## Features

- **Account & Auth:** Sign up (`POST /accounts`), log in (`POST /login`) for a JWT bearer token, and verify identity (`GET /me`).
- **Password Security:** Passwords hashed with Argon2 via `pwdlib[argon2]`.
- **Expense CRUD:** Create, filter/group by category, fetch by ID, update (`category` / `description`), and delete expenses — all scoped to the logged-in user.
- **Live Currency Conversion:** Non-`INR` expenses automatically fetch the live exchange rate to `INR` from `https://open.er-api.com/v6/latest/{currency}` and compute `total_amount = amount * exchange_rate` rounded to 2 decimal places (`INR` uses `1.000000`).
- **Async PostgreSQL:** SQLAlchemy 2.0 asyncio + `asyncpg`.
- **Tested:** 63 `pytest` unit & edge-case tests with mocked DB and HTTP calls.

## Project Structure

```text
.
├── main.py                      # FastAPI app, schemas, JWT dependency, endpoints
├── database/
│   ├── connection.py            # Settings (.env), async engine, session factory, get_db, init_db
│   ├── database_schema.py       # SQLAlchemy ORM models (User, Expense)
│   └── crud.py                  # Async CRUD helpers & exchange-rate fetcher
├── installs.txt                 # Python dependencies
├── .env.example                 # Environment variable template (copy to .env)
├── test_main.py                 # Pytest test suite (63 tests)
├── Dockerfile                   # Container build definition
└── .dockerignore
```

## Local Setup

1. **Create and activate a virtual environment**

   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```

2. **Install dependencies**

   ```powershell
   pip install -r installs.txt
   ```

3. **Configure environment variables**

   Copy `.env.example` to `.env` and fill in your values:

   ```powershell
   Copy-Item .env.example .env
   ```

   | Variable | Description |
   | --- | --- |
   | `DATABASE_URL` | Async PostgreSQL URL (`postgresql+asyncpg://...`) |
   | `SECRET_KEY` | Strong random secret used to sign JWTs |
   | `ALGORITHM` | JWT signing algorithm (default: `HS256`) |
   | `ACCESS_TOKEN_EXPIRE_MINUTES` | Token lifetime in minutes (default: `30`) |
   | `DEBUG` | Enable SQLAlchemy SQL query logging (`true` / `false`) |

4. **Create database tables**

   ```powershell
   .\venv\Scripts\python.exe -c "import asyncio; from database.connection import init_db; asyncio.run(init_db())"
   ```

5. **Run the API server**

   ```powershell
   .\venv\Scripts\fastapi.exe dev main.py
   ```

   Open interactive Swagger docs at `http://127.0.0.1:8000/docs`.

## API Endpoints

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `POST` | `/accounts` | No | Create a new user account (`201 Created`, `409` on duplicate email) |
| `POST` | `/login` | No | Authenticate and receive a JWT `access_token` |
| `GET` | `/me` | Bearer JWT | Return the currently authenticated user |
| `POST` | `/expenses` | Bearer JWT | Add an expense (`amount`, 3-letter `currency`, `category` ≤ 15 chars, optional `description`) and auto-convert to `INR` |
| `GET` | `/expense` | Bearer JWT | Query with `?filter_by=category` for category totals in INR, or `?expense_id=<id>` for a single row |
| `PATCH` | `/expenses/{expense_id}` | Bearer JWT | Update `category` and/or `description` of an expense you own |
| `DELETE` | `/expenses/{expense_id}` | Bearer JWT | Delete an expense you own (`204 No Content`) |

### Authenticating in Swagger UI (`/docs`)

1. Call `POST /login` and copy the `access_token` value.
2. Click **Authorize** at the top of `/docs`.
3. Paste only the raw token (no `Bearer ` prefix or quotes) and click **Authorize**.

## Running Tests

The test suite mocks the database and external exchange-rate API, so it runs fast and offline:

```powershell
.\venv\Scripts\pytest.exe -v
```

## Docker

Build the image:

```powershell
docker build -t expense-tracker .
```

Run the container with your local `.env` file:

```powershell
docker run --env-file .env -p 8000:8000 expense-tracker
```

The API will be available at `http://localhost:8000/docs`.





# ai failure is its forget to check user id at the time of creatin, causing same user entries without any user id
