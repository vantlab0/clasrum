"""Set/reset a local password for an existing user (admin utility).

Usage:
  cd backend
  python scripts/set_password.py user@example.com 'new-password'
"""
from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select

from app.core.security import hash_password, password_problem
from app.db.models import User
from app.db.session import session_scope


async def main(email: str, password: str) -> int:
    problem = password_problem(password)
    if problem:
        print(f"Invalid password: {problem}")
        return 2
    async with session_scope() as db:
        result = await db.execute(select(User).where(User.email == email.strip().lower()))
        user = result.scalar_one_or_none()
        if user is None:
            print(f"No user found for email: {email}")
            return 1
        user.password_hash = hash_password(password)
        user.is_active = True
        await db.flush()
        print(f"Password updated for {user.email} (id={user.id})")
        return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python scripts/set_password.py <email> <new-password>")
        raise SystemExit(2)
    raise SystemExit(asyncio.run(main(sys.argv[1], sys.argv[2])))
