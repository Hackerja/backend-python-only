from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional, Annotated, Literal

import httpx
import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
import json
import httpx
from database.connection import get_db, settings
from database.crud import (
    add_expense,
    authenticate_user,
    create_user,
    delete_expense,
    get_expense,
    get_expense_by_id,
    get_user_by_email,
    get_user_by_id,
    update_expense,
)
from database.database_schema import User

app = FastAPI(title="Software Expense Tracker", swagger_ui_parameters={"persistAuthorization": True })
bearer_scheme = HTTPBearer()


class ExpenseCreate(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    description: Optional[str] = None

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()


class ExpenseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: Optional[int]
    amount: Decimal
    currency: str
    exchange_rate: Decimal
    total_amount: Decimal
    category: Optional[str]
    description: Optional[str]
    created_at: datetime


class ExpenseUpdate(BaseModel):
    category: Optional[str] = Field(default=None, max_length=100)
    description: Optional[str] = None


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: Optional[str] = Field(default=None, max_length=255)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    full_name: Optional[str]
    created_at: datetime


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


def create_access_token(subject: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
    )
    payload = {"sub": subject, "exp": expire}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        )
        subject = payload.get("sub")
        if subject is None:
            raise credentials_exception
        user_id = int(subject)
    except (jwt.PyJWTError, ValueError):
        raise credentials_exception

    user = await get_user_by_id(db, user_id)
    if user is None:
        raise credentials_exception
    return user






FRANKFURTER_BASE_URL = "https://api.frankfurter.dev/v2"

async def get_exchange_rate(base_currency: str, quote_currency: str) -> Decimal:
    base = base_currency.upper()
    quote = quote_currency.upper()
    
    if base == quote:
        return Decimal("1.00")

    url = f"{FRANKFURTER_BASE_URL}/rate/{base}/{quote}"
    
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(url)
        
    if response.status_code == 422:
        raise HTTPException(status_code=400, detail="Unsupported currency code")
    response.raise_for_status()

    # Parse floats directly as Decimal for accurate financial math
    data = json.loads(response.text, parse_float=Decimal)
    return data["rate"]




@app.get("/me", response_model=UserResponse)
async def read_current_user(
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    return current_user


@app.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    user = await authenticate_user(db, payload.email, payload.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = create_access_token(subject=str(user.id))
    return TokenResponse(access_token=token)


@app.post(
    "/accounts",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_account(
    payload: UserCreate,
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    existing_user = await get_user_by_email(db, payload.email)
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    return await create_user(
        session=db,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
    )


@app.post(
    "/expenses",
    response_model=ExpenseResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_expense(
    payload: ExpenseCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExpenseResponse:
    try:
        return await add_expense(
            session=db,
            user_id=current_user.id,
            amount=payload.amount,
            currency=payload.currency,
            description=payload.description,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )
    except httpx.HTTPError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to fetch live exchange rate.",
        )




class CategoryExpenseSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    user_id: Optional[int] = None
    amount: Optional[Decimal] = None
    currency: Optional[str] = None
    exchange_rate: Optional[Decimal] = None
    total_amount: Optional[Decimal] = None
    category: Optional[str] = None
    description: Optional[str] = None
    created_at: Optional[datetime] = None

class expensepayload(BaseModel):
    filter_by: Optional[Literal['category']]
    expense_id: Optional[int]


@app.get(
    "/get",
    response_model=list[CategoryExpenseSummary],
    status_code=status.HTTP_200_OK,
)
async def list_expenses(
    filter_by: Optional[Literal['category']] = None,
    expense_id: Optional[int] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CategoryExpenseSummary]:
    try:
        return await get_expense(session=db, user_id=current_user.id, filter_by=filter_by, expense_id=expense_id)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error occurred while getting data: {e}",
        )


@app.patch(
    "/expenses/{expense_id}",
    response_model=ExpenseResponse,
    status_code=status.HTTP_200_OK,
)
async def edit_expense(
    expense_id: int,
    payload: ExpenseUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExpenseResponse:
    if payload.category is None and payload.description is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide at least one of 'category' or 'description' to update.",
        )

    updated = await update_expense(
        session=db,
        user_id=current_user.id,
        expense_id=expense_id,
        category=payload.category,
        description=payload.description,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Expense not found.",
        )
    return updated


@app.delete(
    "/expenses/{expense_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_expense(
    expense_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    deleted = await delete_expense(
        session=db,
        user_id=current_user.id,
        expense_id=expense_id,
    )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Expense not found.",
        )


@app.get(
    "/expenses/{expense_id}",
    response_model=ExpenseResponse,
    status_code=status.HTTP_200_OK,
)
async def read_expense(
    expense_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExpenseResponse:
    expense = await get_expense_by_id(
        session=db,
        user_id=current_user.id,
        expense_id=expense_id,
    )
    if expense is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Expense not found.",
        )
    return expense






    