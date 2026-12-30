from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

import httpx
from pwdlib import PasswordHash
from sqlalchemy import func, select
from fastapi import Depends, status
from sqlalchemy.ext.asyncio import AsyncSession
from database.connection import  AsyncSessionLocal
from database.database_schema import Expense, User
from fastapi import HTTPException

password_hash = PasswordHash.recommended()
EXCHANGE_RATE_API_URL = "https://open.er-api.com/v6/latest/{currency}"


async def get_exchange_rate_to_inr(currency: str) -> Decimal:
    """Fetch the live exchange rate from `currency` to INR."""
    code = currency.strip().upper()
    if code == "INR":
        return Decimal("1.000000")

    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(EXCHANGE_RATE_API_URL.format(currency=code))
        response.raise_for_status()
        data = response.json()

    if data.get("result") != "success":
        raise ValueError(f"Unsupported currency code: {code}")

    rate = data.get("rates", {}).get("INR")
    if rate is None:
        raise ValueError(f"INR exchange rate not available for: {code}")

    return Decimal(str(rate)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


async def add_expense(
    user_id: int,
    amount: Decimal,
    currency: str,
    category: str,
    description: Optional[str] = None,
) -> Expense:
    """Create and save a new expense entry, converting non-INR amounts to INR."""
    normalized_currency = currency.strip().upper()
    exchange_rate = await get_exchange_rate_to_inr(normalized_currency)
    total_amount = (amount * exchange_rate).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    async with AsyncSessionLocal() as session:

        expense = Expense(
            user_id=user_id,
            amount=amount,
            currency=normalized_currency,
            exchange_rate=exchange_rate,
            total_amount=total_amount,
            description=description,
            category=category,
        )

        session.add(expense)
        await session.commit()
        await session.refresh(expense)
        return expense


async def get_user_by_id(session: AsyncSession, user_id: int) -> Optional[User]:
    """Fetch a user by primary key ID."""
    result = await session.execute(select(User).where(User.id == user_id))
    return result.scalar_one_or_none()


async def get_user_by_email(session: AsyncSession, email: str) -> Optional[User]:
    """Fetch a user by normalized email address."""
    normalized_email = email.strip().lower()
    result = await session.execute(select(User).where(User.email == normalized_email))
    return result.scalar_one_or_none()


async def create_user(
    session: AsyncSession,
    email: str,
    password: str,
    full_name: Optional[str] = None,
) -> User:
    """Create and persist a new user account with an Argon2-hashed password."""
    normalized_email = email.strip().lower()
    user = User(
        email=normalized_email,
        hashed_password=password_hash.hash(password),
        full_name=full_name,
    )

    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def authenticate_user(
    session: AsyncSession,
    email: str,
    password: str,
) -> Optional[User]:
    """Verify user credentials and return the user if valid, otherwise None."""
    user = await get_user_by_email(session, email)
    if user is None:
        return None
    if not password_hash.verify(password, user.hashed_password):
        return None
    return user



async def get_expense(session: AsyncSession, user_id: int, filter_by, expense_id) -> list[dict]:
    """Fetch total expenses (in INR) grouped by category for the given user ID."""

    if filter_by == 'category':

        result = await session.execute(
            select(
                Expense.category,
                func.sum(Expense.total_amount).label("total_amount"),
            )
            .where(Expense.user_id == user_id)
            .group_by(Expense.category)
        )
        return [
            {"category": row.category, "total_amount": row.total_amount}
            for row in result.all()
        ]
    
    elif expense_id is not None:
        result = await session.execute(
                select(Expense).where(
                    Expense.id == expense_id,
                    Expense.user_id == user_id,
                )
            )
        return list(result.scalars().all())

    else:
        raise HTTPException(
            status_code= status.HTTP_400_BAD_REQUEST,
            detail='provide either expensse id or filter-by'

        )

async def update_expense(
    session: AsyncSession,
    user_id: int,
    expense_id: int,
    category: Optional[str] = None,
    description: Optional[str] = None,
) -> Optional[Expense]:
    """Update the category and/or description of an expense owned by `user_id`."""
    result = await session.execute(
        select(Expense).where(
            Expense.id == expense_id,
            Expense.user_id == user_id,
        )
    )
    expense = result.scalar_one_or_none()
    if expense is None:
        return None

    if category is not None:
        expense.category = category
    if description is not None:
        expense.description = description

    await session.commit()
    await session.refresh(expense)
    return expense


async def delete_expense(
    session: AsyncSession,
    user_id: int,
    expense_id: int,
) -> bool:
    """Delete an expense owned by `user_id`. Returns True if deleted, else False."""
    result = await session.execute(
        select(Expense).where(
            Expense.id == expense_id,
            Expense.user_id == user_id,
        )
    )
    expense = result.scalar_one_or_none()
    if expense is None:
        return False

    await session.delete(expense)
    await session.commit()
    return True

    



