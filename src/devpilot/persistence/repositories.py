from sqlalchemy import select


async def get(c, table, key, lock=False):
    q = select(table).where(table.c.id == key)
    return (
        (await c.execute(q.with_for_update() if lock else q)).mappings().one_or_none()
    )


async def update(c, table, key, **values):
    await c.execute(table.update().where(table.c.id == key).values(**values))
