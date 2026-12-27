import asyncio

from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db import Session, engine
from app.db.models import Dish, Restaurant
from scripts.dataset import read_archive


async def seed() -> None:
    restaurants, dishes, _ = read_archive(settings().dataset_file)
    dish_values = [
        dish.model_dump(exclude={"price"}) | {"price_paise": dish.price * 100} for dish in dishes
    ]
    async with Session.begin() as session:
        for model, values in (
            (Restaurant, [row.model_dump() for row in restaurants]),
            (Dish, dish_values),
        ):
            for start in range(0, len(values), 250):
                statement = insert(model).values(values[start : start + 250])
                await session.execute(
                    statement.on_conflict_do_update(
                        index_elements=["id"],
                        set_={
                            column.name: statement.excluded[column.name]
                            for column in model.__table__.columns
                            if column.name != "id"
                        },
                    )
                )
    await engine.dispose()
    print(f"Imported {len(restaurants)} restaurants and {len(dishes)} dishes.")


if __name__ == "__main__":
    asyncio.run(seed())
