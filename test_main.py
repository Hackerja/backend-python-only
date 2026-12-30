from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import main
from database.connection import get_db, settings
from database.crud import get_exchange_rate_to_inr
from database.database_schema import Expense, User


# ---------------------------------------------------------------------------
# Helpers & Fixtures (shared setup reused across tests)
# ---------------------------------------------------------------------------

def make_fake_user(user_id: int = 1, email: str = "test@example.com") -> User:
    # Build an in-memory User object so tests never hit the real database.
    return User(
        id=user_id,
        email=email,
        hashed_password="hashed-secret-value",
        full_name="Test User",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def make_fake_expense(
    expense_id: int = 3,
    user_id: int = 1,
    amount: Decimal = Decimal("10.00"),
    currency: str = "USD",
    exchange_rate: Decimal = Decimal("93.525357"),
    total_amount: Decimal = Decimal("935.25"),
    category: str = "Cloud",
    description: str = "AWS hosting",
) -> Expense:
    # Build an in-memory Expense ORM object to return from mocked CRUD calls.
    return Expense(
        id=expense_id,
        user_id=user_id,
        amount=amount,
        currency=currency,
        exchange_rate=exchange_rate,
        total_amount=total_amount,
        category=category,
        description=description,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


@pytest.fixture
def client():
    # Create a FastAPI TestClient and clear dependency overrides after each test.
    test_client = TestClient(main.app)
    yield test_client
    main.app.dependency_overrides.clear()


@pytest.fixture
def auth_client(client):
    # Override auth and DB dependencies so protected routes run as fake user id=1
    # without needing a live JWT lookup or a real Supabase connection.
    fake_user = make_fake_user()

    async def override_current_user():
        return fake_user

    async def override_get_db():
        yield AsyncMock()

    main.app.dependency_overrides[main.get_current_user] = override_current_user
    main.app.dependency_overrides[get_db] = override_get_db
    return client


# ---------------------------------------------------------------------------
# 1. JWT & Auth Wall Tests
# ---------------------------------------------------------------------------

def test_create_access_token_contains_sub_and_exp():
    # Create a token for user id "1" and decode it to confirm the payload.
    token = main.create_access_token("1")
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    assert payload["sub"] == "1"
    assert "exp" in payload


@pytest.mark.parametrize(
    "method,url,kwargs",
    [
        ("GET", "/me", {}),
        ("POST", "/expenses", {"json": {"amount": "10.00", "currency": "USD", "category": "Cloud"}}),
        ("GET", "/expense", {"params": {"filter_by": "category"}}),
        ("PATCH", "/expenses/1", {"json": {"category": "Food"}}),
        ("DELETE", "/expenses/1", {}),
    ],
)
def test_protected_routes_require_token(client, method, url, kwargs):
    # Calling any protected endpoint without an Authorization header must return 401.
    response = client.request(method, url, **kwargs)
    assert response.status_code == 401


def test_invalid_jwt_returns_401(client):
    # A malformed or tampered Bearer token must be rejected with 401.
    response = client.get("/me", headers={"Authorization": "Bearer not.a.real.jwt"})
    assert response.status_code == 401


def test_read_me_returns_user_without_password(auth_client):
    # /me should return the current user's profile and never expose hashed_password.
    response = auth_client.get("/me")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == 1
    assert body["email"] == "test@example.com"
    assert "hashed_password" not in body


# ---------------------------------------------------------------------------
# 2. Input Schema Validation Tests (ExpenseCreate)
# ---------------------------------------------------------------------------

def test_expense_create_normalizes_currency_to_uppercase():
    # Lowercase "inr" should be automatically converted to "INR".
    payload = main.ExpenseCreate(amount="25.00", currency="inr", category="Food")
    assert payload.currency == "INR"


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"amount": "10.00", "category": "Cloud"},                      # missing currency
        {"amount": "10.00", "currency": "US", "category": "Cloud"},    # currency too short
        {"amount": "10.00", "currency": "123", "category": "Cloud"},   # non-letter currency
        {"amount": "10.00", "currency": "USD"},                        # missing category
        {"amount": "10.00", "currency": "USD", "category": "A" * 16},  # category > 15 chars
        {"amount": "0.00", "currency": "USD", "category": "Cloud"},    # amount must be > 0
        {"amount": "-5.00", "currency": "USD", "category": "Cloud"},   # negative amount
    ],
)
def test_expense_create_rejects_invalid_inputs(bad_payload):
    # Every invalid payload above should raise a Pydantic ValidationError.
    with pytest.raises(ValidationError):
        main.ExpenseCreate(**bad_payload)


# ---------------------------------------------------------------------------
# 3. Accounts & Login Tests
# ---------------------------------------------------------------------------

def test_create_account_success(client):
    # Override DB so the route doesn't connect to Postgres.
    async def override_get_db():
        yield AsyncMock()

    main.app.dependency_overrides[get_db] = override_get_db
    fake_user = make_fake_user()

    # Pretend email does not exist yet, then return our fake created user.
    with (
        patch("main.get_user_by_email", new_callable=AsyncMock, return_value=None),
        patch("main.create_user", new_callable=AsyncMock, return_value=fake_user),
    ):
        response = client.post(
            "/accounts",
            json={
                "email": "test@example.com",
                "password": "strongpassword123",
                "full_name": "Test User",
            },
        )

    assert response.status_code == 201
    assert response.json()["email"] == "test@example.com"
    assert "hashed_password" not in response.json()


def test_create_account_duplicate_email_returns_409(client):
    async def override_get_db():
        yield AsyncMock()

    main.app.dependency_overrides[get_db] = override_get_db

    # Pretend the email is already registered -> route should return 409 Conflict.
    with patch("main.get_user_by_email", new_callable=AsyncMock, return_value=make_fake_user()):
        response = client.post(
            "/accounts",
            json={"email": "test@example.com", "password": "strongpassword123"},
        )

    assert response.status_code == 409


def test_login_success_returns_bearer_token(client):
    async def override_get_db():
        yield AsyncMock()

    main.app.dependency_overrides[get_db] = override_get_db

    # Valid credentials should return 200 with a bearer access_token.
    with patch("main.authenticate_user", new_callable=AsyncMock, return_value=make_fake_user()):
        response = client.post(
            "/login",
            json={"email": "test@example.com", "password": "strongpassword123"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert "access_token" in body


def test_login_invalid_credentials_returns_401(client):
    async def override_get_db():
        yield AsyncMock()

    main.app.dependency_overrides[get_db] = override_get_db

    # authenticate_user returning None means wrong email/password -> 401.
    with patch("main.authenticate_user", new_callable=AsyncMock, return_value=None):
        response = client.post(
            "/login",
            json={"email": "test@example.com", "password": "wrongpassword"},
        )

    assert response.status_code == 401


# ---------------------------------------------------------------------------
# 4. Expense CRUD Endpoint Tests
# ---------------------------------------------------------------------------

def test_create_expense_success(auth_client):
    fake_expense = make_fake_expense()

    # Mock add_expense so we verify the endpoint forwards current_user.id and returns 201.
    with patch("main.add_expense", new_callable=AsyncMock, return_value=fake_expense) as mock_add:
        response = auth_client.post(
            "/expenses",
            json={
                "amount": "10.00",
                "currency": "usd",
                "category": "Cloud",
                "description": "AWS hosting",
            },
        )

    assert response.status_code == 201
    assert response.json()["total_amount"] == "935.25"
    # Confirm user_id came from auth (1) and currency was uppercased ("USD").
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs["user_id"] == 1
    assert mock_add.call_args.kwargs["currency"] == "USD"


def test_create_expense_unsupported_currency_returns_400(auth_client):
    # ValueError from exchange rate lookup should map to 400 Bad Request.
    with patch(
        "main.add_expense",
        new_callable=AsyncMock,
        side_effect=ValueError("Unsupported currency code: XYZ"),
    ):
        response = auth_client.post(
            "/expenses",
            json={"amount": "10.00", "currency": "XYZ", "category": "Cloud"},
        )

    assert response.status_code == 400


def test_create_expense_api_failure_returns_502(auth_client):
    # Network/HTTP failure from the exchange rate API should map to 502 Bad Gateway.
    with patch(
        "main.add_expense",
        new_callable=AsyncMock,
        side_effect=httpx.ConnectError("API down"),
    ):
        response = auth_client.post(
            "/expenses",
            json={"amount": "10.00", "currency": "USD", "category": "Cloud"},
        )

    assert response.status_code == 502


def test_list_expenses_grouped_by_category(auth_client):
    grouped_rows = [
        {"category": "Cloud", "total_amount": Decimal("3273.39")},
        {"category": "Software", "total_amount": Decimal("1699.00")},
    ]

    with patch("main.get_expense", new_callable=AsyncMock, return_value=grouped_rows):
        response = auth_client.get("/expense", params={"filter_by": "category"})

    assert response.status_code == 200
    body = response.json()
    assert body[0]["category"] == "Cloud"
    assert body[0]["total_amount"] == "3273.39"


def test_list_expenses_by_expense_id(auth_client):
    fake_expense = make_fake_expense(expense_id=3)

    with patch("main.get_expense", new_callable=AsyncMock, return_value=[fake_expense]):
        response = auth_client.get("/expense", params={"expense_id": 3})

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] == 3


def test_update_expense_requires_at_least_one_field(auth_client):
    # Sending an empty PATCH body (no category or description) must return 400.
    response = auth_client.patch("/expenses/3", json={})
    assert response.status_code == 400


def test_update_expense_not_found_returns_404(auth_client):
    with patch("main.update_expense", new_callable=AsyncMock, return_value=None):
        response = auth_client.patch("/expenses/999", json={"category": "Travel"})
    assert response.status_code == 404


def test_update_expense_success(auth_client):
    updated = make_fake_expense(category="Travel", description="Flight")

    with patch("main.update_expense", new_callable=AsyncMock, return_value=updated):
        response = auth_client.patch(
            "/expenses/3",
            json={"category": "Travel", "description": "Flight"},
        )

    assert response.status_code == 200
    assert response.json()["category"] == "Travel"
    assert response.json()["description"] == "Flight"


def test_delete_expense_not_found_returns_404(auth_client):
    with patch("main.delete_expense", new_callable=AsyncMock, return_value=False):
        response = auth_client.delete("/expenses/999")
    assert response.status_code == 404


def test_delete_expense_success_returns_204(auth_client):
    with patch("main.delete_expense", new_callable=AsyncMock, return_value=True):
        response = auth_client.delete("/expenses/3")
    assert response.status_code == 204


# ---------------------------------------------------------------------------
# 5. Exchange Rate Helper Unit Test
# ---------------------------------------------------------------------------

def test_exchange_rate_for_inr_is_one():
    # For INR, the helper must immediately return 1.000000 with no HTTP request.
    import asyncio

    rate = asyncio.run(get_exchange_rate_to_inr("inr"))
    assert rate == Decimal("1.000000")


# ---------------------------------------------------------------------------
# 6. Strict JWT Edge Cases (expired, wrong secret, missing/bad sub, deleted user)
# ---------------------------------------------------------------------------

def test_expired_jwt_returns_401(client):
    # A token whose expiry timestamp is in the past must be rejected with 401.
    expired_payload = {
        "sub": "1",
        "exp": datetime.now(timezone.utc) - timedelta_seconds(60),
    }
    token = jwt.encode(expired_payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    response = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def timedelta_seconds(seconds: int):
    # Small helper to keep timestamp math readable.
    from datetime import timedelta

    return timedelta(seconds=seconds)


def test_jwt_signed_with_wrong_secret_returns_401(client):
    # A token signed with a different secret key must fail signature verification.
    payload = {
        "sub": "1",
        "exp": datetime.now(timezone.utc) + timedelta_seconds(300),
    }
    bad_token = jwt.encode(payload, "wrong-secret-key", algorithm=settings.ALGORITHM)
    response = client.get("/me", headers={"Authorization": f"Bearer {bad_token}"})
    assert response.status_code == 401


def test_jwt_missing_sub_claim_returns_401(client):
    # A token without a "sub" (user ID) claim must be rejected with 401.
    payload = {"exp": datetime.now(timezone.utc) + timedelta_seconds(300)}
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    response = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_jwt_non_integer_sub_returns_401(client):
    # "sub" must convert to an integer user ID; "abc" should return 401.
    payload = {
        "sub": "abc",
        "exp": datetime.now(timezone.utc) + timedelta_seconds(300),
    }
    token = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    response = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_jwt_for_deleted_user_returns_401(client):
    # Even a valid JWT must return 401 if the user no longer exists in the DB.
    async def override_get_db():
        yield AsyncMock()

    main.app.dependency_overrides[get_db] = override_get_db
    token = main.create_access_token("999")

    with patch("main.get_user_by_id", new_callable=AsyncMock, return_value=None):
        response = client.get("/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


# ---------------------------------------------------------------------------
# 7. Strict Schema & Query-Parameter Validation Edge Cases
# ---------------------------------------------------------------------------

def test_expense_create_accepts_category_at_exact_max_length():
    # Exactly 15 characters is the allowed maximum for category.
    payload = main.ExpenseCreate(amount="10.00", currency="USD", category="A" * 15)
    assert len(payload.category) == 15


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"amount": "10.123", "currency": "USD", "category": "Cloud"},          # 3 decimal places
        {"amount": "12345678901.00", "currency": "USD", "category": "Cloud"},  # > 12 total digits
        {"amount": "10.00", "currency": "USDD", "category": "Cloud"},          # 4-letter currency
        {"amount": "10.00", "currency": " US", "category": "Cloud"},           # leading space
    ],
)
def test_expense_create_strict_boundary_rejections(bad_payload):
    with pytest.raises(ValidationError):
        main.ExpenseCreate(**bad_payload)


@pytest.mark.parametrize(
    "bad_user",
    [
        {"email": "not-an-email", "password": "strongpassword123"},      # invalid email format
        {"email": "a@b.com", "password": "short"},                       # password < 8 chars
        {"email": "a@b.com", "password": "a" * 129},                     # password > 128 chars
    ],
)
def test_user_create_rejects_invalid_inputs(bad_user):
    with pytest.raises(ValidationError):
        main.UserCreate(**bad_user)


def test_expense_update_rejects_category_over_100_chars():
    with pytest.raises(ValidationError):
        main.ExpenseUpdate(category="X" * 101)


@pytest.mark.parametrize(
    "method,url,params",
    [
        ("GET", "/expense", {"filter_by": "invalid"}),   # only "category" is allowed
        ("GET", "/expense", {"expense_id": "abc"}),      # expense_id must be int
        ("PATCH", "/expenses/abc", {}),                  # path param must be int
        ("DELETE", "/expenses/abc", {}),                 # path param must be int
    ],
)
def test_invalid_query_and_path_params_return_422(auth_client, method, url, params):
    kwargs = {"params": params} if params else {}
    if method == "PATCH":
        kwargs["json"] = {"category": "Food"}
    response = auth_client.request(method, url, **kwargs)
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# 8. Ownership, Spoofing & Partial-Update Edge Cases
# ---------------------------------------------------------------------------

def test_create_expense_ignores_spoofed_user_id_in_body(auth_client):
    # Even if a client sends user_id=999 in the JSON body, the endpoint must
    # always save the expense under the authenticated user's id (1).
    fake_expense = make_fake_expense(user_id=1)

    with patch("main.add_expense", new_callable=AsyncMock, return_value=fake_expense) as mock_add:
        response = auth_client.post(
            "/expenses",
            json={
                "user_id": 999,
                "amount": "10.00",
                "currency": "USD",
                "category": "Cloud",
            },
        )

    assert response.status_code == 201
    assert mock_add.call_args.kwargs["user_id"] == 1


def test_update_expense_only_description_leaves_category_none(auth_client):
    # Updating only description should pass category=None so CRUD keeps it unchanged.
    updated = make_fake_expense(description="Renamed item")

    with patch("main.update_expense", new_callable=AsyncMock, return_value=updated) as mock_upd:
        response = auth_client.patch("/expenses/3", json={"description": "Renamed item"})

    assert response.status_code == 200
    assert mock_upd.call_args.kwargs["category"] is None
    assert mock_upd.call_args.kwargs["description"] == "Renamed item"
    assert mock_upd.call_args.kwargs["user_id"] == 1


def test_update_expense_only_category_leaves_description_none(auth_client):
    # Updating only category should pass description=None so CRUD keeps it unchanged.
    updated = make_fake_expense(category="Travel")

    with patch("main.update_expense", new_callable=AsyncMock, return_value=updated) as mock_upd:
        response = auth_client.patch("/expenses/3", json={"category": "Travel"})

    assert response.status_code == 200
    assert mock_upd.call_args.kwargs["category"] == "Travel"
    assert mock_upd.call_args.kwargs["description"] is None


def test_list_expenses_missing_id_returns_empty_list(auth_client):
    # Asking for an expense_id that doesn't exist (or belongs to another user)
    # should return an empty list [] with 200 OK.
    with patch("main.get_expense", new_callable=AsyncMock, return_value=[]):
        response = auth_client.get("/expense", params={"expense_id": 9999})

    assert response.status_code == 200
    assert response.json() == []


def test_list_expenses_forwards_user_id_and_filter(auth_client):
    with patch("main.get_expense", new_callable=AsyncMock, return_value=[]) as mock_get:
        response = auth_client.get("/expense", params={"filter_by": "category"})

    assert response.status_code == 200
    assert mock_get.call_args.kwargs["user_id"] == 1
    assert mock_get.call_args.kwargs["filter_by"] == "category"


def test_list_expenses_handles_unexpected_db_error_with_500(auth_client):
    # If get_expense raises an unexpected exception, the endpoint must return 500.
    with patch("main.get_expense", new_callable=AsyncMock, side_effect=RuntimeError("DB down")):
        response = auth_client.get("/expense", params={"filter_by": "category"})

    assert response.status_code == 500
    assert "DB down" in response.json()["detail"]


def test_get_expense_crud_without_filter_or_id_raises_400():
    # Direct CRUD check: calling get_expense with neither filter_by nor expense_id
    # must raise HTTPException with status 400.
    import asyncio
    from fastapi import HTTPException
    from database.crud import get_expense

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(get_expense(AsyncMock(), user_id=1, filter_by=None, expense_id=None))

    assert exc_info.value.status_code == 400


# ---------------------------------------------------------------------------
# 9. Strict Exchange-Rate Helper Tests (mocked HTTP responses)
# ---------------------------------------------------------------------------

def _mock_httpx_client(json_data=None, status_error=None):
    # Helper to build a fake async httpx.AsyncClient context manager.
    fake_response = AsyncMock()
    if status_error is not None:
        fake_response.raise_for_status = lambda: (_ for _ in ()).throw(status_error)
    else:
        fake_response.raise_for_status = lambda: None
        fake_response.json = lambda: json_data

    fake_client = AsyncMock()
    fake_client.get = AsyncMock(return_value=fake_response)
    fake_client.__aenter__ = AsyncMock(return_value=fake_client)
    fake_client.__aexit__ = AsyncMock(return_value=False)
    return fake_client


def test_exchange_rate_rounds_to_6_decimal_places():
    # Non-INR rate must be rounded to 6 decimal places using ROUND_HALF_UP.
    import asyncio

    fake_client = _mock_httpx_client({"result": "success", "rates": {"INR": 83.1234567}})
    with patch("database.crud.httpx.AsyncClient", return_value=fake_client):
        rate = asyncio.run(get_exchange_rate_to_inr("usd"))

    assert rate == Decimal("83.123457")


def test_exchange_rate_raises_value_error_on_unsupported_currency():
    import asyncio

    fake_client = _mock_httpx_client({"result": "error"})
    with patch("database.crud.httpx.AsyncClient", return_value=fake_client):
        with pytest.raises(ValueError, match="Unsupported currency code: XYZ"):
            asyncio.run(get_exchange_rate_to_inr("XYZ"))


def test_exchange_rate_raises_value_error_when_inr_missing():
    import asyncio

    fake_client = _mock_httpx_client({"result": "success", "rates": {"EUR": 0.9}})
    with patch("database.crud.httpx.AsyncClient", return_value=fake_client):
        with pytest.raises(ValueError, match="INR exchange rate not available"):
            asyncio.run(get_exchange_rate_to_inr("USD"))


def test_exchange_rate_propagates_http_status_error():
    import asyncio

    request = httpx.Request("GET", "https://open.er-api.com/v6/latest/USD")
    response = httpx.Response(500, request=request)
    error = httpx.HTTPStatusError("Server error", request=request, response=response)
    fake_client = _mock_httpx_client(status_error=error)

    with patch("database.crud.httpx.AsyncClient", return_value=fake_client):
        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(get_exchange_rate_to_inr("USD"))


# ---------------------------------------------------------------------------
# 10. Strict Authentication Helper Tests (authenticate_user)
# ---------------------------------------------------------------------------

def test_authenticate_user_returns_none_when_user_not_found():
    import asyncio
    from database.crud import authenticate_user

    with patch("database.crud.get_user_by_email", new_callable=AsyncMock, return_value=None):
        result = asyncio.run(authenticate_user(AsyncMock(), "missing@example.com", "secret123"))

    assert result is None


def test_authenticate_user_returns_none_on_wrong_password():
    import asyncio
    from database.crud import authenticate_user

    fake_user = make_fake_user()
    with (
        patch("database.crud.get_user_by_email", new_callable=AsyncMock, return_value=fake_user),
        patch("database.crud.password_hash.verify", return_value=False),
    ):
        result = asyncio.run(authenticate_user(AsyncMock(), fake_user.email, "wrongpass"))

    assert result is None


def test_authenticate_user_returns_user_on_valid_password():
    import asyncio
    from database.crud import authenticate_user

    fake_user = make_fake_user()
    with (
        patch("database.crud.get_user_by_email", new_callable=AsyncMock, return_value=fake_user),
        patch("database.crud.password_hash.verify", return_value=True),
    ):
        result = asyncio.run(authenticate_user(AsyncMock(), fake_user.email, "rightpass"))

    assert result is fake_user
