#!/bin/bash
# Start script for web panel on Ubuntu VPS
set -e

cd "$(dirname "$0")"

# Load environment
if [ -f .env ]; then
    export $(grep -v '^#' .env | xargs)
fi

# Install/update dependencies
pip install -r requirements.txt

# Run database migrations if needed
python -c "
import asyncio
from db_engine import open_db, ensure_postgres_schema
async def init():
    db = await open_db()
    try:
        await ensure_postgres_schema(db)
    except:
        pass
    await db.close()
asyncio.run(init())
"

# Start the web panel
exec uvicorn app:app --host 0.0.0.0 --port 8080 --workers 1