import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.commerce import FLOW, due_time
from app.db import Session, engine
from app.db.models import Order, OrderEvent
from app.policies import now


async def tick() -> int:
    async with Session.begin() as session:
        orders = list(
            await session.scalars(
                select(Order)
                .where(Order.due <= now())
                .order_by(Order.due)
                .limit(50)
                .with_for_update(skip_locked=True)
            )
        )
        for order in orders:
            at = now()
            scheduled = order.due or at
            order.status = FLOW[order.status][0]
            order.due = due_time(order, scheduled)
            session.add(
                OrderEvent(order_id=order.id, user_id=order.user_id, at=at, status=order.status)
            )
        return len(orders)


async def run() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        while True:
            try:
                if not await tick():
                    await asyncio.sleep(0.5)
            except SQLAlchemyError:
                logging.exception("Simulator database operation failed")
                await asyncio.sleep(2)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
